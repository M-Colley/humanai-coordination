"""Opt in to a one-shot, fixed-cohort count check using a selected Twin outcome."""

import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import collection_review, count_mask, market, outcomes
from .cli import _message, _write_message
from .messages import message_id
from .transport import exchange


class EarlierSubmission(ValueError):
    """A previously submitted count needs consent before linking it to the note."""


@dataclass(frozen=True)
class _Check:
    round: market.Round
    owner: object
    received: int = field(repr=False)
    review: str = field(repr=False)
    handoff_id: str
    receipt_id: str
    need_id: str
    collected: int
    reserved: int
    group_reserved: int
    supplier_key: str
    tracked: bool

    def bounds(self):
        """What could a coordinator infer if all bounded reports match?"""
        lower = max(0, self.collected - (self.group_reserved - self.reserved))
        upper = min(self.collected, self.reserved)
        return {
            "minimum_if_matched": lower,
            "maximum_if_matched": upper,
            "uniquely_determined_if_matched": lower == upper,
            "compatible_with_total": lower <= self.received <= upper,
        }

    def bounds_text(self):
        info = self.bounds()
        low, high = info["minimum_if_matched"], info["maximum_if_matched"]
        if not info["compatible_with_total"]:
            return (
                f"Your count already conflicts with the group total. Matching reports require "
                f"{low} to {high} units here. Check the records before sharing."
            )
        if low == high:
            return f"A match lets the coordinator infer your exact count of {low} units."
        return f"If totals match, the coordinator can infer you received between {low} and {high} units."

    def sign(self, kind, data):
        return self.owner.sign(kind, self.round.round_id, data, self.round.coordinator)

    def enrollment(self, secret):
        return self.sign(
            "count-key",
            {
                "mask_key": count_mask.public(secret),
                "need_id": self.need_id,
                "receipt_id": self.receipt_id,
                "handoff_id": self.handoff_id,
            },
        )

    def contribution(self, secret, keys):
        return self.sign(
            "masked-count",
            {
                **self.enrollment(secret)["payload"],
                "roster_id": count_mask.roster_id(self.handoff_id, keys),
                "value": count_mask.masked(secret, self.handoff_id, keys, self.received),
            },
        )

    def session(self, path, *, create=False, kind="local-count-session"):
        # A key can be reused only to retry this exact observation. The owner
        # keeps this signed private file locally. No network call receives it.
        if not os.path.lexists(path):
            if os.path.lexists(_lock_path(path)):
                raise ValueError("Restore the original private session before continuing.")
            if not create:
                raise ValueError("Enroll first and keep the original private session file.")
            secret = count_mask.generate()
            saved = self.owner.sign(
                kind,
                self.round.round_id,
                {"secret": secret.hex(), "review": self.review, "handoff_id": self.handoff_id},
                self.owner.public_key,
            )
            _write_message(path, saved)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or (
            os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
        ):
            raise ValueError("Choose an owner-only regular session file.")
        key = self.owner.public_key
        data = market._read(self.round, _message(path), kind, (key,), key)
        market._shape(data, "secret", "review", "handoff_id")
        if data["review"] != self.review or data["handoff_id"] != self.handoff_id:
            raise ValueError(
                "This session is bound to a different outcome. Never change its count."
            )
        return bytes.fromhex(market._key(data["secret"]))


def _selected(vault, uid, owner, *, historical=False):
    revision = vault.revision()
    try:
        note = vault.get(uid)
    except KeyError:
        raise ValueError("The selected outcome is unavailable.") from None
    report, state = outcomes._verified(note)
    if report["buyer"] != owner.public_key or "handoff" not in report:
        raise ValueError("Use your own saved outcome with the supplier's signed handoff.")
    if state and state["decision"] == "corrected":
        if not historical:
            raise ValueError(collection_review.CORRECTED)
        # Only the original count and digest can reproduce the old commitment.
        # This path verifies a saved reply and never contacts a peer.
        report = {
            **report,
            "received": state["original_received"],
            "preview_id": state["original_preview_id"],
        }
    source = note["features"][outcomes._FEATURE]
    return revision, _Check(
        market.Round.from_dict(source["round"]),
        owner,
        report["received"],
        report["preview_id"],
        message_id(source["handoff"]),
        report["receipt_id"],
        report["need_id"],
        report["handoff"]["collected"],
        report["reserved"],
        source["proof"]["payload"]["result"]["receipt"]["payload"]["quantity"],
        source["handoff"]["sender"],
        state is not None,
    )


