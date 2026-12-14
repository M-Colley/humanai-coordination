"""Negotiate a pickup using signed files or a private TLS relay."""

import argparse
import getpass
import json
import sqlite3
import sys
import warnings
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from time import monotonic, sleep

from . import buyer, ledger, market, private_inference, private_sum, twin
from . import private_market as trade
from .cli import _configuration, _message, _write_message
from .messages import Identity, message_id, verify_message

_BOARD = {
    "demand-enrollment",
    "masked-demand",
    "masked-vote",
    "demand-commitment",
    "approval",
    "request",
    "quote",
    "reservation",
    "receipt",
}
_STORE = {"request", "quote", "reservation", "receipt", "not-selected"}


def _repeat_exact(path, row):
    """Allow a lost receipt response to be replayed. Reject conflicting output."""
    try:
        _write_message(path, row)
    except FileExistsError:
        if message_id(_message(path)) != message_id(row):
            raise ValueError("The destination contains a different signed message.") from None


class Exchange:
    """An append-only directory. Signed messages remain visible to its readers."""

    def __init__(self, path, role, timeout, *, store=False):
        self.path = path
        self.round = role
        self.timeout = timeout
        self.allowed = _STORE if store else _BOARD
        if not path.is_dir():
            raise ValueError("Create a fresh exchange directory for this round.")

    def _file(self, kind, key):
        if kind not in self.allowed:
            raise ValueError("That message must stay private.")
        return self.path / f"{kind}.{market._key(key)}.json"

    def send(self, message, *, send_guard=nullcontext):
        with send_guard():
            row = verify_message(message() if callable(message) else message)
            if row["round_id"] != self.round.round_id:
                raise ValueError("Wrong round for this exchange.")
            _repeat_exact(self._file(row["kind"], row["sender"]), row)

    def wait(self, kinds, key, *, closed_ok=False):
        end = monotonic() + self.timeout
        while True:
            if not closed_ok:
                self.round.require_open()
            for kind in kinds:
                path = self._file(kind, key)
                if path.exists():
                    signed = verify_message(_message(path), expected_sender=key)
                    if signed["kind"] != kind or signed["round_id"] != self.round.round_id:
                        raise ValueError("A signed message belongs to another step or round.")
                    return signed
            if monotonic() >= end:
                raise TimeoutError(
                    "A participant did not respond. Check the round before retrying."
                )
            sleep(0.1)

    def read(self, kind, key, *, closed_ok=False):
        return self.wait([kind], key, closed_ok=closed_ok)

    def households(self, kind):
        return [self.read(kind, key) for key in self.round.approval_keys]


def _shop(args, role, key):
    path = args.store / market._key(key)
    path.mkdir(exist_ok=True, mode=0o700)
    if path.is_symlink() or path.resolve() != args.store.resolve() / key:
        raise ValueError("Keep supplier messages within the store exchange.")
    return Exchange(path, role, args.timeout, store=True)


def _exchange(args, role, owner, *, store=False):
    if args.relay or args.invite:
        from .private_client import RelayExchange
        from .transport import Endpoint

        endpoint = (
            args.endpoint
            if args.invite
            else Endpoint.from_dict(_configuration(args.relay), args.relay.parent)
        )
        return RelayExchange(role, owner, endpoint, args.timeout, store=store)
    if store:
        return _shop(args, role, owner.public_key)
    return Exchange(args.board, role, args.timeout)


