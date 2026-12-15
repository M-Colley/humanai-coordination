# SPDX-License-Identifier: MIT
"""Bind an optional group check and the owner's later decision to one local receipt.

The owner attests to the result observed on their device. This is separate
from the supplier's signature on the group pickup. No masking secret,
household roster or message transcript is needed to read the decision.
"""

from . import market, outcomes
from .messages import message_id

_FEATURE = "collection_review_v1"
_KIND = "local-collection-review"
CORRECTED = "A corrected outcome cannot be shared again. Keep the original signed submission."
_IDS = ("roster_id", "submission_id", "original_preview_id", "current_preview_id", "handoff_id")


def _source(record, report):
    data = record["features"][outcomes._FEATURE]
    role = market.Round.from_dict(data["round"])
    if (
        "handoff" not in data
        or "handoff" not in report
        or role.buyers != (report["buyer"],)
        or role.round_id != report["round_id"]
        or data["preview_id"] != report["preview_id"]
    ):
        raise ValueError("Choose your verified pickup with a signed supplier count.")
    return role, data


def _check_result(state, data, report):
    quantity = data["proof"]["payload"]["result"]["receipt"]["payload"]["quantity"]
    collected = report["handoff"]["collected"]
    reserved = report["reserved"]
    original = market._integer(
        state["original_received"], 0, min(reserved, collected), "original household count"
    )
    if state["status"] == "pending":
        if state["reported_total"] is not None or state["transcript_id"] is not None:
            raise ValueError("A pending check cannot contain a final count.")
    else:
        market._key(state["transcript_id"])
        total = state["reported_total"]
        # Direct coordinator replies can attest a discrepancy without disclosing
        # the sum. The private board lets each household recompute it.
        if total is not None or data["proof"]["kind"] != "update":
            market._integer(total, 0, quantity, "reported group total")
        matched = total == collected
        if state["status"] != ("matched" if matched else "discrepancy"):
            raise ValueError("The signed result disagrees with the supplier comparison.")
        if matched and collected - original > quantity - reserved:
            raise ValueError("A match is incompatible with the original household count.")
    decision = state["decision"]
    automatic = "matched" if state["status"] == "matched" else "held"
    if decision not in (automatic, "confirmed", "corrected"):
        raise ValueError("Invalid local pickup decision.")
    if decision != "corrected" and (
        state["current_preview_id"] != state["original_preview_id"]
        or original != report["received"]
    ):
        raise ValueError("The count changed without an owner correction.")


def status(record, report):
    """Read a signed review alongside the verified report from outcomes.read(record)."""
    if _FEATURE not in record["features"]:
        if "review_id" in record["features"][outcomes._FEATURE]:
            raise ValueError("The signed pickup review is missing.")
        return None
    role, data = _source(record, report)
    owner = report["buyer"]
    signed = record["features"][_FEATURE]
    state = market._read(role, signed, _KIND, (owner,), owner)
    if data.get("review_id") != message_id(signed):
        raise ValueError("The pickup outcome and signed review do not match.")
    market._shape(
        state, *_IDS, "status", "decision", "original_received", "reported_total", "transcript_id"
    )
    for field in _IDS:
        market._key(state[field])
    if (
        state["handoff_id"] != message_id(data["handoff"])
        or state["current_preview_id"] != report["preview_id"]
    ):
        raise ValueError("The signed review belongs to a different pickup or observation.")
    _check_result(state, data, report)
    return state


def _load(vault, uid, owner, revision):
    if vault.revision() != revision:
        raise ValueError("The vault changed. Review the pickup again.")
    try:
        record = vault.get(uid)
    except KeyError:
        raise ValueError("The selected pickup outcome is unavailable.") from None
    report, state = outcomes._verified(record)
    if owner.public_key != report["buyer"]:
        raise ValueError("Use the key of the household that recorded this pickup.")
    _source(record, report)
    return record, report, state