def _inspect(check, secret, reply, lock, *, offline=False):
    """Authenticate the coordinator's statement and bind it to our exact contribution."""
    role = check.round
    payload = market._read(role, reply, "update", (role.coordinator,), check.owner.public_key)
    market._shape(payload, "delivery", "result")
    market._key(payload["delivery"])
    result = market._shape(
        payload["result"],
        "status",
        "members",
        "enrolled",
        "submitted",
        "handoff_id",
        "mask_key",
        "keys",
        "submission_id",
    )
    own = count_mask.public(secret)
    if result["mask_key"] != own or result["handoff_id"] != check.handoff_id:
        raise ValueError("The count check refers to a different key or supplier handoff.")
    members = market._integer(result["members"], 2, 100, "household count")
    enrolled = market._integer(result["enrolled"], 1, members, "enrollment count")
    submitted = market._integer(result["submitted"], 0, enrolled, "submission count")
    status, keys, entry = result["status"], result["keys"], result["submission_id"]
    roster = None
    if enrolled < members:
        if keys != [] or submitted or entry is not None or status != "waiting_keys":
            raise ValueError("A partial roster cannot receive counts.")
    else:
        roster = count_mask.roster_id(check.handoff_id, keys)
        if keys != sorted(keys) or len(keys) != members or own not in keys:
            raise ValueError("The coordinator returned an inconsistent household roster.")
        if entry is None:
            if status != "ready" or submitted == members:
                raise ValueError("The coordinator has no matching submission from this owner.")
        else:
            if not os.path.lexists(lock) or entry != message_id(check.contribution(secret, keys)):
                raise ValueError("The coordinator did not acknowledge your exact signed count.")
            if status == "matched" and not check.bounds()["compatible_with_total"]:
                raise ValueError("A match conflicts with your count and the reserved quantities.")
            terminal = status in ("matched", "discrepancy")
            if (
                not submitted
                or (not terminal and status != "waiting_counts")
                or (terminal != (submitted == members))
            ):
                raise ValueError("Every participant must report before comparing the totals.")
    if os.path.lexists(lock) and (roster or not offline):
        if not roster or _message(lock) != _commitment(check, secret, keys):
            raise ValueError("The roster or the local submission record changed.")
    return {
        "handoff_id": check.handoff_id,
        "roster_id": roster,
        "members": members,
        "enrolled": enrolled,
        "submitted": submitted,
        "submission_id": entry,
        "status": status,
    }


def _commitment(check, secret, keys):
    # Save a signed digest before the network request. An interrupted send can
    # only be retried with the original handoff, local outcome and full roster.
    return check.owner.sign(
        "local-count-commitment",
        check.round.round_id,
        {"submission_id": message_id(check.contribution(secret, keys))},
        check.owner.public_key,
    )


def _lock_path(session):
    return session.with_name(session.name + ".sent")


def verify_saved(vault, uid, owner, session, reply):
    """Check an earlier signed result offline. A pending reply may now be stale."""
    revision, check = _selected(vault, uid, owner, historical=True)
    path = Path(session)
    result = _inspect(check, check.session(path), reply, _lock_path(path), offline=True)
    with vault.guard_revision(revision):
        return result


async def check_group(vault, uid, owner, endpoint, session, *, action, confirm=None):
    """Enroll, poll or authorize one count. Confirmations run locally before release."""
    report, reply, _ = await _checked_group(
        vault, uid, owner, endpoint, session, action=action, confirm=confirm
    )
    return report, reply


