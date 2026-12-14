"""Evaluate the synthetic buying group against comparable direct orders."""

import argparse
import json
from fractions import Fraction
from itertools import product

from humanai_coordination.market import Round, Supply

if __package__:
    from .verify_agent_exchange import _BUYER_TERMS, _ITEM, _SUPPLIER_POLICIES
else:
    from verify_agent_exchange import _BUYER_TERMS, _ITEM, _SUPPLIER_POLICIES


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def _quotes(round_, supplies, quantity):
    for seller, supply in enumerate(supplies):
        try:
            unit_price = supply.price(round_, quantity)
        except ValueError:
            continue
        yield seller, unit_price


def _direct_orders(round_, quantities, supplies):
    options = [tuple(_quotes(round_, supplies, quantity)) for quantity in quantities]
    best = None
    for assignment in product(*options):
        purchased = [0] * len(supplies)
        for quantity, (seller, _) in zip(quantities, assignment, strict=True):
            purchased[seller] += quantity
        if any(units > supply.stock for units, supply in zip(purchased, supplies, strict=True)):
            continue
        total = sum(q * price for q, (_, price) in zip(quantities, assignment, strict=True))
        if best is None or total < best[0]:
            best = total, assignment
    if best is None:
        raise ValueError(
            "The suppliers cannot fill comparable direct orders for every household."
        )
    return best[1]


def _seller_result(supply, seller, direct, pooled, handling_minor):
    costs = [
        (sum(units * (price - supply.unit_cost_minor) for units, price in orders), len(orders))
        for orders in (direct, pooled)
    ]
    (gross_direct, orders_direct), (gross_pooled, orders_pooled) = costs
    order_reduction = orders_direct - orders_pooled
    gross_change = gross_pooled - gross_direct
    break_even = Fraction(-gross_change, order_reduction) if order_reduction else None
    return {
        "seller": seller,
        "direct_orders": orders_direct,
        "pooled_orders": orders_pooled,
        "direct_units": sum(units for units, _ in direct),
        "pooled_units": sum(units for units, _ in pooled),
        "direct_gross_margin_minor": gross_direct,
        "pooled_gross_margin_minor": gross_pooled,
        "gross_margin_change_minor": gross_change,
        "direct_surplus_minor": gross_direct - orders_direct * handling_minor,
        "pooled_surplus_minor": gross_pooled - orders_pooled * handling_minor,
        "surplus_change_minor": gross_change + order_reduction * handling_minor,
        "orders_avoided": order_reduction,
        "break_even_handling_minor": (
            {"numerator": break_even.numerator, "denominator": break_even.denominator}
            if break_even is not None
            else None
        ),
    }


def evaluate(
    round_, quantities, supplies, *, direct_pickup_minor, pooled_pickup_minor, handling_minor
):
    """Compare matched quantities and terms for two or three synthetic households."""
    quantities = tuple(quantities)
    supplies = tuple(supplies)
    direct_pickup_minor = tuple(direct_pickup_minor)
    pooled_pickup_minor = tuple(pooled_pickup_minor)
    if not 2 <= len(quantities) <= 3 or not all(_integer(q, 1) for q in quantities):
        raise ValueError("Use positive whole-unit quantities for two or three households.")
    if len(supplies) != len(round_.suppliers):
        raise ValueError("Specify one supply policy per supplier in round order.")
    for pickup in (direct_pickup_minor, pooled_pickup_minor):
        if len(pickup) != len(quantities) or not all(map(_integer, pickup)):
            raise ValueError(
                "Specify one nonnegative integer pickup cost per household and route."
            )
    if not _integer(handling_minor):
        raise ValueError("Specify a nonnegative integer supplier handling cost per order.")
    direct = _direct_orders(round_, quantities, supplies)
    units = sum(quantities)
    pool_offers = tuple(_quotes(round_, supplies, units))
    if not pool_offers:
        raise ValueError("No comparable supplier can fill the combined order.")
    winner, pooled_price = min(
        pool_offers, key=lambda offer: (offer[1], round_.suppliers[offer[0]])
    )
    buyers = []
    orders_by_seller = [[] for _ in supplies]
    for q, (seller, direct_price), direct_pickup, pooled_pickup in zip(
        quantities, direct, direct_pickup_minor, pooled_pickup_minor, strict=True
    ):
        orders_by_seller[seller].append((q, direct_price))
        saving = q * (direct_price - pooled_price)
        buyers.append(
            {
                "units": q,
                "direct_seller": seller,
                "direct_unit_minor": direct_price,
                "pooled_unit_minor": pooled_price,
                "direct_pickup_minor": direct_pickup,
                "pooled_pickup_minor": pooled_pickup,
                "direct_total_minor": q * direct_price + direct_pickup,
                "pooled_total_minor": q * pooled_price + pooled_pickup,
                "net_benefit_minor": saving + direct_pickup - pooled_pickup,
                "break_even_extra_pickup_minor": saving,
            }
        )
    sellers = [
        _seller_result(
            supply,
            seller,
            orders_by_seller[seller],
            [(units, pooled_price)] if seller == winner else [],
            handling_minor,
        )
        for seller, supply in enumerate(supplies)
    ]
    buyer_gains = [buyer["net_benefit_minor"] for buyer in buyers]
    seller_gains = [seller["surplus_change_minor"] for seller in sellers]
    all_gains = buyer_gains + seller_gains
    return {
        "currency": round_.currency,
        "units": units,
        "pooled_seller": winner,
        "handling_per_order_minor": handling_minor,
        "households": buyers,
        "suppliers": sellers,
        "household_net_benefit_minor": sum(buyer_gains),
        "minimum_household_net_benefit_minor": min(buyer_gains),
        "total_surplus_change_minor": sum(all_gains),
        "no_participant_loses": min(all_gains) >= 0,
        "pareto_improvement": min(all_gains) >= 0 and max(all_gains) > 0,
        "mutual_improvement": min(buyer_gains) > 0
        and seller_gains[winner] > 0
        and min(seller_gains) >= 0,
    }


