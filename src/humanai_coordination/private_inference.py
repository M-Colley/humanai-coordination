"""Estimate demand disclosure from the group total and accepted public fee rules."""

from . import market, private_sum


def bounds(
    round_: market.Round,
    owner_key: str,
    total: int,
    unit_minor: int | None,
    comparison_minor: int,
    rules: tuple[str, ...],
) -> list[int] | None:
    """Return the inclusive feasible quantity interval or None for inconsistent terms.

    Assume honest households using private_share.share. Count every passed rule,
    even when the group selected a different rule. An empty tuple uses the public
    total alone and allows an unknown quote. Private prices, rejected options and
    side information can further narrow the range.
    """
    if not isinstance(round_, market.Round):
        raise ValueError("Supply a validated round.")
    keys = round_.approval_keys
    count = len(keys)
    if count < 3 or market._key(owner_key) not in keys or owner_key not in round_.buyers:
        raise ValueError("Use an invited buyer and at least three pinned households.")
    if (
        type(rules) is not tuple
        or any(type(r) is not str or r not in private_sum.RULES for r in rules)
        or len(set(rules)) != len(rules)
    ):
        raise ValueError("Supply a tuple of distinct passed fee rules.")
    market._integer(total, 1, market._MAX_UNITS, "group quantity")
    market._integer(comparison_minor, 2, market._MAX_UNIT_MINOR, "public comparison price")
    if rules or unit_minor is not None:
        market._integer(unit_minor, 1, market._MAX_UNIT_MINOR, "quoted unit price")
    pool = round_.pool
    if pool is None and any(r != "benchmark" for r in rules):
        raise ValueError("Alternative fee rules require a shared expense.")
    if total < count:
        return None
    if not rules or pool is None:
        return [1, total - count + 1]

    loss, expense = pool.shortfall_units, pool.expense_minor
    margin = comparison_minor - unit_minor
    level, extra = divmod((total - count * loss) * margin - expense, count)
    if "benchmark" in rules and (margin <= 0 or level < 1):
        return None
    base, remainder = divmod(expense - total, count)
    lower, upper = [], []
    for rank in range(count):
        # Equal fees impose only the common planned shortfall constraint.
        lo, hi = loss + 1, total - (count - 1) * (loss + 1)
        if "benchmark" in rules:
            # 0 <= (q - loss) * margin - gain <= expense.
            gain = level + int(rank < extra)
            lo = max(lo, loss + (gain + margin - 1) // margin)
            hi = min(hi, loss + (expense + gain) // margin)
        if "weighted" in rules:
            # 0 <= q + offset <= expense. The offset can be negative.
            offset = base + int(rank < remainder)
            lo = max(lo, -offset)
            hi = min(hi, expense - offset)
        if lo > hi:
            return None
        lower.append(lo)
        upper.append(hi)

    # Sums of integer intervals cover every integer between their endpoint sums.
    i = keys.index(owner_key)
    lo = max(lower[i], total - (sum(upper) - upper[i]))
    hi = min(upper[i], total - (sum(lower) - lower[i]))
    return [lo, hi] if lo <= hi else None
