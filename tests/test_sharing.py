"""Check the robust expense split against every outcome of small pickup rounds."""

from itertools import product

import pytest

from humanai_coordination.sharing import allocate, floor_gain


def _need(quantity, reference=29):
    return {
        "quantity": quantity,
        "reference_unit_minor": reference,
        "max_unit_minor": reference - 1,
    }


def test_shop_rehearsal_protects_every_household_at_each_distribution():
    needs = {key: _need(q) for key, q in zip("abc", (24, 18, 30), strict=True)}
    shares = allocate(needs, unit_minor=27, expense_minor=90, shortfall_units=6)
    assert shares == {"a": 30, "b": 18, "c": 42}
    for key, need in needs.items():
        assert floor_gain(need, 27, 6) - shares[key] == 6
    assert allocate(needs, 27, 105, 6) == {"a": 35, "b": 23, "c": 47}
    assert allocate(needs, 27, 106, 6) is None


def test_one_negative_outcome_or_one_price_veto_prevents_a_split():
    needs = {"a": _need(30), "b": _need(6)}
    assert allocate(needs, 27, 0, 6) is None
    assert allocate(needs, 27, 0, 5) == {"a": 0, "b": 0}
    needs["a"]["max_unit_minor"] = 26
    assert allocate(needs, 27, 0, 5) is None
    assert allocate(needs, 26, 0, 5) == {"a": 0, "b": 0}


def test_smallest_gross_gain_caps_one_household_and_lexical_key_breaks_tie():
    # One buyer can gain at most 1p. The other two can retain 7p between them.
    needs = {"c": _need(6), "a": _need(8), "b": _need(1)}
    expected = {"a": 4, "b": 0, "c": 3}
    assert allocate(needs, 28, 7, 0) == expected
    assert allocate(dict(reversed(needs.items())), 28, 7, 0) == expected


def test_large_round_has_an_exact_single_penny_boundary():
    needs = {f"buyer-{i}": _need(100, 10_000_000) for i in range(100)}
    largest_share = 100 * (10_000_000 - 1) - 1
    assert allocate(needs, 1, largest_share * 100, 0) == dict.fromkeys(needs, largest_share)
    assert allocate(needs, 1, largest_share * 100 + 1, 0) is None
    assert allocate(needs, 1, 100_000_000_000, 0) is None


def _oracle(quantities, margins, shortfall):
    # Any positive guarantee requires a gain even at full collection. Thus these
    # finite ranges contain every feasible fee vector, including zero fees.
    possible_fees = [range(q * m) for q, m in zip(quantities, margins, strict=True)]
    outcomes = [
        tuple((q - d) * m for q, d, m in zip(quantities, lost, margins, strict=True))
        for lost in product(*(range(q + 1) for q in quantities))
        if sum(lost) <= shortfall
    ]
    best = {}
    for fees in product(*possible_fees):
        gains = tuple(min(row[i] for row in outcomes) - fee for i, fee in enumerate(fees))
        if min(gains) <= 0:
            continue
        score = tuple(sorted(gains)), gains
        expense = sum(fees)
        if expense not in best or score > best[expense][0]:
            best[expense] = score, fees
    return {expense: dict(zip("abc", fees, strict=True)) for expense, (_, fees) in best.items()}


def test_every_small_split_matches_exhaustive_worst_case_leximin_optimum():
    for quantities in product(range(1, 4), repeat=3):
        for margins in product((1, 2), repeat=3):
            needs = {
                key: _need(q, 10 + m)
                for key, q, m in zip("abc", quantities, margins, strict=True)
            }
            for loss in range(3):
                expected = _oracle(quantities, margins, loss)
                for expense in range(20):
                    assert allocate(needs, 10, expense, loss) == expected.get(expense), (
                        quantities,
                        margins,
                        loss,
                        expense,
                    )


@pytest.mark.parametrize("invalid", [True, False, 1.5, -1, "1", None])
def test_requires_whole_nonnegative_costs_and_shortfalls(invalid):
    needs = {"a": _need(12), "b": _need(18)}
    with pytest.raises(ValueError):
        allocate(needs, 27, invalid, 1)
    with pytest.raises(ValueError):
        allocate(needs, 27, 1, invalid)
    with pytest.raises(ValueError):
        allocate(needs, invalid, 1, 1)
    with pytest.raises(ValueError):
        allocate({"a": _need(12), "b": _need(invalid)}, 27, 1, 1)


def test_pre_expense_floor_accounts_for_margin_direction_and_ignores_extra_fields():
    need = {"quantity": 6, "reference_unit_minor": 29, "unused": None}
    assert floor_gain(need, 27, 1) == 10
    assert floor_gain(need, 27, 12) == 0
    assert floor_gain(need, 29, 1) == 0
    assert floor_gain(need, 30, 1) == -6


@pytest.mark.parametrize("malformed", [None, {}, {"a": None}, {"a": {}}, {1: _need(6)}])
def test_invalid_household_needs_cannot_share_an_expense(malformed):
    with pytest.raises(ValueError):
        allocate(malformed, 27, 1, 1)
