"""Households can authorize a joint pickup without exporting their personal offers."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from humanai_coordination import buyer, ledger, market, private_sum
from humanai_coordination import private_market as trade
from humanai_coordination.messages import Identity, message_id

NOW = 100


def group(pool=True):
    a, b, c, hub, seller, other = (Identity.generate() for _ in range(6))
    keys = tuple(x.public_key for x in (a, b, c))
    r = market.Round(
        "g1",
        "diapers",
        "north",
        "GBP",
        200,
        hub.public_key,
        keys,
        (seller.public_key, other.public_key),
        market.Pickup("shop", 250, 450, 1),
        market.CostPool(90, 6) if pool else None,
        keys,
    )
    store = replace(r, buyers=(), pool=None)
    supply = market.Supply("diapers", "north", "GBP", 100, 15, 1, ((1, 29), (60, 27)))
    owners = (a, b, c)
    clients = [replace(r, buyers=(owner.public_key,)) for owner in owners]
    tickets = [
        private_sum.Ticket(role, owner, 29, now=NOW)
        for role, owner in zip(clients, owners, strict=True)
    ]
    invitations = [t.enrollment for t in tickets]
    counts = [
        t.contribute(invitations, q, now=NOW) for t, q in zip(tickets, (24, 18, 30), strict=True)
    ]
    for t in tickets:
        assert t.verify_total(counts, now=NOW) == 72
    needs = [
        market.need(
            t.round,
            t.owner,
            quantity=t.quantity,
            reference_unit_minor=29,
            max_unit_minor=27,
            now=NOW,
        )
        for t in tickets
    ]
    req = trade.request(r, hub, 29, invitations, counts, now=NOW)
    quotes = [
        market.quote(store, other, req, replace(supply, tiers=((2, 28),)), now=NOW),
        market.quote(store, seller, req, supply, now=NOW),
    ]
    members = list(zip(tickets, needs, strict=True))
    commitments = [trade.commit(t, n, req, quotes, now=NOW) for t, n in members]
    proposals = [trade.proposal(t, n, req, quotes, commitments, now=NOW) for t, n in members]
    approvals = [
        market.approve(t.round, t.owner, n, p, confirm=message_id(p), now=NOW)
        for (t, n), p in zip(members, proposals, strict=True)
    ]
    return SimpleNamespace(**locals())


@pytest.mark.parametrize("pool", [False, True])
def test_owners_verify_receipt_without_sending_private_terms(tmp_path, pool):
    d = group(pool)
    order = trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals, now=NOW)
    assert order["recipient"] == d.seller.public_key
    path = tmp_path / "stock.db"
    receipt = ledger.reserve(
        d.store, d.seller, d.req, d.quotes[1], order, d.supply, path, now=NOW
    )
    for (t, n), p, a, fee in zip(d.members, d.proposals, d.approvals, [30, 18, 42], strict=True):
        proof = trade.proof(t.round, t.owner, n, p, a, order, receipt)
        result = buyer.inspect_update(t.round, n, proof)
        assert result["verified_approvals"] == 3
        assert result["group_quantity"] == 72
        assert result["terms"]["quantity"] == t.quantity
        if pool:
            assert result["terms"]["pool"]["share_minor"] == fee
            assert result["terms"]["pool"]["minimum_saving_minor"] == 6
        else:
            assert "pool" not in result["terms"]
        assert result["terms"]["unit_minor"] == 27
    assert (
        ledger.reserve(d.store, d.seller, d.req, d.quotes[1], order, d.supply, path, now=300)
        == receipt
    )


def ballots(d, answers):
    quote_id = message_id(d.quotes[1])
    return [t.vote(quote_id, v, now=NOW) for t, v in zip(d.tickets, answers, strict=True)]


def test_group_elects_acceptable_alternative_and_rejects_a_different_one():
    d = group()
    # The smallest household needs a more favorable reference for weighted sharing.
    needs = [
        market.need(
            t.round,
            t.owner,
            quantity=t.quantity,
            reference_unit_minor=30,
            max_unit_minor=28,
            now=NOW,
        )
        for t in d.tickets
    ]
    rows = [
        trade.choices(t, n, d.req, d.quotes, extra_pickup_minor=cost, now=NOW)
        for t, n, cost in zip(d.tickets, needs, (0, 0, 31), strict=True)
    ]
    assert [r["lowest_net_minor"] for r in rows[2]] == [-1, 5, 11]
    messages = ballots(d, [tuple(r["acceptable"] for r in table) for table in rows])
    for t in d.tickets:
        assert trade.select(t, d.req, d.quotes, messages, now=NOW) == "weighted"
    for t, n in zip(d.tickets, needs, strict=True):
        with pytest.raises(ValueError):
            trade.commit(t, n, d.req, d.quotes, rule="equal", now=NOW)
    points = [
        trade.commit(t, n, d.req, d.quotes, rule="weighted", now=NOW)
        for t, n in zip(d.tickets, needs, strict=True)
    ]
    assert all(
        a["payload"]["commitment"] != b["payload"]["commitment"]
        for a, b in zip(points, d.commitments, strict=True)
    )
    with pytest.raises(ValueError):
        trade.finalize(
            d.r, d.hub, 29, d.req, d.quotes, points, d.approvals, rule="weighted", now=NOW
        )


def test_no_agreement_does_not_fall_back_to_incompatible_split():
    d = group()
    votes = ballots(d, [(False, True, True), (True, False, True), (True, True, False)])
    for t, n in d.members:
        with pytest.raises(market.NoAffordablePlan):
            trade.select(t, d.req, d.quotes, votes, now=NOW)
        with pytest.raises(ValueError):
            trade.commit(t, n, d.req, d.quotes, now=NOW)


def test_quote_must_cover_all_suppliers_and_authorized_total():
    d = group()
    for quotes in (d.quotes[:1], d.quotes * 2):
        with pytest.raises(ValueError):
            trade.commit(d.tickets[0], d.needs[0], d.req, quotes, now=NOW)
    req = d.hub.sign("request", d.r.round_id, {**d.r.terms, "quantity": 74})
    quotes = [market.quote(d.store, k, req, d.supply, now=NOW) for k in (d.seller, d.other)]
    with pytest.raises(ValueError, match="quantity"):
        trade.commit(d.tickets[0], d.needs[0], req, quotes, now=NOW)
    assert trade.best_quote(d.r, req, quotes)["sender"] == min(d.r.suppliers)


def test_repricing_carries_personal_cost_when_the_group_fee_rises():
    d = group()
    t, n = d.members[0]
    # The last trip cost 28p, including a 25p share. A new 30p share plus
    # the same 3p personal cost consumes more than the 32p projected saving.
    history = {
        "scenarios": [dict(projected_units=16, trip_minor=28, share_minor=25, excess_minor=0)]
    }
    row = trade.choices(t, n, d.req, d.quotes, history=history, now=NOW)[0]
    assert row["share_minor"] == 30
    assert row["lowest_net_minor"] == -1
    assert not row["acceptable"]


def test_forecast_and_expenses_remain_private_and_veto_locally():
    d = group()
    t, n = d.members[0]
    history = {"scenarios": [{"projected_units": 16, "trip_minor": 45, "excess_minor": 0}]}
    options = trade.choices(t, n, d.req, d.quotes, history=history, now=NOW)
    assert all(not item["acceptable"] for item in options)
    with pytest.raises(market.NoAffordablePlan):
        market.approve(
            t.round,
            t.owner,
            n,
            d.proposals[0],
            confirm=message_id(d.proposals[0]),
            extra_pickup_minor=6,
            now=NOW,
        )
    restricted = market.need(
        t.round, t.owner, quantity=24, reference_unit_minor=29, max_unit_minor=26, now=NOW
    )
    assert all(
        not row["acceptable"] for row in trade.choices(t, restricted, d.req, d.quotes, now=NOW)
    )
    changed = market.need(
        t.round, t.owner, quantity=25, reference_unit_minor=29, max_unit_minor=27, now=NOW
    )
    with pytest.raises(ValueError, match="quantity"):
        trade.commit(t, changed, d.req, d.quotes, now=NOW)
    for packet in d.approvals:
        assert set(packet["payload"]) == {"proposal_id", "plan_id", "offer_id"}
    for point in d.commitments:
        assert set(point["payload"]) == {"commitment", "fee_rule", "comparison_minor", "quote_id"}


@pytest.mark.parametrize(
    "alter", ["missing", "duplicated", "mixed", "expired", "point", "wrong-price"]
)
def test_coordinator_rejects_invalid_finalization(alter):
    d = group()
    points = d.commitments.copy()
    approvals = d.approvals.copy()
    if alter == "missing":
        approvals.pop()
    if alter == "duplicated":
        approvals[2] = approvals[0]
    if alter == "mixed":
        approvals[2] = group().approvals[2]
    if alter == "point":
        points[1] = d.b.sign(
            "demand-commitment",
            d.r.round_id,
            {**points[1]["payload"], "commitment": points[2]["payload"]["commitment"]},
        )
    with pytest.raises(ValueError):
        trade.finalize(
            d.r,
            d.hub,
            28 if alter == "wrong-price" else 29,
            d.req,
            d.quotes,
            points,
            approvals,
            now=200 if alter == "expired" else NOW,
        )


def test_private_proposal_can_never_be_accepted_as_a_coordinator_proposal():
    d = group()
    with pytest.raises(ValueError, match="stay with"):
        market.finalize(d.r, d.hub, d.needs, d.proposals, d.approvals, now=NOW)
    data = {**d.proposals[0]["payload"], "fee_rule": "equal"}
    same_fee = d.a.sign("private-proposal", d.r.round_id, data, d.a.public_key)
    with pytest.raises(ValueError, match="plan"):
        market.review(d.clients[0], d.needs[0], same_fee)
    with pytest.raises(ValueError):
        buyer.inspect_update(
            d.clients[0],
            d.needs[0],
            d.hub.sign(
                "update",
                d.r.round_id,
                {
                    "delivery": "x",
                    "result": {"phase": "review", "proposal": d.proposals[0], "approval": None},
                },
                d.a.public_key,
            ),
        )


@pytest.mark.parametrize("clock", [True, False, float("nan"), float("inf"), -1, "100"])
def test_invalid_round_clock_never_authorizes_disclosure(clock):
    d = group()
    with pytest.raises(ValueError):
        trade.commit(d.tickets[0], d.needs[0], d.req, d.quotes, now=clock)
    with pytest.raises(ValueError):
        trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals, now=clock)
