"""Reserve supplier inventory once, even if a request is retried."""

import json
import sqlite3
from contextlib import closing

from .market import _quote, _read, _shape, _sign
from .messages import message_id

_TABLE = """
CREATE TABLE IF NOT EXISTS reservations (
    supplier TEXT NOT NULL, round_id TEXT NOT NULL, request_id TEXT NOT NULL,
    sku TEXT NOT NULL, region TEXT NOT NULL, currency TEXT NOT NULL,
    quantity INTEGER NOT NULL, receipt TEXT NOT NULL,
    PRIMARY KEY (supplier, round_id)
)
"""


def reserve(
    round_, supplier, request_message, quote_message, reservation, supply, path, *, now=None
):
    """Check an authorized aggregate request and publish one durable reservation receipt."""
    supplier_id = supplier.public_key
    if supplier_id not in round_.suppliers or quote_message.get("sender") != supplier_id:
        raise ValueError("Use the supplier identity that signed this quote.")
    terms = _quote(round_, request_message, quote_message)
    claims = _read(round_, reservation, "reservation", (round_.coordinator,), supplier_id)
    _shape(claims, *terms, "quote_id")
    if claims != {**terms, "quote_id": message_id(quote_message)}:
        raise ValueError("The reservation request changes the signed supplier terms.")
    request_id = message_id(reservation)
    stock_bucket = (supplier_id, round_.sku, round_.region, round_.currency)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(_TABLE)
        already = db.execute(
            "SELECT request_id, receipt FROM reservations WHERE supplier=? AND round_id=?",
            (supplier_id, round_.round_id),
        ).fetchone()
        if already is not None:
            if already[0] != request_id:
                raise ValueError(
                    "This supplier has already reserved stock for a different request in this round."
                )
            receipt = json.loads(already[1])
            verify_receipt(round_, reservation, receipt)
            return receipt
        round_.require_open(now)
        if supply.price(round_, claims["quantity"]) != claims["unit_minor"]:
            raise ValueError("The quote differs from this supplier's current volume policy.")
        used = db.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM reservations "
            "WHERE supplier=? AND sku=? AND region=? AND currency=?",
            stock_bucket,
        ).fetchone()[0]
        if used + claims["quantity"] > supply.stock:
            raise ValueError("The supplier lacks unreserved inventory for the entire group.")
        receipt = _sign(
            round_,
            supplier,
            round_.suppliers,
            "receipt",
            {"reservation_id": request_id, **claims},
            round_.coordinator,
        )
        db.execute(
            "INSERT INTO reservations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                supplier_id,
                round_.round_id,
                request_id,
                *stock_bucket[1:],
                claims["quantity"],
                json.dumps(receipt),
            ),
        )
        return receipt


def verify_receipt(round_, reservation, receipt):
    """Return authenticated reservation terms from the selected supplier's receipt."""
    supplier = reservation.get("recipient")
    claims = _read(round_, reservation, "reservation", (round_.coordinator,), supplier)
    if supplier not in round_.suppliers:
        raise ValueError("The reservation names an unknown supplier.")
    result = _read(round_, receipt, "receipt", (supplier,), round_.coordinator)
    if result != {"reservation_id": message_id(reservation), **claims}:
        raise ValueError("The receipt differs from the reservation request.")
    return result
