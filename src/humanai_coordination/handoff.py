"""Authenticate the supplier's final aggregate pickup counts against a group receipt."""

from math import isfinite
from time import time

from . import ledger, market
from .messages import message_id


def _clock(now):
    stamp = time() if now is None else now
    if (
        type(stamp) not in (int, float)
        or not 1 <= stamp < market._MAX_PICKUP_TIME + 1
        or not isfinite(stamp)
    ):
        raise ValueError("Use a valid pickup time in Unix seconds.")
    return int(stamp)


def _quantity(round_, reservation, receipt):
    if round_.pickup is None or not isinstance(reservation, dict):
        raise ValueError("Choose a pickup reservation and its supplier receipt.")
    return ledger.verify_receipt(round_, reservation, receipt)["quantity"]


def _check_collection(round_, quantity, collected, recorded_at):
    market._integer(collected, 0, quantity, "number of units collected by the group")
    if collected and recorded_at < round_.pickup.starts_at:
        raise ValueError("Collection starts at the agreed pickup time.")


def issue(round_, supplier_identity, reservation, receipt, *, collected, now=None):
    """Sign the final group count. A zero count releases the entire reservation."""
    quantity = _quantity(round_, reservation, receipt)
    if supplier_identity.public_key != receipt["sender"]:
        raise ValueError("Only the reserving supplier can confirm a pickup.")
    recorded_at = _clock(now)
    _check_collection(round_, quantity, collected, recorded_at)
    payload = {
        "receipt_id": message_id(receipt),
        "collected": collected,
        "released": quantity - collected,
        "recorded_at": recorded_at,
    }
    return supplier_identity.sign("handoff", round_.round_id, payload, round_.coordinator)


def verify(round_, reservation, receipt, handoff, *, now=None):
    """Return the signed group totals. Individual distribution remains owner-reported."""
    quantity = _quantity(round_, reservation, receipt)
    payload = market._read(round_, handoff, "handoff", (receipt["sender"],), round_.coordinator)
    market._shape(payload, "receipt_id", "collected", "released", "recorded_at")
    if payload["receipt_id"] != message_id(receipt):
        raise ValueError("The handoff covers a different supplier receipt.")
    market._integer(payload["recorded_at"], 1, _clock(now), "handoff timestamp")
    _check_collection(round_, quantity, payload["collected"], payload["recorded_at"])
    released = market._integer(payload["released"], 0, quantity, "number of units released")
    if payload["collected"] + released != quantity:
        raise ValueError("Collected and released units must add up to the reservation.")
    return payload
