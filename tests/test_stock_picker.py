"""Exercise the local stock picker and the owner's choices before forecasting."""

import threading
from datetime import UTC, date, datetime, timedelta
from time import monotonic, sleep

import pytest

from humanai_coordination import stock_book, stock_picker
from humanai_coordination.owner_source import stock_notes

SKU = "diapers-size-4"
PASSWORD = "synthetic counts only"


def finish(root, ui):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        root.update()
        if ui.pending is None:
            return
        sleep(0.01)
    pytest.fail("Stock picker did not finish.")


def enter(ui, key, value):
    entry = ui.entries[key]
    entry.delete(0, "end")
    entry.insert(0, value)


@pytest.mark.parametrize("action", ["choose", "save"])
def test_revoke_during_selection_clears_the_stale_view(root, tmp_path, action):
    Vault = pytest.importorskip("aitwin.vault").Vault
    path = tmp_path / "inventory.vault"
    with Vault.create(path, PASSWORD):
        pass
    with stock_notes(path, (), PASSWORD) as source:
        book = stock_book.read(source, SKU)
        stock_book.add(source, SKU, book, date(2026, 1, 7), 30, 0)
        ui = stock_picker.StockPicker(root, source, SKU)
        ui.scan_button.invoke()
        finish(root, ui)
        ui.all_button.invoke()
        root.update()
        with Vault.open(path, PASSWORD) as vault:
            vault.withdraw([ui.book.rows[0].uid], revision=vault.revision(), use="recall")
        enter(ui, "day", "2026-01-08")
        enter(ui, "on_hand", "22")
        enter(ui, "restocked", "0")
        getattr(ui, action + "_button").invoke()
        finish(root, ui)
        assert ui.book is None and not ui.rows.get_children()
        assert ui.result is None
        assert ui.choose_button.instate(["disabled"])
        assert ui.save_button.instate(["disabled"])
        assert "Scan again" in ui.status.cget("text")
        ui.cancel()


def test_failed_refresh_keeps_the_saved_tally(root, tmp_path, monkeypatch):
    Vault = pytest.importorskip("aitwin.vault").Vault
    path = tmp_path / "counts.vault"
    with Vault.create(path, PASSWORD):
        pass
    with stock_notes(path, (), PASSWORD) as source:
        ui = stock_picker.StockPicker(root, source, SKU)
        ui.scan_button.invoke()
        finish(root, ui)

        def fail(*args):
            raise OSError("read unavailable")

        monkeypatch.setattr(stock_book, "read", fail)
        enter(ui, "on_hand", "12")
        enter(ui, "restocked", "0")
        ui.save_button.invoke()
        finish(root, ui)
        assert "Count saved" in ui.status.cget("text")
        assert ui.save_button.instate(["disabled"])
        assert len(source.executor.submit(source.vault.records).result()) == 1
        ui.cancel()


def test_modal_cancel_before_scan(root, monkeypatch):
    calls = []
    original = stock_picker.StockPicker

    def cancel(*args):
        ui = original(*args)
        calls.append(ui.window.grab_current() == ui.window)
        root.after_idle(ui.cancel_button.invoke)
        return ui

    monkeypatch.setattr(stock_picker, "StockPicker", cancel)
    monkeypatch.setattr(stock_book, "read", lambda *_: calls.append("unexpected scan"))
    assert stock_picker.choose_counts(root, object(), SKU) is None
    assert calls == [True]


def test_encrypted_counts_require_explicit_scan_and_selection(root, tmp_path):
    Vault = pytest.importorskip("aitwin.vault").Vault
    from aitwin.capture import observation

    path = tmp_path / "inventory.vault"
    today = datetime.now(UTC).date()
    with Vault.create(path, PASSWORD) as vault:

        def save(offset, sku, uses):
            day = today - timedelta(days=offset)
            return vault.add(
                observation(
                    f"On hand {12 + offset * 4} restocked 0",
                    occurred_at=f"{day}T00:00:00+00:00",
                    tags=["stock-count", sku],
                    uses=uses,
                )
            )

        ids = [save(offset, SKU, ["recall"]) for offset in (9, 6, 3, 0)]
        save(1, SKU, [])
        save(2, "other", ["recall"])
    with stock_notes(path, (), PASSWORD) as source:
        ui = stock_picker.StockPicker(root, source, SKU)
        finish(root, ui)
        assert ui.book is None and not ui.rows.get_children()
        assert ui.save_button.instate(["disabled"])
        ui.scan_button.invoke()
        finish(root, ui)
        assert len(ui.rows.get_children()) == 4 and not ui.rows.selection()
        assert ui.choose_button.instate(["disabled"])
        assert ui.rows.set("0", "day") == (today - timedelta(days=9)).isoformat()
        assert ui.rows.set("3", "on_hand") == "12"
        assert not any(uid in str(ui.rows.item("0")) for uid in ids)

        x, y, _, _ = ui.rows.bbox("0")
        ui.rows.event_generate("<Button-1>", x=x + 5, y=y + 5)
        assert ui.rows.selection() == ("0",)
        root.update()
        ui.choose_button.invoke()
        finish(root, ui)
        assert ui.result is None and "usable intervals" in ui.status.cget("text")
        ui.rows.selection_add("3")
        root.update()
        ui.choose_button.invoke()
        finish(root, ui)
        assert ui.result is None and "each visible date" in ui.status.cget("text")
        ui.clear_button.invoke()
        root.update()
        assert not ui.rows.selection()
        ui.all_button.invoke()
        root.update()
        assert len(ui.rows.selection()) == 4
        assert "selected dates" in ui.status.cget("text")
        ui.choose_button.invoke()
        finish(root, ui)
        assert not ui.window.winfo_exists()
        assert source.ids == ()
        assert ui.result.ids == tuple(ids) and ui.result.selection_revision == ui.book.revision


