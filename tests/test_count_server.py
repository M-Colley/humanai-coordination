"""Check household contributions against a signed pickup after a withdrawal."""

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace

import pytest

from humanai_coordination import count_mask, count_server, handoff, ledger, market
from humanai_coordination.agents import Coordinator
from humanai_coordination.count_server import respond
from humanai_coordination.messages import Identity, message_id


@pytest.fixture
def pickup(tmp_path):
    hub, seller = Identity.generate(), Identity.generate()
    owners = [Identity.generate() for _ in range(4)]
    group = market.Round(
        "pickup",
        "diapers",
        "north",
        "GBP",
        200,
        hub.public_key,
        tuple(owner.public_key for owner in owners),
        (seller.public_key,),
        market.Pickup("community-centre", 300, 600, 1),
    )
    agent = Coordinator(group, hub, {seller.public_key: None}, tmp_path / "journal")
    needs = [
        market.need(group, owner, quantity=n, reference_unit_minor=29, max_unit_minor=28, now=100)
        for owner, n in zip(owners, (24, 18, 30, 12), strict=True)
    ]
    withdrawn = market.withdraw(group, owners[-1], needs[-1], now=101)
    request = market.request(group, hub, needs[:-1], now=102)
    supply = market.Supply(group.sku, group.region, group.currency, 100, 19, 4, ((12, 27),))
    quote = market.quote(group, seller, request, supply, now=103)
    offers = market.propose(group, hub, needs[:-1], request, [quote], now=104)
    approvals = [
        market.approve(group, owner, need, offer, confirm=message_id(offer), now=105)
        for owner, need, offer in zip(owners[:-1], needs[:-1], offers, strict=True)
    ]
    reservation = market.finalize(group, hub, needs[:-1], offers, approvals, now=106)
    receipt = ledger.reserve(
        group, seller, request, quote, reservation, supply, tmp_path / "store", now=107
    )
    signed = handoff.issue(group, seller, reservation, receipt, collected=66, now=301)
    version, state = agent._journal.load()
    state.update(
        phase="reserved",
        needs={need["sender"]: need for need in needs},
        withdrawals={withdrawn["sender"]: withdrawn},
        offers={offer["recipient"]: offer for offer in offers},
        approvals={approval["sender"]: approval for approval in approvals},
        reservation=dict(request=request, quote=quote, reservation=reservation),
        receipt=receipt,
        handoff=signed,
    )
    agent._journal.save(version, state)
    secrets = [count_mask.generate() for _ in owners]
    keys = [count_mask.public(secret) for secret in secrets]
    handoff_id = message_id(signed)
    joins = []
    for owner, need, key in zip(owners, needs, keys, strict=True):
        payload = {
            "need_id": message_id(need),
            "receipt_id": message_id(receipt),
            "handoff_id": handoff_id,
            "mask_key": key,
        }
        joins.append(owner.sign("count-key", group.round_id, payload, hub.public_key))
    counts = []
    for i, received in enumerate((24, 12, 30)):
        payload = {
            **joins[i]["payload"],
            "roster_id": count_mask.roster_id(handoff_id, keys[:-1]),
            "value": count_mask.masked(secrets[i], handoff_id, keys[:-1], received),
        }
        counts.append(owners[i].sign("masked-count", group.round_id, payload, hub.public_key))
    return agent, owners, joins, counts


def _send(agent, message):
    return respond(agent, message["sender"], {"count_check": message})


def _change(owner, message, **changes):
    return owner.sign(
        message["kind"],
        message["round_id"],
        {**message["payload"], **changes},
        message["recipient"],
    )