def _supplier(args, role, owner):
    if role.buyers or role.pool or owner.public_key not in role.suppliers:
        raise ValueError("Use the supplier's invitation and matching key.")
    shop = _exchange(args, role, owner, store=True)
    if args.recover_receipt:
        order = shop.read("reservation", role.coordinator, closed_ok=True)
        receipt = ledger.recover_receipt(role, owner.public_key, order, args.ledger)
        shop.send(receipt)
        return {
            "phase": "reserved",
            "quantity": receipt["payload"]["quantity"],
            "receipt_id": message_id(receipt),
        }
    if not args.supply:
        raise ValueError("Choose a supply policy before quoting.")
    policy = market.Supply.from_dict(_configuration(args.supply))
    inquiry = shop.read("request", role.coordinator)
    quote = ledger.quote(role, owner, inquiry, policy, args.ledger)
    shop.send(quote)
    order = shop.wait(("reservation", "not-selected"), role.coordinator)
    if order["kind"] == "not-selected":
        if order["recipient"] != owner.public_key or order["payload"] != {
            "quote_id": message_id(quote)
        }:
            raise ValueError("Decline does not identify this offer.")
        return {"phase": "not_selected"}
    receipt = ledger.reserve(role, owner, inquiry, quote, order, policy, args.ledger)
    shop.send(receipt)
    return {
        "phase": "reserved",
        "quantity": receipt["payload"]["quantity"],
        "receipt_id": message_id(receipt),
    }


def _coordinate(args, role, owner):
    if role.coordinator != owner.public_key or set(role.buyers) != set(role.approval_keys):
        raise ValueError("Use the coordinator key and a full roster.")
    board = Exchange(args.board, role, args.timeout)
    if args.recover_receipt:
        order = board.read("reservation", role.coordinator, closed_ok=True)
        key = order["recipient"]
        if key not in role.suppliers:
            raise ValueError("The reservation names an unknown supplier.")
        receipt = _shop(args, role, key).read("receipt", key, closed_ok=True)
        claims = ledger.verify_receipt(role, order, receipt)
        board.send(receipt)
        return {
            "phase": "reserved",
            "quantity": claims["quantity"],
            "receipt_id": message_id(receipt),
        }
    if not args.comparison_minor:
        raise ValueError("Set the shared comparison price.")
    comparison = args.comparison_minor
    inquiry = trade.request(
        role,
        owner,
        comparison,
        board.households("demand-enrollment"),
        board.households("masked-demand"),
    )
    board.send(inquiry)
    shops = {key: _shop(args, role, key) for key in role.suppliers}
    for shop in shops.values():
        shop.send(inquiry)
    quotes = [shop.read("quote", key) for key, shop in shops.items()]
    winner = trade.best_quote(role, inquiry, quotes)
    seller = winner["sender"]
    for quote in quotes:
        board.send(quote)
        if quote["sender"] != seller:
            shops[quote["sender"]].send(
                owner.sign(
                    "not-selected",
                    role.round_id,
                    {"quote_id": message_id(quote)},
                    quote["sender"],
                )
            )
    points = board.households("demand-commitment")
    rule = points[0]["payload"].get("fee_rule")
    approvals = board.households("approval")
    order = trade.finalize(role, owner, comparison, inquiry, quotes, points, approvals, rule=rule)
    board.send(order)
    shops[seller].send(order)
    receipt = shops[seller].read("receipt", seller, closed_ok=True)
    claims = ledger.verify_receipt(role, order, receipt)
    board.send(receipt)
    return {
        "phase": "reserved",
        "quantity": claims["quantity"],
        "fee_rule": rule,
        "receipt_id": message_id(receipt),
    }


def _ask(args, token, description, summary):
    from . import private_review

    print("\n" + private_review.summary(token, summary), file=sys.stderr)
    if args.details:
        print(json.dumps(summary, indent=2, allow_nan=False), file=sys.stderr)
    print(
        f"{description} Type {token} to proceed. Any other response stops here.",
        file=sys.stderr,
        flush=True,
    )
    if input().strip() != token:
        raise ValueError("Stopped by the owner.")


def _unlock(args):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = input() if args.password_stdin else getpass.getpass("Vault passphrase: ")
    return password


def _recover(args, role, owner):
    from aitwin.vault import Vault

    with Vault.open(args.evidence / "order.vault", _unlock(args)) as case:
        return _collect(args, role, owner, case)


