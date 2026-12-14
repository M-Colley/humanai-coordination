"""Readable local decision summaries for the private household process."""

from datetime import UTC, datetime


def _time(stamp):
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _window(pickup):
    return f"Pickup at {pickup['site']} from {_time(pickup['starts_at'])} to {_time(pickup['ends_at'])}."


def _range(row):
    low, high = row["possible_units"]
    return f"exactly {low}" if low == high else f"{low} to {high}"


def _join(data):
    item = data["forecast"]
    yield "1 / 3    Review household demand"
    if data["matched"]:
        yield "The selected reminder matched locally."
    yield f"You have {item['on_hand']} units of {item['sku']}. Estimated use is {item['daily_usage']:g} per day."
    yield f"Request {item['quantity']} units for a {item['target_days']}-day supply, in packs of {item['pack_size']}."
    yield _window(item["pickup"])
    yield f"Round {item['round_id']} closes at {_time(item['expires_at'])}."
    yield f"All amounts use {item['currency']} minor units. Your individual alternative costs {item['reference_unit_minor']} per item."
    yield f"The current price limit is {item['max_unit_minor']}. The public comparison price is {data['comparison_minor']}."
    yield f"Allow {item['extra_pickup_minor']} in personal expenses and require a saving of {item['minimum_gain_minor']}."
    if item.get("pickup_history"):
        yield f"The forecast includes {len(item['pickup_history']['scenarios'])} earlier pickups."
    pool = item["pool"]
    yield f"{len(data['members'])} households would share {pool['expense_minor']} in costs and plan for up to {pool['shortfall_units']} missing units."
    yield f"Roster ID  {item['roster_id']}"


def _vote(data):
    yield "2 / 3    Compare pickup expenses"
    yield f"The lowest signed offer is {data['unit_minor']} per unit for {data['group_quantity']} units."
    yield f"Supplier  {data['supplier']}"
    yield "The first rule that everyone accepts wins. The last column includes your personal costs."
    yield "Rule          Your vote        Your fee      Lowest modeled gain"
    for row in data["options"]:
        vote = "accept" if row["acceptable"] else "reject"
        yield f"{row['fee_rule']:<14}{vote:<17}{row.get('share_minor', 'unavailable')!s:<14}{row.get('lowest_net_minor', 'unavailable')}"
    yield "Quantities others could infer under different results"
    for row in data["conditional_disclosure"]:
        result = ", ".join(row["if_accepted"]) or "total alone"
        yield f"  {result:<30}  {_range(row)} units"


def _approve(data):
    item = data["terms"]
    fee = item["pool"]["share_minor"]
    local = data["extra_pickup_minor"]
    yield "3 / 3    Review your reservation"
    yield f"Reserve {item['quantity']} units of {item['sku']} at {item['unit_minor']} each in {item['currency']} minor units."
    yield _window(item["pickup"])
    yield f"The {item['fee_rule']} rule assigns you {fee}. Your other expenses are {local}."
    yield f"If all units arrive, the estimated total is {item['total_minor'] + fee + local}."
    yield f"Your lowest modeled gain is {data['lowest_net_minor']}. Your required gain is {data['minimum_gain_minor']}."
    yield f"The plan allows {item['pool']['shortfall_units']} missing units. A larger shortfall can cause a loss."
    yield f"The accepted rules imply your quantity is {_range(data['observed_disclosure'])} units."
    yield f"Supplier  {item['supplier']}"
    yield f"Offer ID  {item['proposal_id']}"


def summary(token, data):
    """Show the owning person what the next signature would authorize."""
    return "\n".join({"JOIN": _join, "VOTE": _vote, "APPROVE": _approve}[token](data))
