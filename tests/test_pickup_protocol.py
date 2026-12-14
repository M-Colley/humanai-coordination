import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from humanai_coordination import ledger, market, planning
from humanai_coordination.agents import Supplier, _Journal
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import certificate, exchange, listen

NOW = 2_000_000_000


@pytest.fixture
def agreement():
    coordinator = Identity.generate()
    buyers = tuple(Identity.generate() for _ in range(2))
    supplier = Identity.generate()
    round_ = market.Round(
        "pickup-round",
        "diapers",
        "north",
        "GBP",
        NOW + 60,
        coordinator.public_key,
        tuple(buyer.public_key for buyer in buyers),
        (supplier.public_key,),
        pickup=market.Pickup("community-centre", NOW + 60, NOW + 3600, 1, "older-round"),
    )
    return round_, coordinator, buyers, supplier


def needs_for(round_, buyers):
    return [
        market.need(
            round_, buyer, quantity=12, reference_unit_minor=29, max_unit_minor=28, now=NOW
        )
        for buyer in buyers
    ]


def supply_for(round_):
    return market.Supply(round_.sku, round_.region, round_.currency, 100, 19, 4, ((12, 25),))


def test_round_configuration_and_legacy_agreement_remain_compatible(agreement, tmp_path):
    round_, coordinator, buyers, supplier = agreement
    assert market.Round.from_dict(round_.to_dict()) == round_
    assert round_.terms["pickup"] == asdict(round_.pickup)
    legacy = replace(round_, pickup=None)
    old_config = asdict(legacy)
    del old_config["pickup"]
    del old_config["pool"]
    del old_config["approval_keys"]
    old_json = json.dumps(old_config, sort_keys=True)
    assert market.Round.from_dict(json.loads(old_json)) == legacy
    assert market.Round.from_dict({**legacy.to_dict(), "pickup": None}) == legacy
    assert "pickup" not in legacy.to_dict()
    old_handshake = json.dumps(
        {
            **legacy.terms,
            "coordinator": coordinator.public_key,
            "suppliers": [supplier.public_key],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    assert market._agreement(legacy) == sha256(old_handshake).hexdigest()
    assert market._agreement(legacy) != market._agreement(round_)
    assert "agreement" not in needs_for(legacy, buyers)[0]["payload"]

    path = tmp_path / "legacy-journal.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE coordination (id INTEGER PRIMARY KEY, agreement TEXT, version INTEGER, state TEXT)"
        )
        db.execute(
            "INSERT INTO coordination VALUES (1, ?, 3, ?)", (old_json, '{"phase":"collecting"}')
        )
    assert _Journal(path, legacy).load() == (3, {"phase": "collecting"})
    with pytest.raises(ValueError, match="separate coordinator journal"):
        _Journal(path, round_)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("site", "two words"),
        ("starts_at", True),
        ("starts_at", 0),
        ("ends_at", NOW + 60),
        ("ends_at", 32_535_216_000),
        ("handoffs", True),
        ("handoffs", 0),
        ("handoffs", 101),
        ("previous_round_id", "?"),
    ],
)
def test_pickup_fields_have_strict_validated_types_and_ranges(agreement, field, value):
    round_, *_ = agreement
    config = round_.to_dict()
    config["pickup"][field] = value
    with pytest.raises(ValueError):
        market.Round.from_dict(config)


def test_pickup_window_and_previous_round_are_checked_against_agreement(agreement):
    round_, *_ = agreement
    with pytest.raises(ValueError, match="at or after"):
        replace(round_, expires_at=round_.pickup.starts_at + 1)
    with pytest.raises(ValueError, match="different ID"):
        replace(round_, pickup=replace(round_.pickup, previous_round_id=round_.round_id))
    config = round_.to_dict()
    del config["pickup"]["previous_round_id"]
    assert market.Round.from_dict(config).pickup.previous_round_id is None


def test_signed_need_binds_pickup_terms_and_suppliers_without_mutating_the_envelope(agreement):
    round_, coordinator, buyers, _ = agreement
    needs = needs_for(round_, buyers)
    before = message_id(needs[0])
    buyer_view = replace(round_, buyers=(buyers[0].public_key,))
    assert needs_for(buyer_view, buyers[:1])[0] == needs[0]
    request = market.request(round_, coordinator, needs, now=NOW)
    assert request["payload"] == {**round_.terms, "quantity": 24}
    assert message_id(needs[0]) == before and "agreement" in needs[0]["payload"]

    for mismatched in (
        replace(round_, pickup=replace(round_.pickup, site="other")),
        replace(round_, pickup=replace(round_.pickup, handoffs=2)),
        replace(round_, pickup=replace(round_.pickup, ends_at=NOW + 90)),
        replace(round_, pickup=replace(round_.pickup, previous_round_id=None)),
        replace(round_, suppliers=(Identity.generate().public_key,)),
        replace(round_, region="elsewhere"),
        replace(round_, pickup=None),
    ):
        with pytest.raises(ValueError, match="pickup"):
            market.request(mismatched, coordinator, needs, now=NOW)
    old_needs = needs_for(replace(round_, pickup=None), buyers)
    with pytest.raises(ValueError, match="pickup"):
        market.request(round_, coordinator, old_needs, now=NOW)


