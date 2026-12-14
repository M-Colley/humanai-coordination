"""Exercise owner decisions and supplier inventory through the signed protocol."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from threading import Barrier

import pytest

from humanai_coordination import ledger, market
from humanai_coordination.agents import Supplier
from humanai_coordination.messages import Identity, message_id

NOW = 1_800_000_000
EXPIRES = NOW + 600
SKU = "diapers-size-four"
REGION = "north"
CURRENCY = "GBP"


@dataclass
class Parties:
    coordinator: Identity
    buyers: tuple[Identity, Identity]
    suppliers: tuple[Identity, Identity]


@pytest.fixture
def parties():
    return Parties(
        Identity.generate(),
        (Identity.generate(), Identity.generate()),
        (Identity.generate(), Identity.generate()),
    )


def make_round(parties, round_id="diaper-pool"):
    return market.Round(
        round_id=round_id,
        sku=SKU,
        region=REGION,
        currency=CURRENCY,
        expires_at=EXPIRES,
        coordinator=parties.coordinator.public_key,
        buyers=tuple(buyer.public_key for buyer in parties.buyers),
        suppliers=tuple(supplier.public_key for supplier in parties.suppliers),
    )


def make_supply(*, stock=120, cost=160, margin=40, price=220):
    return market.Supply(
        sku=SKU,
        region=REGION,
        currency=CURRENCY,
        stock=stock,
        unit_cost_minor=cost,
        minimum_margin_minor=margin,
        tiers=((10, price + 50), (60, price)),
    )


def buyer_view(round_, buyer):
    return replace(round_, buyers=(buyer.public_key,))


def supplier_view(round_):
    return replace(round_, buyers=())


def submit_needs(round_, parties, *, quantities=(36, 44)):
    return [
        market.need(
            buyer_view(round_, buyer),
            buyer,
            quantity=quantity,
            reference_unit_minor=reference,
            max_unit_minor=ceiling,
            now=NOW,
        )
        for buyer, quantity, reference, ceiling in zip(
            parties.buyers, quantities, (320, 340), (250, 245), strict=True
        )
    ]


def collect_approvals(round_, parties, needs, offers):
    return [
        market.approve(
            buyer_view(round_, buyer),
            buyer,
            own_need,
            proposal,
            confirm=market.review(buyer_view(round_, buyer), own_need, proposal)["proposal_id"],
            now=NOW,
        )
        for buyer, own_need, proposal in zip(parties.buyers, needs, offers, strict=True)
    ]


def signed_reservation(round_, parties, policy, *, quantities=(36, 44)):
    needs = submit_needs(round_, parties, quantities=quantities)
    request = market.request(round_, parties.coordinator, needs, now=NOW)
    supplier = parties.suppliers[0]
    quote = market.quote(supplier_view(round_), supplier, request, policy, now=NOW)
    proposals = market.propose(round_, parties.coordinator, needs, request, [quote], now=NOW)
    approvals = collect_approvals(round_, parties, needs, proposals)
    reservation = market.finalize(
        round_, parties.coordinator, needs, proposals, approvals, now=NOW
    )
    return request, quote, reservation


@pytest.mark.parametrize("later", ["closed", "smaller"])
def test_old_signed_packet_cannot_book_a_retired_inquiry(tmp_path, parties, later):
    group = replace(make_round(parties), expires_at=2**53 - 1)
    supplier = parties.suppliers[0]
    policy = make_supply()
    view = supplier_view(group)
    path = tmp_path / "inquiries.db"
    agent = Supplier(view, supplier, policy, path)
    request, quote, reservation = signed_reservation(group, parties, policy)
    coordinator = group.coordinator
    assert asyncio.run(agent.handle(coordinator, {"request": request})) == {"quote": quote}
    if later == "closed":
        asyncio.run(agent.handle(coordinator, {"close": group.round_id}))
    else:
        revised, *_ = signed_reservation(group, parties, policy, quantities=(32, 34))
        asyncio.run(agent.handle(coordinator, {"request": revised}))
    with pytest.raises(ledger.Unavailable):
        ledger.quote(view, supplier, request, policy, path)
    with pytest.raises(ledger.Unavailable):
        ledger.reserve(view, supplier, request, quote, reservation, policy, path)
    assert agent.report()["inventory"]["booked_units"] == 0


def test_closed_notification_cannot_reclassify_an_existing_booking(tmp_path, parties):
    group = replace(make_round(parties), expires_at=2**53 - 1)
    supplier = parties.suppliers[0]
    policy = make_supply()
    path = tmp_path / "inquiries.db"
    view = supplier_view(group)
    agent = Supplier(view, supplier, policy, path)
    packet = signed_reservation(group, parties, policy)
    asyncio.run(agent.handle(group.coordinator, {"request": packet[0]}))
    receipt = ledger.reserve(view, supplier, *packet, policy, path)
    asyncio.run(agent.handle(group.coordinator, {"close": group.round_id}))
    assert ledger.reserve(view, supplier, *packet, policy, path) == receipt
    plan = agent.report()
    assert plan["inventory"]["booked_units"] == 80
    assert plan["closed_unbooked_units"] == 0
    assert plan["demand"]["observed_booked_units"] == 80


def test_close_and_reservation_serialize_across_ledger_connections(tmp_path, parties):
    group = replace(make_round(parties), expires_at=2**53 - 1)
    supplier = parties.suppliers[0]
    policy = make_supply()
    path = tmp_path / "concurrent.db"
    view = supplier_view(group)
    agent = Supplier(view, supplier, policy, path)
    packet = signed_reservation(group, parties, policy)
    asyncio.run(agent.handle(group.coordinator, {"request": packet[0]}))
    start = Barrier(2, timeout=10)

    def close():
        start.wait()
        return asyncio.run(agent.handle(group.coordinator, {"close": group.round_id}))

    def reserve():
        start.wait()
        try:
            return ledger.reserve(view, supplier, *packet, policy, path)
        except ledger.Unavailable:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        closure = executor.submit(close)
        receipt = executor.submit(reserve).result()
        assert closure.result() == {"closed": group.round_id}

    report = agent.report()
    assert report["demand"]["open_unbooked_units"] == 0
    if receipt is None:
        assert report["closed_unbooked_units"] == 80
        assert report["inventory"]["booked_units"] == 0
        with pytest.raises(ledger.Unavailable):
            ledger.reserve(view, supplier, *packet, policy, path)
    else:
        assert report["closed_unbooked_units"] == 0
        assert report["inventory"]["booked_units"] == 80
        assert ledger.reserve(view, supplier, *packet, policy, path) == receipt


def test_two_offers_choose_feasible_savings_and_keep_individual_needs_local(tmp_path, parties):
    round_ = make_round(parties)
    needs = submit_needs(round_, parties)
    request = market.request(round_, parties.coordinator, needs, now=NOW)
    suppliers = supplier_view(round_)
    assert suppliers.buyers == ()
    policies = (make_supply(), make_supply(cost=175, margin=35, price=232))
    quotes = [
        market.quote(suppliers, supplier, request, policy, now=NOW)
        for supplier, policy in zip(parties.suppliers, policies, strict=True)
    ]
    assert [quote["payload"]["unit_minor"] for quote in quotes] == [220, 232]
    assert request["payload"] == {**round_.terms, "quantity": 80}
    assert request["recipient"] is None

    proposals = market.propose(
        round_, parties.coordinator, needs, request, reversed(quotes), now=NOW
    )
    savings = []
    for buyer, own_need, proposal in zip(parties.buyers, needs, proposals, strict=True):
        config = buyer_view(round_, buyer)
        assert config.buyers == (buyer.public_key,)
        review = market.review(config, own_need, proposal)
        assert proposal["recipient"] == buyer.public_key
        assert review["supplier"] == parties.suppliers[0].public_key
        assert review["quantity"] == own_need["payload"]["quantity"]
        assert review["unit_minor"] == 220
        assert review["total_minor"] == 220 * review["quantity"]
        savings.append(review["savings_minor"])
        assert proposal["payload"]["quote"] == quotes[0]
    assert savings == [3600, 5280]

    approvals = collect_approvals(round_, parties, needs, proposals)
    reservation = market.finalize(
        round_, parties.coordinator, needs, proposals, approvals, now=NOW
    )
    assert reservation["recipient"] == parties.suppliers[0].public_key
    assert reservation["payload"] == {
        **round_.terms,
        "quantity": 80,
        "unit_minor": 220,
        "request_id": message_id(request),
        "quote_id": message_id(quotes[0]),
    }
    # Suppliers receive the aggregate, no buyer keys, approval bodies, or reference prices.
    packet = json.dumps([request, reservation])
    assert all(buyer.public_key not in packet for buyer in parties.buyers)
    assert all(message_id(approval) not in packet for approval in approvals)
    assert all(field not in packet for field in ("reference_unit_minor", "max_unit_minor"))

    path = tmp_path / "supplier.sqlite3"
    receipt = ledger.reserve(
        suppliers,
        parties.suppliers[0],
        request,
        quotes[0],
        reservation,
        policies[0],
        path,
        now=NOW,
    )
    confirmed = ledger.verify_receipt(round_, reservation, receipt)
    assert confirmed["reservation_id"] == message_id(reservation)
    assert confirmed["quantity"] == 80
    assert (
        confirmed["unit_minor"] - policies[0].unit_cost_minor >= policies[0].minimum_margin_minor
    )


def test_review_requires_exact_confirmation_and_every_unexpired_buyer_approval(parties):
    round_ = make_round(parties)
    needs = submit_needs(round_, parties)
    request = market.request(round_, parties.coordinator, needs, now=NOW)
    supplier = parties.suppliers[0]
    quote = market.quote(supplier_view(round_), supplier, request, make_supply(), now=NOW)
    proposals = market.propose(round_, parties.coordinator, needs, request, [quote], now=NOW)
    first, second = parties.buyers
    viewed_round = buyer_view(round_, first)
    details = market.review(viewed_round, needs[0], proposals[0])
    with pytest.raises(ValueError, match="exact reviewed proposal"):
        market.approve(viewed_round, first, needs[0], proposals[0], confirm="a" * 64, now=NOW)
    with pytest.raises(ValueError, match="exact reviewed proposal"):
        market.approve(
            viewed_round, second, needs[0], proposals[0], confirm=details["proposal_id"], now=NOW
        )
    with pytest.raises(ValueError, match="expired"):
        market.approve(
            viewed_round,
            first,
            needs[0],
            proposals[0],
            confirm=details["proposal_id"],
            now=EXPIRES,
        )
    approvals = collect_approvals(round_, parties, needs, proposals)
    with pytest.raises(ValueError, match="Every participating buyer"):
        market.finalize(round_, parties.coordinator, needs, proposals, approvals[:1], now=NOW)
    with pytest.raises(ValueError, match="expired"):
        market.finalize(round_, parties.coordinator, needs, proposals, approvals, now=EXPIRES)
    wrong_proposal = first.sign(
        "approval",
        round_.round_id,
        {"proposal_id": message_id(proposals[1])},
        recipient=round_.coordinator,
    )
    with pytest.raises(ValueError, match="different proposal"):
        market.finalize(
            round_, parties.coordinator, needs, proposals, [wrong_proposal, approvals[1]], now=NOW
        )
    withdrawal = market.withdraw(viewed_round, first, needs[0], now=NOW)
    with pytest.raises(ValueError, match="buyer withdrew"):
        market.finalize(
            round_, parties.coordinator, needs, proposals, [*approvals, withdrawal], now=NOW
        )


def test_supplier_margin_and_buyer_cap_are_both_enforced(tmp_path, parties):
    round_ = make_round(parties)
    with pytest.raises(ValueError, match="tier price"):
        make_supply(cost=180, margin=41, price=220)

    needs = submit_needs(round_, parties)
    request = market.request(round_, parties.coordinator, needs, now=NOW)
    supplier = parties.suppliers[0]
    too_costly = make_supply(cost=210, margin=40, price=260)
    expensive_quote = market.quote(supplier_view(round_), supplier, request, too_costly, now=NOW)
    with pytest.raises(ValueError, match="price cap"):
        market.propose(round_, parties.coordinator, needs, request, [expensive_quote], now=NOW)

    request, quote, reservation = signed_reservation(round_, parties, make_supply())
    revised_policy = make_supply(cost=182, margin=40, price=230)
    with pytest.raises(ValueError, match="current volume policy"):
        ledger.reserve(
            supplier_view(round_),
            supplier,
            request,
            quote,
            reservation,
            revised_policy,
            tmp_path / "supplier.sqlite3",
            now=NOW,
        )


def test_untrusted_or_altered_replies_fail_before_reserving(tmp_path, parties):
    round_ = make_round(parties)
    policy = make_supply()
    needs = submit_needs(round_, parties)
    request = market.request(round_, parties.coordinator, needs, now=NOW)
    supplier = parties.suppliers[0]
    quote = market.quote(supplier_view(round_), supplier, request, policy, now=NOW)
    stranger = Identity.generate()
    unsigned_discount = {**quote, "payload": {**quote["payload"], "unit_minor": 1}}
    with pytest.raises(ValueError, match="signature"):
        market.propose(round_, parties.coordinator, needs, request, [unsigned_discount], now=NOW)
    unknown_quote = stranger.sign("quote", round_.round_id, quote["payload"], round_.coordinator)
    with pytest.raises(ValueError, match="authorized quote"):
        market.propose(round_, parties.coordinator, needs, request, [unknown_quote], now=NOW)

    other_round = replace(round_, round_id="another-pool")
    with pytest.raises(ValueError, match="authorized request"):
        market.quote(supplier_view(other_round), supplier, request, policy, now=NOW)
    proposals = market.propose(round_, parties.coordinator, needs, request, [quote], now=NOW)
    approvals = collect_approvals(round_, parties, needs, proposals)
    wrong_recipient = stranger.sign(
        "approval", round_.round_id, approvals[0]["payload"], parties.buyers[0].public_key
    )
    with pytest.raises(ValueError, match="recipient"):
        market.finalize(
            round_,
            parties.coordinator,
            needs,
            proposals,
            [wrong_recipient, approvals[1]],
            now=NOW,
        )
    reservation = market.finalize(
        round_, parties.coordinator, needs, proposals, approvals, now=NOW
    )
    unauthorized = stranger.sign(
        "reservation", round_.round_id, reservation["payload"], recipient=supplier.public_key
    )
    path = tmp_path / "supplier.sqlite3"
    with pytest.raises(ValueError, match="authorized reservation"):
        ledger.reserve(
            supplier_view(round_), supplier, request, quote, unauthorized, policy, path, now=NOW
        )
    assert not path.exists()

    receipt = ledger.reserve(
        supplier_view(round_), supplier, request, quote, reservation, policy, path, now=NOW
    )
    other_supplier = parties.suppliers[1]
    wrong_receipt = other_supplier.sign(
        "receipt", round_.round_id, receipt["payload"], recipient=round_.coordinator
    )
    with pytest.raises(ValueError, match="authorized receipt"):
        ledger.verify_receipt(round_, reservation, wrong_receipt)


def test_retry_returns_original_receipt_and_cannot_change_existing_reservation(tmp_path, parties):
    round_ = make_round(parties)
    policy = make_supply()
    supplier = parties.suppliers[0]
    args = supplier_view(round_), supplier
    signed = signed_reservation(round_, parties, policy)
    path = tmp_path / "supplier.sqlite3"
    receipt = ledger.reserve(*args, *signed, policy, path, now=NOW)
    assert ledger.reserve(*args, *signed, policy, path, now=EXPIRES) == receipt
    competing = signed_reservation(round_, parties, policy, quantities=(31, 41))
    with pytest.raises(ValueError, match="different request"):
        ledger.reserve(*args, *competing, policy, path, now=NOW)
    with closing(sqlite3.connect(path)) as database:
        assert database.execute(
            "SELECT COUNT(*), SUM(quantity) FROM reservations"
        ).fetchone() == (
            1,
            80,
        )
    with pytest.raises(ValueError, match="expired"):
        ledger.reserve(*args, *signed, policy, tmp_path / "unused.sqlite3", now=EXPIRES)


def test_simultaneous_rounds_cannot_overbook_one_suppliers_inventory(tmp_path, parties):
    rounds = [make_round(parties, round_id) for round_id in ("pool-a", "pool-b")]
    policy = make_supply(stock=120)
    supplier = parties.suppliers[0]
    path = tmp_path / "supplier.sqlite3"
    signed = [signed_reservation(round_, parties, policy) for round_ in rounds]
    ready = Barrier(2)

    def reserve_one(index):
        ready.wait(timeout=10)
        try:
            return ledger.reserve(
                supplier_view(rounds[index]), supplier, *signed[index], policy, path, now=NOW
            )
        except ValueError as exc:
            assert "unreserved inventory" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(reserve_one, (0, 1)))
    assert sum(outcome is not None for outcome in outcomes) == 1
    with closing(sqlite3.connect(path)) as database:
        assert database.execute("SELECT SUM(quantity) FROM reservations").fetchone() == (80,)


def test_verify_receipt_rejects_reused_round_identifier_for_another_item(tmp_path, parties):
    round_ = make_round(parties)
    supply = make_supply()
    packet = signed_reservation(round_, parties, supply)
    receipt = ledger.reserve(
        supplier_view(round_),
        parties.suppliers[0],
        *packet,
        supply,
        tmp_path / "stock.db",
        now=NOW,
    )
    with pytest.raises(ValueError, match="agreed round"):
        ledger.verify_receipt(replace(round_, sku="paper"), packet[2], receipt)
