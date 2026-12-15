"""Summarize one supplier's authenticated aggregate demand and inventory commitments."""

from collections import defaultdict
from dataclasses import asdict
from time import time

from .ledger import _stock_bucket, _supply_bookings
from .market import _key, _request
from .messages import message_id
from .pickup import PickupPriceUnavailable

_SCHEDULED_OPEN = {"available", "insufficient_stock"}


def _economics(quantity, unit_minor, unit_cost_minor):
    cost = quantity * unit_cost_minor
    revenue = quantity * unit_minor
    return {
        "unit_minor": unit_minor,
        "revenue_minor": revenue,
        "estimated_cost_minor": cost,
        "estimated_margin_minor": revenue - cost,
    }


def _outcome(booking):
    if booking.final is None:
        return {}
    return {
        "status": "collected" if booking.used else "released",
        "collected": booking.used,
        "released": booking.final["released"],
        "recorded_at": booking.final["recorded_at"],
    }


def _booking_row(booking, supply):
    row = {
        "round_id": booking.round_id,
        "request_id": booking.request_id,
        "quantity": booking.quantity,
        **_economics(booking.used, booking.unit_minor, supply.unit_cost_minor),
        **_outcome(booking),
    }
    if booking.pickup is not None:
        row["pickup"] = asdict(booking.pickup)
        if supply.pickup_floor is not None:
            handling = (
                booking.pickup.handoffs * supply.pickup_floor.handling_minor
                if booking.used
                else 0
            )
            row["estimated_handling_minor"] = handling
            row["estimated_surplus_after_handling_minor"] = (
                row["estimated_margin_minor"] - handling
            )
    return row


def _schedule(windows, pickup, quantity, status):
    key = (pickup.starts_at, pickup.ends_at, pickup.site)
    row = windows.setdefault(
        key,
        {
            "site": pickup.site,
            "starts_at": pickup.starts_at,
            "ends_at": pickup.ends_at,
            "booked_units": 0,
            "booked_handoffs": 0,
            "open_units": 0,
            "open_handoffs": 0,
        },
    )
    row[f"{status}_units"] += quantity
    row[f"{status}_handoffs"] += pickup.handoffs


def _observe(supplier_id, supply, observations):
    groups = defaultdict(dict)
    for round_, request in observations:
        if supplier_id not in round_.suppliers:
            raise ValueError("This supplier is not authorized for an observed round.")
        if _stock_bucket(supplier_id, round_) != _stock_bucket(supplier_id, supply):
            raise ValueError("An observed request targets a different supplier stock bucket.")
        terms = _request(round_, request)
        groups[round_.round_id][message_id(request)] = (round_, terms["quantity"])
    return groups


def _open_request(round_, quantity, supply, available):
    shortfall = max(0, quantity - available)
    if quantity < supply.tiers[0][0]:
        return {"status": "below_minimum_quantity"}
    result = {
        "status": "insufficient_stock" if shortfall else "available",
        "quantity_shortfall_with_current_stock": shortfall,
    }
    try:
        if quantity <= supply.stock:
            result.update(
                _economics(quantity, supply.price(round_, quantity), supply.unit_cost_minor)
            )
        else:
            supply._pickup_minimum(round_, quantity)
    except PickupPriceUnavailable as error:
        return {"status": "policy_ineligible", "reason": str(error)}
    return result