def _collect(args, role, owner, case):
    from . import private_case

    stored, need, proposal, approval = private_case.decision(case)
    if stored != role or role.buyers != (owner.public_key,):
        raise ValueError("Use the invitation and key matching this encrypted decision.")
    board = _exchange(args, role, owner)
    terms = market.review(role, need, proposal)
    order = board.read("reservation", role.coordinator, closed_ok=True)
    receipt = board.read("receipt", terms["supplier"], closed_ok=True)
    proof = trade.proof(role, owner, need, proposal, approval, order, receipt)
    result = buyer.inspect_update(role, need, proof)
    private_case.finish(case, proof)
    return result


def _check_reminder(args, vault):
    from aitwin import intentions
    from aitwin.sensory_cue import SensoryCue

    if not args.reminder:
        if args.image or args.audio:
            raise ValueError("Choose a reminder for these sensory cues.")
        return
    cue = SensoryCue.from_files(image=args.image, audio=args.audio)
    if not any(m["id"] == args.reminder for m in intentions.check(vault, cue)["matches"]):
        raise ValueError("The selected reminder did not match. No participation.")


def _settings(path):
    data = _configuration(path)
    if not isinstance(data, dict):
        raise ValueError("Choose a local household policy.")
    market._shape(
        data,
        "ids",
        "target_days",
        "pack_size",
        "max_unit_minor",
        "reference_unit_minor",
        "extra_pickup_minor",
        "minimum_gain_minor",
        *(("outcome_ids",) if "outcome_ids" in data else ()),
    )
    return data


def _disclosure(ticket, unit, rules):
    """Show bounds an observer can compute if each possible set of rules passes."""
    rows = []
    for size in range(len(rules) + 1):
        for subset in combinations(rules, size):
            interval = private_inference.bounds(
                ticket.round,
                ticket.owner.public_key,
                ticket.total,
                unit,
                ticket.comparison_minor,
                subset,
            )
            if interval and interval[0] <= ticket.quantity <= interval[1]:
                rows.append(
                    {
                        "if_accepted": list(subset),
                        "possible_units": interval,
                        "reveals_exact_quantity": interval[0] == interval[1],
                    }
                )
    return rows


