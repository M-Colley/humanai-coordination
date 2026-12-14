"""Create a need from owner-selected stock notes in a HumanAI Twin vault."""

import argparse
import getpass
import hashlib
import json
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import household
from .cli import _configuration, _require_new, _write_message
from .market import Round
from .messages import Identity

_COUNT = re.compile(r"On hand ([0-9]{1,7}) restocked ([0-9]{1,7})")


def _count(record, sku):
    if (
        record.get("modality") != "note"
        or record.get("encoder") != "owner"
        or not isinstance(record.get("uses"), list)
        or "recall" not in record["uses"]
        or not isinstance(record.get("tags"), list)
        or sorted(record["tags"]) != sorted(["stock-count", sku])
    ):
        raise ValueError("Select owner stock notes with recall permission for this item.")
    match = _COUNT.fullmatch(record.get("description", ""))
    if not match:
        raise ValueError("Use the exact count format 'On hand N restocked M'.")
    stamp = datetime.fromisoformat(record["occurred_at"])
    if stamp.utcoffset() is None:
        raise ValueError("The count needs a timezone.")
    return household.StockCount(stamp.astimezone(UTC).date(), int(match[1]), int(match[2]))


def _review(vault, round_, buyer, ids, policy):
    if (
        not isinstance(ids, (tuple, list))
        or not 1 <= len(ids) <= household._MAX_TALLIES
        or not all(isinstance(k, str) for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Select distinct stock note IDs in chronological order.")
    revision = vault.revision()
    try:
        inventory = household.Inventory(
            round_.sku, tuple(_count(vault.get(k), round_.sku) for k in ids)
        )
    except KeyError:
        raise ValueError("A selected stock note is unavailable.") from None
    report = household.preview_need(round_, buyer, inventory, **policy)
    local_id = report["preview_id"]
    if local_id is not None:
        binding = json.dumps([revision, ids, local_id], separators=(",", ":")).encode()
        report["preview_id"] = hashlib.sha256(b"humanai-stock-v1\0" + binding).hexdigest()
    return report, revision, inventory, local_id


def preview(vault, round_, buyer, ids, **policy):
    """Read just the selected IDs. Return a local forecast bound to the vault revision."""
    report, revision, _, _ = _review(vault, round_, buyer, ids, policy)
    with vault.guard_revision(revision):
        return report


def publish(vault, round_, owner, ids, output, *, confirm, **policy):
    """Recheck all grants and publish a minimal need while the revision is locked."""
    output = Path(output)
    _require_new(output)
    report, revision, inventory, local_id = _review(vault, round_, owner.public_key, ids, policy)
    if not confirm or confirm != report["preview_id"]:
        raise ValueError("Review the current vault and confirm the exact preview ID.")
    with vault.guard_revision(revision):
        message = household.approve_need(round_, owner, inventory, confirm=local_id, **policy)
        _write_message(output, message)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "publish"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--vault", type=Path, required=True)
        cmd.add_argument("--round", type=Path, required=True)
        cmd.add_argument("--ids", nargs="+", required=True)
        for option in ("target-days", "pack-size", "reference-unit-minor", "max-unit-minor"):
            cmd.add_argument("--" + option, type=int, required=True)
        cmd.add_argument(
            "--extra-pickup-minor", type=int, help="private additional cost for the agreed pickup"
        )
        cmd.add_argument(
            "--minimum-gain-minor",
            type=int,
            default=1,
            help="required net gain after pickup costs",
        )
        if name == "publish":
            cmd.add_argument("--key", type=Path, required=True)
            cmd.add_argument("--output", type=Path, required=True)
            cmd.add_argument("--confirm", required=True)
    args = parser.parse_args(argv)
    try:
        from aitwin.vault import Vault
    except ImportError:
        print(
            "Install the Twin dependency group with uv sync --locked --group twin.",
            file=sys.stderr,
        )
        return 1
    try:
        round_ = Round.from_dict(_configuration(args.round))
        if len(round_.buyers) != 1:
            raise ValueError("Use the round file listing just this buyer.")
        policy = {
            k: getattr(args, k)
            for k in (
                "target_days",
                "pack_size",
                "reference_unit_minor",
                "max_unit_minor",
                "extra_pickup_minor",
                "minimum_gain_minor",
            )
        }
        with Vault.open(args.vault, getpass.getpass("Vault passphrase: ")) as vault:
            if args.command == "preview":
                report = preview(vault, round_, round_.buyers[0], args.ids, **policy)
                print(json.dumps(report, indent=2, allow_nan=False))
            else:
                publish(
                    vault,
                    round_,
                    Identity.load(args.key),
                    args.ids,
                    args.output,
                    confirm=args.confirm,
                    **policy,
                )
    except (ValueError, OSError, sqlite3.Error, EOFError) as exc:
        print(f"Stock note operation failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
