"""Each buyer gets a fee from its own quantity and the same public terms."""

from dataclasses import replace
from itertools import product

import pytest

from humanai_coordination import market, sharing
from humanai_coordination.messages import Identity
from humanai_coordination.private_share import share


def group(size=3):
    keys = tuple(sorted(Identity.generate().public_key for _ in range(size)))
    return market.Round(
        "local",
        "diapers",
        "north",
        "GBP",
        100,
        Identity.generate().public_key,
        tuple(reversed(keys)),
        (Identity.generate().public_key,),
        market.Pickup("store", 200, 300, 1),
        market.CostPool(90, 6),
        tuple(reversed(keys)),
    )


@pytest.fixture(scope="module")
def role():
    return group()


def split(round_, quantities, unit=27, comparison=29):
    return [
        share(round_, key, quantity, sum(quantities), unit, comparison)
        for key, quantity in zip(round_.approval_keys, quantities, strict=True)
    ]


def test_local_buyer_reproduces_group_and_rounds_by_key(role):
    quantities = (24, 18, 30)
    for expense, fees in [
        (90, [30, 18, 42]),
        (89, [29, 18, 42]),
        (88, [29, 17, 42]),
        (105, [35, 23, 47]),
    ]:
        full = replace(role, pool=market.CostPool(expense, 6))
        assert split(full, quantities) == fees
        for key, q, fee in zip(role.approval_keys, quantities, fees, strict=True):
            local = replace(full, buyers=(key,))
            assert share(local, key, q, 72, 27, 29) == fee


def test_no_pool_has_no_fee(role):
    assert split(replace(role, pool=None), (24, 18, 30)) == [0, 0, 0]


@pytest.mark.parametrize(
    "q,total,unit,price,expense",
    [
        (6, 72, 27, 29, 90),  # All six units could go missing.
        (20, 72, 29, 29, 0),
        (20, 72, 30, 29, 0),
        (24, 72, 27, 29, 106),  # Only two pence remain for three people.
        (7, 72, 27, 29, 90),  # Equal net gains require a negative fee.
        (58, 72, 27, 29, 90),  # One fee would exceed the shared cost.
        (18, 30, 10, 29, 0),  # Too few units left for two other orders above six.
    ],
)
def test_unaffordable_or_impossible_split_is_refused(role, q, total, unit, price, expense):
    with pytest.raises(market.NoAffordablePlan):
        share(
            replace(role, pool=market.CostPool(expense, 6)),
            role.approval_keys[0],
            q,
            total,
            unit,
            price,
        )


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("bad", [0, -1, True, False, 3.0, "3", None])
def test_only_positive_bounded_whole_amounts(role, index, bad):
    args = [24, 72, 27, 29]
    args[index] = bad
    with pytest.raises(ValueError):
        share(role, role.approval_keys[0], *args)


@pytest.mark.parametrize(
    "args",
    [
        (10001, 72, 27, 29),
        (24, 10001, 27, 29),
        (24, 72, 10000001, 29),
        (24, 72, 27, 10000001),
        (1, 3, 1, 1),
        (24, 25, 27, 29),
    ],
)
def test_outside_protocol_ranges_even_without_sharing(role, args):
    with pytest.raises(ValueError):
        share(replace(role, pool=None), role.approval_keys[0], *args)


def test_requires_authorized_owner_and_three_pinned_households(role):
    a, b, _ = role.approval_keys
    for invalid in [group(2), replace(role, approval_keys=())]:
        with pytest.raises(ValueError):
            share(invalid, invalid.buyers[0], 24, 72, 27, 29)
    local = replace(role, buyers=(a,))
    for invalid in [b, role.coordinator, role.suppliers[0], True, None, "not a key"]:
        with pytest.raises(ValueError):
            share(local, invalid, 24, 72, 27, 29)
    with pytest.raises(ValueError):
        share(None, a, 24, 72, 27, 29)


def test_large_valid_round_and_one_penny_limit():
    cohort = group(100)
    fee = 100 * (10_000_000 - 1) - 1
    terms = replace(cohort, pool=market.CostPool(fee * 100, 0))
    assert split(terms, [100] * 100, 1, 10_000_000) == [fee] * 100
    with pytest.raises(market.NoAffordablePlan):
        split(replace(terms, pool=market.CostPool(fee * 100 + 1, 0)), [100] * 100, 1, 10_000_000)