def test_save_requires_a_distinct_action_and_refreshes_the_list(root, tmp_path):
    Vault = pytest.importorskip("aitwin.vault").Vault
    path = tmp_path / "inventory.vault"
    with Vault.create(path, PASSWORD):
        pass
    with stock_notes(path, (), PASSWORD) as source:
        ui = stock_picker.StockPicker(root, source, SKU)
        ui.scan_button.invoke()
        finish(root, ui)
        assert not ui.rows.get_children()
        enter(ui, "day", "2026-02-31")
        ui.save_button.invoke()
        assert "YYYY-MM-DD" in ui.status.cget("text")
        enter(ui, "day", "2026-02-10")
        enter(ui, "on_hand", "24")
        enter(ui, "restocked", "-1")
        ui.save_button.invoke()
        assert "whole" in ui.status.cget("text")
        enter(ui, "restocked", "0")
        assert source.executor.submit(source.vault.records).result() == []
        ui.save_button.invoke()
        finish(root, ui)
        assert ui.rows.set("0", "day") == "2026-02-10"
        assert ui.rows.set("0", "on_hand") == "24"
        assert not ui.rows.selection() and ui.entries["on_hand"].get() == ""
        ui.all_button.invoke()
        root.update()
        enter(ui, "day", "2026-02-12")
        enter(ui, "on_hand", "22")
        enter(ui, "restocked", "6")
        ui.save_button.invoke()
        finish(root, ui)
        assert not ui.rows.selection() and ui.rows.set("1", "restocked") == "6"
        assert "Saved for recall" in ui.status.cget("text")
        ui.cancel_button.invoke()
        assert ui.result is None
    with Vault.open(path, PASSWORD) as vault:
        saved, second = vault.records()
        assert second["description"] == "On hand 22 restocked 6"
        assert saved["uses"] == ["recall"] and saved["description"] == "On hand 24 restocked 0"


def test_scan_off_main_thread_filters_unexpected_errors_and_supports_keyboard(root, monkeypatch):
    from types import SimpleNamespace

    threads = []

    def read(source, sku):
        threads.append(threading.get_ident())
        if len(threads) == 1:
            raise RuntimeError("sensitive path")
        if len(threads) == 3:
            raise ValueError("The vault changed.")
        row = stock_book.Tally("private-id", date(2026, 1, 7), 32, 4, True)
        second = stock_book.Tally("other-id", date(2026, 1, 10), 20, 0, False)
        return stock_book.Book(sku, "revision", (row, second))

    monkeypatch.setattr(stock_book, "read", read)
    ui = stock_picker.StockPicker(root, object(), SKU)
    ui.scan_button.invoke()
    finish(root, ui)
    assert "sensitive" not in ui.status.cget("text")
    assert ui.choose_button.instate(["disabled"])
    ui.scan_button.invoke()
    finish(root, ui)
    assert ui.rows.set("0", "kind") == "Pickup"
    assert ui.rows.set("0", "restocked") == "4"
    ui._toggle(SimpleNamespace(keysym="space"))
    root.update()
    assert ui.rows.selection() == ("0",)
    ui._move(SimpleNamespace(keysym="Down"))
    ui._toggle(SimpleNamespace(keysym="space"))
    assert ui.rows.selection() == ("0", "1")
    ui.scan_button.invoke()
    finish(root, ui)
    assert not ui.rows.get_children() and not ui.book
    assert ui.choose_button.instate(["disabled"])
    assert threading.get_ident() not in threads
    ui.cancel_button.invoke()


def test_cancel_during_selection_does_not_start_forecast(root, monkeypatch):
    row = stock_book.Tally("uid", date(2026, 1, 7), 10, 0, False)
    monkeypatch.setattr(stock_book, "read", lambda *args: stock_book.Book(SKU, "rev", (row,)))
    ready = threading.Event()

    def select(*args):
        ready.wait(3)
        return object()

    monkeypatch.setattr(stock_book, "select", select)
    ui = stock_picker.StockPicker(root, object(), SKU)
    ui.scan_button.invoke()
    finish(root, ui)
    ui.all_button.invoke()
    root.update()
    ui.choose_button.invoke()
    assert ui.pending == "choose" and ui.save_button.instate(["disabled"])
    ui.cancel_button.invoke()
    ready.set()
    finish(root, ui)
    assert ui.result is None and not ui.window.winfo_exists()
