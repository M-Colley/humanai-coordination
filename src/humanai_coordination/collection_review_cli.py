# SPDX-License-Identifier: MIT
"""Inspect a private pickup and authorize a local decision after an independent check."""

import sys

from . import collection_review, outcome_cli, outcomes

_LABELS = {
    "observed_at": "Count time",
    "received": "Units received",
    "paid_minor": "Amount paid for items",
    "extra_minor": "Other expenses",
    "on_hand": "Units on hand",
    "other_restocked": "Other units added",
    "net_vs_reference_minor": "Net saving against your alternative",
}


def _details(report, after=None):
    print(f"Amounts use {report['currency']} minor units.", file=sys.stderr)
    for field, label in _LABELS.items():
        change = "" if after is None else f"    After {after[field]}"
        before = "" if after is None else "Before "
        print(f"{label}    {before}{report[field]}{change}", file=sys.stderr, flush=True)


def _status(report, state):
    if state is None:
        print("This record has no saved group comparison.", file=sys.stderr)
    else:
        collected = report["handoff"]["collected"]
        print(f"The supplier signed a group pickup of {collected} units.", file=sys.stderr)
        if state["status"] == "pending":
            print("The household comparison is incomplete.", file=sys.stderr)
        else:
            total = state["reported_total"]
            if total is None:
                print("The signed result omits the household total.", file=sys.stderr)
            else:
                print(
                    f"The households originally reported {total} units in total.",
                    file=sys.stderr,
                )
            if state["status"] == "matched":
                print("Matching totals alone cannot establish your own share.", file=sys.stderr)
            else:
                print(
                    "The totals differ. The difference cannot identify who received each unit.",
                    file=sys.stderr,
                )
        if state["decision"] == "held":
            print("The local record is on hold for future forecasts.", file=sys.stderr)
        elif state["decision"] in ("confirmed", "corrected"):
            print(
                f"You previously {state['decision']} this local record. "
                f"Your original submission was {state['original_received']} units.",
                file=sys.stderr,
            )
    _details(report)


def _summary(report, state):
    return {
        "status": state["status"] if state else "unchecked",
        "decision": state["decision"] if state else "unchecked",
        "reported_total": state["reported_total"] if state else None,
        "original_received": state["original_received"] if state else report["received"],
        "received": report["received"],
        "on_hand": report["on_hand"],
        "net_vs_reference_minor": report["net_vs_reference_minor"],
    }


def _correction():
    return {
        "observed_at": outcome_cli._prompt("Count time in ISO 8601 with UTC offset:").strip(),
        "received": outcome_cli._whole("Units actually received from this pickup:"),
        "paid_minor": outcome_cli._whole("Total paid for these items:"),
        "extra_minor": outcome_cli._whole(
            "Other expenses, including your actual fee share once:"
        ),
        "on_hand": outcome_cli._whole("Total units on hand at the count:"),
        "other_restocked": outcome_cli._whole(
            "Units added from other sources since the previous count:"
        ),
    }


def _load(vault, uid, owner):
    revision = vault.revision()
    try:
        record = vault.get(uid)
    except KeyError:
        raise ValueError("The selected pickup outcome is unavailable.") from None
    report = outcomes.read(record)
    if report["buyer"] != owner.public_key:
        raise ValueError("Use the household key for this pickup.")
    return revision, record, report, collection_review.status(record, report)


def run(args, owner):
    """Review one household's signed evidence without contacting the group or supplier."""
    correct = getattr(args, "correct", False)
    with outcome_cli._unlock(args.vault, password_stdin=args.password_stdin) as vault:
        revision, record, report, state = _load(vault, args.id, owner)
        with vault.guard_revision(revision):
            _status(report, state)
            if state is None:
                if correct:
                    raise ValueError("A correction needs a saved comparison or pending check.")
                return _summary(report, state)
            if not correct and state["decision"] != "held":
                return _summary(report, state)
        if correct:
            print(
                "After checking your physical stock and receipts, enter all six values again.",
                file=sys.stderr,
            )
            choice = "CORRECT"
        else:
            choice = outcome_cli._prompt(
                "Type VIEW to leave the hold in place. After checking your physical stock and "
                "receipts, type KEEP to verify these values or CORRECT to enter all six values "
                "again. Any other response cancels."
            )
        if choice == "VIEW":
            with vault.guard_revision(revision):
                return _summary(report, state)
        if choice not in ("KEEP", "CORRECT"):
            raise ValueError("Cancelled before local review.")
        fields = _correction() if choice == "CORRECT" else None
        with vault.guard_revision(revision):
            after = collection_review.preview(record, fields) if fields is not None else report
            if fields is not None and after["preview_id"] == report["preview_id"]:
                raise ValueError("The values are unchanged. No correction was saved.")
            print("Review the proposed local decision.", file=sys.stderr)
            _details(report, after)
            if fields is not None:
                print("A corrected count cannot be shared again.", file=sys.stderr)
            print(
                "Saving replaces this note in your encrypted vault and deletes any comparisons "
                "and reminders linked to it. The supplier statement and previously shared count "
                "stay unchanged.",
                file=sys.stderr,
                flush=True,
            )
        if (
            outcome_cli._prompt(
                "Type CONFIRM to sign this local decision after your independent check and allow "
                "future forecasts to use these values. Nothing is sent. The original group result "
                "stays unchanged. Any other response cancels."
            )
            != "CONFIRM"
        ):
            raise ValueError("Cancelled before local review.")
        updated = collection_review.resolve(
            vault, args.id, owner, revision, confirm=after["preview_id"], fields=fields
        )
        current, _, saved, decision = _load(vault, args.id, owner)
        with vault.guard_revision(current):
            if decision != updated or saved["preview_id"] != after["preview_id"]:
                raise ValueError("The pickup changed during review.")
            return _summary(saved, decision)
