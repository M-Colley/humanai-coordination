"""Quote available supplier stock and reserve it once, even if a request is retried."""

import json
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from re import fullmatch

from . import consent, market
from .market import _MAX_UNIT_MINOR, _MAX_UNITS, _integer, _quote, _read, _shape, _sign
from .messages import _canonical, decode_message, message_id, verify_message

_TABLE = """
CREATE TABLE IF NOT EXISTS reservations (
    supplier TEXT NOT NULL, round_id TEXT NOT NULL, request_id TEXT NOT NULL,
    sku TEXT NOT NULL, region TEXT NOT NULL, currency TEXT NOT NULL,
    quantity INTEGER NOT NULL, receipt TEXT NOT NULL,
    PRIMARY KEY (supplier, round_id)
)
"""
_BOOKING_COLUMNS = "round_id, request_id, sku, region, currency, quantity, receipt"


@dataclass(frozen=True)
class _Booking:
    round_id: str
    request_id: str
    quote_id: str
    quantity: int
    unit_minor: int
    pickup: market.Pickup | None = None


class Unavailable(ValueError):
    """A valid request that the supplier cannot fulfill under its current policy."""


def _stock_bucket(supplier_id, scope):
    return supplier_id, scope.sku, scope.region, scope.currency


def _stock_used(db, bucket):
    rows = db.execute(
        f"SELECT {_BOOKING_COLUMNS} FROM reservations WHERE supplier=?", (bucket[0],)
    )
    return sum(_booking(bucket[0], row).quantity for row in rows if row[2:5] == bucket[1:])


def _has_table(db, name):
    table = db.execute("SELECT type FROM sqlite_master WHERE name=?", (name,)).fetchone()
    if table is not None and table != ("table",):
        raise ValueError(f"The supplier ledger has an invalid {name} table.")
    return table is not None


def _current_inquiry(db, supplier_id, round_):
    """Return the active signed request. File-only rounds may have no live inquiry."""
    if not _has_table(db, "inquiries"):
        return None
    row = db.execute(
        "SELECT inquiry, closed FROM inquiries WHERE supplier=? AND coordinator=? AND round_id=?",
        (supplier_id, round_.coordinator, round_.round_id),
    ).fetchone()
    if row is None:
        return None
    if row[1]:
        raise Unavailable("The coordinator closed this supplier inquiry.")
    current = decode_message(row[0])
    market._request(round_, current)
    return current


def _check_inquiry(db, supplier_id, round_, request):
    current = _current_inquiry(db, supplier_id, round_)
    if current is not None and message_id(current) != message_id(request):
        raise Unavailable("A newer group quantity superseded this request.")


def _round_booking(db, supplier_id, round_):
    if not _has_table(db, "reservations"):
        return None
    return db.execute(
        f"SELECT {_BOOKING_COLUMNS} FROM reservations WHERE supplier=? AND round_id=?",
        (supplier_id, round_.round_id),
    ).fetchone()


@contextmanager
def _read_inventory(path):
    """Read one consistent ledger snapshot without creating an empty ledger."""
    path = Path(path).absolute()
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        yield None
        return
    if not stat.S_ISREG(mode):
        raise ValueError("Choose a regular supplier ledger file.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)) as db, db:
        db.execute("BEGIN")
        yield db


def _booking(supplier_id, row):
    round_id, reservation_id, sku, region, currency, quantity, encoded = row
    receipt = verify_message(decode_message(encoded), expected_sender=supplier_id)
    if (
        receipt["kind"] != "receipt"
        or receipt["round_id"] != round_id
        or receipt["recipient"] in (None, supplier_id)
    ):
        raise ValueError("A stored receipt does not match its booking.")
    payload = receipt["payload"]
    optional = {"pickup", "roster_id"}.intersection(payload)
    _shape(
        payload,
        "reservation_id",
        "request_id",
        "quote_id",
        "sku",
        "region",
        "currency",
        "quantity",
        "unit_minor",
        "expires_at",
        *optional,
    )
    if "roster_id" in payload:
        market._key(payload["roster_id"])
    expected = reservation_id, sku, region, currency, quantity
    actual = tuple(
        payload[key] for key in ("reservation_id", "sku", "region", "currency", "quantity")
    )
    if actual != expected:
        raise ValueError("A stored receipt differs from its booking.")
    if any(
        not isinstance(payload[key], str) or fullmatch(r"[0-9a-f]{64}", payload[key]) is None
        for key in ("reservation_id", "request_id", "quote_id")
    ):
        raise ValueError("A stored receipt has an invalid message ID.")
    _integer(payload["quantity"], 2, _MAX_UNITS, "booked quantity")
    _integer(payload["expires_at"], 1, 2**53 - 1, "booked round deadline")
    _integer(payload["unit_minor"], 1, _MAX_UNIT_MINOR, "booked unit price")
    pickup = (
        market._signed_pickup(payload["pickup"], round_id, payload["expires_at"])
        if "pickup" in payload
        else None
    )
    return _Booking(
        round_id,
        payload["request_id"],
        payload["quote_id"],
        quantity,
        payload["unit_minor"],
        pickup,
    )


def _supply_bookings(supplier_id, supply, path, observed_rounds):
    """Read this stock bucket and detect other bookings for observed round IDs."""
    bookings, other_rounds = [], set()
    with _read_inventory(path) as db:
        if db is None or not _has_table(db, "reservations"):
            return bookings, other_rounds
        _, sku, region, currency = _stock_bucket(supplier_id, supply)
        rows = db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM reservations WHERE supplier=? ORDER BY round_id",
            (supplier_id,),
        )
        for row in rows:
            if row[2:5] == (sku, region, currency):
                bookings.append(_booking(supplier_id, row))
            elif row[0] in observed_rounds:
                other_rounds.add(_booking(supplier_id, row).round_id)
    return bookings, other_rounds