def _store(vault, uid, owner, revision, record, report, state):
    """Replace the source in place. Twin also invalidates dependent comparisons."""
    key = owner.public_key
    signed = owner.sign(_KIND, report["round_id"], state, key)
    features = dict(record["features"])
    features[_FEATURE] = signed
    features[outcomes._FEATURE] = {
        **features[outcomes._FEATURE],
        "actual": {k: report[k] for k in outcomes._FIELDS},
        "preview_id": report["preview_id"],
        # Older clients reject the unfamiliar field instead of bypassing a hold.
        "review_id": message_id(signed),
    }
    updated = dict(
        record,
        features=features,
        occurred_at=report["observed_at"],
        description=outcomes._description(report),
    )
    status(updated, report)
    del updated["id"]
    vault.replace(uid, updated, expected=record, expected_revision=revision)
    # replace returns no revision. Ensure we still hold the very same source
    # before the caller uses the new revision to authorize a publication.
    current = vault.revision()
    try:
        stored = vault.get(uid)
    except KeyError:
        raise ValueError("The pickup was withdrawn during review.") from None
    if stored != {**updated, "id": record["id"]}:
        raise ValueError("The pickup changed during review.")
    return current


def _same_submission(state, roster_id, submission_id):
    if state["roster_id"] != roster_id or state["submission_id"] != submission_id:
        raise ValueError("Retry the original roster and signed count for this pickup.")


def begin(vault, uid, owner, revision, *, roster_id, submission_id):
    """Hold the note before publishing a masked count, including on interrupted sends."""
    record, report, state = _load(vault, uid, owner, revision)
    if state is not None:
        if state["decision"] == "corrected":
            raise ValueError(CORRECTED)
        _same_submission(state, roster_id, submission_id)
        with vault.guard_revision(revision):
            return revision
    state = dict(
        status="pending",
        decision="held",
        reported_total=None,
        transcript_id=None,
        original_received=report["received"],
        original_preview_id=report["preview_id"],
        current_preview_id=report["preview_id"],
        roster_id=roster_id,
        submission_id=submission_id,
        handoff_id=message_id(record["features"][outcomes._FEATURE]["handoff"]),
    )
    return _store(vault, uid, owner, revision, record, report, state)


def finish(
    vault, uid, owner, revision, *, roster_id, submission_id, transcript_id, reported_total=None
):
    """Attest to the verified board result once, retaining any later owner decision."""
    record, report, state = _load(vault, uid, owner, revision)
    if state is None:
        raise ValueError("Begin the local count check before recording its result.")
    _same_submission(state, roster_id, submission_id)
    if state["status"] != "pending":
        if (
            (reported_total is not None and type(reported_total) is not int)
            or state["reported_total"] != reported_total
            or state["transcript_id"] != transcript_id
        ):
            raise ValueError("A different result is already recorded for this pickup.")
        with vault.guard_revision(revision):
            return revision
    if state["decision"] == "corrected":
        raise ValueError(CORRECTED)
    matched = reported_total == report["handoff"]["collected"]
    state.update(
        status="matched" if matched else "discrepancy",
        reported_total=reported_total,
        transcript_id=transcript_id,
    )
    if matched and state["decision"] == "held":
        state["decision"] = "matched"
    return _store(vault, uid, owner, revision, record, report, state)


def preview(record, fields):
    """Preview all six replacement observations using the original evidence."""
    report, state = outcomes._verified(record)
    role, data = _source(record, report)
    if state is None:
        raise ValueError("Select a pickup with an existing group check.")
    market._shape(fields, *outcomes._FIELDS)
    return outcomes.preview(role, data["need"], data["proof"], handoff=data["handoff"], **fields)


def resolve(vault, uid, owner, revision, *, confirm, fields=None):
    """Keep or correct an observation locally. The submitted count never changes."""
    record, report, state = _load(vault, uid, owner, revision)
    if state is None:
        raise ValueError("Select a pickup with an existing group check.")
    reviewed = report if fields is None else preview(record, fields)
    if confirm != reviewed["preview_id"]:
        raise ValueError("Confirm the exact pickup preview before saving.")
    if reviewed["preview_id"] != report["preview_id"]:
        state.update(decision="corrected", current_preview_id=reviewed["preview_id"])
    elif state["decision"] == "held":
        state["decision"] = "confirmed"
    else:
        with vault.guard_revision(revision):
            return state
    _store(vault, uid, owner, revision, record, reviewed, state)
    return state
