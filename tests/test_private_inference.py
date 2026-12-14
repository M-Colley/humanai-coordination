"""Check disclosure diagnostics against integer splits and actual local fee checks."""

from dataclasses import replace
from itertools import combinations, product

import pytest

from humanai_coordination import market, private_sum
from humanai_coordination.messages import Identity
from humanai_coordination.private_inference import bounds
from humanai_coordination.private_share import share


def group(n):
    keys = tuple(Identity.generate().public_key for _ in range(n))
    return market.Round(
        "g1",
        "diapers",
        "north",
        "GBP",
        200,
        Identity.generate().public_key,
        keys,
        (Identity.generate().public_key,),
        market.Pickup("store", 250, 450, 1),
        market.CostPool(3, 0),
        approval_keys=keys,
    )


@pytest.fixture(scope="module")
def role():
    return group(3)


def test_passing_benchmark_can_reveal_every_household_quantity(role):
    for key in role.approval_keys:
        local = replace(role, buyers=(key,))
        assert bounds(local, key, 30, None, 100, ()) == [1, 28]
        assert bounds(local, key, 30, 90, 100, ("equal",)) == [1, 28]
        assert bounds(local, key, 30, 90, 100, ("benchmark",)) == [10, 10]
        assert bounds(local, key, 30, 90, 100, private_sum.RULES) == [10, 10]


def test_shortfall_is_observable_only_with_a_passed_rule(role):
    local = replace(role, pool=market.CostPool(100, 2))
    key = local.buyers[0]
    assert bounds(local, key, 8, 90, 100, ()) == [1, 6]
    assert bounds(local, key, 8, 90, 100, ("equal",)) is None
    assert bounds(local, key, 9, 90, 100, ("equal",)) == [3, 3]
    assert bounds(local, key, 2, 90, 100, ()) is None


def test_no_pool_and_largest_roster():
    role = group(100)
    key = role.buyers[0]
    assert bounds(role, key, 10_000, 1, 10_000_000, private_sum.RULES) == [100, 100]
    plain = replace(role, pool=None)
    assert bounds(plain, key, 10_000, 100, 90, ("benchmark",)) == [1, 9901]
    with pytest.raises(ValueError):
        bounds(plain, key, 10_000, 100, 90, ("weighted",))


def valid_rules(role, key, quantity, total, unit, comparison):
    valid = set()
    for rule in private_sum.RULES:
        try:
            share(role, key, quantity, total, unit, comparison, rule=rule)
        except market.NoAffordablePlan:
            continue
        valid.add(rule)
    return valid


def test_all_subsets_match_exhaustive_three_owner_splits(role):
    subsets = [
        rules
        for n in range(len(private_sum.RULES) + 1)
        for rules in combinations(private_sum.RULES, n)
    ]
    keys = role.approval_keys
    for expense, loss in product((0, 1, 2, 3, 5, 10, 24), range(3)):
        current = replace(role, pool=market.CostPool(expense, loss))
        for total, comparison in product(range(3, 14), (2, 3, 4, 5, 11)):
            # Cache each household's actual fee decisions across repeated candidate splits.
            valid = [
                {
                    q: valid_rules(current, key, q, total, 3, comparison)
                    for q in range(1, total - 1)
                }
                for key in keys
            ]
            feasible = {rules: [set(), set(), set()] for rules in subsets}
            for a in range(1, total - 1):
                for b in range(1, total - a):
                    c = total - a - b
                    common = valid[0][a] & valid[1][b] & valid[2][c]
                    for rules in subsets:
                        if common.issuperset(rules):
                            for slot, q in zip(feasible[rules], (a, b, c), strict=True):
                                slot.add(q)
            for rules, slots in feasible.items():
                for key, possible in zip(keys, slots, strict=True):
                    result = bounds(current, key, total, 3, comparison, rules)
                    if possible:
                        assert result == [min(possible), max(possible)]
                        assert set(range(result[0], result[1] + 1)) == possible
                    else:
                        assert result is None


@pytest.mark.parametrize("rules", [None, [], "equal", ("equal", "equal"), ("invalid",), ([],)])
def test_bad_rules(role, rules):
    with pytest.raises(ValueError):
        bounds(role, role.buyers[0], 30, 90, 100, rules)


@pytest.mark.parametrize(
    "total, unit, comparison",
    [(True, 90, 100), (10001, 90, 100), (30, None, 100), (30, True, 100), (30, 90, 1)],
)
def test_bad_amounts(role, total, unit, comparison):
    with pytest.raises(ValueError):
        bounds(role, role.buyers[0], total, unit, comparison, ("equal",))


def test_requires_a_pinned_owner(role):
    a, b, _ = role.buyers
    with pytest.raises(ValueError):
        bounds(replace(role, buyers=(a,)), b, 30, 90, 100, ())
    with pytest.raises(ValueError):
        bounds(replace(role, approval_keys=()), a, 30, 90, 100, ())