def quote(round_, supplier, request_message, supply, path, *, now=None):
    """Sign a quote only when this ledger shows enough unreserved supplier stock.

    A quote does not allocate inventory. reserve() checks the quantity again in
    a write transaction. An exact retry of an already booked quote is harmless.
    """
    try:
        offer = market.quote(round_, supplier, request_message, supply, now=now)
    except ValueError as exc:
        market._request(round_, request_message)
        if supplier.public_key not in round_.suppliers:
            raise
        raise Unavailable(str(exc)) from exc
    supplier_id = supplier.public_key
    with _read_inventory(path) as db:
        if db is not None:
            row = _round_booking(db, supplier_id, round_)
            if row is not None:
                booking = _booking(supplier_id, row)
                if booking.quote_id != message_id(offer):
                    raise Unavailable(
                        "This supplier has already booked a different quote in this round."
                    )
                return offer
            _check_inquiry(db, supplier_id, round_, request_message)
            if _has_table(db, "reservations") and (
                _stock_used(db, _stock_bucket(supplier_id, round_)) + offer["payload"]["quantity"]
                > supply.stock
            ):
                raise Unavailable("The supplier lacks unreserved inventory for the entire group.")
    return offer


def _validated_reservation(round_, supplier, request_message, quote_message, reservation):
    supplier_id = supplier.public_key
    if supplier_id not in round_.suppliers or quote_message.get("sender") != supplier_id:
        raise ValueError("Use the supplier identity that signed this quote.")
    terms = _quote(round_, request_message, quote_message)
    claims = consent.checked_claims(round_, reservation)
    if reservation["recipient"] != supplier_id:
        raise ValueError("The reservation names a different supplier.")
    _shape(claims, *terms, "quote_id")
    # Python treats True as equal to a one-penny price. Compare the signed JSON types.
    if _canonical(claims) != _canonical({**terms, "quote_id": message_id(quote_message)}):
        raise ValueError("The reservation request changes the signed supplier terms.")
    return claims


def reserve(
    round_, supplier, request_message, quote_message, reservation, supply, path, *, now=None
):
    """Check an authorized aggregate request and publish one durable reservation receipt."""
    supplier_id = supplier.public_key
    claims = _validated_reservation(round_, supplier, request_message, quote_message, reservation)
    request_id = message_id(reservation)
    stock_bucket = _stock_bucket(supplier_id, round_)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(_TABLE)
        already = _round_booking(db, supplier_id, round_)
        if already is not None:
            _booking(supplier_id, already)
            if already[1] != request_id:
                raise Unavailable(
                    "This supplier has already reserved stock for a different request in this round."
                )
            receipt = decode_message(already[-1])
            verify_receipt(round_, reservation, receipt)
            return receipt
        _check_inquiry(db, supplier_id, round_, request_message)
        try:
            round_.require_open(now)
            price = supply.price(round_, claims["quantity"])
        except ValueError as exc:
            raise Unavailable(str(exc)) from exc
        if price != claims["unit_minor"]:
            raise Unavailable("The quote differs from this supplier's current volume policy.")
        used = _stock_used(db, stock_bucket)
        if used + claims["quantity"] > supply.stock:
            raise Unavailable("The supplier lacks unreserved inventory for the entire group.")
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
    claims = consent.checked_claims(round_, reservation)
    supplier = reservation["recipient"]
    if supplier not in round_.suppliers:
        raise ValueError("The reservation names an unknown supplier.")
    _shape(claims, *round_.terms, "quantity", "unit_minor", "request_id", "quote_id")
    if any(claims[k] != v for k, v in round_.terms.items()):
        raise ValueError("Receipt terms differ from the agreed round.")
    _integer(claims["quantity"], 2, _MAX_UNITS, "group quantity")
    _integer(claims["unit_minor"], 1, _MAX_UNIT_MINOR, "price")
    market._key(claims["request_id"])
    market._key(claims["quote_id"])
    result = _read(round_, receipt, "receipt", (supplier,), round_.coordinator)
    if _canonical(result) != _canonical({"reservation_id": message_id(reservation), **claims}):
        raise ValueError("The receipt differs from the reservation request.")
    return result


def recover_receipt(round_, supplier_id, reservation, path):
    """Read the original receipt for this exact authorized booking, even after expiry."""
    order = verify_message(
        reservation,
        expected_sender=round_.coordinator,
        expected_recipient=market._key(supplier_id),
    )
    consent.checked_claims(round_, order)
    with _read_inventory(path) as db:
        row = _round_booking(db, supplier_id, round_) if db is not None else None
        if row is None:
            raise Unavailable("No reservation is recorded for this supplier and round.")
        _booking(supplier_id, row)
        if row[1] != message_id(order):
            raise ValueError("The supplier booked a different reservation in this round.")
        receipt = decode_message(row[-1])
    verify_receipt(round_, order, receipt)
    return receipt