@pytest.mark.parametrize("discrepancy", [False, True])
def test_full_roster_required_and_only_own_evidence_returned(pickup, discrepancy):
    agent, owners, joins, counts = pickup
    expected = {
        "handoff_id": joins[0]["payload"]["handoff_id"],
        "mask_key": joins[0]["payload"]["mask_key"],
        "members": 3,
        "enrolled": 1,
        "submitted": 0,
        "keys": [],
        "submission_id": None,
        "status": "waiting_keys",
    }
    assert _send(agent, joins[0]) == expected
    before = agent._journal.load()
    assert _send(agent, joins[0]) == expected
    assert agent._journal.load() == before
    assert _send(agent, joins[1])["keys"] == []
    with pytest.raises(ValueError):
        _send(agent, counts[0])
    assert _send(agent, joins[2])["status"] == "ready"
    expected.update(
        enrolled=3, keys=sorted(j["payload"]["mask_key"] for j in joins[:3]), status="ready"
    )
    assert _send(agent, joins[0]) == expected
    expected.update(submitted=1, submission_id=message_id(counts[0]), status="waiting_counts")
    assert _send(agent, counts[0]) == expected
    assert _send(agent, joins[2])["status"] == "ready"
    restarted = Coordinator(agent.round, agent.identity, agent.routes, agent._journal.path)
    assert _send(restarted, counts[0]) == expected
    assert _send(restarted, counts[1])["status"] == "waiting_counts"
    if discrepancy:
        counts[2] = _change(owners[2], counts[2], value=counts[2]["payload"]["value"] ^ 1)
    expected.update(submitted=3, status="discrepancy" if discrepancy else "matched")
    assert _send(restarted, counts[2])["status"] == expected["status"]
    final = restarted._journal.load()
    assert _send(restarted, joins[0]) == _send(restarted, counts[0]) == expected
    assert restarted._journal.load() == final


def test_enrollment_binds_owner_booking_and_unique_key(pickup):
    agent, owners, joins, _ = pickup
    _send(agent, joins[0])
    before = agent._journal.load()
    # Include a valid X25519 encoding among the role keys.
    agent.round = replace(
        agent.round, buyers=(*agent.round.buyers, joins[3]["payload"]["mask_key"])
    )
    for message in (
        joins[3],
        {**joins[1], "signature": "0" * 128},
        _change(owners[0], joins[0], mask_key=joins[1]["payload"]["mask_key"]),
        _change(owners[1], joins[1], mask_key=joins[0]["payload"]["mask_key"]),
        _change(owners[1], joins[1], mask_key=joins[3]["payload"]["mask_key"]),
        _change(owners[1], joins[1], mask_key="0" * 64),
        _change(owners[1], joins[1], mask_key="AA" * 32),
        _change(owners[1], joins[1], need_id=joins[0]["payload"]["need_id"]),
        _change(owners[1], joins[1], receipt_id="a" * 64),
        _change(owners[1], joins[1], handoff_id="a" * 64),
        _change(owners[1], joins[1], value=1),
        owners[1].sign("count-key", agent.round.round_id, joins[1]["payload"]),
    ):
        with pytest.raises(ValueError):
            _send(agent, message)
    with pytest.raises(ValueError):
        respond(agent, owners[1].public_key, {"count_check": joins[0]})
    with pytest.raises(ValueError):
        respond(agent, owners[1].public_key, {"count_check": joins[1], "extra": None})
    assert agent._journal.load() == before


def test_rejects_unbound_or_revised_contributions(pickup):
    agent, owners, joins, counts = pickup
    for join in joins[:-1]:
        _send(agent, join)
    before = agent._journal.load()
    for changes in (
        {"value": True},
        {"value": -1},
        {"value": 2**48},
        {"mask_key": joins[1]["payload"]["mask_key"]},
        {"roster_id": "a" * 64},
        {"handoff_id": "a" * 64},
        {"receipt_id": "a" * 64},
        {"received": 24},
    ):
        with pytest.raises(ValueError):
            _send(agent, _change(owners[0], counts[0], **changes))
    assert agent._journal.load() == before
    _send(agent, _change(owners[0], counts[0], value=0))
    with pytest.raises(ValueError):
        _send(agent, _change(owners[0], counts[0], value=1))
    assert _send(agent, _change(owners[1], counts[1], value=2**48 - 1))["submitted"] == 2


def test_concurrent_enrollment_preserves_other_households_key(pickup, monkeypatch):
    agent, _, joins, _ = pickup
    second = Coordinator(agent.round, agent.identity, agent.routes, agent._journal.path)
    save = agent._journal.save

    def overlapping_save(version, state):
        _send(second, joins[1])
        return save(version, state)

    monkeypatch.setattr(agent._journal, "save", overlapping_save)
    with pytest.raises(ValueError, match="Concurrent update"):
        _send(agent, joins[0])
    assert _send(second, joins[1])["enrolled"] == 1
    assert _send(second, joins[0])["enrolled"] == 2


