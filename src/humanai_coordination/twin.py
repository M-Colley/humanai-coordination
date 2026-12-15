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

from . import experience, household, outcomes
from .cli import _configuration, _require_new, _write_message
from .market import Round
from .messages import Identity

_COUNT = re.compile(r"On hand ([0-9]{1,7}) restocked ([0-9]{1,7})")


def _count(record, sku, cutoff, *, baseline=False):
    if (
        record.get("modality") != "note"
        or record.get("encoder") != "owner"
        or not isinstance(record.get("uses"), list)
        or "recall" not in record["uses"]
        or not isinstance(record.get("tags"), list)
        or sorted(record["tags"]) != sorted({"stock-count", sku})
    ):
        raise ValueError("Select owner stock notes with recall permission for this item.")
    match = _COUNT.fullmatch(record.get("description", ""))
    if not match:
        raise ValueError("Use the exact count format 'On hand N restocked M'.")
    stamp = datetime.fromisoformat(record["occurred_at"])
    if stamp.utcoffset() is None:
        raise ValueError("The count needs a timezone.")
    if stamp > cutoff:
        raise ValueError("A selected stock count is in the future.")
    additions = int(match[2])
    if outcomes._FEATURE in record.get("features", {}):
        outcomes.for_forecast(record, now=cutoff.timestamp())
        # Receipts at the start of the series precede all measured intervals.
        if baseline:
            additions = 0
    return household.StockCount(stamp.astimezone(UTC).date(), int(match[1]), additions)


def _review(vault, round_, buyer, ids, policy, outcome_ids, expected_revision=None):
    if (
        not isinstance(ids, (tuple, list))
        or not 1 <= len(ids) <= household._MAX_TALLIES
        or not all(isinstance(k, str) for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Select distinct stock note IDs in chronological order.")
    revision = vault.revision()
    if expected_revision is not None and revision != expected_revision:
        raise ValueError("The vault changed. Reopen the count picker and review your selection.")
    now = policy.get("now")
    cutoff = datetime.now(UTC) if now is None else datetime.fromtimestamp(now, UTC)
    try:
        inventory = household.Inventory(
            round_.sku,
            tuple(
                _count(vault.get(k), round_.sku, cutoff, baseline=i == 0)
                for i, k in enumerate(ids)
            ),
        )
    except KeyError:
        raise ValueError("A selected stock note is unavailable.") from None
    report = household.preview_need(round_, buyer, inventory, **policy)
    if outcome_ids is not None:
        observations = experience.selected(
            vault, round_, buyer, outcome_ids, cutoff, household._day(report["as_of"])
        )
        if report["status"] == "ready":
            history = experience.replay(report, observations)
            limit = history["adjusted_cap_minor"]
            if limit is None:
                report.update(
                    status="history_conflict",
                    preview_id=None,
                    max_unit_minor=None,
                    minimum_net_saving_minor=None,
                    reason="A selected pickup would miss your target at every positive unit price.",
                )
            else:
                policy = {**policy, "max_unit_minor": limit}
                report = household.preview_need(round_, buyer, inventory, **policy)
                report["owner_limit_minor"] = history["owner_limit_minor"]
                report["full_order_net_at_cap_minor"] = (
                    report["quantity"] * (report["reference_unit_minor"] - limit)
                    - report["extra_pickup_minor"]
                )
                report["minimum_net_saving_minor"] = min(
                    report["minimum_net_saving_minor"], history["lowest_net_at_cap_minor"]
                )
                if not round_.pool:
                    report["reason"] = (
                        "The price limit meets your gain target in every selected pickup scenario."
                    )
            report["pickup_history"] = history
    local_id = report["preview_id"]
    if local_id is not None:
        inputs = [revision, ids, local_id]
        if outcome_ids is not None:
            inputs.extend([outcome_ids, report["pickup_history"]])
        binding = json.dumps(inputs, separators=(",", ":")).encode()
        report["preview_id"] = hashlib.sha256(b"humanai-stock-v1\0" + binding).hexdigest()
    return report, revision, inventory, local_id, policy


def preview(vault, round_, buyer, ids, *, outcome_ids=None, expected_revision=None, **policy):
    """Read just the selected IDs. Return a local forecast bound to the vault revision."""
    report, revision, _, _, _ = _review(
        vault, round_, buyer, ids, policy, outcome_ids, expected_revision
    )
    with vault.guard_revision(revision):
        return report


def publish(
    vault,
    round_,
    owner,
    ids,
    output,
    *,
    confirm,
    outcome_ids=None,
    expected_revision=None,
    **policy,
):
    """Recheck all grants and publish a minimal need while the revision is locked."""
    output = Path(output)
    _require_new(output)
    report, revision, inventory, local_id, policy = _review(
        vault, round_, owner.public_key, ids, policy, outcome_ids, expected_revision
    )
    if not confirm or confirm != report["preview_id"]:
        raise ValueError("Review the current vault and confirm the exact preview ID.")
    with vault.guard_revision(revision):
        message = household.approve_need(round_, owner, inventory, confirm=local_id, **policy)
        _write_message(output, message)
    return message, revision


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "publish"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--vault", type=Path, required=True)
        cmd.add_argument("--round", type=Path, required=True)
        cmd.add_argument("--ids", nargs="+", required=True)
        cmd.add_argument(
            "--outcomes",
            nargs="+",
            dest="outcome_ids",
            help="Replay these local pickup outcome IDs when setting the unit limit.",
        )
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
                "outcome_ids",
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
