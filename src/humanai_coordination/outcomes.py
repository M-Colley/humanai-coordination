"""Pair a signed group reservation with one household's private account of collection."""

import hashlib
from datetime import UTC, datetime
from time import time

from . import buyer, household, market
from .handoff import verify as verify_handoff
from .messages import _canonical, message_id

_FEATURE = "pickup_outcome_v1"
_FIELDS = ("observed_at", "received", "paid_minor", "extra_minor", "on_hand", "other_restocked")
_MAX_PAYMENT = market._MAX_UNITS * market._MAX_UNIT_MINOR


def _digest(domain, value):
    return hashlib.sha256(domain + b"\0" + _canonical(value)).hexdigest()


def preview(
    round_,
    need,
    proof,
    *,
    observed_at,
    received,
    paid_minor,
    extra_minor,
    on_hand,
    other_restocked=0,
    handoff=None,
    now=None,
):
    """Verify the reservation and calculate a private comparison for units actually received."""
    if round_.pickup is None or len(round_.buyers) != 1:
        raise ValueError("Choose your own single-buyer pickup round.")
    if not isinstance(need, dict) or need.get("sender") != round_.buyers[0]:
        raise ValueError("Use the signed need from this buyer.")
    try:
        summary = buyer.inspect_update(round_, need, proof)
    except (KeyError, TypeError) as exc:
        raise ValueError("Choose a complete signed update.") from exc
    if summary["phase"] != "reserved":
        raise ValueError("Only a signed stock reservation can support an outcome.")
    terms = summary["terms"]
    reserved = terms["quantity"]
    market._integer(received, 0, reserved, "number of received units")
    market._integer(paid_minor, 0, _MAX_PAYMENT, "amount paid for items")
    market._integer(extra_minor, 0, _MAX_PAYMENT, "additional expense")
    market._integer(other_restocked, 0, household._MAX_STOCK, "other restocking quantity")
    try:
        stamp = datetime.fromisoformat(observed_at)
        if stamp.utcoffset() is None:
            raise ValueError
        stamp = stamp.astimezone(UTC)
        cutoff = datetime.fromtimestamp(time() if now is None else now, UTC)
    except (OverflowError, OSError, TypeError, ValueError) as exc:
        raise ValueError("Enter an observed time with a UTC offset.") from exc
    if not datetime.fromtimestamp(round_.pickup.starts_at, UTC) <= stamp <= cutoff:
        raise ValueError("Record the count at or after the pickup start and no later than now.")
    count = household.StockCount(stamp.date(), on_hand, received + other_restocked)
    reference = need["payload"]["reference_unit_minor"]
    report = {
        "sku": round_.sku,
        "region": round_.region,
        "site": round_.pickup.site,
        "handoffs": round_.pickup.handoffs,
        "currency": round_.currency,
        "round_id": round_.round_id,
        "buyer": need["sender"],
        "supplier": terms["supplier"],
        "need_id": message_id(need),
        "proposal_id": terms["proposal_id"],
        "receipt_id": summary["receipt_id"],
        "reserved": reserved,
        "quoted_unit_minor": terms["unit_minor"],
        "reference_unit_minor": reference,
        "observed_at": stamp.isoformat(),
        "received": received,
        "shortfall": reserved - received,
        "paid_minor": paid_minor,
        "extra_minor": extra_minor,
        "net_vs_reference_minor": reference * received - paid_minor - extra_minor,
        "on_hand": count.on_hand,
        "other_restocked": other_restocked,
        "restocked": count.restocked,
    }
    if round_.pool:
        report["pool"] = terms["pool"]
    if handoff is not None:
        result = proof["payload"]["result"]
        group = verify_handoff(
            round_, result["reservation"], result["receipt"], handoff, now=cutoff.timestamp()
        )
        if stamp < datetime.fromtimestamp(group["recorded_at"], UTC):
            raise ValueError("The household count precedes the supplier's handoff.")
        if received > group["collected"]:
            raise ValueError(
                "The household received more than the supplier recorded for the group."
            )
        report["handoff"] = group
    report["preview_id"] = _digest(b"humanai-pickup-review-v1", report)
    return report


