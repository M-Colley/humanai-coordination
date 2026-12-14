"""Follow one signed reservation through a private, owner-reported stock count."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from humanai_coordination import buyer, ledger, market, outcomes, twin
from humanai_coordination.messages import Identity, message_id

START = 1_740_000_000
PASSWORD = "disposable household observations"


def _stamp(time):
    return datetime.fromtimestamp(time, UTC).isoformat()


def facts(starts_at=START, **overrides):
    return {
        "observed_at": _stamp(starts_at + 3600),
        "now": starts_at + 7200,
        "received": 24,
        "paid_minor": 624,
        "extra_minor": 30,
        "on_hand": 28,
        "other_restocked": 0,
        **overrides,
    }


def _update(coordinator, local, result, delivery="a" * 64):
    return coordinator.sign(
        "update", local.round_id, {"delivery": delivery, "result": result}, local.buyers[0]
    )


def booking(
    tmp_path,
    *,
    owner=None,
    supplier=None,
    coordinator=None,
    site="market",
    sku="diapers-size-4",
    region="north",
    currency="GBP",
    starts_at=START,
    round_id="diapers-01",
    handoffs=1,
    all_owners=False,
):
    """Produce the signed buyer evidence for 24 units in a 72-unit group reservation."""
    owner = owner or Identity.generate()
    supplier = supplier or Identity.generate()
    coordinator = coordinator or Identity.generate()
    buyers = (owner, Identity.generate(), Identity.generate())
    group = market.Round(
        round_id,
        sku,
        region,
        currency,
        starts_at - 60,
        coordinator.public_key,
        tuple(agent.public_key for agent in buyers),
        (supplier.public_key,),
        market.Pickup(site, starts_at, starts_at + 3600, handoffs)
        if handoffs is not None
        else None,
    )
    now = starts_at - 600
    needs = [
        market.need(group, agent, quantity=n, reference_unit_minor=29, max_unit_minor=28, now=now)
        for agent, n in zip(buyers, (24, 18, 30), strict=True)
    ]
    path = tmp_path / "supplier.db"
    supply = market.Supply(sku, region, currency, 10_000, 19, 4, ((12, 26),))
    seller = replace(group, buyers=())
    request = market.request(group, coordinator, needs, now=now)
    quote = ledger.quote(seller, supplier, request, supply, path, now=now)
    proposals = market.propose(group, coordinator, needs, request, [quote], now=now)
    approvals = [
        market.approve(group, agent, need, proposal, confirm=message_id(proposal), now=now)
        for agent, need, proposal in zip(buyers, needs, proposals, strict=True)
    ]
    reservation = market.finalize(group, coordinator, needs, proposals, approvals, now=now)
    receipt = ledger.reserve(seller, supplier, request, quote, reservation, supply, path, now=now)

    def evidence(index):
        local = replace(group, buyers=(buyers[index].public_key,))
        proof = _update(
            coordinator,
            local,
            {
                "phase": "reserved",
                "proposal": proposals[index],
                "approval": approvals[index],
                "reservation": reservation,
                "receipt": receipt,
            },
        )
        return local, needs[index], proof

    return [evidence(i) for i in range(len(buyers))] if all_owners else evidence(0)


@pytest.fixture
def booked(tmp_path):
    return booking(tmp_path)


@pytest.fixture
def vault(tmp_path):
    Vault = pytest.importorskip("aitwin.vault").Vault
    with Vault.create(tmp_path / "owner.vault", PASSWORD) as opened:
        yield opened


@pytest.mark.parametrize(
    ("received", "paid", "extra", "net"), [(24, 624, 30, 42), (18, 500, 30, -8), (0, 0, 30, -30)]
)
def test_report_uses_actual_household_quantity_and_costs(booked, received, paid, extra, net):
    assert buyer.inspect_update(*booked)["group_quantity"] == 72
    fields = facts(received=received, paid_minor=paid, extra_minor=extra, other_restocked=2)
    report = outcomes.preview(*booked, **fields)
    assert report["preview_id"]
    assert report["reserved"] == 24
    assert report["received"] == received
    assert report["shortfall"] == 24 - received
    assert report["paid_minor"] == paid and report["extra_minor"] == extra
    assert report["net_vs_reference_minor"] == net
    assert report["on_hand"] == 28 and report["restocked"] == received + 2
    assert report["currency"] == "GBP" and report["site"] == "market"
    assert report["sku"] == booked[0].sku
    assert report["observed_at"] == fields["observed_at"]


@pytest.mark.parametrize(
    "change",
    [
        {"received": 25},
        {"received": -1},
        {"received": True},
        {"paid_minor": -1},
        {"paid_minor": 624.0},
        {"extra_minor": -1},
        {"extra_minor": False},
        {"on_hand": -1},
        {"on_hand": 1_000_001},
        {"other_restocked": -1},
        {"other_restocked": 1_000_000},
        {"observed_at": _stamp(START - 1)},
        {"observed_at": _stamp(START + 7201)},
        {"observed_at": "2025-02-20T12:00:00"},
        {"observed_at": "tomorrow"},
    ],
)
def test_refuses_invalid_cost_quantity_or_time(booked, change):
    with pytest.raises(ValueError):
        outcomes.preview(*booked, **facts(**change))


def test_uses_the_instant_of_count_including_late_delivery(booked):
    for instant in (START, START + 7200):
        shifted = datetime.fromtimestamp(instant, UTC).replace(tzinfo=None) + timedelta(hours=1)
        report = outcomes.preview(*booked, **facts(observed_at=shifted.isoformat() + "+01:00"))
        assert datetime.fromisoformat(report["observed_at"]).timestamp() == instant


def test_refuses_other_owners_group_roster_missing_pickup_and_changed_terms(booked, tmp_path):
    local, need, proof = booked
    other = Identity.generate().public_key
    for wrong in (
        replace(local, buyers=(other,)),
        replace(local, buyers=(*local.buyers, other)),
        replace(local, pickup=replace(local.pickup, site="elsewhere")),
    ):
        with pytest.raises(ValueError):
            outcomes.preview(wrong, need, proof, **facts())
    with pytest.raises(ValueError):
        outcomes.preview(*booking(tmp_path, handoffs=None), **facts())


def test_refuses_pending_approval_and_mismatched_nested_evidence(tmp_path):
    hub = Identity.generate()
    local, need, proof = booking(tmp_path, coordinator=hub)
    result = proof["payload"]["result"]
    pending = dict(phase="reserving", approval=result["approval"], proposal=result["proposal"])
    assert buyer.inspect_update(local, need, _update(hub, local, pending))["approved"]
    invalid_receipt = deepcopy(result)
    invalid_receipt["receipt"]["payload"]["unit_minor"] += 1
    for invalid in (pending, invalid_receipt, {**result, "approval": None}):
        with pytest.raises(ValueError):
            outcomes.preview(local, need, _update(hub, local, invalid), **facts())


def test_save_rechecks_the_reviewed_facts_and_the_proof(booked, vault):
    revision = vault.revision()
    confirm = outcomes.preview(*booked, **facts())["preview_id"]
    for change in (
        {"received": 23},
        {"paid_minor": 625},
        {"extra_minor": 29},
        {"on_hand": 27},
        {"other_restocked": 1},
        {"observed_at": _stamp(START + 3601)},
    ):
        with pytest.raises(ValueError):
            outcomes.save(vault, *booked, confirm=confirm, **facts(**change))
    local, need, proof = booked
    invalid = deepcopy(proof)
    invalid["payload"]["delivery"] = "c" * 64
    with pytest.raises(ValueError):
        outcomes.save(vault, local, need, invalid, confirm=confirm, **facts())
    assert vault.revision() == revision
    assert vault.records() == []


def test_one_count_survives_reopening_and_fresh_signed_status(tmp_path):
    Vault = pytest.importorskip("aitwin.vault").Vault
    hub = Identity.generate()
    local, need, first = booking(tmp_path, coordinator=hub)
    fresh = _update(hub, local, first["payload"]["result"], delivery="b" * 64)
    assert message_id(fresh) != message_id(first)
    confirm = outcomes.preview(local, need, first, **facts())["preview_id"]
    path = tmp_path / "counts.vault"
    with Vault.create(path, PASSWORD) as opened:
        note_id, inserted = outcomes.save(opened, local, need, first, confirm=confirm, **facts())
        assert inserted is True
        revision = opened.revision()
    assert b"On hand 28 restocked 24" not in path.read_bytes()
    with Vault.open(path, PASSWORD) as reopened:
        later = facts(now=START + 86400)
        assert outcomes.preview(local, need, fresh, **later)["preview_id"] == confirm
        assert outcomes.save(reopened, local, need, fresh, confirm=confirm, **later) == (
            note_id,
            False,
        )
        assert reopened.revision() == revision
        assert len(reopened.records()) == 1
        note = reopened.get(note_id)
        assert note["modality"] == "note" and note["encoder"] == "owner"
        assert note["description"] == "On hand 28 restocked 24"
        assert note["occurred_at"] == facts()["observed_at"]
        assert note["uses"] == ["recall"]
        assert set(note["tags"]) == {"stock-count", local.sku}


def test_new_confirmation_cannot_overwrite_or_restore_a_prior_count(booked, vault):
    confirm = outcomes.preview(*booked, **facts())["preview_id"]
    note_id, _ = outcomes.save(vault, *booked, confirm=confirm, **facts())
    revision = vault.revision()
    revised = facts(extra_minor=60)
    changed = outcomes.preview(*booked, **revised)["preview_id"]
    with pytest.raises(ValueError):
        outcomes.save(vault, *booked, confirm=changed, **revised)
    assert vault.revision() == revision
    vault.withdraw([note_id], revision=revision, use="recall")
    revoked = vault.revision()
    with pytest.raises(ValueError):
        outcomes.save(vault, *booked, confirm=confirm, **facts())
    assert vault.revision() == revoked
    assert "recall" not in vault.get(note_id)["uses"]
    withdrawal = vault.withdraw([note_id], revision=revoked, block_replay=True)
    assert withdrawal["blocked_replay_ids"] == [note_id]
    with pytest.raises(ValueError):
        outcomes.save(vault, *booked, confirm=confirm, **facts())
    assert vault.records() == []


def test_partial_pickup_updates_the_next_forecast_and_respects_withdrawal(booked, vault):
    from aitwin.capture import observation

    local, need, _ = booked
    count_time = datetime.fromisoformat(facts()["observed_at"])
    ids = vault.add_many(
        observation(
            f"On hand {8 + 4 * days} restocked 0",
            occurred_at=(count_time - timedelta(days=days)).isoformat(),
            uses=["recall"],
            tags=["stock-count", local.sku],
        )
        for days in (10, 7, 4, 1)
    )
    fields = facts(received=18, paid_minor=468, other_restocked=2)
    confirm = outcomes.preview(*booked, **fields)["preview_id"]
    note_id, _ = outcomes.save(vault, *booked, confirm=confirm, **fields)
    assert vault.get(note_id)["description"] == "On hand 28 restocked 20"
    future = replace(
        local,
        round_id="next",
        expires_at=START + 8200,
        pickup=market.Pickup("market", START + 9000, START + 10000, 1),
    )
    options = dict(
        target_days=9,
        pack_size=6,
        reference_unit_minor=29,
        max_unit_minor=28,
        extra_pickup_minor=0,
        now=fields["now"],
    )
    selected = [*ids, note_id]
    result = twin.preview(vault, future, need["sender"], selected, **options)
    assert result["daily_usage"] == 4 and result["quantity"] == 12
    vault.withdraw([note_id], revision=vault.revision(), use="recall")
    with pytest.raises(ValueError):
        twin.preview(vault, future, need["sender"], selected, **options)


def test_shared_receipt_preserves_independent_owner_counts(tmp_path, vault):
    first, second, _ = booking(tmp_path, all_owners=True)
    inputs = ((first, facts()), (second, facts(received=18, paid_minor=468)))
    reports = []
    for evidence, fields in inputs:
        confirm = outcomes.preview(*evidence, **fields)["preview_id"]
        note_id, inserted = outcomes.save(vault, *evidence, confirm=confirm, **fields)
        assert inserted is True
        reports.append(outcomes.read(vault.get(note_id), now=fields["now"]))
    assert reports[0]["receipt_id"] == reports[1]["receipt_id"]
    assert reports[0]["buyer"] != reports[1]["buyer"]
    assert [report["reserved"] for report in reports] == [24, 18]


def test_edited_stock_note_requires_review_before_reuse(booked, vault):
    confirm = outcomes.preview(*booked, **facts())["preview_id"]
    note_id, _ = outcomes.save(vault, *booked, confirm=confirm, **facts())
    note = vault.get(note_id)
    note.pop("id")
    vault.replace(note_id, {**note, "description": "On hand 27 restocked 24"})
    revision = vault.revision()
    with pytest.raises(ValueError):
        outcomes.read(vault.get(note_id), now=facts()["now"])
    with pytest.raises(ValueError):
        outcomes.save(vault, *booked, confirm=confirm, **facts())
    assert vault.revision() == revision
    assert vault.get(note_id)["description"] == "On hand 27 restocked 24"
