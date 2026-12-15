"""Record or review a household's pickup outcome in its local encrypted Twin vault."""

import argparse
import asyncio
import getpass
import json
import sqlite3
import sys
import warnings
from contextlib import nullcontext
from pathlib import Path

from websockets.exceptions import WebSocketException

from . import count_client, outcomes
from .cli import _configuration, _message, _require_new, _write_message
from .market import Round
from .messages import Identity
from .transport import Endpoint


def _prompt(label):
    print(label, end=" ", file=sys.stderr, flush=True)
    return input("")


def _whole(label):
    value = _prompt(label).strip()
    if not value.isascii() or not value.isdecimal():
        raise ValueError("Enter a nonnegative whole number for each amount.")
    return int(value)


def _unlock(path, *, password_stdin=False):
    from aitwin.vault import Vault

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return Vault.open(
            path, input("") if password_stdin else getpass.getpass("Vault passphrase: ")
        )


def separate_vaults(case, target):
    if case.resolve() == target.resolve() or case.samefile(target):
        raise ValueError("Choose separate vaults for the private case and household outcomes.")


def _record(args):
    paths = (args.round, args.need, args.proof)
    if args.case is not None:
        from . import private_case

        if any(paths):
            raise ValueError("Use --case alone or supply --round, --need and --proof together.")
        separate_vaults(args.case, args.vault)
        print("Unlock the private pickup case.", file=sys.stderr)
        with _unlock(args.case) as case:
            revision = case.revision()
            round_, need, proof = private_case.evidence(case)
            return _review(args, round_, need, proof, lambda: case.guard_revision(revision))
    if not all(paths):
        raise ValueError("Supply --case or all three of --round, --need and --proof.")
    round_ = Round.from_dict(_configuration(args.round))
    need = _message(args.need)
    proof = _message(args.proof)
    return _review(args, round_, need, proof, nullcontext)


def _review(args, round_, need, proof, guard):
    handoff = _message(args.handoff) if args.handoff else None
    return review_and_save(
        args.vault, round_, need, proof, guard, handoff=handoff, case=args.case is not None
    )


def review_and_save(path, round_, need, proof, guard, *, handoff, case, password_stdin=False):
    """Collect the owner's account locally and require a separate recall decision."""
    print(
        f"Enter counts for your household. Give costs in minor units of {round_.currency}. "
        "Use zero for any amount that did not apply.",
        file=sys.stderr,
    )
    if round_.pool:
        from .buyer import inspect_update

        verified = inspect_update(round_, need, proof)
        if verified["phase"] != "reserved":
            raise ValueError("Only a signed stock reservation can support an outcome.")
        share = verified["terms"]["pool"]["share_minor"]
        with guard():
            print(
                f"Approved share of common expenses: {share} minor units. Include your actual "
                "share once in additional expenses, together with personal costs.",
                file=sys.stderr,
            )
    fields = {
        "observed_at": _prompt("Count time in ISO 8601 with UTC offset:").strip(),
        "received": _whole("Units actually received from this pickup:"),
        "paid_minor": _whole("Total paid for these items:"),
        "extra_minor": _whole("Additional expenses for this pickup:"),
        "on_hand": _whole("Total units on hand at the count:"),
        "other_restocked": _whole("Units added from other sources since your previous count:"),
    }
    if handoff is not None:
        fields["handoff"] = handoff
    report = outcomes.preview(round_, need, proof, **fields)
    if handoff is not None:
        print(
            "The supplier signed the total collected by the group. "
            "You report the units your household received and the amounts you spent.",
            file=sys.stderr,
        )
    with guard():
        print(json.dumps(report, indent=2, allow_nan=False), file=sys.stderr)
    if (
        _prompt(
            "Type SAVE to store the count, costs and signed evidence in your encrypted vault "
            "and allow Twin recall. Any other answer cancels."
        )
        != "SAVE"
    ):
        raise ValueError("Cancelled before saving.")
    if case:
        print("Unlock the household vault to save the outcome.", file=sys.stderr)
    with _unlock(path, password_stdin=password_stdin) as vault, guard():
        uid, inserted = outcomes.save(
            vault, round_, need, proof, confirm=report["preview_id"], **fields
        )
    return {"id": uid, "inserted": inserted}


def _show(args):
    from . import collection_review

    with _unlock(args.vault, password_stdin=args.password_stdin) as vault:
        revision = vault.revision()
        try:
            record = vault.get(args.id)
            report = outcomes.read(record)
            review = collection_review.status(record, report)
        except KeyError:
            raise ValueError("The selected pickup outcome is unavailable.") from None
        with vault.guard_revision(revision):
            if review:
                print(
                    f"Group comparison {review['status']}. Local decision {review['decision']}. "
                    "Use humanai-private review for the household decision.",
                    file=sys.stderr,
                )
            print(json.dumps(report, indent=2, allow_nan=False), flush=True)


