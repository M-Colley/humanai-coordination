"""Reconcile an optional group count using only the private pickup board.

Households verify one another's masked counts. No household exports an
inventory ID, private receipt, request ID, cost or unmasked count. All board
readers can reconstruct the sum, including on disagreement. This protocol
assumes honest reports and non-colluding participants.
"""

import os
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from . import collection_review, count_client, count_mask, market, private_channels
from .cli import _message, _write_message
from .messages import _canonical, message_id

_SESSION = "local-collection-session"
_DOMAIN = b"humanai-coordination/private-collection/v1\x00"


def _rows(board, source, expected):
    """Require one authenticated contribution per pinned key, including this owner's."""
    role = source.round
    kind = expected["kind"]
    entries = board.households(kind, closed_ok=True)
    if len(entries) != len(role.approval_keys):
        raise ValueError("The complete household roster must participate.")
    for key, entry in zip(role.approval_keys, entries, strict=True):
        fields = market._read(role, entry, kind, (key,), None)
        private_channels.household_fields(entry)
        if fields["handoff_id"] != source.handoff_id:
            raise ValueError("The households are checking different supplier statements.")
        if key == source.owner.public_key and entry != expected:
            raise ValueError("The relay has another message for this household.")
    return entries


def _result(source, enrollments, reports, roster):
    values = []
    for key, report in zip(enrollments, reports, strict=True):
        payload = report["payload"]
        if payload["mask_key"] != key["payload"]["mask_key"] or payload["roster_id"] != roster:
            raise ValueError("A count does not match the enrolled key and roster.")
        values.append(payload["value"])
    total = count_mask.reported_total(values)
    if total > source.group_reserved:
        raise ValueError("The reported total exceeds the group reservation. Review the count.")
    matched = total == source.collected
    if matched and not source.bounds()["compatible_with_total"]:
        raise ValueError("The match is incompatible with this household's receipt.")
    # The common digest lets participants compare exactly what each device verified.
    transcript = sha256(
        _DOMAIN + _canonical([message_id(m) for m in [*enrollments, *reports]])
    ).hexdigest()
    return dict(
        status="matched" if matched else "discrepancy",
        members=len(values),
        reported_total=total,
        collected=source.collected,
        handoff_id=source.handoff_id,
        roster_id=roster,
        transcript_id=transcript,
    )


def check(vault, uid, owner, board, session, *, confirm):
    """Authorize enrollment and a single masked contribution separately."""
    revision, source = count_client._selected(vault, uid, owner)
    role = source.round
    key = owner.public_key
    if (
        role != board.round
        or role.buyers != (key,)
        or key not in role.approval_keys
        or len(role.approval_keys) < 3
        or not role.pool
    ):
        raise ValueError("Choose the matching private invitation and local outcome.")
    path = Path(session)
    lock = count_client._lock_path(path)
    if hasattr(board, "path") and any(
        p.resolve().is_relative_to(board.path.resolve()) for p in (path, lock)
    ):
        raise ValueError("Keep session files outside the household board.")
    if (
        confirm(
            "ENROLL",
            f"The shop reports {source.collected} units collected. Enrolling shares your "
            "participation and a fresh public key with the coordinator and all "
            f"{len(role.approval_keys)} households. All must take part. Keep both private "
            "session files for retries. The count needs separate approval."
            f"\nSupplier statement ID\n{source.handoff_id}",
        )
        is not True
    ):
        raise ValueError("Cancelled before enrollment.")
    # A local file exchange may point at another pickup. Check before writing to it.
    with vault.guard_revision(revision):
        supplier_key = source.supplier_key
    statement = board.read("handoff", supplier_key, closed_ok=True)
    if message_id(statement) != source.handoff_id:
        raise ValueError("The board has a different signed supplier statement.")
    with vault.guard_revision(revision):
        secret = source.session(path, create=True, kind=_SESSION)

    @contextmanager
    def authorized(commitment=None):
        with vault.guard_revision(revision):
            if source.session(path, kind=_SESSION) != secret or (
                commitment is not None and (lock.is_symlink() or _message(lock) != commitment)
            ):
                raise ValueError("The private count session changed.")
            yield

    fields = dict(mask_key=count_mask.public(secret), handoff_id=source.handoff_id)
    enrollment = owner.sign("collection-key", role.round_id, fields)
    board.send(enrollment, send_guard=authorized)
    entries = _rows(board, source, enrollment)
    # The owner may have withdrawn the note while waiting for other participants.
    with authorized():
        keys = [row["payload"]["mask_key"] for row in entries]
        if set(keys).intersection((role.coordinator, *role.approval_keys, *role.suppliers)):
            raise ValueError("Choose fresh count keys for this pickup.")
        roster = count_mask.roster_id(source.handoff_id, keys)
        summary = (
            f"Send one masked count of {source.received} units. The coordinator and every "
            "household can learn the sum, even when it disagrees with the supplier's "
            f"{source.collected}. Known purchases and small groups can disclose individual "
            f"amounts. {source.bounds_text()} Assume honest participants. "
            "A sent count cannot be withdrawn or changed. Before sending, the agent stores "
            "a local review in the encrypted note. Updating the note removes linked reminders "
            "and comparisons. A pending or disputed count blocks use of this outcome in "
            "forecasts until you check the delivery and confirm or correct your own report."
            f"\nRoster ID\n{roster}"
        )
    if confirm("SHARE", summary) is not True:
        raise ValueError("Cancelled before sharing the masked count.")
    with authorized():
        value = count_mask.masked(secret, source.handoff_id, keys, source.received)
        row = owner.sign(
            "collection-count", role.round_id, dict(fields, roster_id=roster, value=value)
        )
        commitment = owner.sign(
            "local-collection-commitment", role.round_id, {"submission_id": message_id(row)}, key
        )
        if not os.path.lexists(lock):
            _write_message(lock, commitment)
        elif lock.is_symlink() or _message(lock) != commitment:
            raise ValueError("The private count session changed.")
    # If sending or receiving fails, the owner can retry this exact report
    # or review the pending observation offline. A timeout is ambiguous.
    submission = dict(roster_id=roster, submission_id=message_id(row))
    revision = collection_review.begin(vault, uid, owner, revision, **submission)
    board.send(row, send_guard=lambda: authorized(commitment))
    reports = _rows(board, source, row)
    with authorized(commitment):
        result = _result(source, entries, reports, roster)
    revision = collection_review.finish(
        vault,
        uid,
        owner,
        revision,
        **submission,
        transcript_id=result["transcript_id"],
        reported_total=result["reported_total"],
    )
    with authorized(commitment):
        return result
