"""Exercise a private expense vote against real Oscar inventory in an isolated shop."""

import json
import sys
from copy import deepcopy
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path

import pytest
from test_oscar_supplier import LAB, NOW, PICKUP, POLICY, _reserve, _run, _stock
from test_outcomes import PASSWORD, facts

from humanai_coordination import buyer, handoff, market, outcomes, private_sum
from humanai_coordination import private_market as trade
from humanai_coordination.messages import Identity, message_id


@pytest.mark.skipif(find_spec("oscar") is None, reason="Requires the shop group")
def test_weighted_pickup_after_one_household_vetoes_the_benchmark(tmp_path):
    database = tmp_path / "stock.db"
    _run(database, Path(__file__).resolve(), database)


def _negotiate(group, hub, owners, shop):
    tickets = [
        private_sum.Ticket(replace(group, buyers=(o.public_key,)), o, 29, now=NOW) for o in owners
    ]
    enrollments = [t.enrollment for t in tickets]
    counts = [
        t.contribute(enrollments, units, now=NOW)
        for t, units in zip(tickets, (24, 18, 30), strict=True)
    ]
    request = trade.request(group, hub, 29, enrollments, counts, now=NOW)
    assert request["payload"]["quantity"] == 72
    quote = _reserve(shop, {"request": request})["quote"]
    assert quote["payload"]["unit_minor"] == 27
    members, ballots = [], []
    for t, extra in zip(tickets, (0, 0, 31), strict=True):
        assert t.verify_total(counts, now=NOW) == 72
        need = market.need(
            t.round,
            t.owner,
            quantity=t.quantity,
            reference_unit_minor=30,
            max_unit_minor=28,
            now=NOW,
        )
        members.append((t, need, extra))
        choices = trade.choices(t, need, request, [quote], extra_pickup_minor=extra, now=NOW)
        assert tuple(c["fee_rule"] for c in choices) == private_sum.RULES
        if extra:
            # The six-unit shortfall would make this household lose 1p under the benchmark.
            assert {c["fee_rule"]: c["lowest_net_minor"] for c in choices} == {
                "benchmark": -1,
                "weighted": 5,
                "equal": 11,
            }
        votes = tuple(c["acceptable"] for c in choices)
        assert votes == (extra == 0, True, True)
        ballot = t.vote(message_id(quote), votes, now=NOW)
        assert set(ballot["payload"]) == {"context", "slots"}
        ballots.append(ballot)
    selected = [trade.select(t, request, [quote], ballots, now=NOW) for t in tickets]
    assert selected == ["weighted"] * 3
    return request, quote, selected[0], members


def _book(group, hub, shop, request, quote, rule, members):
    from humanai_coordination.oscar_store.models import GroupPickup

    commitments = [
        trade.commit(t, n, request, [quote], rule=rule, now=NOW) for t, n, _ in members
    ]
    evidence = []
    for (t, need, extra), fee in zip(members, (30, 24, 36), strict=True):
        proposal = trade.proposal(t, need, request, [quote], commitments, rule=rule, now=NOW)
        review = market.review(t.round, need, proposal)
        assert review["fee_rule"] == rule and review["pool"]["share_minor"] == fee
        decision = market.approve(
            t.round,
            t.owner,
            need,
            proposal,
            confirm=review["proposal_id"],
            extra_pickup_minor=extra,
            now=NOW,
        )
        evidence.append((proposal, decision))

    def finalize(approvals):
        return trade.finalize(
            group, hub, 29, request, [quote], commitments, approvals, rule=rule, now=NOW
        )

    approvals = [a for _, a in evidence]
    with pytest.raises(ValueError, match="Every invited household"):
        finalize(approvals[:-1])
    reservation = finalize(approvals)
    # Oscar independently checks unanimous consent even if the coordinator signs again.
    incomplete = deepcopy(reservation["payload"])
    incomplete["consent"]["approvals"].pop()
    forged = hub.sign("reservation", group.round_id, incomplete, shop.identity.public_key)
    action = dict(request=request, quote=quote, reservation=reservation)
    with pytest.raises(ValueError, match="every pinned household"):
        _reserve(shop, {**action, "reservation": forged})
    pending = GroupPickup.objects.get()
    assert pending.reservation is None and pending.receipt is None
    assert shop.report(now=NOW)["group_units"]["open"] == 72
    _stock(100, 0)
    receipt = _reserve(shop, action)["receipt"]
    _stock(100, 72)
    assert _reserve(shop, action, now=PICKUP) == {"receipt": receipt}
    _stock(100, 72)

    confirm = message_id(receipt)
    signed = shop.finish(confirm=confirm, collected=66, now=PICKUP)
    assert shop.finish(confirm=confirm, collected=66, now=PICKUP + 1) == signed
    assert _reserve(shop, action, now=PICKUP + 1) == {"receipt": receipt}
    _stock(34, 0)
    assert shop.report(now=PICKUP)["group_units"] == dict(
        open=0, held=0, collected=66, released=6
    )
    assert handoff.verify(shop.round, reservation, receipt, signed, now=PICKUP)["released"] == 6
    public = json.dumps(GroupPickup.objects.values().get())
    for (t, need, _), (proposal, approval) in zip(members, evidence, strict=True):
        assert message_id(need) not in public and proposal["signature"] not in public
        proof = trade.proof(t.round, t.owner, need, proposal, approval, reservation, receipt)
        summary = buyer.inspect_update(t.round, need, proof)
        assert summary["verified_approvals"] == 3
        assert summary["terms"]["fee_rule"] == rule
        assert summary["receipt_id"] == confirm
        if t.quantity == 30:
            _outcome(t.round, need, proof, signed)


def _outcome(role, need, proof, signed):
    # The last household received 24 of its 30 units and paid both fees.
    actual = facts(PICKUP, paid_minor=24 * 27, extra_minor=36 + 31, handoff=signed)
    report = outcomes.preview(role, need, proof, **actual)
    assert report["shortfall"] == 6 and report["handoff"]["collected"] == 66
    assert report["pool"]["share_minor"] == 36
    assert report["net_vs_reference_minor"] == 5
    if find_spec("aitwin") is not None:
        from aitwin.vault import Vault

        path = Path("owner.vault")
        with Vault.create(path, PASSWORD) as vault:
            saved, created = outcomes.save(
                vault, role, need, proof, confirm=report["preview_id"], **actual
            )
            assert created
        with Vault.open(path, PASSWORD) as vault:
            assert outcomes.read(vault.get(saved), now=actual["now"]) == report


def _exercise():
    from humanai_coordination.oscar_store.supplier import OscarSupplier

    hub, seller = Identity.generate(), Identity.generate()
    owners = [Identity.generate() for _ in range(3)]
    keys = tuple(o.public_key for o in owners)
    group = market.Round(
        "private-vote",
        POLICY.sku,
        POLICY.region,
        POLICY.currency,
        NOW + 300,
        hub.public_key,
        keys,
        (seller.public_key,),
        market.Pickup("market", PICKUP, PICKUP + 3600, 1),
        pool=market.CostPool(90, 6),
        approval_keys=keys,
    )
    shop = OscarSupplier(
        replace(group, buyers=(), pool=None), seller, replace(POLICY, tiers=((60, 27),)), 1
    )
    request, quote, rule, members = _negotiate(group, hub, owners, shop)
    _book(group, hub, shop, request, quote, rule, members)


if __name__ == "__main__":
    sys.path.insert(0, str(LAB.parent))
    import oscar_lab

    oscar_lab.create(Path(sys.argv[1]))
    _exercise()
