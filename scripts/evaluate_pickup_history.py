"""Enumerate the cost of using a past pickup when conditions repeat or change."""

import argparse
import json
from itertools import product
from pathlib import Path

from humanai_coordination.experience import replay
from humanai_coordination.pickup import buyer_limit

# Each scenario specifies units received, extra trip cost and item surcharge in pence.
CASES = {
    "ordinary": (24, 30, 0),
    "expensive": (24, 90, 0),
    "partial": (12, 30, 0),
    "missed": (0, 30, 0),
    "surcharge": (24, 30, 48),
}
PRICES = (24, 25, 26, 27, 28)


def _remember(label, limit):
    received, trip, surcharge = CASES[label]
    paid = received * 26 + surcharge
    report = {
        "quantity": 24,
        "reference_unit_minor": 29,
        "owner_limit_minor": 28,
        "max_unit_minor": limit,
        "extra_pickup_minor": 30,
        "minimum_gain_minor": 1,
    }
    prior = {
        "observed_at": "2026-01-01T12:00:00+00:00",
        "reserved": 24,
        "received": received,
        "quoted_unit_minor": 26,
        "paid_minor": paid,
        "extra_minor": trip,
        "net_vs_reference_minor": received * 29 - paid - trip,
    }
    return replay(report, [prior])["adjusted_cap_minor"]


def _score(rows):
    return {
        "offers": len(rows),
        "accepted": sum(accepted for accepted, _ in rows),
        "accepted_losses": sum(accepted and value < 0 for accepted, value in rows),
        "missed_gains": sum(not accepted and value > 0 for accepted, value in rows),
        "sum_net_minor": sum(value for accepted, value in rows if accepted),
        "regret_minor": sum(max(value, 0) - value * int(accepted) for accepted, value in rows),
    }


def evaluate():
    base = buyer_limit(24, 29, 28, 30)
    limits = {label: _remember(label, base) for label in CASES}
    output = {
        "synthetic": True,
        "currency": "GBP",
        "prices": PRICES,
        "cases": CASES,
        "no_history_limit": base,
        "one_prior_limits": limits,
    }
    for repeat, label in ((True, "same_conditions"), (False, "changed_conditions")):
        choices = {"no_history": [], "one_prior": []}
        for previous, current, price in product(CASES, CASES, PRICES):
            if (previous == current) != repeat:
                continue
            received, trip, surcharge = CASES[current]
            net = received * (29 - price) - trip - surcharge
            cap = limits[previous]
            choices["no_history"].append((price <= base, net))
            choices["one_prior"].append((cap is not None and price <= cap, net))
        output[label] = {key: _score(rows) for key, rows in choices.items()}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    report = json.dumps(evaluate(), indent=2)
    if parser.parse_args().check:
        path = Path(__file__).resolve().parents[1] / "research" / "pickup-history.json"
        if json.loads(report) != json.loads(path.read_text(encoding="utf-8")):
            raise ValueError("Pickup history results changed.")
    print(report)


if __name__ == "__main__":
    main()
