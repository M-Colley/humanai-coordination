"""Check supplier pickup records, inventory conservation and concurrent retries."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier

import pytest
from test_private_market import NOW, group

from humanai_coordination import handoff, ledger, market, planning
from humanai_coordination import private_market as trade
from humanai_coordination.agents import Supplier
from humanai_coordination.messages import message_id
from humanai_coordination.pickup import PickupFloor


@pytest.fixture
def booked(tmp_path):
    d = group()
    d.path = tmp_path / "stock.db"
    d.order = trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals, now=NOW)
    d.receipt = ledger.reserve(
        d.store, d.seller, d.req, d.quotes[1], d.order, d.supply, d.path, now=NOW
    )
    return d


def collect(d, count, now=250):
    return ledger.collect(
        d.store,
        d.seller,
        d.order,
        d.path,
        confirm=message_id(d.receipt),
        collected=count,
        now=now,
    )


def recover(d):
    return ledger.recover_handoff(d.store, d.seller.public_key, d.order, d.path)


def report(d, *, supply=None, now=300):
    return planning.plan(
        d.seller.public_key, supply or d.supply, d.path, [(d.store, d.req)] * 2, now=now
    )


def later(d, quantity=34, round_id="later"):
    role = replace(
        d.store,
        round_id=round_id,
        expires_at=500,
        approval_keys=(),
        pickup=market.Pickup("shop", 600, 800, 1),
    )
    request = d.hub.sign("request", role.round_id, {**role.terms, "quantity": quantity})
    quote = market.quote(role, d.seller, request, d.supply, now=300)
    order = d.hub.sign(
        "reservation",
        role.round_id,
        {**quote["payload"], "quote_id": message_id(quote)},
        d.seller.public_key,
    )
    return role, request, quote, order


def test_original_ledger_supports_one_final_signed_count_and_exact_retry(booked):
    d = booked
    before = report(d)
    assert before["inventory"] == {
        "stock_units": 100,
        "booked_units": 72,
        "available_units": 28,
        "overcommitted_units": 0,
    }
    assert "status" not in before["bookings"][0]
    assert before["pickup_windows"][0]["booked_units"] == 72
    with pytest.raises(ledger.Unavailable):
        recover(d)
    signed = collect(d, 66)
    assert signed == collect(d, 66, now=900) == recover(d)
    assert handoff.verify(d.r, d.order, d.receipt, signed, now=350) == {
        "receipt_id": message_id(d.receipt),
        "collected": 66,
        "released": 6,
        "recorded_at": 250,
    }
    assert ledger.recover_receipt(d.store, d.seller.public_key, d.order, d.path) == d.receipt
    with pytest.raises(ValueError, match="different count"):
        collect(d, 67)
    after = report(d)
    assert after["inventory"] == {
        "stock_units": 100,
        "booked_units": 0,
        "available_units": 34,
        "overcommitted_units": 0,
        "collected_units": 66,
        "released_units": 6,
    }
    assert "pickup_windows" not in after
    assert after["pricing"]["booked_revenue_minor"] == 0
    assert after["pricing"]["collected_revenue_minor"] == 66 * 27
    assert after["pricing"]["estimated_collected_margin_minor"] == 66 * 12
    assert after["demand"]["resolved_observed_units"] == 72
    assert after["demand"]["observed_collected_units"] == 66
    assert after["demand"]["observed_released_units"] == 6
    assert after["demand"]["booked_plus_open_demand_units"] == 0
    for row in (after["bookings"][0], after["requests"][0]):
        assert row["quantity"] == 72 and row["status"] == "collected"
        assert row["collected"] == 66 and row["released"] == 6 and row["recorded_at"] == 250
    assert after["bookings"][0]["revenue_minor"] == 66 * 27


def test_only_released_units_can_be_booked_again(booked):
    d = booked
    role, req, quote, order = later(d)
    args = role, d.seller, req, quote, order, d.supply, d.path
    with pytest.raises(ledger.Unavailable):
        ledger.quote(role, d.seller, req, d.supply, d.path, now=300)
    with pytest.raises(ledger.Unavailable):
        ledger.reserve(*args, now=300)
    collect(d, 66)
    assert ledger.quote(role, d.seller, req, d.supply, d.path, now=300) == quote
    receipt = ledger.reserve(*args, now=300)
    assert ledger.reserve(*args, now=300) == receipt
    assert report(d)["inventory"]["available_units"] == 0
    ledger.collect(
        role, d.seller, order, d.path, confirm=message_id(receipt), collected=34, now=600
    )
    after = report(d, now=700)
    assert after["inventory"] == {
        "stock_units": 100,
        "collected_units": 100,
        "released_units": 6,
        "available_units": 0,
        "booked_units": 0,
        "overcommitted_units": 0,
    }
    assert after["pricing"]["collected_revenue_minor"] == 66 * 27 + 34 * 29
    assert after["demand"]["observed_collected_units"] == 66
    assert "pickup_windows" not in after
    supplier_report = Supplier(d.store, d.seller, d.supply, d.path).report()
    assert supplier_report["inventory"] == after["inventory"]
    assert supplier_report["bookings"] == after["bookings"]
    next_role = replace(role, round_id="third", expires_at=900, pickup=None)
    request = d.hub.sign("request", next_role.round_id, {**next_role.terms, "quantity": 2})
    with pytest.raises(ledger.Unavailable):
        ledger.quote(next_role, d.seller, request, d.supply, d.path, now=700)
    demand = planning.plan(d.seller.public_key, d.supply, d.path, [(next_role, request)], now=700)
    assert demand["requests"][0]["status"] == "insufficient_stock"
    assert demand["demand"]["open_stock_shortfall_units"] == 2
    assert (
        report(d, supply=replace(d.supply, stock=90), now=700)["inventory"]["overcommitted_units"]
        == 10
    )


def test_only_explicit_zero_releases_inventory_early(booked):
    d = booked
    with pytest.raises(ValueError, match="starts"):
        collect(d, 1, now=249)
    collect(d, 0, now=249)
    after = report(d)
    assert after["inventory"]["available_units"] == 100
    assert after["bookings"][0]["status"] == "released"
    assert after["pricing"]["collected_revenue_minor"] == 0
    assert after["demand"]["observed_released_units"] == 72
    with pytest.raises(ValueError):
        collect(d, False)
    with pytest.raises(ValueError):
        report(d, now=248)


def test_wrong_order_or_supplier_or_confirmation_cannot_close_pickup(booked):
    d = booked
    for count in (-1, True, 1.0, 73, None):
        with pytest.raises(ValueError):
            collect(d, count)
    with pytest.raises(ValueError):
        ledger.collect(
            d.store, d.seller, d.order, d.path, confirm=message_id(d.order), collected=66
        )
    with pytest.raises(ValueError):
        ledger.collect(
            d.store, d.other, d.order, d.path, confirm=message_id(d.receipt), collected=66
        )
    role, _, _, order = later(d)
    with pytest.raises(ValueError):
        ledger.collect(role, d.seller, order, d.path, confirm=message_id(d.receipt), collected=66)
    with pytest.raises(ledger.Unavailable):
        recover(d)
    d.path = d.path.with_name("missing.db")
    with pytest.raises(ledger.Unavailable):
        collect(d, 66)
    with pytest.raises(ledger.Unavailable):
        recover(d)
    assert not d.path.exists()


@pytest.mark.parametrize(
    "change", [{"released": 72}, {"receipt_id": "0" * 64}, {"collected": True}, None]
)
def test_invalid_ledger_cannot_free_stock_or_be_overwritten(booked, change):
    d = booked
    signed = collect(d, 1)
    if change is None:
        signed["signature"] = "0" * 128
    else:
        signed = d.seller.sign(
            "handoff", d.store.round_id, {**signed["payload"], **change}, d.store.coordinator
        )
    with closing(sqlite3.connect(d.path)) as db, db:
        db.execute("UPDATE handoffs SET handoff=?", (json.dumps(signed),))
    role, req, quote, order = later(d)
    with pytest.raises(ValueError):
        recover(d)
    with pytest.raises(ValueError):
        collect(d, 1)
    with pytest.raises(ValueError):
        report(d)
    with pytest.raises(ValueError):
        ledger.quote(role, d.seller, req, d.supply, d.path, now=300)
    with pytest.raises(ValueError):
        ledger.reserve(role, d.seller, req, quote, order, d.supply, d.path, now=300)


def test_concurrent_conflicting_closures_commit_one_count(booked):
    d = booked
    barrier = Barrier(4)

    def attempt(count):
        barrier.wait(timeout=10)
        try:
            return collect(d, count)
        except ValueError as exc:
            assert "different count" in str(exc)
            return None

    with ThreadPoolExecutor(4) as workers:
        results = list(workers.map(attempt, [0, 66, 0, 66]))
    winner = recover(d)
    assert results.count(winner) == 2
    assert results.count(None) == 2
    assert report(d)["inventory"]["available_units"] == 100 - winner["payload"]["collected"]


@pytest.mark.parametrize("quantity, handling", [(0, 0), (1, 30), (72, 30)])
def test_estimated_handling_tracks_pickup_and_can_exceed_collected_margin(
    booked, quantity, handling
):
    d = booked
    supply = replace(d.supply, pickup_floor=PickupFloor(0, 30))
    collect(d, quantity)
    row = report(d, supply=supply)["bookings"][0]
    assert row["estimated_handling_minor"] == handling
    assert row["estimated_surplus_after_handling_minor"] == quantity * 12 - handling


def test_different_authorized_order_in_same_round_cannot_claim_the_receipt(booked):
    d = booked
    role, request, quote, order = later(d, quantity=20)
    receipt = ledger.reserve(role, d.seller, request, quote, order, d.supply, d.path, now=300)
    *_, other = later(d, quantity=21)
    with pytest.raises(ValueError, match="different reservation"):
        ledger.collect(
            role, d.seller, other, d.path, confirm=message_id(receipt), collected=0, now=300
        )
    ledger.collect(
        role, d.seller, order, d.path, confirm=message_id(receipt), collected=0, now=300
    )
    with pytest.raises(ValueError, match="different reservation"):
        ledger.recover_handoff(role, d.seller.public_key, other, d.path)
    mixed = report(d)
    assert mixed["inventory"]["available_units"] == 28
    assert mixed["inventory"]["booked_units"] == 72
    assert mixed["pricing"]["booked_revenue_minor"] == 72 * 27
    assert mixed["inventory"]["released_units"] == 20
    assert mixed["demand"]["observed_released_units"] == 0


def test_two_orders_cannot_spend_the_same_released_units(booked):
    d = booked
    collect(d, 66)
    barrier = Barrier(2)

    def attempt(round_id):
        role, request, quote, order = later(d, round_id=round_id)
        assert ledger.quote(role, d.seller, request, d.supply, d.path, now=300) == quote
        barrier.wait(timeout=10)
        try:
            ledger.reserve(role, d.seller, request, quote, order, d.supply, d.path, now=300)
            return True
        except ledger.Unavailable:
            return False

    with ThreadPoolExecutor(2) as workers:
        assert sum(workers.map(attempt, ("next", "another"))) == 1
    assert report(d)["inventory"]["available_units"] == 0
    assert report(d)["inventory"]["booked_units"] == 34