def plan(supplier_public_key, supply, path, observations, *, now=None):
    """Return a read-only report for one supplier, item, region and currency.

    observations supplies (supplier-facing Round, signed aggregate request)
    pairs. Their coordinators must already be pinned in those rounds. An
    identical request counts once. Conflicting unbooked versions need operator
    resolution. Booked requests count once, even when observed again.

    Supply.stock is the baseline. Closed bookings retain the original quantity
    and debit only signed collected units. Released units count cumulatively,
    including units reserved again. Revenue estimates use the signed unit price
    and assume payment per collected unit. A zero count assumes no handling.
    """
    supplier_id = _key(supplier_public_key)
    now = time() if now is None else now
    groups = _observe(supplier_id, supply, observations)
    receipts, other_rounds = _supply_bookings(supplier_id, supply, path, groups, now=now)
    bookings = {booking.round_id: booking for booking in receipts}
    active = [booking for booking in receipts if booking.final is None]
    closed = [booking for booking in receipts if booking.final is not None]
    booked_units = sum(booking.quantity for booking in active)
    collected_units = sum(booking.used for booking in closed)
    used = booked_units + collected_units
    available = max(0, supply.stock - used)
    booking_rows = []
    pickup_windows = {}
    for booking in bookings.values():
        booking_rows.append(_booking_row(booking, supply))
        if booking.pickup is not None and booking.final is None:
            _schedule(pickup_windows, booking.pickup, booking.quantity, "booked")
    request_rows = []
    for round_id, messages in sorted(groups.items()):
        booking = bookings.get(round_id)
        for request_id, (round_, quantity) in sorted(messages.items()):
            row = {"round_id": round_id, "request_id": request_id, "quantity": quantity}
            if booking is not None:
                if booking.request_id == request_id:
                    row.update(_outcome(booking) or {"status": "booked"})
                else:
                    row["status"] = "different_request_booked"
            elif round_id in other_rounds:
                row["status"] = "different_stock_bucket_booked"
            elif len(messages) > 1:
                row["status"] = "conflicting_request"
            elif now >= round_.expires_at:
                row["status"] = "expired"
            else:
                row.update(_open_request(round_, quantity, supply, available))
                if round_.pickup is not None and row["status"] in _SCHEDULED_OPEN:
                    _schedule(pickup_windows, round_.pickup, quantity, "open")
            request_rows.append(row)

    quantities = defaultdict(int)
    for row in request_rows:
        quantities[row["status"]] += row["quantity"]
    open_eligible = quantities["available"] + quantities["insufficient_stock"]
    policy_ineligible = quantities["policy_ineligible"]
    open_demand = open_eligible + quantities["below_minimum_quantity"] + policy_ineligible
    observed = open_demand + quantities["expired"] + quantities["booked"]
    revenue = sum(booking.quantity * booking.unit_minor for booking in active)
    estimated_cost = booked_units * supply.unit_cost_minor
    final_inventory, final_pricing, final_demand = {}, {}, {}
    if closed:
        final_inventory = {
            "collected_units": collected_units,
            "released_units": sum(booking.final["released"] for booking in closed),
        }
        collected_revenue = sum(booking.used * booking.unit_minor for booking in closed)
        collected_cost = collected_units * supply.unit_cost_minor
        final_pricing = {
            "collected_revenue_minor": collected_revenue,
            "estimated_collected_cost_minor": collected_cost,
            "estimated_collected_margin_minor": collected_revenue - collected_cost,
        }
        observed += quantities["collected"] + quantities["released"]
        final_demand = {
            "observed_collected_units": sum(row.get("collected", 0) for row in request_rows),
            "observed_released_units": sum(row.get("released", 0) for row in request_rows),
        }
    return {
        "sku": supply.sku,
        "region": supply.region,
        "currency": supply.currency,
        "inventory": {
            "stock_units": supply.stock,
            "booked_units": booked_units,
            "available_units": available,
            "overcommitted_units": max(0, used - supply.stock),
            **final_inventory,
        },
        "pricing": {
            "current_unit_cost_minor": supply.unit_cost_minor,
            "minimum_unit_margin_minor": supply.minimum_margin_minor,
            "minimum_quantity": supply.tiers[0][0],
            "booked_revenue_minor": revenue,
            "estimated_booked_cost_minor": estimated_cost,
            "estimated_booked_margin_minor": revenue - estimated_cost,
            **final_pricing,
            "booked_units_below_current_margin_floor": sum(
                booking.quantity
                for booking in active
                if booking.unit_minor - supply.unit_cost_minor < supply.minimum_margin_minor
            ),
        },
        "demand": {
            "unique_observed_requests": len(request_rows),
            "observed_rounds": len(groups),
            "resolved_observed_units": observed,
            "observed_booked_units": quantities["booked"],
            **final_demand,
            "expired_unbooked_units": quantities["expired"],
            "open_unbooked_units": open_demand,
            "open_below_minimum_quantity_units": quantities["below_minimum_quantity"],
            **(
                {"open_policy_ineligible_units": policy_ineligible} if supply.pickup_floor else {}
            ),
            "open_tier_eligible_units": open_eligible,
            "booked_plus_open_demand_units": booked_units + open_demand,
            "open_stock_shortfall_units": max(0, open_eligible - available),
            "conflicting_unbooked_rounds": sum(
                len(messages) > 1
                for round_id, messages in groups.items()
                if round_id not in bookings and round_id not in other_rounds
            ),
        },
        "requests": request_rows,
        "bookings": booking_rows,
        **(
            {"pickup_windows": [pickup_windows[key] for key in sorted(pickup_windows)]}
            if pickup_windows
            else {}
        ),
    }
