# SPDX-License-Identifier: MIT
"""Set up one independent station in the synthetic diaper pickup lab."""

import argparse
import getpass
import json
import os
import secrets
import shutil
import sys
import warnings
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

import verify_private_processes as demo
from aitwin.vault import Vault
from verify_agent_exchange import _ITEM, _json, _require, _write

from humanai_coordination import (
    market,
    outcome_cli,
    outcomes,
    private_cli,
    private_invite,
    private_relay,
    transport,
    twin,
)
from humanai_coordination.cli import _message, _write_message
from humanai_coordination.messages import Identity

BUYERS = ("A", "B", "C")
SELLERS = ("shop", "rival")
HUB = "coordinator"
COMMON = ["--key", "identity.key"]
LOCAL = [*COMMON, "--round", "round.json", "--board", "board", "--store", "store"]


def household(args):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = input() if args.password_stdin else getpass.getpass("New vault passphrase: ")
        _require(len(password) >= 12, "Choose at least 12 characters.")
        if not args.password_stdin:
            _require(password == getpass.getpass("Repeat passphrase: "), "Passphrases differ.")
    i = BUYERS.index(args.role)
    reminder = None
    with TemporaryDirectory(dir=".") as tmp:
        source = Path(tmp)
        ids = demo._inventory(source, demo._UNITS[i], datetime.now(UTC).date())
        if args.role == "C":
            reminder = demo._reminder(source)
            for name in ("probe.png", "probe.wav"):
                shutil.copyfile(source / name, name)
        with Vault.open(source / "inventory.vault", demo._VAULT_PASSPHRASE) as vault:
            vault.rekey(Path("inventory.vault"), password)
    _write(
        Path("policy.json"),
        dict(
            ids=ids,
            target_days=9,
            pack_size=6,
            max_unit_minor=29,
            reference_unit_minor=30,
            extra_pickup_minor=demo._EXTRA[i],
            minimum_gain_minor=1,
        ),
    )
    return reminder


def initialize(args):
    reminder = household(args) if args.role in BUYERS else None
    if args.role in SELLERS:
        _write(
            Path("supply.json"),
            {
                **_ITEM,
                "stock": 100,
                "unit_cost_minor": 19,
                "minimum_margin_minor": 4,
                "tiers": [
                    {"minimum_quantity": 12, "unit_minor": 29},
                    {"minimum_quantity": 60, "unit_minor": 25 if args.role == "shop" else 28},
                ],
                "pickup_floor": {
                    "outside_surplus_minor": 390,
                    "handling_minor": 110,
                    "minimum_gain_minor": 1,
                    "shortfall_units": 6,
                },
            },
        )
    identity = Identity.generate()
    identity.save("identity.key")
    _write(Path("station.json"), dict(role=args.role, reminder=reminder))
    print(json.dumps(dict(role=args.role, public_key=identity.public_key)))
    return 0


def invite(args):
    if args.window is not None:
        _require(15 <= args.window <= 1800, "Choose 15 to 1800 seconds for booking.")
    now = int(time())
    expires = now + (args.window or 1800)
    start = expires + (1 if args.window is not None else 300)
    role = market.Round(
        **_ITEM,
        round_id="lab-" + secrets.token_hex(8),
        coordinator=Identity.load("identity.key").public_key,
        expires_at=expires,
        buyers=tuple(args.buyers),
        suppliers=tuple(args.shops),
        approval_keys=tuple(args.buyers),
        pickup=market.Pickup("market", start, start + 3600, 1),
        pool=market.CostPool(90, 6),
    )
    _require(1 <= len(args.shops) <= 2, "Choose one or two shops.")
    _require(
        1 <= args.board_port <= 65535
        and 1 <= args.store_port <= 65535
        and args.board_port != args.store_port,
        "Choose two distinct ports from 1 to 65535.",
    )
    _require(not Path("round.json").exists(), "Use fresh stations for each new round.")
    transport.certificate(Path("tls"), args.host)
    for name in ("board", "store"):
        Path(name).mkdir(mode=0o700)
    _write(Path("round.json"), role.to_dict())
    _write(Path("ports.json"), dict(board=args.board_port, store=args.store_port))
    return private_invite.main(
        [
            "issue",
            *COMMON,
            "--round",
            "round.json",
            "--certificate",
            "tls/public.pem",
            "--output",
            "invitations",
            "--host",
            args.host,
            "--board-port",
            str(args.board_port),
            "--store-port",
            str(args.store_port),
            "--comparison-minor",
            "29",
        ]
    )