def test_pickup_terms_follow_the_signed_chain_and_validate_stored_receipts(agreement, tmp_path):
    round_, coordinator, buyers, supplier = agreement
    supply = supply_for(round_)
    seller_round = replace(round_, buyers=())
    path = tmp_path / "inventory.db"
    needs = needs_for(round_, buyers)
    request = market.request(round_, coordinator, needs, now=NOW)
    quote = ledger.quote(seller_round, supplier, request, supply, path, now=NOW)
    proposals = market.propose(round_, coordinator, needs, request, [quote], now=NOW)
    approvals = []
    for owner, need, proposal in zip(buyers, needs, proposals, strict=True):
        buyer_round = replace(round_, buyers=(owner.public_key,))
        reviewed = market.review(buyer_round, need, proposal)
        assert reviewed["pickup"] == round_.terms["pickup"]
        approvals.append(
            market.approve(
                buyer_round,
                owner,
                need,
                proposal,
                confirm=reviewed["proposal_id"],
                now=NOW,
            )
        )
    reservation = market.finalize(round_, coordinator, needs, proposals, approvals, now=NOW)
    receipt = ledger.reserve(
        seller_round, supplier, request, quote, reservation, supply, path, now=NOW
    )
    for envelope in (request, quote, reservation, receipt):
        assert envelope["payload"]["pickup"] == round_.terms["pickup"]
    assert ledger.verify_receipt(round_, reservation, receipt)["pickup"] == round_.terms["pickup"]
    assert (
        ledger.reserve(
            seller_round,
            supplier,
            request,
            quote,
            reservation,
            supply,
            path,
            now=round_.expires_at,
        )
        == receipt
    )
    assert (
        planning.plan(supplier.public_key, supply, path, [(seller_round, request)], now=NOW)[
            "inventory"
        ]["booked_units"]
        == 24
    )

    for envelope, signer, reader in (
        (request, coordinator, lambda message: market._request(round_, message)),
        (quote, supplier, lambda message: market._quote(round_, request, message)),
        (
            reservation,
            coordinator,
            lambda message: ledger.verify_receipt(round_, message, receipt),
        ),
        (receipt, supplier, lambda message: ledger.verify_receipt(round_, reservation, message)),
    ):
        pickup = {**envelope["payload"]["pickup"], "handoffs": True}
        malformed = signer.sign(
            envelope["kind"],
            round_.round_id,
            {**envelope["payload"], "pickup": pickup},
            envelope["recipient"],
        )
        with pytest.raises(ValueError, match="handoffs"):
            reader(malformed)

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE reservations SET receipt=?", (json.dumps(malformed),))
    with pytest.raises(ValueError, match="handoffs"):
        planning.plan(supplier.public_key, supply, path, [], now=NOW)


def test_tls_rejects_a_different_pickup_agreement_before_the_supplier_records_it(
    agreement, tmp_path
):
    round_, coordinator, buyers, identity = agreement
    supplier_round = replace(round_, buyers=())
    seller = Supplier(supplier_round, identity, supply_for(round_), tmp_path / "inventory.db")
    needs = needs_for(round_, buyers)
    request = market.request(round_, coordinator, needs, now=NOW)
    certificates = tmp_path / "supplier-tls"
    certificate(certificates, "127.0.0.1")

    async def scenario():
        async with listen(
            supplier_round, identity, (coordinator.public_key,), seller.handle, certificates
        ) as endpoint:
            mismatch = replace(round_, pickup=replace(round_.pickup, site="other"))
            with pytest.raises(ValueError, match="different round terms"):
                await exchange(
                    mismatch, coordinator, identity.public_key, endpoint, {"request": request}
                )
            assert seller.report()["demand"]["open_unbooked_units"] == 0
            reply = await exchange(
                round_, coordinator, identity.public_key, endpoint, {"request": request}
            )
            offered = reply["payload"]["result"]["quote"]
            assert offered["payload"]["pickup"] == round_.terms["pickup"]
            assert seller.report()["demand"]["open_unbooked_units"] == 24

    asyncio.run(scenario())
