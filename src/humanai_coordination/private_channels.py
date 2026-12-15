"""The public fields that can leave a household or supplier for the relay.

Call after verifying the envelope, round, role and recipient. Peers check the
links between messages against their own records before taking an action.
"""

import re

from . import consent, count_mask, handoff, market, private_sum
from .messages import _canonical

COLLECTION = {"collection-key", "collection-count"}
HOUSEHOLD = {
    *COLLECTION,
    "demand-enrollment",
    "masked-demand",
    "masked-vote",
    "demand-commitment",
    "approval",
}
SHOP = {"quote", "receipt", "handoff"}
LATE_PUBLICATIONS = {"receipt", "handoff", *COLLECTION}
BATCH = 16


def household_fields(row):
    """Restrict the board to the public fields of each household step."""
    kind, data = row["kind"], row["payload"]
    if kind in COLLECTION:
        extra = ("roster_id", "value") if kind == "collection-count" else ()
        market._shape(data, "handoff_id", "mask_key", *extra)
        market._key(data["handoff_id"])
        count_mask.validate_public(data["mask_key"])
        if kind == "collection-count":
            market._key(data["roster_id"])
            market._integer(data["value"], 0, count_mask._MODULUS - 1, "masked count")
    elif kind == "demand-enrollment":
        market._shape(data, "public_key", "context")
        market._key(data["context"])
        count_mask.validate_public(data["public_key"])
    elif kind == "masked-demand":
        market._shape(data, "transcript", "masked")
        market._key(data["transcript"])
        market._integer(data["masked"], 0, count_mask._MODULUS - 1, "masked quantity")
    elif kind == "masked-vote":
        market._shape(data, "context", "slots")
        market._key(data["context"])
        slots = data["slots"]
        if (
            not isinstance(slots, list)
            or len(slots) != len(private_sum.RULES)
            or not all(isinstance(x, str) and re.fullmatch("[0-9a-f]{32}", x) for x in slots)
        ):
            raise ValueError("Expected one masked vote per fee rule.")
    elif kind == "demand-commitment":
        market._shape(data, "commitment", "quote_id", "comparison_minor", "fee_rule")
        market._key(data["quote_id"])
        consent._point(data["commitment"])
        market._integer(data["comparison_minor"], 2, market._MAX_UNIT_MINOR, "comparison price")
        if data["fee_rule"] not in private_sum.RULES:
            raise ValueError("Unknown fee rule.")
    elif kind == "approval":
        market._shape(data, "plan_id", "proposal_id", "offer_id")
        for value in data.values():
            market._key(value)
    else:
        raise ValueError("That message must stay private.")


def shop_fields(row, role):
    """Check the signed public terms without requiring the earlier order."""
    if row["kind"] not in SHOP:
        raise ValueError("Only a supplier quote, receipt or handoff can be published.")
    data = row["payload"]
    if row["kind"] == "handoff":
        market._shape(data, "receipt_id", "collected", "released", "recorded_at")
        market._key(data["receipt_id"])
        if role.pickup is None:
            raise ValueError("A handoff requires a pickup.")
        stamp = market._integer(data["recorded_at"], 1, handoff._clock(None), "handoff timestamp")
        count = market._integer(data["collected"], 0, market._MAX_UNITS, "collected units")
        released = market._integer(data["released"], 0, market._MAX_UNITS, "released units")
        total = market._integer(count + released, 2, market._MAX_UNITS, "group quantity")
        handoff._check_collection(role.pickup, total, count, stamp)
        return
    terms = role.terms
    ids = (
        ("request_id", "quote_id", "reservation_id")
        if row["kind"] == "receipt"
        else ("request_id",)
    )
    market._shape(data, *terms, "quantity", "unit_minor", *ids)
    if _canonical({k: data[k] for k in terms}) != _canonical(terms):
        raise ValueError("The supplier message differs from the invitation.")
    market._integer(data["quantity"], 2, market._MAX_UNITS, "group quantity")
    market._integer(data["unit_minor"], 1, market._MAX_UNIT_MINOR, "quoted unit price")
    for name in ids:
        market._key(data[name])
