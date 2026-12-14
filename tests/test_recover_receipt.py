"""A supplier can recover a committed receipt after an interrupted exchange."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from humanai_coordination import ledger, market
from humanai_coordination.messages import Identity, message_id


@pytest.fixture
def booking(tmp_path):
    hub, shop, other, *owners = [Identity.generate() for _ in range(6)]
    keys = tuple(owner.public_key for owner in owners)
    role = market.Round(
        "test",
        "diapers",
        "north",
        "GBP",
        200,
        hub.public_key,
        keys,
        (shop.public_key, other.public_key),
        market.Pickup("store", 300, 400, 1),
        market.CostPool(12, 0),
        approval_keys=keys,
    )
    store = replace(role, buyers=(), pool=None)
    needs = [
        market.need(role, owner, quantity=10, reference_unit_minor=50, max_unit_minor=40, now=100)
        for owner in owners
    ]
    inquiry = market.request(role, hub, needs, now=100)
    supply = market.Supply("diapers", "north", "GBP", 30, 19, 4, ((1, 27),))
    quote = market.quote(store, shop, inquiry, supply, now=100)

    def authorize():
        offers = market.propose(role, hub, needs, inquiry, [quote], now=100)
        approvals = [
            market.approve(role, owner, need, offer, confirm=message_id(offer), now=100)
            for owner, need, offer in zip(owners, needs, offers, strict=True)
        ]
        return market.finalize(role, hub, needs, offers, approvals, now=100)

    order = authorize()
    path = tmp_path / "supplier.db"
    receipt = ledger.reserve(store, shop, inquiry, quote, order, supply, path, now=100)
    return SimpleNamespace(
        store=store,
        hub=hub,
        shop=shop,
        other=other,
        order=order,
        receipt=receipt,
        path=path,
        authorize=authorize,
    )


def test_recovery_reads_exact_signed_receipt_after_expiry(booking):
    b = booking
    before = b.path.read_bytes()
    with pytest.raises(ValueError, match="expired"):
        b.store.require_open()
    result = ledger.recover_receipt(b.store, b.shop.public_key, b.order, b.path)
    assert result == b.receipt
    result["payload"].clear()
    assert ledger.recover_receipt(b.store, b.shop.public_key, b.order, b.path) == b.receipt
    assert b.path.read_bytes() == before


def test_missing_ledger_or_table_is_never_created(booking, tmp_path):
    b = booking
    path = tmp_path / "missing.db"
    with pytest.raises(ledger.Unavailable):
        ledger.recover_receipt(b.store, b.shop.public_key, b.order, path)
    assert not path.exists()
    path.touch()
    with pytest.raises(ledger.Unavailable):
        ledger.recover_receipt(b.store, b.shop.public_key, b.order, path)
    assert path.read_bytes() == b""
    with closing(sqlite3.connect(path)) as db:
        db.execute(ledger._TABLE)
    before = path.read_bytes()
    with pytest.raises(ledger.Unavailable):
        ledger.recover_receipt(b.store, b.shop.public_key, b.order, path)
    assert path.read_bytes() == before


def test_another_fully_authorized_plan_for_the_same_quote_is_rejected(booking):
    b = booking
    alternative = b.authorize()
    assert alternative["payload"]["quote_id"] == b.order["payload"]["quote_id"]
    assert message_id(alternative) != message_id(b.order)
    with pytest.raises(ValueError, match="different reservation"):
        ledger.recover_receipt(b.store, b.shop.public_key, alternative, b.path)


def test_valid_supplier_signature_does_not_replace_the_approved_terms(booking):
    b = booking
    changed = b.shop.sign(
        "receipt",
        b.store.round_id,
        {
            **b.receipt["payload"],
            "unit_minor": 28,
        },
        b.hub.public_key,
    )
    with closing(sqlite3.connect(b.path)) as db, db:
        db.execute("UPDATE reservations SET receipt=?", (json.dumps(changed),))
    with pytest.raises(ValueError, match="receipt differs"):
        ledger.recover_receipt(b.store, b.shop.public_key, b.order, b.path)


def test_recovery_requires_pinned_supplier_and_approval_roster(booking):
    b = booking
    with pytest.raises(ValueError, match="recipient"):
        ledger.recover_receipt(b.store, b.other.public_key, b.order, b.path)
    with pytest.raises(ValueError, match="original pinned"):
        ledger.recover_receipt(
            replace(b.store, approval_keys=()), b.shop.public_key, b.order, b.path
        )
    payload = deepcopy(b.order["payload"])
    payload["consent"]["approvals"][0][1] = "00" * 64
    changed = b.hub.sign("reservation", b.store.round_id, payload, b.shop.public_key)
    with pytest.raises(ValueError, match="signature"):
        ledger.recover_receipt(b.store, b.shop.public_key, changed, b.path)


@pytest.mark.parametrize("field", ["request_id", "quantity", "receipt"])
def test_recovery_checks_ledger_and_signed_evidence(booking, field):
    b = booking
    receipt = deepcopy(b.receipt)
    receipt["signature"] = "00" * 64
    value = {"request_id": "00" * 32, "quantity": 31, "receipt": json.dumps(receipt)}[field]
    with closing(sqlite3.connect(b.path)) as db, db:
        db.execute(f"UPDATE reservations SET {field}=?", (value,))
    with pytest.raises(ValueError):
        ledger.recover_receipt(b.store, b.shop.public_key, b.order, b.path)
