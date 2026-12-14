"""Preview locally measured depletion before an owner signs a household need."""

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from fractions import Fraction
from math import ceil
from pathlib import Path

from . import market
from .cli import _configuration, _require_new, _write_message
from .messages import Identity

_MIN_INTERVALS = 3
_MIN_OBSERVED_DAYS = 7
_MAX_TALLY_AGE_DAYS = 2
_MAX_TALLIES = 365
_MAX_STOCK = 1_000_000


def _day(value):
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError("Use YYYY-MM-DD for inventory dates.")


@dataclass(frozen=True)
class StockCount:
    date: date
    on_hand: int
    restocked: int

    def __post_init__(self):
        if type(self.date) is not date:
            raise ValueError("Use a calendar date for each stock count.")
        market._integer(self.on_hand, 0, _MAX_STOCK, "on-hand tally")
        market._integer(self.restocked, 0, _MAX_STOCK, "restocked quantity")

    @classmethod
    def from_dict(cls, data):
        market._shape(data, "date", "on_hand", "restocked")
        return cls(_day(data["date"]), data["on_hand"], data["restocked"])


@dataclass(frozen=True)
class Inventory:
    """Owner-local counts. Restocking belongs to the interval ending at each count."""

    sku: str
    counts: tuple[StockCount, ...]

    def __post_init__(self):
        market._slug(self.sku, "inventory item")
        if not isinstance(self.counts, tuple) or not 1 <= len(self.counts) <= _MAX_TALLIES:
            raise ValueError(f"Record between 1 and {_MAX_TALLIES} inventory counts.")
        if any(not isinstance(count, StockCount) for count in self.counts):
            raise ValueError("Use dated stock counts.")
        if self.counts[0].restocked:
            raise ValueError("Enter zero restocking on the starting count.")
        for prior, current in zip(self.counts, self.counts[1:]):
            if current.date <= prior.date:
                raise ValueError("Enter inventory counts in ascending order on distinct days.")
            if current.on_hand > prior.on_hand + current.restocked:
                raise ValueError("A tally rose beyond prior stock and recorded restocking.")

    @classmethod
    def from_dict(cls, data):
        market._shape(data, "sku", "counts")
        rows = data["counts"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_TALLIES:
            raise ValueError(f"Record between 1 and {_MAX_TALLIES} inventory counts.")
        return cls(data["sku"], tuple(StockCount.from_dict(row) for row in rows))


def _today(now):
    return (datetime.now(UTC) if now is None else datetime.fromtimestamp(now, UTC)).date()


def _sample(inventory):
    intervals = []
    excluded = 0
    for prior, current in zip(inventory.counts, inventory.counts[1:]):
        # A recorded zero can hide demand while the product is unavailable.
        if not prior.on_hand or not current.on_hand:
            excluded += 1
            continue
        intervals.append(
            (
                (current.date - prior.date).days,
                prior.on_hand + current.restocked - current.on_hand,
            )
        )
    return intervals, excluded


def _preview_digest(round_, inventory, report):
    token = {
        "version": 1,
        "report": report,
        "coordinator": round_.coordinator,
        "suppliers": round_.suppliers,
        "counts": [
            (count.date.isoformat(), count.on_hand, count.restocked) for count in inventory.counts
        ],
    }
    data = json.dumps(token, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(
        b"humanai-coordination/household-preview/v1\x00" + data.encode()
    ).hexdigest()


def preview_need(
    round_,
    buyer,
    inventory,
    *,
    target_days,
    pack_size,
    reference_unit_minor,
    max_unit_minor,
    as_of=None,
    now=None,
):
    """Report a local usage estimate, purchase range, and optional approval ID."""
    round_.require_open(now)
    if buyer not in round_.buyers:
        raise ValueError("Choose a buyer key pinned for this round.")
    if inventory.sku != round_.sku:
        raise ValueError("The inventory and round concern different items.")
    market._integer(target_days, 1, 365, "number of target days")
    market._integer(pack_size, 1, market._MAX_UNITS, "pack size")
    market._need(
        {
            "quantity": 1,
            "reference_unit_minor": reference_unit_minor,
            "max_unit_minor": max_unit_minor,
        }
    )
    today = _today(now)
    day = _day(as_of) if as_of is not None else today
    latest = inventory.counts[-1]
    if day > today or latest.date > day:
        raise ValueError(
            "The forecast date must include the latest tally and be today or earlier."
        )
    age = (day - latest.date).days
    intervals, excluded = _sample(inventory)
    days = sum(duration for duration, _ in intervals)
    used = sum(quantity for _, quantity in intervals)
    report = {
        "round_id": round_.round_id,
        **round_.terms,
        "buyer": buyer,
        "as_of": day.isoformat(),
        "latest_tally": latest.date.isoformat(),
        "on_hand": latest.on_hand,
        "target_days": target_days,
        "pack_size": pack_size,
        "reference_unit_minor": reference_unit_minor,
        "max_unit_minor": max_unit_minor,
        "usable_intervals": len(intervals),
        "excluded_zero_stock_intervals": excluded,
        "observed_days": days,
        "observed_depletion": used,
        "daily_usage": None,
        "observed_daily_range": None,
        "quantity": None,
        "quantity_range": None,
        "preview_id": None,
    }
    if age > _MAX_TALLY_AGE_DAYS:
        return {
            **report,
            "status": "stale_count",
            "reason": "Take a new stock count. The latest count is more than two days old.",
        }
    if len(intervals) < _MIN_INTERVALS or days < _MIN_OBSERVED_DAYS:
        return {
            **report,
            "status": "insufficient_data",
            "reason": "Record at least three usable intervals covering seven observed days.",
        }

    rates = [Fraction(quantity, duration) for duration, quantity in intervals]
    low_rate, rate, high_rate = min(rates), Fraction(used, days), max(rates)

    def purchase(daily):
        missing = max(0, ceil(daily * (target_days + age)) - latest.on_hand)
        return ceil(Fraction(missing, pack_size)) * pack_size

    low, quantity, high = map(purchase, (low_rate, rate, high_rate))
    report.update(
        daily_usage=float(rate),
        observed_daily_range=[float(low_rate), float(high_rate)],
        quantity=quantity,
        quantity_range=[low, high],
    )
    if high == 0:
        return {
            **report,
            "status": "enough_stock",
            "reason": "Current stock covers the target under the fastest observed use.",
        }
    if low == 0 or high - low > pack_size or high > market._MAX_UNITS:
        return {
            **report,
            "status": "uncertain",
            "reason": "The observed usage range gives materially different or unsupported purchases.",
        }
    report.update(status="ready", reason="The observed usage range supports a pack-sized need.")
    report["preview_id"] = _preview_digest(round_, inventory, report)
    return report


def approve_need(
    round_,
    owner,
    inventory,
    *,
    confirm,
    target_days,
    pack_size,
    reference_unit_minor,
    max_unit_minor,
    as_of=None,
    now=None,
):
    """Recompute the exact current preview and disclose only approved market need fields."""
    if as_of is not None and _day(as_of) != _today(now):
        raise ValueError("Generate a preview for today before approving a need.")
    preview = preview_need(
        round_,
        owner.public_key,
        inventory,
        target_days=target_days,
        pack_size=pack_size,
        reference_unit_minor=reference_unit_minor,
        max_unit_minor=max_unit_minor,
        as_of=as_of,
        now=now,
    )
    if preview["status"] != "ready":
        raise ValueError(preview["reason"])
    if confirm != preview["preview_id"]:
        raise ValueError("Approve the exact current preview ID.")
    return market.need(
        round_,
        owner,
        quantity=preview["quantity"],
        reference_unit_minor=reference_unit_minor,
        max_unit_minor=max_unit_minor,
        now=now,
    )


def main(argv=None):
    """Run the local preview or sign a reviewed purchase need."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview", help="inspect a private inventory forecast")
    preview.add_argument("--buyer", help="buyer public key if the round pins more than one")
    approve = commands.add_parser("approve", help="sign the exact reviewed need")
    approve.add_argument("--key", type=Path, required=True)
    approve.add_argument("--confirm", required=True, help="preview ID from the approved forecast")
    approve.add_argument("--output", type=Path, required=True, help="new signed need file")
    for command in (preview, approve):
        command.add_argument("--round", type=Path, required=True)
        command.add_argument("--inventory", type=Path, required=True)
        for name in ("target-days", "pack-size", "reference-unit-minor", "max-unit-minor"):
            command.add_argument(f"--{name}", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        round_ = market.Round.from_dict(_configuration(args.round))
        inventory = Inventory.from_dict(_configuration(args.inventory))
        options = {
            name: getattr(args, name)
            for name in ("target_days", "pack_size", "reference_unit_minor", "max_unit_minor")
        }
        if args.command == "preview":
            buyer = args.buyer
            if buyer is None and len(round_.buyers) == 1:
                buyer = round_.buyers[0]
            result = preview_need(round_, buyer, inventory, **options)
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            _require_new(args.output)
            envelope = approve_need(
                round_, Identity.load(args.key), inventory, confirm=args.confirm, **options
            )
            _write_message(args.output, envelope)
    except OSError as exc:
        print(f"Household need failed. {exc.strerror or type(exc).__name__}.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Household need failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