def test_central_allocator_can_succeed_when_local_equal_savings_fail(role):
    # One buyer can keep at most 1p. The centralized allocator can cap this buyer.
    q = (8, 1, 6)
    round_ = replace(role, pool=market.CostPool(7, 0))
    needs = {
        k: dict(quantity=n, reference_unit_minor=29, max_unit_minor=28)
        for k, n in zip(round_.approval_keys, q, strict=True)
    }
    assert list(sharing.allocate(needs, 28, 7, 0).values()) == [4, 0, 3]
    with pytest.raises(market.NoAffordablePlan):
        split(round_, q, 28, 29)


def test_local_decisions_match_exhaustive_equal_savings_oracle(role):
    # Resolve the key tie before checking the nonnegative fee constraint.
    for cost, loss in product(range(10), range(3)):
        round_ = replace(role, pool=market.CostPool(cost, loss))
        fees = [row for row in product(range(cost + 1), repeat=3) if sum(row) == cost]
        for quantities in product(range(1, 5), repeat=3):
            gross = [2 * (q - loss) for q in quantities]
            feasible = []
            for candidate in fees:
                gains = [g - f for g, f in zip(gross, candidate, strict=True)]
                if (
                    min(gains) >= 1
                    and gains[0] >= gains[1] >= gains[2]
                    and gains[0] - gains[2] <= 1
                ):
                    feasible.append(list(candidate))
            if feasible:
                assert [split(round_, quantities)] == feasible
            else:
                with pytest.raises(market.NoAffordablePlan):
                    split(round_, quantities)


@pytest.mark.parametrize("rule", ["equal", "weighted"])
def test_alternatives_still_need_the_local_private_gain_check(role, rule):
    # The alternative is a proposed fee even if the public benchmark fails.
    key = role.approval_keys[1]
    fee = share(role, key, 18, 72, 27, 27, rule=rule)
    assert fee == (30 if rule == "equal" else 24)
    need = {"quantity": 18, "reference_unit_minor": 29}
    assert sharing.floor_gain(need, 27, 6) - fee <= 0
    with pytest.raises(market.NoAffordablePlan):
        share(role, key, 18, 72, 27, 27, rule="benchmark")
    with pytest.raises(market.NoAffordablePlan):
        share(role, key, 6, 72, 27, 29, rule=rule)
    with pytest.raises(ValueError):
        share(replace(role, pool=None), key, 18, 72, 27, 29, rule=rule)
    with pytest.raises(ValueError):
        share(role, key, 18, 72, True, 29, rule=rule)


@pytest.mark.parametrize(
    "expense, equal, weighted",
    [
        (90, [30, 30, 30], [30, 24, 36]),
        (91, [31, 30, 30], [31, 24, 36]),
        (92, [31, 31, 30], [31, 25, 36]),
        # Negative base adjustment uses floor division before assigning remainders.
        (70, [24, 23, 23], [24, 17, 29]),
        (71, [24, 24, 23], [24, 18, 29]),
    ],
)
def test_alternative_fee_rounding_uses_key_order(role, expense, equal, weighted):
    for rule, expected in [("equal", equal), ("weighted", weighted)]:
        fees = []
        for key, q in zip(role.approval_keys, (24, 18, 30), strict=True):
            local = replace(role, buyers=(key,), pool=market.CostPool(expense, 6))
            fees.append(share(local, key, q, 72, 27, 29, rule=rule))
        assert fees == expected and sum(fees) == expense


@pytest.mark.parametrize("q", [7, 58])
def test_weighted_share_must_be_within_expense(role, q):
    local = replace(role, pool=market.CostPool(2, 6))
    with pytest.raises(market.NoAffordablePlan):
        share(local, role.approval_keys[0], q, 72, 27, 29, rule="weighted")


@pytest.mark.parametrize("rule", ["", "Benchmark", "equal ", "invalid", 1, True, None, [], {}])
def test_unknown_rules_fail_even_without_an_expense(role, rule):
    for local in (role, replace(role, pool=None)):
        with pytest.raises(ValueError):
            share(local, role.approval_keys[0], 24, 72, 27, 29, rule=rule)
