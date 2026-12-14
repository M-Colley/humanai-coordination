import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace

import pytest

from humanai_coordination import ledger, market, planning
from humanai_coordination.agents import Supplier
from humanai_coordination.messages import Identity, message_id

NOW = 1_800_000_000


@dataclass
class Agents:
    coordinator: Identity
    supplier: Identity
    buyers: tuple[Identity, Identity]


@pytest.fixture
def agents():
    return Agents(
        Identity.generate(),
        Identity.generate(),
        (Identity.generate(), Identity.generate()),
    )


@pytest.fixture
def supply():
    return market.Supply("diapers", "north", "GBP", 100, 160, 40, ((10, 275), (60, 220)))


def make_round(agents, round_id, *, sku="diapers", deadline=NOW + 600):
    return market.Round(
        round_id=round_id,
        sku=sku,
        region="north",
        currency="GBP",
        expires_at=deadline,
        coordinator=agents.coordinator.public_key,
        buyers=tuple(buyer.public_key for buyer in agents.buyers),
        suppliers=(agents.supplier.public_key,),
    )


def make_request(network, round_, quantity):
    needs = [
        market.need(
            replace(round_, buyers=(buyer.public_key,)),
            buyer,
            quantity=units,
            reference_unit_minor=400,
            max_unit_minor=300,
            now=NOW,
        )
        for buyer, units in zip(network.buyers, (1, quantity - 1), strict=True)
    ]
    return needs, market.request(round_, network.coordinator, needs, now=NOW)


def supplier_view(round_):
    return replace(round_, buyers=())


def book(network, round_, quantity, supply, path, *, policy_only=False):
    needs, request = make_request(network, round_, quantity)
    config = supplier_view(round_)
    offer = (
        market.quote(config, network.supplier, request, supply, now=NOW)
        if policy_only
        else ledger.quote(config, network.supplier, request, supply, path, now=NOW)
    )
    proposals = market.propose(round_, network.coordinator, needs, request, [offer], now=NOW)
    decisions = [
        market.approve(
            replace(round_, buyers=(buyer.public_key,)),
            buyer,
            own_need,
            proposal,
            confirm=message_id(proposal),
            now=NOW,
        )
        for buyer, own_need, proposal in zip(network.buyers, needs, proposals, strict=True)
    ]
    reservation = market.finalize(
        round_, network.coordinator, needs, proposals, decisions, now=NOW
    )
    receipt = ledger.reserve(
        config, network.supplier, request, offer, reservation, supply, path, now=NOW
    )
    assert ledger.verify_receipt(round_, reservation, receipt)
    return request, offer


def test_quote_declines_new_round_when_stock_is_already_reserved(tmp_path, agents, supply):
    path = tmp_path / "supplier.sqlite3"
    round_one = make_round(agents, "round-one")
    round_two = make_round(agents, "round-two")
    _, competing = make_request(agents, round_two, 70)
    assert (
        ledger.quote(supplier_view(round_two), agents.supplier, competing, supply, path, now=NOW)[
            "payload"
        ]["quantity"]
        == 70
    )
    assert not path.exists()

    original, offer = book(agents, round_one, 60, supply, path)
    with pytest.raises(ValueError, match="unreserved inventory"):
        ledger.quote(supplier_view(round_two), agents.supplier, competing, supply, path, now=NOW)
    assert (
        ledger.quote(supplier_view(round_one), agents.supplier, original, supply, path, now=NOW)
        == offer
    )
    _, revised = make_request(agents, round_one, 36)
    with pytest.raises(ValueError, match="already booked a different quote"):
        ledger.quote(supplier_view(round_one), agents.supplier, revised, supply, path, now=NOW)


def test_plan_separates_booked_open_rejected_expired_and_conflicting_demand(
    tmp_path, agents, supply
):
    path = tmp_path / "supplier.sqlite3"
    completed = make_round(agents, "booked", deadline=NOW + 15)
    booked_request, _ = book(agents, completed, 60, supply, path)
    observed = [(supplier_view(completed), booked_request)] * 2
    for label, quantity, deadline in (
        ("booked", 18, NOW + 15),
        ("open-stock-shortfall", 70, NOW + 600),
        ("open-available", 36, NOW + 600),
        ("below-minimum", 8, NOW + 600),
        ("expired", 22, NOW + 20),
        ("conflict", 30, NOW + 600),
        ("conflict", 36, NOW + 600),
    ):
        round_ = make_round(agents, label, deadline=deadline)
        _, request = make_request(agents, round_, quantity)
        observed.append((supplier_view(round_), request))

    report = planning.plan(agents.supplier.public_key, supply, path, observed, now=NOW + 100)
    assert report["inventory"] == {
        "stock_units": 100,
        "booked_units": 60,
        "available_units": 40,
        "overcommitted_units": 0,
    }
    assert report["pricing"]["booked_revenue_minor"] == 13200
    assert report["pricing"]["estimated_booked_cost_minor"] == 9600
    assert report["pricing"]["estimated_booked_margin_minor"] == 3600
    assert report["pricing"]["booked_units_below_current_margin_floor"] == 0
    assert report["demand"] == {
        "unique_observed_requests": 8,
        "observed_rounds": 6,
        "resolved_observed_units": 196,
        "observed_booked_units": 60,
        "expired_unbooked_units": 22,
        "open_unbooked_units": 114,
        "open_below_minimum_quantity_units": 8,
        "open_tier_eligible_units": 106,
        "booked_plus_open_demand_units": 174,
        "open_stock_shortfall_units": 66,
        "conflicting_unbooked_rounds": 1,
    }
    rows = {(row["round_id"], row["quantity"]): row for row in report["requests"]}
    assert rows["booked", 60]["status"] == "booked"
    assert rows["booked", 18]["status"] == "different_request_booked"
    assert rows["expired", 22]["status"] == "expired"
    assert rows["below-minimum", 8]["status"] == "below_minimum_quantity"
    assert (
        rows["conflict", 30]["status"] == rows["conflict", 36]["status"] == "conflicting_request"
    )
    assert rows["open-available", 36]["status"] == "available"
    waiting = rows["open-stock-shortfall", 70]
    assert waiting["status"] == "insufficient_stock"
    assert waiting["quantity_shortfall_with_current_stock"] == 30
    assert waiting["estimated_margin_minor"] == 4200
    assert len(report["bookings"]) == 1
    public = json.dumps(report)
    assert all(buyer.public_key not in public for buyer in agents.buyers)
    assert all(
        field not in public for field in ("reference_unit_minor", "max_unit_minor", "approval")
    )


