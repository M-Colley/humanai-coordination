"""Compare private fee proposals and negotiation on the same synthetic household decisions and deliveries."""

import argparse
import json
from dataclasses import replace
from functools import cache
from itertools import product
from pathlib import Path

from humanai_coordination import market, sharing
from humanai_coordination.messages import Identity
from humanai_coordination.private_share import share

# Slots follow ascending signing keys. No key material enters the report.
QUANTITIES = ((24, 18, 30), (24, 24, 24), (12, 24, 36), (6, 30, 36))
REFERENCES = (28, 29, 30)
PERSONAL = (0, 7)
EXPENSES = (30, 90, 105)
SHORTFALLS = (0, 3, 6)
UNIT = 27
COMPARISON = 29
RULES = {"benchmark": "local_public_price", "weighted": "weighted", "equal": "equal_fees"}
METHODS = (*RULES.values(), "central_private_prices", "masked_negotiation")
REFERENCE = Path(__file__).resolve().parents[1] / "research" / "private-share.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def round_fixture():
    hub, shop, *buyers = (Identity.generate().public_key for _ in range(5))
    keys = tuple(sorted(buyers))
    return market.Round(
        "trip",
        "diapers",
        "north",
        "GBP",
        100,
        hub,
        keys,
        (shop,),
        market.Pickup("store", 200, 300, 1),
        approval_keys=keys,
    )


def local_fees(roles, quantities, rule):
    total = sum(quantities)
    try:
        return tuple(
            share(role, role.buyers[0], q, total, UNIT, COMPARISON, rule=rule)
            for role, q in zip(roles, quantities, strict=True)
        )
    except market.NoAffordablePlan:
        return None


def central_fees(role, quantities, prices):
    needs = {
        key: {"quantity": q, "reference_unit_minor": p, "max_unit_minor": p - 1}
        for key, q, p in zip(role.approval_keys, quantities, prices, strict=True)
    }
    fees = sharing.allocate(needs, UNIT, role.pool.expense_minor, role.pool.shortfall_units)
    if fees is not None:
        return tuple(fees[k] for k in role.approval_keys)
    return None


@cache
def deliveries(quantities, shortfall):
    # All allowed distributions including full delivery. The stress case takes
    # exactly four more units than planned from the group.
    allowed = []
    stress = []
    for missing in product(*(range(min(q, shortfall + 4) + 1) for q in quantities)):
        received = tuple(q - d for q, d in zip(quantities, missing, strict=True))
        if sum(missing) <= shortfall:
            allowed.append(received)
        elif sum(missing) == shortfall + 4:
            stress.append(received)
    return allowed, stress


def losses(rows, prices, costs):
    """Count distributions where at least one owner loses or fails to gain."""
    negative = nonpositive = 0
    for row in rows:
        low = min(q * (p - UNIT) - c for q, p, c in zip(row, prices, costs, strict=True))
        negative += low < 0
        nonpositive += low <= 0
    return {"deliveries": len(rows), "any_loss": negative, "any_nonpositive_gain": nonpositive}


def score(quantities, prices, personal, fees, loss):
    guaranteed = tuple(
        max(0, q - loss) * (p - UNIT) - cost
        for q, p, cost in zip(quantities, prices, personal, strict=True)
    )
    # With full information, each agent can pay at most its guarantee less 1p.
    # Any integer sum from zero through the sum of these caps is attainable.
    result = {}
    for method, charges in fees.items():
        if charges is None:
            result[method] = {"status": "no_split"}
            continue
        costs = tuple(c + f for c, f in zip(personal, charges, strict=True))
        gains = [g - f for g, f in zip(guaranteed, charges, strict=True)]
        veto = min(gains) < 1
        allowed, stress = deliveries(quantities, loss)
        record = {
            "status": "private_veto" if veto else "accepted",
            "fees": list(charges),
            "minimum_private_gains": gains,
            "if_booked_before_veto": losses(allowed, prices, costs),
        }
        require(
            veto == bool(record["if_booked_before_veto"]["any_nonpositive_gain"]),
            "Enumerated distributions disagree with an owner veto.",
        )
        if not veto:
            record["stress_after_acceptance"] = losses(stress, prices, costs)
        result[method] = record
    result["masked_negotiation"] = negotiate(result)
    return guaranteed, result