def selected_policy(args, role):
    """Select a single earlier count and cost scenario without changing the source notes."""
    policy = _json(Path("policy.json"))
    default = policy["extra_pickup_minor"]
    print(
        f"Review your private pickup expense. Press Enter for {default}p or enter a new amount in whole pence (0 to 70). Any other answer stops here.",
        file=sys.stderr,
        flush=True,
    )
    answer = input().strip()
    if answer:
        _require(
            answer.isascii() and answer.isdecimal() and len(answer) <= 2 and int(answer) <= 70,
            "Stopped before enrollment.",
        )
        policy["extra_pickup_minor"] = int(answer)
    if args.outcome is None:
        return policy
    print(
        "Unlock your vault to preview the earlier count and costs. This step sends nothing.",
        file=sys.stderr,
    )
    with outcome_cli._unlock(
        Path("inventory.vault"), password_stdin=args.password_stdin
    ) as vault:
        revision = vault.revision()
        try:
            original = vault.get(policy["ids"][-1])
            selected = outcomes.read(vault.get(args.outcome))
        except KeyError:
            raise ValueError("Select a saved pickup from this household vault.") from None
        stamp = datetime.fromisoformat(selected["observed_at"]).astimezone(UTC)
        latest = datetime.fromisoformat(original["occurred_at"]).astimezone(UTC)
        _require(stamp >= latest, "Choose a pickup after the last initial tally.")
        # The stock estimator accepts just one tally per UTC day. Preserve both in the vault.
        if stamp.date() == latest.date():
            policy["ids"].pop()
        policy["ids"].append(args.outcome)
        policy["outcome_ids"] = [args.outcome]
        if args.target_days is not None:
            policy["target_days"] = args.target_days
        forecast = twin.preview(vault, role, role.buyers[0], expected_revision=revision, **policy)
        with vault.guard_revision(revision):
            if args.command == "preview":
                print(json.dumps(forecast, indent=2, allow_nan=False), flush=True)
            else:
                _require(forecast["status"] == "ready", forecast["reason"])
                print(
                    "Unlock again to recheck your forecast before deciding whether to join.",
                    file=sys.stderr,
                )
    return policy


def remote(args, config, path):
    _require(
        args.invite and args.coordinator, "Supply --invite and an independent --coordinator key."
    )
    signed = _message(args.invite)
    invite = private_invite.inspect(
        signed, args.coordinator, Identity.load("identity.key").public_key
    )
    role = invite.role
    buyer = config["role"] in BUYERS
    _require(
        role.round_id.startswith("lab-")
        and all(role.to_dict()[key] == value for key, value in _ITEM.items())
        and len(role.approval_keys) == 3
        and len(role.suppliers) in (1, 2)
        and bool(role.buyers) == buyer
        and role.pickup.site == "market"
        and (not buyer or (role.pool == market.CostPool(90, 6) and invite.comparison == 29)),
        "Invitation does not match this lab role.",
    )
    if args.command == "inspect":
        print(json.dumps(invite.review(), indent=2))
        return 0
    selected = getattr(args, "outcome", None)
    if buyer:
        _require(
            args.command in ("run", "recover", "record", "reconcile", "preview"),
            "Use a supplier station for this command.",
        )
    else:
        _require(
            args.command in ("run", "recover", "collect", "recover-handoff") and not selected,
            "Use a household station for this command.",
        )
    _write_message(path, signed)
    channel = [
        *COMMON,
        "--invite",
        str(path),
        "--coordinator",
        args.coordinator,
        "--timeout",
        "600",
    ]
    if not buyer:
        if args.command == "collect":
            mode = ["--collected", str(args.collected), "--confirm-receipt", args.confirm_receipt]
        elif args.command == "recover-handoff":
            mode = ["--recover-handoff"]
        elif args.command == "recover":
            mode = ["--recover-receipt"]
        else:
            mode = ["--supply", "supply.json"]
        return private_cli.main(["supplier", *channel, "--ledger", "stock.db", *mode])

    # Existing stations keep the original local/order.vault and private retry files.
    followup = Path("local-" + role.round_id)
    case = followup if selected or followup.exists() else Path("local")
    if args.password_stdin:
        channel.append("--password-stdin")
    flags = [*channel, "--evidence", str(case)]
    vault = ["--vault", "inventory.vault"]
    if args.command == "recover":
        return private_cli.main(["recover", *flags])
    if args.command == "record":
        return private_cli.main(["record", *flags, *vault])
    if args.command == "reconcile":
        return private_cli.main(
            [
                "reconcile",
                *channel,
                *vault,
                "--id",
                args.id,
                "--session",
                str(case / "check.json"),
            ]
        )
    role.require_open()
    if args.command == "run":
        _require(
            not case.exists(),
            "Keep this decision. Recover it or start a new round with --outcome.",
        )
    policy = selected_policy(args, role)
    if args.command == "preview":
        return 0
    if config["reminder"]:
        flags.extend(
            ["--reminder", config["reminder"], "--image", "probe.png", "--audio", "probe.wav"]
        )
    snapshot = path.with_name("policy.json")
    _write(snapshot, policy)
    return private_cli.main(["owner", *flags, *vault, "--policy", str(snapshot)])


