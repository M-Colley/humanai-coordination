"""Negotiate a group pickup without giving the coordinator household terms.

Only enrollments, masked demand, masked ballots, commitments and approvals leave an owner's
device. Private proposals and private receipts are local signed records.
"""

from . import buyer, consent, experience, market, private_share, private_sum
from .messages import message_id, verify_message


def _coordinator(round_, coordinator, comparison_minor, now):
    round_.require_open(now)
    market._integer(comparison_minor, 2, market._MAX_UNIT_MINOR, "public comparison price")
    if (
        len(round_.approval_keys) < 3
        or set(round_.buyers) != set(round_.approval_keys)
        or coordinator.public_key != round_.coordinator
    ):
        raise ValueError("Use the pinned coordinator and complete private group.")


def request(round_, coordinator, comparison_minor, enrollments, contributions, *, now=None):
    """Request a standard supplier quote for one signed, masked group sum."""
    _coordinator(round_, coordinator, comparison_minor, now)
    quantity = private_sum.total(round_, comparison_minor, enrollments, contributions, now=now)
    return coordinator.sign("request", round_.round_id, {**round_.terms, "quantity": quantity})


def best_quote(round_, inquiry, quotes):
    """Each party chooses the same lowest signed price. Resolve ties by supplier key."""
    offers = {}
    for raw in quotes:
        quote = verify_message(raw)
        market._quote(round_, inquiry, quote)
        sender = quote["sender"]
        if sender in offers:
            raise ValueError("A supplier submitted more than one price.")
        offers[sender] = quote
    if set(offers) != set(round_.suppliers):
        raise ValueError("Review one signed price from every invited supplier.")
    return min(offers.values(), key=lambda q: (q["payload"]["unit_minor"], q["sender"]))


def _terms(ticket, need, inquiry, quotes, rule, now):
    role, key = ticket.round, ticket.owner.public_key
    role.require_open(now)
    local = market._need(market._read(role, need, "need", (key,), role.coordinator))
    if local["quantity"] != ticket.quantity:
        raise ValueError("Use the quantity in your signed contribution.")
    winner = best_quote(role, inquiry, quotes)
    total = winner["payload"]["quantity"]
    if total != ticket.total:
        raise ValueError("Verify all signed contributions against the quoted quantity.")
    unit = winner["payload"]["unit_minor"]
    if unit > local["max_unit_minor"]:
        raise market.NoAffordablePlan("The quote exceeds your private price limit.")
    charge = private_share.share(
        role, key, ticket.quantity, total, unit, ticket.comparison_minor, rule=rule
    )
    if role.pool:
        market._share(role.pool, local, unit, charge, message_id(winner))
    return local, winner, charge


def preview(ticket, need, inquiry, quotes, *, rule="benchmark", now=None):
    """Show the personal offer before releasing even the amount commitment."""
    local, winner, charge = _terms(ticket, need, inquiry, quotes, rule, now)
    unit = winner["payload"]["unit_minor"]
    pool = ticket.round.pool
    minimum = ticket.quantity - (pool.shortfall_units if pool else 0)
    return {
        "fee_rule": rule,
        "quote_id": message_id(winner),
        "supplier": winner["sender"],
        "unit_minor": unit,
        "group_quantity": ticket.total,
        "quantity": ticket.quantity,
        "share_minor": charge,
        "minimum_units": minimum,
        "minimum_saving_minor": minimum * (local["reference_unit_minor"] - unit) - charge,
    }


def choices(
    ticket,
    need,
    inquiry,
    quotes,
    *,
    extra_pickup_minor=0,
    minimum_gain_minor=1,
    history=None,
    now=None,
):
    """Evaluate the three possible charges locally, including selected earlier pickups."""
    if ticket.round.pool is None:
        raise ValueError("Fee voting requires a shared pickup expense.")
    market._integer(
        extra_pickup_minor, 0, market._MAX_UNIT_MINOR * market._MAX_UNITS, "personal expense"
    )
    market._integer(
        minimum_gain_minor, 1, market._MAX_UNIT_MINOR * market._MAX_UNITS, "minimum gain"
    )
    quotes = list(quotes)
    choices = []
    for rule in private_sum.RULES:
        try:
            row = preview(ticket, need, inquiry, quotes, rule=rule, now=now)
        except market.NoAffordablePlan:
            choices.append({"fee_rule": rule, "acceptable": False})
            continue
        worst = row["minimum_saving_minor"] - extra_pickup_minor
        if history is not None:
            worst = min(
                worst,
                experience.lowest_gain(
                    history,
                    need["payload"]["reference_unit_minor"],
                    row["unit_minor"],
                    row["share_minor"] + extra_pickup_minor,
                    share=row["share_minor"],
                ),
            )
        choices.append(
            {**row, "lowest_net_minor": worst, "acceptable": worst >= minimum_gain_minor}
        )
    return choices


def select(ticket, inquiry, quotes, ballots, *, now=None):
    """Find the first common expense rule. Approval of the exact offer is a later step."""
    winner = best_quote(ticket.round, inquiry, quotes)
    options = ticket.options(message_id(winner), ballots, now=now)
    for rule, agreed in zip(private_sum.RULES, options, strict=True):
        if agreed:
            return rule
    raise market.NoAffordablePlan("The households did not agree on any of the three fee rules.")


