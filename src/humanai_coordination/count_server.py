"""Check masked household counts against one signed, completed pickup."""

import json
from hashlib import sha256

from . import count_mask, handoff, market
from .agents import _eligible
from .messages import message_id


def _booking(round_, state):
    """Recover the approved roster from signed evidence after the round has closed."""
    packet = state["reservation"]
    reservation = packet["reservation"]
    for item in ("request", "quote"):
        if message_id(packet[item]) != reservation["payload"][f"{item}_id"]:
            raise ValueError("The supplier packet differs from the approved reservation.")
    for owner, message in state["withdrawals"].items():
        withdrawal = market._read(round_, message, "withdrawal", (owner,), round_.coordinator)
        need = state["needs"][owner]
        market._need(market._read(round_, need, "need", round_.buyers, round_.coordinator))
        if need["sender"] != owner or withdrawal != {"need_id": message_id(need)}:
            raise ValueError("The withdrawal does not identify the household's need.")
    members = state["needs"].keys() - state["withdrawals"].keys()
    if (
        len(members) < 2
        or members != state["approvals"].keys()
        or members != state["offers"].keys()
    ):
        raise ValueError("Expected all participating households' proposals and approvals.")
    quantity = 0
    for member in members:
        need = state["needs"][member]
        offer = state["offers"][member]
        terms = market.review(round_, need, offer)
        approval = market._read(
            round_, state["approvals"][member], "approval", (member,), round_.coordinator
        )
        quote = offer["payload"]["quote"]
        if (
            need["sender"] != member
            or approval != {"proposal_id": terms["proposal_id"]}
            or terms["supplier"] != reservation["recipient"]
            or reservation["payload"] != {**quote["payload"], "quote_id": message_id(quote)}
        ):
            raise ValueError("The household did not approve this pickup reservation.")
        quantity += terms["quantity"]
    if quantity != reservation["payload"]["quantity"]:
        raise ValueError("The household needs do not cover the entire booking.")
    return len(members)


def _read(round_, state, sender, message, kind, handoff_id):
    payload = market._read(round_, message, kind, (sender,), round_.coordinator)
    extra = ("roster_id", "value") if kind == "masked-count" else ()
    market._shape(payload, "need_id", "receipt_id", "handoff_id", "mask_key", *extra)
    _eligible(round_, state, sender, payload["need_id"], payload["receipt_id"])
    if payload["handoff_id"] != handoff_id:
        raise ValueError("This count check concerns a different handoff.")
    return payload


def _tally(round_, state, check, handoff_id, collected, members):
    enrolled = {}
    roles = {round_.coordinator, *round_.buyers, *round_.suppliers}
    for owner, message in check["keys"].items():
        payload = _read(round_, state, owner, message, "count-key", handoff_id)
        key = count_mask.validate_public(payload["mask_key"])
        if key in roles or key in enrolled.values():
            raise ValueError("Use a distinct mask key for each household.")
        enrolled[owner] = key
    keys = sorted(enrolled.values()) if len(enrolled) == members else []
    submissions = check["submissions"]
    if submissions and not keys:
        raise ValueError("Wait for every household to enroll before reporting counts.")
    status = "waiting_keys"
    if keys:
        roster = count_mask.roster_id(handoff_id, keys)
        values = []
        for owner, message in submissions.items():
            payload = _read(round_, state, owner, message, "masked-count", handoff_id)
            if payload["mask_key"] != enrolled[owner] or payload["roster_id"] != roster:
                raise ValueError("The count must match the enrolled key and complete roster.")
            values.append(market._integer(payload["value"], 0, 2**48 - 1, "masked count"))
        if len(values) == members:
            status = "matched" if count_mask.matches(values, collected) else "discrepancy"
        else:
            status = "pending"
    return members, enrolled, keys, status


def _digest(record):
    return sha256(json.dumps(record, allow_nan=False).encode()).digest()


def _result(agent, state, sender, check):
    statement = state.get("handoff")
    if statement is None:
        raise ValueError("Retrieve the signed supplier handoff before checking counts.")
    handoff_id = message_id(statement)
    receipt = state["receipt"]
    reservation = state["reservation"]["reservation"]
    verified = handoff.verify(agent.round, reservation, receipt, statement)

    # Bind both cached results to the signed evidence, even if the SQLite
    # version stays unchanged. Check the handoff clock on every request.
    booking = agent.round, _digest({k: v for k, v in state.items() if k != "count_check"})
    approved = agent._count_booking
    if approved is None or approved[0] != booking:
        approved = booking, _booking(agent.round, state)
        agent._count_booking = approved

    # A new contribution changes the tally but leaves the approvals intact.
    # Always construct a separate answer for this household.
    snapshot = booking, _digest(check)
    cached = agent._count_tally
    if cached is None or cached[0] != snapshot:
        tally = _tally(agent.round, state, check, handoff_id, verified["collected"], approved[1])
        agent._count_tally = snapshot, tally
    else:
        tally = cached[1]
    members, enrolled, keys, status = tally
    submissions = check["submissions"]
    if status == "pending":
        status = "waiting_counts" if sender in submissions else "ready"
    return {
        "handoff_id": handoff_id,
        "mask_key": enrolled[sender],
        "members": members,
        "enrolled": len(enrolled),
        "submitted": len(submissions),
        "keys": list(keys),
        "submission_id": message_id(submissions[sender]) if sender in submissions else None,
        "status": status,
    }


def respond(agent, sender, action):
    """Enroll, poll or contribute once. Persist only fully verified signed messages."""
    market._shape(action, "count_check")
    message = action["count_check"]
    if not isinstance(message, dict) or message.get("kind") not in ("count-key", "masked-count"):
        raise ValueError("Expected a signed household mask key or masked count.")
    version, state = agent._journal.load()
    try:
        check = state.setdefault("count_check", {"keys": {}, "submissions": {}})
        market._shape(check, "keys", "submissions")
        if not all(isinstance(records, dict) for records in check.values()):
            raise ValueError("Expected a household record for each key and contribution.")
        entries = check["keys" if message["kind"] == "count-key" else "submissions"]
        fresh = sender not in entries
        if fresh:
            entries[sender] = message
        elif message_id(entries[sender]) != message_id(message):
            raise ValueError("A household cannot change its enrolled key or submitted count.")
        result = _result(agent, state, sender, check)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Expected complete pickup and count evidence.") from exc
    if fresh:
        agent._journal.save(version, state)
    return result
