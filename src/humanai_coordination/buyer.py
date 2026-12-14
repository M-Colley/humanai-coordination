"""Local checks for the buyer. Only forward a need or a specific signed decision."""

from contextlib import nullcontext

from . import ledger, market
from .market import _agreement, _need, _read, _shape
from .messages import message_id
from .transport import exchange


def inspect_update(round_, need, update):
    """Independently verify what happened to this owner's need."""
    buyer = need["sender"]
    _need(_read(round_, need, "need", round_.buyers, round_.coordinator))
    private = isinstance(update, dict) and update.get("kind") == "private-receipt"
    if private:
        payload = _read(round_, update, "private-receipt", (buyer,), buyer)
    else:
        payload = _read(round_, update, "update", (round_.coordinator,), buyer)
    _shape(payload, "delivery", "result")
    result = payload["result"]
    if not isinstance(result, dict):
        raise ValueError("Invalid result.")
    phase = result.get("phase")
    proposal = result.get("proposal")
    local = isinstance(proposal, dict) and proposal.get("kind") == "private-proposal"
    if private != local or (
        private and (phase != "reserved" or payload["delivery"] != message_id(need))
    ):
        raise ValueError("Use this owner's complete private pickup proof.")
    if phase == "withdrawn":
        _shape(result, "phase", "withdrawal")
        withdrawn = _read(
            round_, result["withdrawal"], "withdrawal", (buyer,), round_.coordinator
        )
        if withdrawn != {"need_id": message_id(need)}:
            raise ValueError("Withdrawal concerns another need.")
        return {"phase": phase, "withdrawal_id": message_id(result["withdrawal"])}
    if phase not in (
        "collecting",
        "awaiting_quotes",
        "review",
        "no_deal",
        "reserving",
        "reserved",
        "declined",
        "expired",
    ):
        raise ValueError("Unknown round outcome.")
    extra = ("reservation", "receipt") if phase == "reserved" else ()
    report = {"phase": phase, "approved": False}
    if phase in ("collecting", "awaiting_quotes", "no_deal") and (
        result.get("proposal") is not None or result.get("approval") is not None
    ):
        raise ValueError("This phase cannot include a proposal or approval.")
    if phase == "review" and result.get("proposal") is None:
        raise ValueError("A review requires a proposal.")
    if phase == "no_deal" and "alternative" in result:
        from .alternatives import revised

        option = revised(round_, result["alternative"])
        report["alternative"] = option.to_dict()
        extra = ("alternative",)
    _shape(result, "phase", "proposal", "approval", *extra)
    if proposal is not None:
        report["terms"] = market.review(round_, need, proposal)
    if result["approval"] is not None:
        approval = _read(round_, result["approval"], "approval", (buyer,), round_.coordinator)
        if proposal is None or approval != market._approval(round_, proposal):
            raise ValueError("The proposal differs from the buyer's approval.")
        report["approved"] = True
    if phase in ("reserved", "reserving", "declined") and not report["approved"]:
        raise ValueError("Missing signed owner approval.")
    if phase == "reserved":
        receipt = ledger.verify_receipt(round_, result["reservation"], result["receipt"])
        quote = proposal["payload"]["quote"]
        if result["receipt"]["sender"] != quote["sender"] or receipt != {
            **quote["payload"],
            "quote_id": message_id(quote),
            "reservation_id": message_id(result["reservation"]),
        }:
            raise ValueError("The receipt does not cover the approved quote.")
        if round_.approval_keys:
            from . import consent

            consent.check_owner(round_, result["reservation"], proposal, result["approval"])
            report["verified_approvals"] = len(round_.approval_keys)
        report["receipt_id"] = message_id(result["receipt"])
        report["group_quantity"] = receipt["quantity"]
    return report


async def collection(round_, owner, endpoint, need, update):
    """Ask the coordinator to retrieve signed aggregate evidence for a verified reservation."""
    from . import handoff

    summary = inspect_update(round_, need, update)
    if (
        round_.pickup is None
        or summary["phase"] != "reserved"
        or need["sender"] != owner.public_key
    ):
        raise ValueError("Use your own verified pickup reservation.")
    reply = await exchange(
        round_,
        owner,
        round_.coordinator,
        endpoint,
        {"pickup_receipt": summary["receipt_id"], "need_id": message_id(need)},
    )
    signed = _shape(reply["payload"]["result"], "handoff")["handoff"]
    if signed is not None:
        proof = update["payload"]["result"]
        handoff.verify(round_, proof["reservation"], proof["receipt"], signed)
    return signed


async def contact(
    round_,
    owner,
    endpoint,
    need,
    command,
    *,
    confirm=None,
    extra_pickup_minor=0,
    minimum_gain_minor=1,
    send_guard=nullcontext,
):
    """Return a private summary and the signed evidence for this interaction."""
    if owner.public_key not in round_.buyers:
        raise ValueError("Use the buyer's own round and key.")
    if command == "decline-pickup":
        if (
            need is not None
            or round_.pickup is None
            or round_.pickup.previous_round_id is None
            or confirm != round_.round_id
        ):
            raise ValueError("Confirm the exact alternative round before joining.")
        notice = owner.sign(
            "decline-pickup",
            round_.round_id,
            {"agreement": _agreement(round_)},
            round_.coordinator,
        )
        update = await exchange(round_, owner, round_.coordinator, endpoint, {"decline": notice})
        if update["payload"]["result"] != {"declined": message_id(notice)}:
            raise ValueError("The coordinator did not acknowledge the pickup refusal.")
        return {"phase": "opted_out", "decline_id": message_id(notice)}, update
    _need(_read(round_, need, "need", (owner.public_key,), round_.coordinator))
    if command == "join":
        round_.require_open()
        message = need
    elif command == "status":
        message = None
    elif command == "withdraw":
        message = market.withdraw(round_, owner, need)
    elif command == "approve":
        previous, proof = await contact(round_, owner, endpoint, need, "status")
        if previous.get("approved") and previous["terms"]["proposal_id"] == confirm:
            return previous, proof
        if previous["phase"] != "review":
            raise ValueError("There is no open proposal to approve.")
        message = market.approve(
            round_,
            owner,
            need,
            proof["payload"]["result"]["proposal"],
            confirm=confirm,
            extra_pickup_minor=extra_pickup_minor,
            minimum_gain_minor=minimum_gain_minor,
        )
    else:
        raise ValueError("Unknown buyer action.")
    update = await exchange(
        round_,
        owner,
        round_.coordinator,
        endpoint,
        {"need_id": message_id(need), "message": message},
        send_guard=send_guard,
    )
    summary = inspect_update(round_, need, update)
    if command == "withdraw" and summary["phase"] != "withdrawn":
        raise ValueError("The coordinator did not acknowledge withdrawal.")
    if command == "approve" and (
        not summary.get("approved") or update["payload"]["result"]["approval"] != message
    ):
        raise ValueError("The coordinator did not acknowledge this approval.")
    return summary, update