def _description(report):
    return f"On hand {report['on_hand']} restocked {report['restocked']}"


def _receipt_key(report):
    # One group receipt serves multiple households. A status retry signs a new update.
    return _digest(b"humanai-pickup-outcome-v1", [report["buyer"], report["receipt_id"]])


def _verified(record, *, now=None):
    """Recheck consent, the signed reservation and any signed local review."""
    from . import collection_review

    if (
        record.get("modality") != "note"
        or record.get("encoder") != "owner"
        or not isinstance(record.get("uses"), list)
        or "recall" not in record["uses"]
    ):
        raise ValueError("Select an owner outcome note with recall permission.")
    try:
        data = record["features"][_FEATURE]
        optional = ("handoff",) if "handoff" in data else ()
        # Earlier readers reject unexpected fields in this envelope. Requiring
        # the signed review ID also prevents those readers using a held note.
        if "review_id" in data:
            optional += ("review_id",)
        market._shape(data, "round", "need", "proof", "actual", "preview_id", *optional)
        if "handoff" in data and data["handoff"] is None:
            raise ValueError("The stored supplier handoff is missing.")
        market._shape(data["actual"], *_FIELDS)
        round_ = market.Round.from_dict(data["round"])
        report = preview(
            round_,
            data["need"],
            data["proof"],
            handoff=data.get("handoff"),
            now=now,
            **data["actual"],
        )
    except (KeyError, TypeError) as exc:
        raise ValueError("Choose an intact pickup outcome.") from exc
    if (
        report["preview_id"] != data["preview_id"]
        or record.get("occurred_at") != report["observed_at"]
        or record.get("description") != _description(report)
        or record.get("tags") != list(dict.fromkeys(("stock-count", report["sku"])))
    ):
        raise ValueError("The selected tally no longer matches its pickup outcome.")
    return report, collection_review.status(record, report)


def read(record, *, now=None):
    """Inspect a verified pickup locally, including a record held for review."""
    return _verified(record, now=now)[0]


def for_forecast(record, *, now=None):
    """Check both the original evidence and any local decision about its reliability."""
    report, review = _verified(record, now=now)
    if review and review["decision"] == "held":
        raise ValueError(
            "This pickup outcome is held for review. Check the delivery, then use "
            "humanai-private review or omit this note from both counts and cost history."
        )
    return report


def save(vault, round_, need, proof, *, confirm, handoff=None, **fields):
    """Append the reviewed outcome once, retaining the evidence inside the encrypted note."""
    from aitwin.capture import observation

    report = preview(round_, need, proof, handoff=handoff, **fields)
    if confirm != report["preview_id"]:
        raise ValueError("Confirm the exact outcome preview before saving.")
    note = observation(
        _description(report),
        occurred_at=report["observed_at"],
        tags=["stock-count", round_.sku],
        uses=["recall"],
        features={
            _FEATURE: {
                "round": round_.to_dict(),
                "need": need,
                "proof": proof,
                **({"handoff": handoff} if handoff is not None else {}),
                "actual": {key: report[key] for key in _FIELDS},
                "preview_id": confirm,
            }
        },
    )
    # A household receipt is one immutable source. This lets Twin honor a
    # withdrawal that explicitly blocks future imports of the same receipt.
    key = _receipt_key(report)
    identifier, inserted = vault.add_once(note, ingest_key=key, source_span=(key, 0, 0))
    if not inserted:
        try:
            previous = read(vault.get(identifier), now=fields.get("now"))
        except KeyError as exc:
            raise ValueError("The previous outcome is unavailable. Review the vault.") from exc
        if previous["preview_id"] != confirm:
            raise ValueError("A different outcome already exists for this buyer and receipt.")
    return identifier, inserted