def _owner(args, role, owner):
    from aitwin.vault import Vault

    if role.buyers != (owner.public_key,):
        raise ValueError("Use the invitation that names only your own buyer key.")
    board = _exchange(args, role, owner)
    options = _settings(args.policy)
    password = _unlock(args)
    with ExitStack() as stack:
        vault = stack.enter_context(Vault.open(args.vault, password))
        revision = vault.revision()
        _check_reminder(args, vault)
        report = twin.preview(
            vault, role, owner.public_key, expected_revision=revision, **options
        )
        if report["status"] != "ready":
            raise ValueError(report["reason"])
        ticket = private_sum.Ticket(role, owner, args.comparison_minor)
        _ask(
            args,
            "JOIN",
            "Share enrollment and masked demand with the fixed group. The group total, accepted fee rules and known purchases can reveal your quantity. No order yet.",
            {
                "forecast": report,
                "matched": bool(args.reminder),
                "members": list(role.approval_keys),
                "comparison_minor": args.comparison_minor,
            },
        )
        args.evidence.mkdir(mode=0o700)
        case = stack.enter_context(Vault.create(args.evidence / "order.vault", password))
        del password
        need = market.need(
            role,
            owner,
            quantity=report["quantity"],
            reference_unit_minor=report["reference_unit_minor"],
            max_unit_minor=report["max_unit_minor"],
        )

        @contextmanager
        def outstanding():
            # No waits or input prompts under the vault guard.
            if datetime.now(UTC).date().isoformat() != report["as_of"]:
                raise ValueError("The forecast date changed. Start a new round.")
            if args.reminder:
                from aitwin import intentions

                if not any(
                    item["id"] == args.reminder and item["status"] == "active"
                    for item in intentions.inventory(vault)["reminders"]
                ):
                    raise ValueError("The reminder is no longer active.")
            with vault.guard_revision(revision):
                role.require_open()
                yield

        def publish(envelope):
            board.send(envelope, send_guard=outstanding)

        publish(ticket.enrollment)
        publish(ticket.contribute(board.households("demand-enrollment"), report["quantity"]))
        ticket.verify_total(board.households("masked-demand"))
        inquiry = board.read("request", role.coordinator)
        quotes = [board.read("quote", key) for key in role.suppliers]
        quote = trade.best_quote(role, inquiry, quotes)
        costs = {k: options[k] for k in ("extra_pickup_minor", "minimum_gain_minor")}
        choices = trade.choices(
            ticket, need, inquiry, quotes, history=report.get("pickup_history"), **costs
        )
        accepted = tuple(row["fee_rule"] for row in choices if row["acceptable"])
        ranges = _disclosure(ticket, quote["payload"]["unit_minor"], accepted)
        print(
            "The group sees the total and which rules pass. The ranges below assume honest participants. Other information may narrow them.",
            file=sys.stderr,
        )
        if any(row["reveals_exact_quantity"] for row in ranges):
            print("Warning. A possible result reveals your exact quantity.", file=sys.stderr)
        _ask(
            args,
            "VOTE",
            "Send masked preferences and a commitment if a common rule exists. Group members can learn which rules passed. Approval follows separately.",
            {
                "supplier": quote["sender"],
                "group_quantity": ticket.total,
                "unit_minor": quote["payload"]["unit_minor"],
                "options": choices,
                "conditional_disclosure": ranges,
            },
        )
        votes = tuple(row["acceptable"] for row in choices)
        publish(ticket.vote(message_id(quote), votes))
        ballots = board.households("masked-vote")
        rule = trade.select(ticket, inquiry, quotes, ballots)
        passed = ticket.options(message_id(quote), ballots)
        public_rules = [k for k, yes in zip(private_sum.RULES, passed, strict=True) if yes]
        observed = next((row for row in ranges if row["if_accepted"] == public_rules), None)
        if observed is None:
            raise ValueError("The common rules conflict with the disclosed group total.")
        selected = choices[private_sum.RULES.index(rule)]
        if not selected["acceptable"]:
            raise ValueError("The selected rule fails your private requirements.")
        publish(trade.commit(ticket, need, inquiry, quotes, rule=rule))
        offer = trade.proposal(
            ticket, need, inquiry, quotes, board.households("demand-commitment"), rule=rule
        )
        terms = market.review(role, need, offer)
        _ask(
            args,
            "APPROVE",
            "Sign this exact reservation request. Keep the evidence encrypted in a separate local vault with the same passphrase. Approval cannot be recalled after publication.",
            {
                "terms": terms,
                **costs,
                "lowest_net_minor": selected["lowest_net_minor"],
                "observed_disclosure": observed,
            },
        )

        def approve():
            decision = market.approve(
                role, owner, need, offer, confirm=terms["proposal_id"], **costs
            )
            from . import private_case

            private_case.prepare(case, role, need, offer, decision)
            role.require_open()
            return decision

        publish(approve)
        return _collect(args, role, owner, case)


def _validate(args, role):
    if not 1 <= args.timeout <= 86400:
        raise ValueError("Use a wait between one second and one day.")
    if (
        len(role.approval_keys) < 3
        or role.pickup is None
        or (args.command != "supplier" and not role.pool)
    ):
        raise ValueError("Use three or more pinned households and one shared pickup.")
    channels = [getattr(args, k).resolve() for k in ("board", "store") if getattr(args, k, None)]
    private = [
        getattr(args, k).resolve()
        for k in (
            "key",
            "round",
            "policy",
            "vault",
            "image",
            "audio",
            "evidence",
            "supply",
            "ledger",
        )
        if getattr(args, k, None)
    ]
    for channel in channels:
        if not channel.is_dir() or any(
            path.is_relative_to(channel) or channel.is_relative_to(path) for path in private
        ):
            raise ValueError("Keep exchange directories separate from all local files.")
    if len(channels) == 2 and any(i.is_relative_to(j) for i, j in [channels, channels[::-1]]):
        raise ValueError("Separate the household board from the store exchange.")


