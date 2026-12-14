"""Read a private, revision-bound view of usable counts on the owner's vault worker."""

from dataclasses import dataclass
from datetime import UTC, date, datetime

from . import household, market, outcomes, twin
from .owner_source import StockNotes


@dataclass(frozen=True)
class Tally:
    uid: str
    day: date
    on_hand: int
    restocked: int
    pickup: bool


@dataclass(frozen=True)
class Book:
    sku: str
    revision: str
    rows: tuple[Tally, ...]


class BookChanged(ValueError):
    """The displayed selection no longer matches this vault."""


def _check(source, book):
    if source.executor.submit(source.vault.revision).result() != book.revision:
        raise BookChanged("The vault changed. Scan again to review current counts.")


def _read(vault, sku):
    market._slug(sku, "inventory item")
    cutoff = datetime.now(UTC)
    revision = vault.revision()
    rows = []
    offset = 0
    while True:
        page = vault.records_page(offset, limit=100)
        if page.revision != revision:
            raise ValueError("The vault changed. Scan again.")
        for record in page.rows:
            try:
                count = twin._count(record, sku, cutoff)
            except (ValueError, KeyError, TypeError, OverflowError):
                # Private, unmatched and malformed entries are all omitted.
                continue
            rows.append(
                Tally(
                    record["id"],
                    count.date,
                    count.on_hand,
                    count.restocked,
                    outcomes._FEATURE in record.get("features", {}),
                )
            )
        offset += len(page.rows)
        if offset >= page.total:
            break
    rows.sort(key=lambda r: r.day)
    with vault.guard_revision(revision):
        return Book(sku, revision, tuple(rows))


def read(source, sku):
    """Scan encrypted pages on explicit request. Only return matching count fields."""
    return source.executor.submit(_read, source.vault, sku).result()


def select(source, sku, book, indices):
    """Return a separate source bound to the reviewed series in chronological order."""
    _check(source, book)
    if not indices or any(type(i) is not int or not 0 <= i < len(book.rows) for i in indices):
        raise ValueError("Select stock counts in the current list.")
    if book.sku != sku:
        raise ValueError("Check the item and scan again.")
    rows = [book.rows[i] for i in sorted(indices)]
    days = {row.day for row in rows}
    if any(rows[0].day <= row.day <= rows[-1].day and row.day not in days for row in book.rows):
        raise ValueError("Include each visible date between the first and last selected counts.")
    inventory = household.Inventory(
        sku,
        tuple(
            household.StockCount(
                row.day, row.on_hand, 0 if i == 0 and row.pickup else row.restocked
            )
            for i, row in enumerate(rows)
        ),
    )
    intervals, _ = household._sample(inventory)
    if (
        len(intervals) < household._MIN_INTERVALS
        or sum(i[0] for i in intervals) < household._MIN_OBSERVED_DAYS
    ):
        raise ValueError(
            "Choose at least three usable intervals covering seven days. Empty stock excludes an interval."
        )
    if (datetime.now(UTC).date() - rows[-1].day).days > household._MAX_TALLY_AGE_DAYS:
        raise ValueError("Include a count from the last two days or add a current count.")
    _check(source, book)
    return StockNotes(
        source.executor,
        source.vault,
        tuple(r.uid for r in rows),
        selection_revision=book.revision,
    )


def add(source, sku, book, day, on_hand, restocked):
    """Save a manually confirmed recall-only count against the displayed vault revision."""
    from aitwin.capture import observation
    from aitwin.vault import VaultError

    _check(source, book)
    count = household.StockCount(day, on_hand, restocked)
    if book.sku != sku or day > datetime.now(UTC).date():
        raise ValueError("Check the item and use today's UTC date or an earlier date.")
    if any(row.day == day for row in book.rows):
        raise ValueError("A count already exists for this date. Review it in Twin.")
    previous = [r for r in book.rows if r.day < day]
    following = [r for r in book.rows if r.day > day]
    if not previous and restocked:
        raise ValueError("Enter zero restocking for the first count. Add earlier counts first.")
    if previous and all(
        on_hand > r.on_hand + restocked for r in previous if r.day == previous[-1].day
    ):
        raise ValueError(
            "The rise since your previous count exceeds the additions. Check the figures."
        )
    if following and all(
        r.on_hand > on_hand + r.restocked for r in following if r.day == following[0].day
    ):
        raise ValueError(
            "The rise to the next count exceeds recorded additions. Check both dates."
        )
    entry = observation(
        f"On hand {count.on_hand} restocked {count.restocked}",
        tags=["stock-count", sku],
        uses=["recall"],
        occurred_at=f"{day}T00:00:00+00:00",
    )
    try:
        source.executor.submit(
            source.vault.add_checked, entry, expected=[], expected_revision=book.revision
        ).result()
    except VaultError as exc:
        raise BookChanged("Cannot confirm the current vault. Scan again before saving.") from exc
    try:
        return read(source, sku)
    except Exception as exc:
        raise BookChanged("Count saved. Scan again to refresh the list.") from exc