_STATUS = {
    "waiting_keys": "Wait for all booked households to enroll.",
    "ready": "Review the complete roster before choosing Submit.",
    "waiting_counts": "Your submission is recorded. Other households still need to submit.",
    "matched": "The coordinator reports matching totals. This cannot establish who received each unit.",
    "discrepancy": "The totals differ. Review the delivery and run humanai-private review before using this note.",
}


def _group(args):
    owner = Identity.load(args.key)
    offline = args.command == "verify-group"
    if offline:
        reply = _message(args.proof)
    else:
        route = Endpoint.from_dict(_configuration(args.route), args.route.parent)
        if args.proof:
            if args.proof.resolve() in (
                args.session.resolve(),
                count_client._lock_path(args.session).resolve(),
            ):
                raise ValueError("Choose a proof path separate from the session files.")
            _require_new(args.proof)

    def consent(prompt):
        word = {"enroll": "ENROLL", "link": "LINK", "submit": "SHARE"}[args.action]
        print(prompt, file=sys.stderr)
        return _prompt(f"Type {word} to proceed. Any other answer cancels.") == word

    with _unlock(args.vault) as vault:
        revision = vault.revision()
        if offline:
            report = count_client.verify_saved(vault, args.id, owner, args.session, reply)
        else:
            report, reply, revision = asyncio.run(
                count_client._checked_group(
                    vault,
                    args.id,
                    owner,
                    route,
                    args.session,
                    action=args.action,
                    confirm=consent,
                )
            )
        with vault.guard_revision(revision):
            if args.proof and not offline:
                _write_message(args.proof, reply)
            if offline:
                print(
                    "This signed response shows the status at the time of the request.",
                    file=sys.stderr,
                )
            else:
                print(_STATUS[report["status"]], file=sys.stderr)
            print(json.dumps(report, indent=2), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("record", help="review and save a pickup outcome")
    record.add_argument("--vault", type=Path, required=True)
    record.add_argument(
        "--case", type=Path, help="encrypted pickup case replacing --round, --need and --proof"
    )
    for name in ("round", "need", "proof"):
        record.add_argument(f"--{name}", type=Path)
    record.add_argument("--handoff", type=Path, help="supplier-signed group pickup result")
    show = commands.add_parser("show", help="check the evidence and display the local outcome")
    show.add_argument("--vault", type=Path, required=True)
    show.add_argument("--id", required=True)
    show.add_argument(
        "--password-stdin", action="store_true", help="Read a passphrase from a private pipe"
    )
    practice = commands.add_parser(
        "practice-group", help="try a local check with two scripted households"
    )
    practice.add_argument("--discrepancy", action="store_true", help="simulate a missing unit")
    inspect = commands.add_parser(
        "inspect-group", help="check the bounds locally without contacting anyone"
    )
    inspect.add_argument("--id", required=True, help="outcome note with the signed handoff")
    inspect.add_argument("--vault", type=Path, required=True)
    inspect.add_argument("--key", type=Path, required=True)
    for name, help_text in (
        ("check-group", "enroll, contribute a masked count or check progress"),
        ("verify-group", "verify an earlier signed group result offline"),
        ("group-window", "review the group count in a desktop window"),
    ):
        cmd = commands.add_parser(name, help=help_text)
        for path in ("vault", "key", "session"):
            cmd.add_argument("--" + path, type=Path, required=True)
        cmd.add_argument("--id", required=True, help="outcome note with the signed handoff")
        if name != "verify-group":
            cmd.add_argument("--route", type=Path, required=True)
        if name == "check-group":
            cmd.add_argument(
                "--action", choices=["enroll", "status", "submit", "link"], required=True
            )
        if name != "group-window":
            cmd.add_argument("--proof", type=Path, required=name == "verify-group")
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            print(json.dumps(_record(args)))
        elif args.command == "show":
            _show(args)
        elif args.command == "inspect-group":
            with _unlock(args.vault) as vault:
                revision, check = count_client._selected(vault, args.id, Identity.load(args.key))
                with vault.guard_revision(revision):
                    print(check.bounds_text(), file=sys.stderr)
                    print(
                        json.dumps(
                            {
                                "received": check.received,
                                "collected": check.collected,
                                **check.bounds(),
                            },
                            indent=2,
                        ),
                        flush=True,
                    )
        elif args.command == "practice-group":
            from .count_practice import launch

            return launch(discrepancy=args.discrepancy)
        elif args.command == "group-window":
            from .count_window import launch

            return launch(args)
        else:
            _group(args)
    except ImportError:
        print("Install the Twin group with uv sync --locked --group twin.", file=sys.stderr)
        return 1
    except getpass.GetPassWarning:
        print("Use a terminal that supports hidden passphrase entry.", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("Pickup outcome operation interrupted.", file=sys.stderr)
        return 1
    except WebSocketException:
        print(
            "Coordinator connection interrupted. Refresh status before retrying.", file=sys.stderr
        )
        return 1
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"Pickup outcome operation failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
