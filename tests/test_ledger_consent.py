"""Check the supplier's approval evidence before stock changes and on later reads."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from humanai_coordination import ledger, market
from humanai_coordination.messages import Identity, message_id

NOW = 100
POLICY = market.Supply("diapers", "north", "GBP", 100, 0, 1, ((2, 1),))


def _order(*, certified=False):
    coordinator, seller, first, second = (Identity.generate() for _ in range(4))
    households = first, second
    group = market.Round(
        "signed-order",
        POLICY.sku,
        POLICY.region,
        POLICY.currency,
        NOW + 300,
        coordinator.public_key,
        tuple(owner.public_key for owner in households),
        (seller.public_key, Identity.generate().public_key),
        market.Pickup("shop", NOW + 600, NOW + 3600, 1),
    )
    if certified:
        group = replace(group, approval_keys=tuple(sorted(group.buyers)))
    supplier = replace(group, buyers=())
    needs = [
        market.need(group, owner, quantity=5, reference_unit_minor=3, max_unit_minor=2, now=NOW)
        for owner in households
    ]
    request = market.request(group, coordinator, needs, now=NOW)
    quote = market.quote(supplier, seller, request, POLICY, now=NOW)
    offers = market.propose(group, coordinator, needs, request, [quote], now=NOW)
    approvals = [
        market.approve(group, owner, need, offer, confirm=message_id(offer), now=NOW)
        for owner, need, offer in zip(households, needs, offers, strict=True)
    ]
    order = market.finalize(group, coordinator, needs, offers, approvals, now=NOW)
    return supplier, seller, coordinator, request, quote, order


def test_boolean_price_cannot_consume_stock_or_verify_as_one_penny(tmp_path):
    role, seller, coordinator, request, quote, order = _order()
    path = tmp_path / "stock.db"
    invalid = coordinator.sign(
        "reservation", role.round_id, {**order["payload"], "unit_minor": True}, seller.public_key
    )
    with pytest.raises(ValueError):
        ledger.reserve(role, seller, request, quote, invalid, POLICY, path, now=NOW)
    assert not path.exists()
    receipt = ledger.reserve(role, seller, request, quote, order, POLICY, path, now=NOW)
    assert ledger.verify_receipt(role, order, receipt)["unit_minor"] == 1
    altered = seller.sign(
        "receipt", role.round_id, {**receipt["payload"], "unit_minor": True}, role.coordinator
    )
    with pytest.raises(ValueError):
        ledger.verify_receipt(role, order, altered)


def test_booking_must_address_the_supplier_that_issued_the_quote(tmp_path):
    role, seller, coordinator, request, quote, order = _order()
    redirected = coordinator.sign(
        "reservation", role.round_id, order["payload"], role.suppliers[1]
    )
    path = tmp_path / "stock.db"
    with pytest.raises(ValueError, match="different supplier"):
        ledger.reserve(role, seller, request, quote, redirected, POLICY, path, now=NOW)
    assert not path.exists()


@pytest.mark.parametrize("tamper", ["missing", "duplicated"])
def test_invalid_household_approvals_stop_booking_and_receipt_verification(tmp_path, tamper):
    role, seller, coordinator, request, quote, order = _order(certified=True)
    path = tmp_path / "stock.db"
    stripped = dict(order["payload"])
    proof = stripped.pop("consent")
    payload = dict(stripped)
    if tamper == "duplicated":
        # Keep the right number of signatures, using the first owner's twice.
        payload["consent"] = {**proof, "approvals": proof["approvals"][:1] * 2}
    incomplete = coordinator.sign("reservation", role.round_id, payload, seller.public_key)
    with pytest.raises(ValueError):
        ledger.reserve(role, seller, request, quote, incomplete, POLICY, path, now=NOW)
    assert not path.exists()
    # A matching pair of coordinator and supplier signatures cannot replace the owners.
    reissued = seller.sign(
        "receipt",
        role.round_id,
        {**stripped, "reservation_id": message_id(incomplete)},
        role.coordinator,
    )
    with pytest.raises(ValueError):
        ledger.verify_receipt(role, incomplete, reissued)


def test_signed_roster_receipt_is_reusable_and_excludes_private_evidence(tmp_path):
    role, seller, _, request, quote, order = _order(certified=True)
    path = tmp_path / "stock.db"
    stripped = dict(order["payload"])
    proof = stripped.pop("consent")
    receipt = ledger.reserve(role, seller, request, quote, order, POLICY, path, now=NOW)
    assert ledger.verify_receipt(role, order, receipt) == {
        **stripped,
        "reservation_id": message_id(order),
    }
    assert "consent" not in receipt["payload"]
    assert receipt["payload"]["roster_id"] == role.terms["roster_id"]
    again = ledger.reserve(role, seller, request, quote, order, POLICY, path, now=NOW + 400)
    assert again == receipt
    leaked = seller.sign(
        "receipt", role.round_id, {**receipt["payload"], "consent": proof}, role.coordinator
    )
    with pytest.raises(ValueError):
        ledger.verify_receipt(role, order, leaked)
    # A stock read also validates the format of the roster ID in a stored receipt.
    assert ledger.quote(role, seller, request, POLICY, path, now=NOW) == quote
    altered = seller.sign(
        "receipt", role.round_id, {**receipt["payload"], "roster_id": "bad"}, role.coordinator
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE reservations SET receipt=?", (json.dumps(altered),))
    with pytest.raises(ValueError):
        ledger.quote(role, seller, request, POLICY, path, now=NOW)
