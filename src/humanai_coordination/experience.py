"""Replay selected local pickup experiences before signing another buying request."""

from datetime import datetime

from . import household, outcomes
from .pickup import buyer_limit


def selected(vault, round_, owner, identifiers, cutoff, day):
    """Require distinct, readable household outcomes for the same pickup context."""
    if round_.pickup is None:
        raise ValueError("Pickup history requires a pickup round.")
    if (
        not isinstance(identifiers, (tuple, list))
        or not 1 <= len(identifiers) <= household._MAX_TALLIES
        or not all(isinstance(k, str) for k in identifiers)
    ):
        raise ValueError("Choose between 1 and 365 pickup outcomes.")
    seen = set()
    observations = []
    for identifier in identifiers:
        try:
            note = vault.get(identifier)
        except KeyError:
            raise ValueError("A selected pickup outcome is unavailable.") from None
        item = outcomes.for_forecast(note, now=cutoff.timestamp())
        if (
            item["buyer"] != owner
            or item["sku"] != round_.sku
            or item["region"] != round_.region
            or item["currency"] != round_.currency
            or item["site"] != round_.pickup.site
            or item["handoffs"] != round_.pickup.handoffs
        ):
            raise ValueError(
                "Select the same buyer, item, region, currency, site and handoff count."
            )
        if (
            item["round_id"] == round_.round_id
            or datetime.fromisoformat(item["observed_at"]).date() > day
        ):
            raise ValueError("Select earlier rounds observed by the forecast date.")
        if item["receipt_id"] in seen:
            raise ValueError("Select distinct pickup receipts.")
        seen.add(item["receipt_id"])
        observations.append(item)
    return observations


def lowest_gain(history, direct, unit, extra, *, share=0):
    """Reprice all-in costs, retaining past personal expenses if the fee increases.

    The current total includes the proposed share. Keep the earlier trip
    total as a floor even if the share falls. Legacy summaries without a
    breakdown retain their original all-in comparison.
    """
    return min(
        row["projected_units"] * (direct - unit)
        - max(extra, row["trip_minor"] + max(0, share - row.get("share_minor", share)))
        - row["excess_minor"]
        for row in history["scenarios"]
    )


def replay(report, observations):
    """Find the largest unit cap meeting the gain target under every selected outcome."""
    quantity = report["quantity"]
    limit = report["max_unit_minor"]
    base = limit
    direct = report["reference_unit_minor"]
    scenarios = []
    for item in observations:
        # Preserve the observed fill fraction, rounding received units down.
        units = quantity * item["received"] // item["reserved"]
        excess = max(0, item["paid_minor"] - item["received"] * item["quoted_unit_minor"])
        expense = max(report["extra_pickup_minor"], item["extra_minor"]) + excess
        cap = (
            buyer_limit(units, direct, base, expense, report["minimum_gain_minor"])
            if units
            else None
        )
        scenarios.append(
            {
                "observed_at": item["observed_at"],
                "source_review": item.get("preview_id"),
                "trip_minor": item["extra_minor"],
                "share_minor": item.get("pool", {}).get("share_minor", 0),
                "excess_minor": excess,
                "received": item["received"],
                "reserved": item["reserved"],
                "net_vs_reference_minor": item["net_vs_reference_minor"],
                "projected_units": units,
                "extra_and_excess_minor": expense,
                "max_unit_minor": cap,
            }
        )
        limit = None if limit is None or cap is None else min(limit, cap)
    history = {
        "model": "selected-pickup-replay-v2",
        "unadjusted_cap_minor": base,
        "owner_limit_minor": report["owner_limit_minor"],
        "adjusted_cap_minor": limit,
        "scenarios": scenarios,
    }
    history["lowest_net_at_cap_minor"] = (
        None
        if limit is None
        else lowest_gain(history, direct, limit, report["extra_pickup_minor"])
    )
    return history
