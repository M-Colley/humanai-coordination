"""Test who benefits when a group collects fewer units than it reserved.

Run python scripts/check_pickup_distribution.py research/oscar.json --check
to verify the synthetic reference. A released copy can also run by itself
beside the two downloaded JSON files with Python 3.11 or later.

Copyright (c) 2026 M-Colley
SPDX-License-Identifier: MIT
"""

import argparse
import json
from itertools import product
from pathlib import Path

# The same three orders, direct price and travel costs as scripts/verify_pickup.py.
RESERVED = (24, 18, 30)
DIRECT = 29
EQUAL = (30, 30, 30)


def splits(total, limits, step=1):
    """All feasible integer triples with a given sum, each included once."""
    for first, second in product(
        range(0, min(limits[0], total) + 1, step),
        range(0, min(limits[1], total) + 1, step),
    ):
        third = total - first - second
        if 0 <= third <= limits[2] and third % step == 0:
            yield first, second, third


def gains(price, counts, costs):
    return tuple((DIRECT - price) * qty - fee for qty, fee in zip(counts, costs, strict=True))


def transfer(costs):
    return sum(max(0, new - old) for new, old in zip(costs, EQUAL, strict=True))


def evaluate(record):
    if record["synthetic"] is not True or record["protocol"] != "oscar-pickup-v1":
        raise ValueError("Supply the synthetic Oscar rehearsal.")
    price = record["unit_price_minor"]
    missing = record["released"]
    if (
        record["currency"] != "GBP"
        or record["group_request"] != sum(RESERVED)
        or sum(record["owner_reported_units"]) != sum(RESERVED) - missing
        or record["collected"] != sum(RESERVED) - missing
        or list(gains(price, record["owner_reported_units"], EQUAL))
        != record["household_gains_minor"]
        or (sum(RESERVED) - missing) * (price - 19) - 110 - 390 != record["seller_gain_minor"]
        or record["seller_gain_minor"] <= 0
    ):
        raise ValueError("The rehearsal no longer matches these cost assumptions.")

    def deliveries(step):
        for shortage in splits(missing, RESERVED, step):
            yield tuple(qty - loss for qty, loss in zip(RESERVED, shortage, strict=True))

    units = list(deliveries(1))
    packs = list(deliveries(6))
    # The three minima can occur in different distributions.
    least = tuple(map(min, zip(*units, strict=True)))
    budget = sum(EQUAL)
    options = list(splits(budget, (budget,) * 3))

    def worst(costs):
        return min(gains(price, least, costs))

    feasible = [costs for costs in options if worst(costs) > 0]
    if not feasible:
        raise ValueError("No fixed split gives each household a gain in every distribution.")
    smallest = min(feasible, key=lambda c: (transfer(c), -worst(c), c))
    balanced = min(feasible, key=lambda c: (-worst(c), transfer(c), c))

    def score(costs):
        scenarios = [gains(price, counts, costs) for counts in units]
        minima = tuple(map(min, zip(*scenarios, strict=True)))
        if minima != gains(price, least, costs):
            raise ValueError("The observed and calculated minima differ.")
        return {
            "costs_minor": list(costs),
            "reassigned_minor": transfer(costs),
            "lowest_gain_by_household_minor": list(minima),
            "positive_for_everyone_individual_units": sum(min(row) > 0 for row in scenarios),
            "positive_for_everyone_six_unit_packs": sum(
                min(gains(price, row, costs)) > 0 for row in packs
            ),
        }

    def exposure(rows):
        """Enumerate possible counts given the public total and private booking limits."""
        observed = record["owner_reported_units"]
        if tuple(observed) not in rows:
            raise ValueError("The synthetic case must be a feasible delivery.")
        counts = [len(set(values)) for values in zip(*rows, strict=True)]
        known = [
            sum(row[index] == quantity for row in rows) for index, quantity in enumerate(observed)
        ]
        return {
            "possible_counts_per_household": counts,
            "remaining_distributions_if_one_actual_count_is_known": known,
        }

    return {
        "synthetic": True,
        "currency": "GBP",
        "reserved": list(RESERVED),
        "collected": record["collected"],
        "supplier_gain_minor": record["seller_gain_minor"],
        "direct_unit_minor": DIRECT,
        "group_unit_minor": price,
        "fixed_expenses_minor": budget,
        "fixed_cost_splits_tested": len(options),
        "splits_positive_in_every_distribution": len(feasible),
        "individual_unit_distributions": len(units),
        "six_unit_pack_distributions": len(packs),
        "individual_unit_disclosure": exposure(units),
        "six_unit_pack_disclosure": exposure(packs),
        "equal_costs": score(EQUAL),
        "least_money_reassigned": score(smallest),
        "largest_minimum_gain": score(balanced),
        "cases": [
            {
                "units": list(row),
                "whole_packs": row in packs,
                "equal_gains_minor": list(gains(price, row, EQUAL)),
                "least_reassignment_gains_minor": list(gains(price, row, smallest)),
                "balanced_gains_minor": list(gains(price, row, balanced)),
            }
            for row in units
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate(json.loads(args.record.read_text(encoding="utf-8-sig")))
    if args.check:
        reference = args.record.with_name("pickup-distribution.json")
        if result != json.loads(reference.read_text(encoding="utf-8-sig")):
            raise SystemExit("Pickup distribution results differ.")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