async def _checked_group(vault, uid, owner, endpoint, session, *, action, confirm=None):
    """Also return the verified revision to guard the CLI's optional proof export."""
    if action not in ("enroll", "status", "submit", "link"):
        raise ValueError("Choose enroll, status, submit or link.")
    revision, check = _selected(vault, uid, owner)
    path = Path(session)
    lock = _lock_path(path)
    if action == "enroll":
        prompt = (
            "What enrollment shares\n"
            "The coordinator keeps your signed enrollment and shares a new public key "
            "with the other households. You can review your count separately.\n\n"
            "Before you decide\n"
            f"All households must participate. Keep the session file private. {check.bounds_text()}\n\n"
            f"Supplier statement for {check.collected} collected units\n{check.handoff_id}\n\n"
            f"Coordinator key\n{check.round.coordinator}"
        )
        if confirm is None or confirm(prompt) is not True:
            raise ValueError("Cancelled before enrollment.")
    with vault.guard_revision(revision):
        secret = check.session(path, create=action == "enroll")
        registration = check.enrollment(secret)

    async def send(message, expected=None):
        @contextmanager
        def authorize():
            with vault.guard_revision(revision):
                if check.session(path) != secret or (expected and _message(lock) != expected):
                    raise ValueError("The session changed before the message could be sent.")
                yield

        update = await exchange(
            check.round,
            owner,
            check.round.coordinator,
            endpoint,
            {"count_check": message},
            send_guard=authorize,
        )
        summary = _inspect(check, secret, update, lock)
        try:
            with vault.guard_revision(revision):
                return summary, update
        except ValueError as exc:
            raise ValueError(
                "The vault changed after sending. Your message may have arrived."
            ) from exc

    def result(summary, reply, revision, tracked):
        if tracked and summary["status"] in ("matched", "discrepancy"):
            # The coordinator signs a new delivery nonce on every refresh. Bind
            # the stable verdict to the exact signed submission and roster.
            revision = collection_review.finish(
                vault,
                uid,
                owner,
                revision,
                roster_id=summary["roster_id"],
                submission_id=summary["submission_id"],
                transcript_id=outcomes._digest(b"humanai-direct-count-result-v1", summary),
                reported_total=check.collected if summary["status"] == "matched" else None,
            )
        with vault.guard_revision(revision):
            return summary, reply, revision

    summary, reply = await send(registration)
    if action == "link" and not summary["submission_id"]:
        raise ValueError("The coordinator has no earlier submission to link. Refresh status.")
    if action != "submit" or summary["status"] != "ready":
        if summary["submission_id"] and not check.tracked:
            # Version 0.12 and earlier made no changes to the vault on submission.
            if action != "link":
                raise EarlierSubmission(
                    "This count predates local review. Use link to attach its existing "
                    "result to the outcome before relying on it."
                )
            prompt = (
                "You already shared this count. Save its existing status in the local "
                "note without sending another count? This invalidates linked reminders "
                "and comparisons. Pending or disputed results block forecasts until review."
            )
            if confirm is None or confirm(prompt) is not True:
                raise ValueError("Cancelled before saving the earlier count status.")
            revision = collection_review.begin(
                vault,
                uid,
                owner,
                revision,
                roster_id=summary["roster_id"],
                submission_id=summary["submission_id"],
            )
            return result(summary, reply, revision, True)
        return result(summary, reply, revision, check.tracked)
    keys = reply["payload"]["result"]["keys"]
    prompt = (
        "What you share\n"
        f"Your agent will mask your count of {check.received} received units and send one "
        "signed value to the coordinator. A submission cannot be changed or recalled. "
        "Your costs and remaining stock stay local. Saving a review to the note removes "
        "linked reminders and comparisons. Pending or disputed counts block forecasts "
        "until you review the delivery.\n\n"
        "What the coordinator can learn\n"
        f"The coordinator learns the sum for all {summary['members']} households, even if it "
        f"differs from the supplier's {check.collected} units. Small groups and other known "
        "counts can expose your quantity. This check assumes honest participants and "
        f"a trusted coordinator. {check.bounds_text()}\n\n"
        f"Supplier statement ID\n{check.handoff_id}\n\n"
        f"Household roster ID\n{summary['roster_id']}"
    )
    if confirm is None or confirm(prompt) is not True:
        raise ValueError("Cancelled before sharing the masked count.")
    with vault.guard_revision(revision):
        contribution = check.contribution(secret, keys)
        commitment = _commitment(check, secret, keys)
        if not os.path.lexists(lock):
            _write_message(lock, commitment)
        if _message(lock) != commitment:
            raise ValueError("The local submission record changed.")
    revision = collection_review.begin(
        vault,
        uid,
        owner,
        revision,
        roster_id=summary["roster_id"],
        submission_id=message_id(contribution),
    )
    summary, reply = await send(contribution, commitment)
    if summary["submission_id"] != message_id(contribution):
        raise ValueError("The coordinator did not acknowledge the contribution.")
    return result(summary, reply, revision, True)