def _opening(ticket, offer, rule):
    # Identical offer prices can support different fees. Never reuse a mask across rules.
    return ticket.opening(consent._digest(b"private-fee-opening", [offer, rule]))


def commit(ticket, need, inquiry, quotes, *, rule="benchmark", now=None):
    """Send a hiding commitment. Neither the opening nor the private offer leaves."""
    _, winner, charge = _terms(ticket, need, inquiry, quotes, rule, now)
    offer = message_id(winner)
    ticket.check_rule(offer, rule, now=now)
    point = consent._commit(ticket.quantity, charge, _opening(ticket, offer, rule))
    return ticket.owner.sign(
        "demand-commitment",
        ticket.round.round_id,
        {
            "quote_id": offer,
            "comparison_minor": ticket.comparison_minor,
            "commitment": point,
            "fee_rule": rule,
        },
    )


def _vector(round_, comparison, winner, commitments, rule):
    if rule not in private_sum.RULES or (not round_.pool and rule != "benchmark"):
        raise ValueError("Unknown expense rule for this round.")
    offer = message_id(winner)
    by_key = {}
    for raw in commitments:
        signed = verify_message(raw)
        payload = market._read(round_, signed, "demand-commitment", round_.approval_keys, None)
        market._shape(payload, "quote_id", "comparison_minor", "commitment", "fee_rule")
        who = signed["sender"]
        if (
            who in by_key
            or payload["quote_id"] != offer
            or payload["comparison_minor"] != comparison
            or payload["fee_rule"] != rule
        ):
            raise ValueError("Expected one commitment per owner for this price and benchmark.")
        consent._point(payload["commitment"])
        by_key[who] = payload["commitment"]
    if set(by_key) != set(round_.approval_keys):
        raise ValueError("Missing an invited household's commitment.")
    vector = [by_key[key] for key in round_.approval_keys]
    expense = round_.pool.expense_minor if round_.pool else 0
    if consent._sum(tuple(vector)) != consent._amount(winner["payload"]["quantity"], expense):
        raise ValueError("The commitments do not sum to the quoted quantity and expense.")
    return vector, consent._plan_id(round_, vector, winner, private_policy=[comparison, rule])


def proposal(ticket, need, inquiry, quotes, commitments, *, rule="benchmark", now=None):
    """Bind the local offer to a plan. Keep this entire message with the owner."""
    role = ticket.round
    local, winner, charge = _terms(ticket, need, inquiry, quotes, rule, now)
    ticket.check_rule(message_id(winner), rule, now=now)
    vector, identifier = _vector(role, ticket.comparison_minor, winner, commitments, rule)
    plan = {
        "commitments": vector,
        "plan_id": identifier,
        "opening": _opening(ticket, message_id(winner), rule).hex(),
    }
    fee = (
        market._share(role.pool, local, winner["payload"]["unit_minor"], charge, identifier)
        if role.pool
        else None
    )
    detail = market._review_payload(
        message_id(need), local, inquiry, winner, winner["payload"], pool=fee, plan=plan
    )
    offer = ticket.owner.sign(
        "private-proposal",
        role.round_id,
        {**detail, "comparison_minor": ticket.comparison_minor, "fee_rule": rule},
        ticket.owner.public_key,
    )
    market.review(role, need, offer)
    return offer


def finalize(
    round_,
    coordinator,
    comparison_minor,
    inquiry,
    quotes,
    commitments,
    approvals,
    *,
    rule="benchmark",
    now=None,
):
    """Ask the supplier to reserve only after every member signs the same plan."""
    _coordinator(round_, coordinator, comparison_minor, now)
    winner = best_quote(round_, inquiry, quotes)
    _, plan = _vector(round_, comparison_minor, winner, commitments, rule)
    claims = {**winner["payload"], "quote_id": message_id(winner)}
    offer = consent._offer(winner["sender"], claims)
    signed = {}
    for raw in approvals:
        approval = verify_message(raw)
        fields = market._read(
            round_, approval, "approval", round_.approval_keys, round_.coordinator
        )
        market._shape(fields, "proposal_id", "plan_id", "offer_id")
        market._key(fields["proposal_id"])
        key = approval["sender"]
        if key in signed or fields["plan_id"] != plan or fields["offer_id"] != offer:
            raise ValueError("One approval per household must cover the same price and plan.")
        signed[key] = approval
    if set(signed) != set(round_.approval_keys):
        raise ValueError("Every invited household must approve before reservation.")
    claims["consent"] = consent.certificate(round_, signed)
    return coordinator.sign("reservation", round_.round_id, claims, winner["sender"])


def proof(round_, owner, need, proposal, approval, reservation, receipt):
    """Rejoin the local evidence and public receipt for a verified Twin outcome."""
    result = {
        "phase": "reserved",
        "proposal": proposal,
        "approval": approval,
        "reservation": reservation,
        "receipt": receipt,
    }
    update = owner.sign(
        "private-receipt",
        round_.round_id,
        {"delivery": message_id(need), "result": result},
        owner.public_key,
    )
    buyer.inspect_update(round_, need, update)
    return update
