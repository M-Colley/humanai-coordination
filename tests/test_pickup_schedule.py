import asyncio
import json
from dataclasses import asdict, replace

import pytest

from humanai_coordination import ledger, market, planning
from humanai_coordination.agents import Supplier
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.pickup import PickupFloor

NOW = 2_000_000_000
HALL = market.Pickup("hall", NOW + 1000, NOW + 2000, 2)


@pytest.fixture
def scenario(tmp_path):
    buyer, other, coordinator, supplier = (Identity.generate() for _ in range(4))
    base = market.Round(
        "pool",
        "diapers",
        "north",
        "GBP",
        NOW + 600,
        coordinator.public_key,
        (buyer.public_key, other.public_key),
        (supplier.public_key,),
        pickup=HALL,
    )
    supply = market.Supply("diapers", "north", "GBP", 100, 19, 4, ((12, 29), (60, 25)))
    return base, (buyer, other), coordinator, supplier, supply, tmp_path / "inventory.db"


def _seller_view(round_):
    return replace(round_, buyers=())


def _request(scenario, round_, quantity):
    _, buyers, coordinator, *_ = scenario
    needs = [
        market.need(
            round_, owner, quantity=units, reference_unit_minor=40, max_unit_minor=39, now=NOW
        )
        for owner, units in zip(buyers, (1, quantity - 1), strict=True)
    ]
    return market.request(round_, coordinator, needs, now=NOW), needs


def _book(scenario, round_, quantity):
    _, buyers, coordinator, supplier, supply, path = scenario
    request, needs = _request(scenario, round_, quantity)
    seller = _seller_view(round_)
    quote = ledger.quote(seller, supplier, request, supply, path, now=NOW)
    proposals = market.propose(round_, coordinator, needs, request, [quote], now=NOW)
    approvals = [
        market.approve(round_, buyer, need, proposal, confirm=message_id(proposal), now=NOW)
        for buyer, need, proposal in zip(buyers, needs, proposals, strict=True)
    ]
    reservation = market.finalize(round_, coordinator, needs, proposals, approvals, now=NOW)
    ledger.reserve(seller, supplier, request, quote, reservation, supply, path, now=NOW)
    return request


def _window(pickup, *, booked=(0, 0), opened=(0, 0)):
    return {
        "site": pickup.site,
        "starts_at": pickup.starts_at,
        "ends_at": pickup.ends_at,
        "booked_units": booked[0],
        "booked_handoffs": booked[1],
        "open_units": opened[0],
        "open_handoffs": opened[1],
    }


def test_schedule_groups_pickup_windows_without_double_counting(scenario):
    base, buyers, coordinator, supplier, supply, path = scenario
    primary = replace(base, round_id="first-booking")
    secondary = replace(base, round_id="unobserved-booking", pickup=replace(HALL, handoffs=1))
    old = replace(base, round_id="old", pickup=None)
    booked = _book(scenario, primary, 20)
    _book(scenario, secondary, 25)
    _book(scenario, old, 12)
    unrelated = replace(base, round_id="other-item", sku="wipes")
    other_supply = replace(supply, sku=unrelated.sku)
    _book((base, buyers, coordinator, supplier, other_supply, path), unrelated, 30)
    observed = [(_seller_view(primary), booked)] * 2

    later = replace(HALL, starts_at=NOW + 1100)
    earlier_end = replace(HALL, ends_at=NOW + 1900)
    alpha = replace(HALL, site="annexe")
    for round_, quantity, repetitions in (
        (replace(base, round_id="available", pickup=replace(HALL, handoffs=3)), 40, 2),
        (replace(base, round_id="insufficient", pickup=replace(HALL, handoffs=1)), 55, 1),
        (replace(base, round_id="latest-window", pickup=later), 15, 1),
        (replace(base, round_id="same-start", pickup=earlier_end), 16, 1),
        (replace(base, round_id="same-time", pickup=alpha), 17, 1),
        (replace(base, round_id="expired", expires_at=NOW + 15), 15, 1),
        (replace(base, round_id="too-small"), 8, 1),
        (replace(base, round_id="conflicting"), 20, 1),
        (replace(base, round_id="conflicting", pickup=later), 25, 1),
        (primary, 21, 1),
    ):
        request, _ = _request(scenario, round_, quantity)
        observed.extend([(_seller_view(round_), request)] * repetitions)
    current = replace(
        supply, pickup_floor=PickupFloor(outside_surplus_minor=50, handling_minor=10)
    )
    report = planning.plan(supplier.public_key, current, path, observed, now=NOW + 120)
    assert report["pickup_windows"] == [
        _window(earlier_end, opened=(16, 2)),
        _window(alpha, opened=(17, 2)),
        _window(HALL, booked=(45, 3), opened=(95, 4)),
        _window(later, opened=(15, 2)),
    ]
    bookings = {row["round_id"]: row for row in report["bookings"]}
    assert bookings[primary.round_id]["pickup"] == asdict(HALL)
    assert bookings[primary.round_id]["estimated_handling_minor"] == 20
    assert bookings[primary.round_id]["estimated_surplus_after_handling_minor"] == 180
    assert bookings[secondary.round_id]["estimated_handling_minor"] == 10
    assert bookings[secondary.round_id]["estimated_surplus_after_handling_minor"] == 240
    assert "pickup" not in bookings[old.round_id]
    assert "estimated_handling_minor" not in bookings[old.round_id]
    assert report["inventory"]["booked_units"] == 57
    encoded = json.dumps(report)
    assert all(buyer.public_key not in encoded for buyer in buyers)


def test_closed_pickup_removes_open_handoffs_from_live_plan(scenario, monkeypatch):
    base, _, coordinator, identity, supply, path = scenario
    request, _ = _request(scenario, base, 24)
    supplier = Supplier(_seller_view(base), identity, supply, path)
    monkeypatch.setattr(market, "time", lambda: NOW)
    monkeypatch.setattr(planning, "time", lambda: NOW)

    async def check():
        assert "quote" in await supplier.handle(coordinator.public_key, {"request": request})
        assert supplier.report()["pickup_windows"] == [_window(HALL, opened=(24, 2))]
        await supplier.handle(coordinator.public_key, {"close": base.round_id})
        closed = supplier.report()
        assert closed["closed_unbooked_units"] == 24
        assert "pickup_windows" not in closed

    asyncio.run(check())


def test_ineligible_price_omits_window_and_legacy_stock_is_still_counted(scenario):
    base, _, _, supplier, supply, path = scenario
    legacy = replace(base, round_id="legacy", pickup=None)
    _book(scenario, legacy, 12)
    request, _ = _request(scenario, base, 12)
    policy = replace(
        supply, pickup_floor=PickupFloor(outside_surplus_minor=10**10, handling_minor=1)
    )
    report = planning.plan(
        supplier.public_key, policy, path, [(_seller_view(base), request)], now=NOW
    )
    assert report["requests"][0]["status"] == "policy_ineligible"
    assert report["inventory"]["booked_units"] == 12
    assert "pickup_windows" not in report
    assert "pickup" not in report["bookings"][0]
