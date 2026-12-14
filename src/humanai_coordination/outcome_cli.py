"""Record or review a household's pickup outcome in its local encrypted Twin vault."""

import argparse
import getpass
import json
import sqlite3
import sys
import warnings
from pathlib import Path

from . import outcomes
from .cli import _configuration, _message
from .market import Round


def _prompt(label):
    print(label, end=" ", file=sys.stderr, flush=True)
    return input("")


def _whole(label):
    value = _prompt(label).strip()
    if not value.isascii() or not value.isdecimal():
        raise ValueError("Enter a nonnegative whole number for each amount.")
    return int(value)


def _unlock(path):
    from aitwin.vault import Vault

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return Vault.open(path, getpass.getpass("Vault passphrase: "))


def _record(args):
    round_ = Round.from_dict(_configuration(args.round))
    need = _message(args.need)
    proof = _message(args.proof)
    handoff = _message(args.handoff) if args.handoff else None
    print(
        f"Enter counts for your household. Give costs in minor units of {round_.currency}. "
        "Use zero for any amount that did not apply.",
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
    print(json.dumps(report, indent=2, allow_nan=False), file=sys.stderr)
    if (
        _prompt(
            "Type SAVE to store the count, costs and signed evidence in your encrypted vault "
            "and allow Twin recall. Any other answer cancels."
        )
        != "SAVE"
    ):
        raise ValueError("Cancelled before saving.")
    with _unlock(args.vault) as vault:
        uid, inserted = outcomes.save(
            vault, round_, need, proof, confirm=report["preview_id"], **fields
        )
    print(json.dumps({"id": uid, "inserted": inserted}))


def _show(args):
    with _unlock(args.vault) as vault:
        revision = vault.revision()
        try:
            report = outcomes.read(vault.get(args.id))
        except KeyError:
            raise ValueError("The selected pickup outcome is unavailable.") from None
        with vault.guard_revision(revision):
            print(json.dumps(report, indent=2, allow_nan=False), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("record", help="review and save a pickup outcome")
    for name in ("vault", "round", "need", "proof"):
        record.add_argument(f"--{name}", type=Path, required=True)
    record.add_argument("--handoff", type=Path, help="supplier-signed group pickup result")
    show = commands.add_parser("show", help="check the evidence and display the local outcome")
    show.add_argument("--vault", type=Path, required=True)
    show.add_argument("--id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            _record(args)
        else:
            _show(args)
    except ImportError:
        print("Install the Twin group with uv sync --locked --group twin.", file=sys.stderr)
        return 1
    except getpass.GetPassWarning:
        print("Use a terminal that supports hidden passphrase entry.", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("Pickup outcome operation interrupted.", file=sys.stderr)
        return 1
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"Pickup outcome operation failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
