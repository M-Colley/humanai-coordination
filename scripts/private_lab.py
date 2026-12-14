"""Build an offline exercise from the private expense experiment's complete case grid."""

import argparse
import json
from collections import Counter
from dataclasses import replace
from itertools import product
from pathlib import Path

import evaluate_private_share as study

from humanai_coordination import market, pickup, private_inference, private_share, private_sum

_TEMPLATE = Path(__file__).with_suffix(".html")
_MARKER = "__PRIVATE_CASES__"


def _fees(role, units, total, rule):
    try:
        return private_share.share(
            role, role.buyers[0], units, total, study.UNIT, study.COMPARISON, rule=rule
        )
    except market.NoAffordablePlan:
        return None


def _supplier(total, loss):
    # A separate illustrative store policy matches verify_private.py.
    cost, margin, outside, handling = 19, 4, 390, 110
    minimum = pickup.supplier_minimum(
        total, cost, margin, outside, 1, handling, shortfall_units=loss
    )
    paid = total - loss
    return {
        "paid": paid,
        "floor": minimum,
        "gain": paid * (study.UNIT - cost) - outside - handling,
    }


def _intervals(roles, quantities, passed):
    ranges = []
    for role, quantity in zip(roles, quantities, strict=True):
        interval = private_inference.bounds(
            role, role.buyers[0], sum(quantities), study.UNIT, study.COMPARISON, passed
        )
        study.require(
            interval and interval[0] <= quantity <= interval[1],
            "The observer's interval excluded the actual household quantity.",
        )
        ranges.append(interval)
    return ranges


def _group(base, quantities, expense, loss):
    role = replace(base, pool=market.CostPool(expense, loss))
    roles = [replace(role, buyers=(key,)) for key in role.approval_keys]
    total = sum(quantities)
    # A local proposal can exist even when a different household cannot compute a fee.
    local, splits = {}, {}
    for rule, method in study.RULES.items():
        fees = tuple(_fees(r, q, total, rule) for r, q in zip(roles, quantities, strict=True))
        local[rule] = fees
        splits[method] = study.local_fees(roles, quantities, rule)
        study.require(
            splits[method] == (None if None in fees else fees),
            "The local charges disagree with the experiment.",
        )
    group = {
        "total": total,
        "supplier": _supplier(total, loss),
        "fees": local,
        "before": _intervals(roles, quantities, ()),
    }
    return roles, splits, group


def _case(quantities, prices, costs, loss, splits, local):
    guaranteed, results = study.score(quantities, prices, costs, splits, loss)
    decision = results["masked_negotiation"]
    passed = tuple(
        rule for rule, method in study.RULES.items() if results[method]["status"] == "accepted"
    )
    gains = {}
    for rule, fees in local.items():
        amounts = [
            None if fee is None else gain - fee
            for gain, fee in zip(guaranteed, fees, strict=True)
        ]
        study.require(
            all(n is not None and n >= 1 for n in amounts) == (rule in passed),
            "The local decisions disagree with the group vote.",
        )
        gains[rule] = amounts
    selected = decision["selected_rule"]
    if selected:
        count = decision["stress_after_acceptance"]
    else:
        count = decision.get("if_booked_before_veto")
    return {
        "status": decision["status"],
        "selected": selected,
        "passed": passed,
        "gains": gains,
        "votes": {
            rule: [n is not None and n >= 1 for n in amounts] for rule, amounts in gains.items()
        },
        "losses": [count["any_loss"], count["deliveries"]] if count else None,
    }


def dataset():
    """Check every group vote against the published benchmark before emitting a page."""
    study.require(tuple(study.RULES) == private_sum.RULES, "The rule order changed.")
    base = study.round_fixture()
    cases, groups = [], []
    totals = Counter()
    for expense, loss, quantities in product(study.EXPENSES, study.SHORTFALLS, study.QUANTITIES):
        roles, splits, group = _group(base, quantities, expense, loss)
        group.update(quantities=quantities, expense=expense, loss=loss)
        intervals = {}
        for prices in product(study.REFERENCES, repeat=3):
            for costs in product(study.PERSONAL, repeat=3):
                case = _case(quantities, prices, costs, loss, splits, group["fees"])
                passed = case["passed"]
                if passed not in intervals:
                    intervals[passed] = _intervals(roles, quantities, passed)
                case.update(
                    group=len(groups), prices=prices, costs=costs, after=intervals[passed]
                )
                cases.append(case)
                totals[case["selected"] or case["status"]] += 1
        groups.append(group)
    published = json.loads(study.REFERENCE.read_text(encoding="utf-8"))
    counts = published["methods"]["masked_negotiation"]
    expected = {
        **counts["selections"],
        "private_veto": counts["private_veto"],
        "no_split": counts["no_split"],
    }
    study.require(
        len(cases) == published["cases"] and totals == expected,
        "The case grid or vote counts differ from research/private-share.json.",
    )
    return {
        "rules": private_sum.RULES,
        "unit": study.UNIT,
        "comparison": study.COMPARISON,
        "quantities": study.QUANTITIES,
        "prices": study.REFERENCES,
        "costs": study.PERSONAL,
        "expenses": study.EXPENSES,
        "shortfalls": study.SHORTFALLS,
        "groups": groups,
        "cases": cases,
    }


def build(output):
    template = _TEMPLATE.read_text(encoding="utf-8")
    study.require(template.count(_MARKER) == 1, "Missing or ambiguous lab data placeholder.")
    data = dataset()
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(template.replace(_MARKER, payload))
    return len(data["cases"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new self-contained HTML file")
    args = parser.parse_args()
    try:
        count = build(args.output)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Wrote {count:,} synthetic cases to {args.output}")


if __name__ == "__main__":
    main()
