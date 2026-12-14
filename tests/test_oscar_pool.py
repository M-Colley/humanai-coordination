"""Check the synthetic store protocol against all whole-penny splits of the common expense."""

import json
from itertools import product
from pathlib import Path


def test_store_split_maximizes_worst_household_gain_with_up_to_six_missed_units():
    trial = json.loads((Path(__file__).parents[1] / "research/oscar-pool.json").read_text())
    pool = trial["pool"]
    orders = (24, 18, 30)
    discount = 29 - trial["unit_price_minor"]
    expense = pool["expense_minor"]
    shortage = pool["shortfall_units"]
    assert (discount, expense, shortage) == (2, 90, 6)

    # Include smaller shortfalls and full collection as well as the signed total.
    gross = [
        tuple((ordered - missed) * discount for ordered, missed in zip(orders, row, strict=True))
        for row in product(range(shortage + 1), repeat=3)
        if sum(row) <= shortage
    ]
    assert len(gross) == 84
    splits = [
        (first, second, expense - first - second)
        for first, second in product(range(expense + 1), repeat=2)
        if first + second <= expense
    ]
    assert len(splits) == 4186

    def worst(shares):
        return min(
            saving - fee for gains in gross for saving, fee in zip(gains, shares, strict=True)
        )

    scores = {shares: worst(shares) for shares in splits}
    optimum = max(scores.values())
    assert optimum == 6
    assert [shares for shares in splits if scores[shares] == optimum] == [
        tuple(pool["shares_minor"])
    ]
    assert scores[30, 30, 30] == -6