def run(args):
    if args.command == "init":
        args.home.mkdir(mode=0o700)
    if getattr(args, "invite", None):
        args.invite = args.invite.absolute()
    os.chdir(args.home)
    if args.command == "init":
        return initialize(args)
    config = _json(Path("station.json"))
    if args.command == "review":
        _require(config["role"] in BUYERS, "Review a household outcome at its own station.")
        return private_cli.main(
            [
                "review",
                *COMMON,
                "--vault",
                "inventory.vault",
                "--id",
                args.id,
                *(["--correct"] if args.correct else []),
                *(["--password-stdin"] if args.password_stdin else []),
            ]
        )
    if args.command in ("run", "preview"):
        _require(args.outcome is None or args.outcome.strip(), "Choose a local outcome ID.")
        _require(args.target_days is None or args.outcome, "Choose --outcome with --target-days.")
    if config["role"] == HUB:
        if args.command == "invite":
            return invite(args)
        if args.command == "relay":
            ports = _json(Path("ports.json"))
            return private_relay.main(
                [
                    *LOCAL,
                    "--tls",
                    "tls",
                    "--host",
                    args.bind,
                    "--board-port",
                    str(ports["board"]),
                    "--store-port",
                    str(ports["store"]),
                ]
            )
        _require(
            args.command in ("run", "recover", "relay-handoff")
            and not getattr(args, "invite", None)
            and not getattr(args, "coordinator", None)
            and not getattr(args, "outcome", None),
            "The coordinator uses its own round.",
        )
        mode = {
            "recover": ["--recover-receipt"],
            "relay-handoff": ["--relay-handoff"],
            "run": ["--comparison-minor", "29"],
        }[args.command]
        return private_cli.main(["coordinator", *LOCAL, "--timeout", "600", *mode])
    _require(
        args.command not in ("invite", "relay", "relay-handoff"), "Use a coordinator station."
    )
    with TemporaryDirectory(dir=".") as tmp:
        return remote(args, config, Path(tmp) / "invite.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    remote_only = ("inspect", "collect", "recover-handoff", "record", "reconcile", "preview")
    for command in (
        "init",
        "invite",
        "relay",
        "run",
        "recover",
        "relay-handoff",
        "review",
        *remote_only,
    ):
        sub = commands.add_parser(command)
        sub.add_argument("home", type=Path, help="Private station directory")
        if command == "init":
            sub.add_argument("role", choices=[*BUYERS, *SELLERS, HUB])
        if command == "invite":
            sub.add_argument("--buyers", nargs=3, required=True)
            sub.add_argument("--shops", nargs="+", required=True)
            sub.add_argument("--host", default="127.0.0.1")
            sub.add_argument("--board-port", type=int, default=8765)
            sub.add_argument("--store-port", type=int, default=8766)
            sub.add_argument(
                "--window",
                type=int,
                help="Lab booking seconds (15 to 1800). Pickup starts one second later and lasts one hour.",
            )
        if command == "relay":
            sub.add_argument("--bind", default="127.0.0.1")
        if command in (*remote_only, "run", "recover"):
            sub.add_argument("--invite", type=Path, required=command in remote_only)
            sub.add_argument("--coordinator", required=command in remote_only)
        if command == "collect":
            sub.add_argument(
                "--collected",
                required=True,
                type=int,
                help="Final group count. Zero releases the full reservation.",
            )
            sub.add_argument("--confirm-receipt", required=True, help="Exact receipt ID from run")
        if command == "review":
            sub.add_argument(
                "--correct",
                action="store_true",
                help="Review replacement values after a physical check",
            )
        if command in ("reconcile", "review"):
            sub.add_argument("--id", required=True, help="Local pickup ID returned by record")
        if command in ("run", "preview"):
            sub.add_argument(
                "--outcome",
                required=command == "preview",
                help="Use a saved pickup ID for a subsequent household forecast",
            )
            sub.add_argument(
                "--target-days", type=int, help="Requested days of stock with --outcome"
            )
        if command in ("init", "run", "recover", "preview", "record", "reconcile", "review"):
            sub.add_argument(
                "--password-stdin", action="store_true", help="Use a private test pipe"
            )
    try:
        return run(parser.parse_args())
    except (OSError, ValueError, EOFError, getpass.GetPassWarning) as error:
        print(f"Station stopped. {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