def negotiate(outcomes):
    """Simulate the public order of proposals using each rule's group decision."""
    first_veto = None
    for rule, method in RULES.items():
        record = outcomes[method]
        if record["status"] == "accepted":
            return {**record, "selected_rule": rule}
        if record["status"] == "private_veto" and first_veto is None:
            first_veto = record
    # A declined negotiation has no selected fee. To count hypothetical harm
    # from ignoring a veto, test only the first otherwise possible proposal.
    if first_veto is not None:
        return {
            "selected_rule": None,
            "status": "private_veto",
            "if_booked_before_veto": first_veto["if_booked_before_veto"],
        }
    return {"selected_rule": None, "status": "no_split"}


def counters():
    return {
        key: 0
        for key in (
            "no_split",
            "private_veto",
            "accepted",
            "dropped",
            "feasible_but_dropped",
            "cases_with_loss_if_veto_ignored",
            "accepted_deliveries",
            "accepted_deliveries_with_loss",
            "accepted_deliveries_without_positive_gain_for_everyone",
            "stress_deliveries_after_acceptance",
            "stress_deliveries_with_loss",
            "stress_deliveries_without_positive_gain_for_everyone",
        )
    }


def accumulate(stats, result, feasible):
    status = result["status"]
    stats[status] += 1
    if status != "accepted":
        stats["dropped"] += 1
        stats["feasible_but_dropped"] += int(feasible)
        if status == "private_veto":
            stats["cases_with_loss_if_veto_ignored"] += int(
                result["if_booked_before_veto"]["any_loss"] > 0
            )
        return
    require(feasible, "Accepted allocation violates the feasibility bound.")
    ok = result["if_booked_before_veto"]
    stress = result["stress_after_acceptance"]
    stats["accepted_deliveries"] += ok["deliveries"]
    stats["accepted_deliveries_with_loss"] += ok["any_loss"]
    stats["accepted_deliveries_without_positive_gain_for_everyone"] += ok["any_nonpositive_gain"]
    stats["stress_deliveries_after_acceptance"] += stress["deliveries"]
    stats["stress_deliveries_with_loss"] += stress["any_loss"]
    stats["stress_deliveries_without_positive_gain_for_everyone"] += stress[
        "any_nonpositive_gain"
    ]


