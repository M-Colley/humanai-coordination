"""Owner-selected stock note discovery and date range integrity."""

from datetime import UTC, datetime, timedelta

import pytest

from humanai_coordination import stock_book
from humanai_coordination.owner_source import stock_notes
from humanai_coordination.pickup_practice import practice_owner

pytest.importorskip("aitwin")
from aitwin.capture import observation
from aitwin.vault import Vault

TODAY = datetime(2026, 12, 14, tzinfo=UTC).date()
SKU = "diapers-size-4"
PASSWORD = "private test passphrase"


def note(sku=SKU, uses=("recall",), *, description="On hand 47 restocked 12", days=12):
    return observation(
        description,
        tags=["stock-count", sku],
        uses=list(uses),
        occurred_at=f"{TODAY - timedelta(days=days)}T00:00:00+00:00",
    )


@pytest.fixture
def stock_clock(monkeypatch):
    # Keep the boundary between today's and tomorrow's counts fixed across UTC midnight.
    class StockClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.combine(TODAY, cls.min.time(), tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(stock_book, "datetime", StockClock)


def test_discovery_filters_private_notes_across_pages_and_sorts_by_day(tmp_path, stock_clock):
    path = tmp_path / "stock.vault"
    with Vault.create(path, PASSWORD) as vault:
        first = vault.add(note(description="On hand 50 restocked 0", days=16))
        vault.add_many(note("secret-other-item") for _ in range(202))
        vault.add(note(uses=("create",)))
        vault.add(note(description="private event"))
        vault.add(note(days=-1))
        last = vault.add(note(days=3))
        middle = vault.add(note())
        newest = vault.add(note(days=0))
    with stock_notes(path, (), PASSWORD) as source:
        book = stock_book.read(source, SKU)
        assert tuple(t.uid for t in book.rows) == (first, middle, last, newest)
        assert "private event" not in repr(book)
        assert "secret-other-item" not in repr(book)
        assert [r.restocked for r in book.rows] == [0, 12, 12, 12]
        with pytest.raises(ValueError):
            stock_book.select(source, SKU, book, (0, 2))
        with pytest.raises(ValueError):
            stock_book.select(source, SKU, book, (1, 2))
        with pytest.raises(ValueError):
            stock_book.select(source, "other-item", book, (0, 1, 2))
        assert stock_book.select(source, SKU, book, (2, 0, 3, 1)).ids == (
            first,
            middle,
            last,
            newest,
        )


def test_add_checks_revision_and_duplicate_days_and_requires_selection(tmp_path, stock_clock):
    path = tmp_path / "stock.vault"
    with Vault.create(path, PASSWORD):
        pass
    with stock_notes(path, (), PASSWORD) as source:
        blank = stock_book.read(source, SKU)
        for day, hand, restocked in (
            (TODAY, -1, 0),
            (TODAY + timedelta(days=1), 5, 0),
            (TODAY, True, 3),
        ):
            with pytest.raises(ValueError):
                stock_book.add(source, SKU, blank, day, hand, restocked)
        with pytest.raises(ValueError, match="zero"):
            stock_book.add(source, SKU, blank, TODAY, 6, 2)
        book = stock_book.add(source, SKU, blank, TODAY, 6, 0)
        with pytest.raises(ValueError, match="rise"):
            stock_book.add(source, SKU, book, TODAY - timedelta(days=1), 5, 0)
        assert source.ids == ()
        assert len(book.rows) == 1
        assert book.rows[0].day == TODAY and book.rows[0].on_hand == 6
        with pytest.raises(ValueError):
            stock_book.add(source, SKU, blank, TODAY - timedelta(days=1), 5, 0)
        with pytest.raises(ValueError):
            stock_book.add(source, SKU, book, TODAY, 6, 0)
        assert stock_book.read(source, SKU) == book
    with Vault.open(path, PASSWORD) as vault:
        saved = vault.get(book.rows[0].uid)
        assert saved["description"] == "On hand 6 restocked 0"
        assert saved["uses"] == ["recall"]


def test_selection_binds_vault_through_preview_and_publication(tmp_path):
    with practice_owner(tmp_path, encrypted=True, pool=True) as owner:
        source = owner.source
        book = stock_book.read(source, SKU)
        indices = tuple(range(4))
        for invalid in [(), (-1,), (0, 0), (4,), (3,), (False,), (0, 2, 3)]:
            with pytest.raises(ValueError):
                stock_book.select(source, SKU, book, invalid)
        selected = stock_book.select(source, SKU, book, indices)
        assert selected.ids == source.ids
        args = owner.round, owner.identity
        preview = selected.preview(*args, owner.forecast_options)
        assert preview["quantity"] == 24
        source.executor.submit(source.vault.add, note("other-item")).result()
        with pytest.raises(ValueError):
            stock_book.select(source, SKU, book, indices)
        with pytest.raises(ValueError):
            selected.preview(*args, owner.forecast_options)
        with pytest.raises(ValueError):
            selected.publish(
                *args, owner.need_path, preview["preview_id"], owner.forecast_options
            )
        assert not owner.need_path.exists()