def _invitation(args, owner):
    if getattr(args, "invite", None):
        from .private_invite import inspect

        if (
            args.round
            or getattr(args, "comparison_minor", None) is not None
            or not args.coordinator
        ):
            raise ValueError(
                "Use the signed invitation with the independently verified --coordinator key and no term overrides."
            )
        invitation = inspect(_message(args.invite), args.coordinator, owner.public_key)
        role = invitation.role
        if (args.command == "supplier") != (owner.public_key in role.suppliers):
            raise ValueError("Choose the role named in the signed invitation.")
        args.endpoint = invitation.endpoint
        args.comparison_minor = invitation.comparison
        return role
    if not args.round or getattr(args, "coordinator", None):
        raise ValueError("Choose a round file or a signed invitation with its coordinator key.")
    if args.command == "owner" and args.comparison_minor is None:
        raise ValueError("Set the shared comparison price.")
    return market.Round.from_dict(_configuration(args.round))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("owner", "coordinator", "supplier", "recover"):
        p = commands.add_parser(name)
        p.add_argument("--key", required=True, type=Path)
        p.add_argument("--round", required=name == "coordinator", type=Path)
        p.add_argument("--timeout", type=int, default=300, help="Maximum seconds per wait")
        if name == "coordinator":
            p.add_argument("--board", required=True, type=Path)
            p.add_argument("--store", required=True, type=Path)
        else:
            channel = p.add_mutually_exclusive_group(required=True)
            channel.add_argument(
                "--invite", type=Path, help="Signed invitation with pinned endpoint and terms"
            )
            p.add_argument("--coordinator", help="Independently verified public key for --invite")
            channel.add_argument("--store" if name == "supplier" else "--board", type=Path)
            channel.add_argument(
                "--relay", type=Path, help="Pinned TLS endpoint JSON on this device"
            )
        if name in ("supplier", "coordinator"):
            p.add_argument(
                "--recover-receipt",
                action="store_true",
                help="Republish an existing receipt without placing a new order",
            )
        if name in ("owner", "coordinator"):
            p.add_argument("--comparison-minor", type=int)
        if name in ("owner", "recover"):
            p.add_argument("--evidence", required=True, type=Path)
            p.add_argument(
                "--password-stdin",
                action="store_true",
                help="Read the passphrase from a private pipe",
            )
        if name == "owner":
            p.add_argument("--vault", required=True, type=Path)
            p.add_argument("--policy", required=True, type=Path)

            p.add_argument(
                "--details", action="store_true", help="Also print the full local decision inputs"
            )
            p.add_argument("--reminder")
            p.add_argument("--image", type=Path)
            p.add_argument("--audio", type=Path)
        if name == "supplier":
            p.add_argument("--supply", type=Path)
            p.add_argument("--ledger", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        identity = Identity.load(args.key)
        role = _invitation(args, identity)
        _validate(args, role)
        handler = {
            "owner": _owner,
            "supplier": _supplier,
            "coordinator": _coordinate,
            "recover": _recover,
        }[args.command]
        report = handler(args, role, identity)
        print(json.dumps(report, indent=2, allow_nan=False))
    except ImportError:
        print("Install the Twin dependency group for local stock notes.", file=sys.stderr)
        return 1
    except (ValueError, OSError, sqlite3.Error, EOFError, getpass.GetPassWarning) as error:
        print(f"Private pickup stopped. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