@pytest.mark.parametrize(
    "corruption",
    [
        "missing",
        "handoff",
        "receipt",
        "needs",
        "offers",
        "approvals",
        "request",
        "quote",
        "another_offer",
        "withdrawals",
        "subset",
        "keys",
        "submissions",
    ],
)
def test_poll_rechecks_saved_evidence_including_other_households(pickup, corruption):
    agent, owners, joins, counts = pickup
    for join in joins[:3]:
        _send(agent, join)
    _send(agent, counts[1])
    version, state = agent._journal.load()
    other = owners[1].public_key
    if corruption == "missing":
        del state["handoff"]
    elif corruption == "withdrawals":
        state["withdrawals"][owners[-1].public_key]["signature"] = "0" * 128
    elif corruption == "another_offer":
        state["approvals"][other] = _change(
            owners[1],
            state["approvals"][other],
            proposal_id=message_id(state["offers"][owners[0].public_key]),
        )
    elif corruption == "subset":
        for name in ("needs", "offers", "approvals"):
            del state[name][other]
        for records in state["count_check"].values():
            del records[other]
    elif corruption in ("request", "quote"):
        state["reservation"][corruption]["signature"] = "0" * 128
    elif corruption in ("handoff", "receipt"):
        state[corruption]["signature"] = "0" * 128
    else:
        source = state["count_check"] if corruption in ("keys", "submissions") else state
        source[corruption][other]["signature"] = "0" * 128
    agent._journal.save(version, state)
    with pytest.raises(ValueError):
        _send(agent, joins[0])


def test_concurrent_contributions_and_personalized_polls(pickup, monkeypatch):
    agent, _, joins, counts = pickup
    reviews, tallies = [], []
    booking, tally = count_server._booking, count_server._tally

    def review(*args):
        reviews.append(threading.get_ident())
        return booking(*args)

    def compare(*args):
        tallies.append(threading.get_ident())
        return tally(*args)

    monkeypatch.setattr(count_server, "_booking", review)
    monkeypatch.setattr(count_server, "_tally", compare)

    async def send(messages):
        return await asyncio.gather(
            *(agent.handle(m["sender"], {"count_check": m}) for m in messages)
        )

    async def run():
        enrolled = await send(joins[:3])
        assert sum(r["status"] == "ready" for r in enrolled) == 1
        submitted = await send(counts)
        assert sum(r["status"] == "matched" for r in submitted) == 1
        submitted[-1]["keys"].clear()
        polls = await send(joins[:3])
        for response, count in zip(polls, counts, strict=True):
            assert response["status"] == "matched"
            assert response["submission_id"] == message_id(count)
            assert response["mask_key"] == count["payload"]["mask_key"]
            assert len(response["keys"]) == 3

    asyncio.run(run())
    assert len(reviews) == 1
    assert len(tallies) == 6
    assert threading.get_ident() not in reviews + tallies


@pytest.mark.parametrize("section", ["approvals", "submissions"])
def test_cached_poll_checks_clock_and_evidence_even_without_version_change(
    pickup, monkeypatch, section
):
    agent, owners, joins, counts = pickup
    for message in joins[:3] + counts:
        _send(agent, message)
    with monkeypatch.context() as clock:
        clock.setattr(handoff, "time", lambda: 300)
        with pytest.raises(ValueError, match="handoff timestamp"):
            _send(agent, joins[0])
    assert _send(agent, joins[0])["status"] == "matched"
    version, state = agent._journal.load()
    source = state if section == "approvals" else state["count_check"]
    source[section][owners[1].public_key]["signature"] = "0" * 128
    with closing(sqlite3.connect(agent._journal.path)) as db, db:
        db.execute("UPDATE coordination SET state=? WHERE id=1", (json.dumps(state),))
    assert agent._journal.load()[0] == version
    with pytest.raises(ValueError):
        _send(agent, joins[0])