def test_plan_uses_inquiries_only_ledger_without_creating_reservations(tmp_path, agents, supply):
    path = tmp_path / "supplier.sqlite3"
    round_ = make_round(agents, "open", deadline=2**53 - 1)
    _, request = make_request(agents, round_, 20)
    seller = Supplier(supplier_view(round_), agents.supplier, supply, path)
    asyncio.run(seller.handle(round_.coordinator, {"request": request}))
    with closing(sqlite3.connect(path)) as db:
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert tables == [("inquiries",)]
    initial = path.read_bytes()
    report = planning.plan(
        agents.supplier.public_key, supply, path, [(supplier_view(round_), request)], now=NOW
    )
    assert report["demand"]["open_unbooked_units"] == 20
    assert report["inventory"]["booked_units"] == 0
    assert report["requests"][0]["status"] == "available"
    assert (
        ledger.quote(supplier_view(round_), agents.supplier, request, supply, path, now=NOW)[
            "payload"
        ]["unit_minor"]
        == 275
    )
    assert path.read_bytes() == initial


def test_plan_rejects_untrusted_or_altered_observations(tmp_path, agents, supply):
    path = tmp_path / "supplier.sqlite3"
    round_ = make_round(agents, "authenticated")
    _, request = make_request(agents, round_, 20)
    scope = supplier_view(round_)
    altered = {**request, "payload": {**request["payload"], "quantity": 91}}
    with pytest.raises(ValueError, match="signature"):
        planning.plan(agents.supplier.public_key, supply, path, [(scope, altered)], now=NOW)
    stranger = Identity.generate()
    unknown = stranger.sign("request", round_.round_id, request["payload"])
    with pytest.raises(ValueError, match="authorized request"):
        planning.plan(agents.supplier.public_key, supply, path, [(scope, unknown)], now=NOW)
    with pytest.raises(ValueError, match="supplier is not authorized"):
        planning.plan(stranger.public_key, supply, path, [(scope, request)], now=NOW)
    assert not path.exists()


def test_plan_rejects_booking_whose_row_and_signed_receipt_disagree(tmp_path, agents, supply):
    path = tmp_path / "supplier.sqlite3"
    round_ = make_round(agents, "damaged")
    book(agents, round_, 60, supply, path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE reservations SET quantity=42")
    with pytest.raises(ValueError, match="stored receipt differs"):
        planning.plan(agents.supplier.public_key, supply, path, [], now=NOW)


def test_other_bucket_booking_blocks_same_round_without_consuming_this_stock(
    tmp_path, agents, supply
):
    path = tmp_path / "supplier.sqlite3"
    other = make_round(agents, "same-id", sku="wipes")
    book(agents, other, 60, replace(supply, sku="wipes"), path)
    round_ = make_round(agents, "same-id")
    _, request = make_request(agents, round_, 36)
    with pytest.raises(ValueError, match="already booked a different quote"):
        ledger.quote(supplier_view(round_), agents.supplier, request, supply, path, now=NOW)
    report = planning.plan(
        agents.supplier.public_key, supply, path, [(supplier_view(round_), request)], now=NOW
    )
    assert report["inventory"]["available_units"] == 100
    assert report["demand"]["open_unbooked_units"] == 0
    assert report["requests"][0]["status"] == "different_stock_bucket_booked"
    assert "wipes" not in json.dumps(report)


def test_quote_and_booking_fail_closed_on_inconsistent_inventory(tmp_path, agents, supply):
    path = tmp_path / "supplier.sqlite3"
    book(agents, make_round(agents, "first"), 60, supply, path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE reservations SET quantity=5")
    second = make_round(agents, "other")
    _, inquiry = make_request(agents, second, 70)
    with pytest.raises(ValueError, match="stored receipt differs"):
        ledger.quote(supplier_view(second), agents.supplier, inquiry, supply, path, now=NOW)
    with pytest.raises(ValueError, match="stored receipt differs"):
        book(agents, second, 70, supply, path, policy_only=True)