def evaluate():
    base = round_fixture()
    totals = {m: counters() for m in METHODS}
    selections = dict.fromkeys(RULES, 0)
    cases = feasible_cases = 0
    examples = []
    overlap = dict.fromkeys(("local_only", "equal_only", "both", "neither"), 0)
    for amount, loss in product(EXPENSES, SHORTFALLS):
        role = replace(base, pool=market.CostPool(amount, loss))
        households = [replace(role, buyers=(key,)) for key in role.approval_keys]
        for quantities in QUANTITIES:
            # This computation cannot access the private references or travel costs.
            policies = {
                name: local_fees(households, quantities, rule) for rule, name in RULES.items()
            }
            local = policies["local_public_price"]
            for prices in product(REFERENCES, repeat=3):
                central = central_fees(role, quantities, prices)
                if local is not None and prices == (COMPARISON,) * 3:
                    require(
                        local == central, "Unexpected centralized shares at the public price."
                    )
                fees = {**policies, "central_private_prices": central}
                for charges in fees.values():
                    if charges is not None:
                        require(
                            min(charges) >= 0 and sum(charges) == amount, "Fees do not balance."
                        )
                for personal in product(PERSONAL, repeat=3):
                    guaranteed, outcomes = score(quantities, prices, personal, fees, loss)
                    feasible = min(guaranteed) >= 1 and sum(guaranteed) - 3 >= amount
                    cases += 1
                    feasible_cases += int(feasible)
                    chosen = outcomes["masked_negotiation"]["selected_rule"]
                    if chosen is not None:
                        selections[chosen] += 1
                    # Comparing acceptance on identical cases avoids treating the
                    # overall counts as evidence that one policy subsumes the other.
                    joint = (
                        outcomes["local_public_price"]["status"] == "accepted",
                        outcomes["equal_fees"]["status"] == "accepted",
                    )
                    overlap[
                        {
                            (True, False): "local_only",
                            (False, True): "equal_only",
                            (True, True): "both",
                            (False, False): "neither",
                        }[joint]
                    ] += 1
                    for method, record in outcomes.items():
                        accumulate(totals[method], record, feasible)
                    if (
                        quantities == QUANTITIES[0]
                        and loss == 6
                        and amount == 90
                        and (prices, personal)
                        in (
                            ((29, 29, 29), (0, 0, 0)),
                            ((30, 28, 30), (0, 0, 0)),
                            ((29, 29, 29), (7, 0, 0)),
                        )
                    ):
                        examples.append(
                            {
                                "quantities": list(quantities),
                                "shortfall": loss,
                                "shared_expense": amount,
                                "private_prices": list(prices),
                                "private_expenses": list(personal),
                                "feasible": feasible,
                                "outcomes": outcomes,
                            }
                        )
    for stats in totals.values():
        require(
            stats["accepted"] + stats["dropped"] == cases
            and stats["accepted"] + stats["feasible_but_dropped"] == feasible_cases,
            "The coverage counts disagree.",
        )
    require(
        sum(selections.values()) == totals["masked_negotiation"]["accepted"]
        and selections["benchmark"] == totals["local_public_price"]["accepted"],
        "Selected rules disagree with accepted negotiations.",
    )
    totals["masked_negotiation"]["selections"] = selections
    return {
        "protocol": "private-share-v1",
        "synthetic": True,
        "currency": "GBP",
        "grid": {
            "quantities": [list(q) for q in QUANTITIES],
            "quoted_unit_minor": UNIT,
            "public_comparison_minor": COMPARISON,
            "private_unit_minor_per_household": list(REFERENCES),
            "private_extra_minor_per_household": list(PERSONAL),
            "shared_expense_minor": list(EXPENSES),
            "planned_shortfall_units": list(SHORTFALLS),
        },
        "assumptions": [
            "Each grid point counts once. Quantities follow signing key order. Prices and costs use pence.",
            "Each private price limit is one penny below the corresponding reference. Every quote meets the limits.",
            "The central allocator knows private prices. The benchmark uses the public comparison price. Weighted fees charge one penny per requested unit and divide the remaining cost or credit evenly. Equal fees divide the expense by three.",
            "The simulation selects the first approved rule in benchmark, weighted, equal order. It evaluates the decisions without simulating the network.",
            "For a declined negotiation, hypothetical loss from ignoring the veto uses the first proposal with a valid split.",
            "All policies apply each owner's private veto after splitting expenses. Owners require at least one penny after all costs for every permitted delivery.",
            "Owners pay for received items and their fixed expenses. The comparison excludes replacement costs and supplier welfare.",
            "Feasibility allows any nonnegative whole-penny division under full information about private costs and prices.",
            "Delivery counts enumerate all distributions by case. The stress test removes exactly four more units than planned.",
            "These synthetic counts do not estimate real-world frequencies.",
        ],
        "cases": cases,
        "feasible_cases": feasible_cases,
        "methods": totals,
        "local_vs_equal_acceptance": overlap,
        "examples": examples,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="compare with the published synthetic counts"
    )
    args = parser.parse_args()
    result = evaluate()
    if args.check:
        require(
            result == json.loads(REFERENCE.read_text(encoding="utf-8")),
            "The expense sharing experiment changed.",
        )
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