def evaluate_demo(
    *, direct_pickup_minor=(0, 0, 0), pooled_pickup_minor=(0, 0, 0), handling_minor=0
):
    """Run the exchange fixture with explicit synthetic costs in pence."""
    round_ = Round(
        "welfare-demo",
        **_ITEM,
        expires_at=2**53 - 1,
        coordinator="00" * 32,
        buyers=(),
        suppliers=("01" * 32, "02" * 32),
    )
    quantities = tuple(quantity for quantity, _, _ in _BUYER_TERMS)
    supplies = tuple(
        Supply(
            **_ITEM, stock=stock, unit_cost_minor=cost, minimum_margin_minor=margin, tiers=tiers
        )
        for stock, cost, margin, tiers in _SUPPLIER_POLICIES
    )
    result = evaluate(
        round_,
        quantities,
        supplies,
        direct_pickup_minor=direct_pickup_minor,
        pooled_pickup_minor=pooled_pickup_minor,
        handling_minor=handling_minor,
    )
    if any(
        row["pooled_unit_minor"] > cap
        for row, (_, _, cap) in zip(result["households"], _BUYER_TERMS, strict=True)
    ):
        raise ValueError("The pooled offer exceeds an owner's approved price cap.")
    return result


def _check(scenarios):
    low, neutral, high = scenarios
    households = low["households"]
    seller_changes = [row["suppliers"][0]["surplus_change_minor"] for row in scenarios]
    other = low["suppliers"][1]
    checks = {
        "matched order quantity": (low["units"], 72),
        "direct prices": ([row["direct_unit_minor"] for row in households], [29] * 3),
        "pooled prices": ([row["pooled_unit_minor"] for row in households], [25] * 3),
        "minimum household benefit": (low["minimum_household_net_benefit_minor"], 72),
        "total household benefit": (low["household_net_benefit_minor"], 288),
        "other supplier's direct and pooled units": (
            (other["direct_units"], other["pooled_units"]),
            (0, 0),
        ),
        "winning supplier changes at 0p, 144p and 180p handling": (seller_changes, [-288, 0, 72]),
        "winning supplier break-even": (
            low["suppliers"][0]["break_even_handling_minor"],
            {"numerator": 144, "denominator": 1},
        ),
        "classification at break-even": (
            (neutral["pareto_improvement"], neutral["mutual_improvement"]),
            (True, False),
        ),
        "mutual improvement at 180p handling": (high["mutual_improvement"], True),
    }
    for metric, (actual, expected) in checks.items():
        if actual != expected:
            raise ValueError(
                f"Welfare check failed for {metric}. Expected {expected}, found {actual}."
            )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the synthetic example")
    args = parser.parse_args(argv)
    scenarios = [evaluate_demo(handling_minor=handling) for handling in (0, 144, 180)]
    if args.check:
        _check(scenarios)
    print(
        json.dumps(
            {
                "synthetic": True,
                "baseline_assumption": "Each household buys the same units directly under the same terms. "
                "The direct allocation minimizes item cost under concurrent stock constraints. "
                "The exchange applies owner price caps to the pooled offer.",
                "pickup_cost_assumption": "Both routes cost zero for each household in these scenarios.",
                "scenarios": scenarios,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
