"""Exercise actual pickup reporting through the owner window and encrypted practice vault."""

import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from time import monotonic, sleep

import pytest

from humanai_coordination import outcomes
from humanai_coordination.console import OwnerConsole, _Owner
from humanai_coordination.pickup_practice import practice_owner


@pytest.fixture
def root():
    tk = pytest.importorskip("tkinter")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        pytest.skip("Run under xvfb-run or provide a graphical display.")
    root = tk.Tk()
    root.withdraw()
    try:
        yield root
    finally:
        root.destroy()


def settle(ui, dialog=None):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        ui.root.update()
        if not ui._busy and (dialog is None or dialog.pending is None):
            return
        sleep(0.01)
    pytest.fail("The owner window did not finish the operation.")


def click(ui, action):
    button = ui.buttons[action]
    assert not button.instate(["disabled"]), ui.status.get()
    button.invoke()
    settle(ui)


def offer(root, owner):
    ui = OwnerConsole(root, owner)
    settle(ui)
    click(ui, "join")
    click(ui, "alternative")
    ui.extra.set("30")
    click(ui, "preview")
    click(ui, "join")
    assert ui.summary["phase"] == "review"
    return ui


def change(dialog, field, value):
    entry = dialog.entries[field]
    entry.delete(0, "end")
    entry.insert(0, value)


def test_encrypted_practice_requires_actual_outcome_review_before_save(root, tmp_path):
    pytest.importorskip("aitwin")
    with practice_owner(tmp_path, encrypted=True) as owner:
        ui = offer(root, owner)
        assert ui.buttons["outcome"].instate(["disabled"])
        click(ui, "approve")
        assert ui.summary["phase"] == "reserved"
        assert "Net saving £0.42" in ui.headline.get()
        source = ui.owner.source

        def records():
            return source.executor.submit(source.vault.records).result()

        assert len(records()) == 4
        click(ui, "outcome")
        dialog = ui.outcome_dialog
        assert dialog.save_button.instate(["disabled"])
        assert dialog.simulated_time.timestamp() > ui.owner.round.pickup.ends_at
        change(dialog, "received", "1.5")
        dialog.review_button.invoke()
        assert dialog.save_button.instate(["disabled"])
        change(dialog, "received", "25")
        dialog.review_button.invoke()
        assert "received units" in dialog.status.cget("text")
        assert dialog.save_button.instate(["disabled"])
        change(dialog, "received", "24")
        dialog.review_button.invoke()
        assert "-£0.18" in dialog.status.cget("text")
        assert all(entry.instate(["readonly"]) for entry in dialog.entries.values())
        assert not dialog.save_button.instate(["disabled"])
        dialog.review_button.invoke()
        assert dialog.save_button.instate(["disabled"])
        dialog.close_button.invoke()
        assert len(records()) == 4

        # Reopening a saved need retrieves the same receipt.
        from tkinter import Toplevel

        reopened = OwnerConsole(Toplevel(root), replace(ui.owner, forecast_options={}), ui.need)
        assert reopened.buttons["outcome"].instate(["disabled"])
        click(reopened, "status")
        assert reopened.summary["receipt_id"] == ui.summary["receipt_id"]
        click(reopened, "outcome")
        dialog = reopened.outcome_dialog
        dialog.review_button.invoke()
        assert len(records()) == 4
        dialog.save_button.invoke()
        settle(reopened, dialog)
        assert "Saved for recall" in dialog.status.cget("text")
        rows = records()
        assert len(rows) == 5
        assert dialog.note.get() == rows[-1]["id"] and rows[-1]["uses"] == ["recall"]
        report = outcomes.read(rows[-1], now=dialog.simulated_time.timestamp())
        assert report["net_vs_reference_minor"] == -18 and report["on_hand"] == 32
        dialog.close_button.invoke()

        # A second signed update must resolve to the same encrypted note.
        click(ui, "status")
        click(ui, "outcome")
        retry = ui.outcome_dialog
        retry.review_button.invoke()
        retry.save_button.invoke()
        settle(ui, retry)
        assert "Already saved" in retry.status.cget("text")
        assert retry.note.get() == rows[-1]["id"]
        assert records() == rows


def test_live_owner_cannot_enter_simulated_or_premature_outcome(root, tmp_path, monkeypatch):
    pytest.importorskip("aitwin")
    with practice_owner(tmp_path, encrypted=True) as owner:
        ui = offer(root, owner)
        click(ui, "approve")
        real = _Owner(
            ui.owner.round,
            owner.identity,
            owner.route,
            ui.owner.need_path,
            None,
            {},
            source=owner.source,
        )
        summary, proof = ui.summary, ui._proof
        monkeypatch.setattr(_Owner, "contact_with_proof", lambda *_: (summary, proof))
        from tkinter import Toplevel

        restored = OwnerConsole(Toplevel(root), real, real.existing_need())
        click(restored, "status")
        click(restored, "outcome")
        assert "once pickup starts" in restored.status.get()
        assert not hasattr(restored, "outcome_dialog")

        # Move the clock past pickup without changing the real role or signed terms.
        from humanai_coordination import console, outcome_dialog

        class Later(datetime):
            @classmethod
            def now(cls, tz):
                return cls.fromtimestamp(real.round.pickup.ends_at, tz)

        monkeypatch.setattr(console, "datetime", Later)
        monkeypatch.setattr(outcome_dialog, "datetime", Later)
        monkeypatch.setattr(outcomes, "time", lambda: real.round.pickup.ends_at)
        click(restored, "outcome")
        dialog = restored.outcome_dialog
        assert dialog.simulated_time is None
        assert dialog.entries["observed_at"].get() == Later.now(UTC).isoformat()
        for key in ("received", "paid_minor", "extra_minor", "on_hand"):
            assert dialog.entries[key].get() == ""
        change(dialog, "received", "12")
        change(dialog, "paid_minor", "312")
        change(dialog, "extra_minor", "40")
        change(dialog, "on_hand", "22")
        dialog.review_button.invoke()
        assert "Received 12 of 24" in dialog.status.cget("text")
        assert "-£0.04" in dialog.status.cget("text")
        dialog.save_button.invoke()
        settle(restored, dialog)
        assert "Saved for recall" in dialog.status.cget("text")
        dialog.close_button.invoke()
        click(restored, "outcome")
        retry = restored.outcome_dialog
        for key in ("received", "paid_minor", "extra_minor", "on_hand"):
            change(retry, key, "0")
        retry.review_button.invoke()
        retry.save_button.invoke()
        settle(restored, retry)
        assert "different outcome" in retry.status.cget("text")
        assert retry.save_button.instate(["disabled"])


@pytest.mark.parametrize("phase", ["declined", "expired"])
def test_closed_decision_keeps_approval_evidence_without_advertising_savings(
    root, tmp_path, phase
):
    with practice_owner(tmp_path) as owner:
        ui = offer(root, owner)
        assert "outcome" not in ui.buttons
        ui.summary.update(phase=phase, approved=True)
        ui.status.set("Decision closed.")
        ui.render()
        assert "No stock reserved" in ui.headline.get()
        assert "signed approval" in ui.details.get("1.0", "end")
        assert ui.buttons["approve"].instate(["disabled"])
        ui.extra.set("")
        assert ui.status.get() == "Decision closed."
        assert "No stock reserved" in ui.headline.get()
        assert "saving" not in ui.headline.get()


def test_history_still_protects_reopened_approval_after_cost_or_consent_change(
    root, tmp_path, monkeypatch
):
    pytest.importorskip("aitwin")
    from time import time

    from aitwin.vault import Vault
    from test_outcomes import PASSWORD, booking, facts

    from humanai_coordination import market
    from humanai_coordination.messages import Identity
    from humanai_coordination.owner_source import stock_notes

    identity = Identity.generate()
    signed = booking(tmp_path, owner=identity)
    fields = facts(received=18, paid_minor=500, extra_minor=30)
    report = outcomes.preview(*signed, **fields)
    path = tmp_path / "vault"
    with Vault.create(path, PASSWORD) as vault:
        key, _ = outcomes.save(vault, *signed, confirm=report["preview_id"], **fields)
    start = int(time()) + 3600
    later = replace(
        signed[0],
        round_id="future",
        expires_at=start - 600,
        pickup=market.Pickup("market", start, start + 1800, 1),
    )
    need = market.need(later, identity, quantity=24, reference_unit_minor=29, max_unit_minor=25)
    messages = []

    def contact(*args):
        messages.append(args[2])
        return {
            "phase": "review",
            "approved": False,
            "terms": {
                "quantity": 24,
                "unit_minor": 25,
                "total_minor": 600,
                "savings_minor": 96,
                "supplier": later.suppliers[0],
                "proposal_id": "b" * 64,
            },
        }, None

    monkeypatch.setattr(_Owner, "contact_with_proof", contact)
    with stock_notes(path, [key], PASSWORD) as source:
        owner = _Owner(
            later,
            identity,
            None,
            tmp_path / "need",
            None,
            {"outcome_ids": [key], "extra_pickup_minor": 30},
            source,
        )
        ui = OwnerConsole(root, owner, need)
        click(ui, "status")
        assert "£0.10" in ui.headline.get()
        assert not ui.buttons["approve"].instate(["disabled"])
        ui.minimum.set("20")
        assert ui.buttons["approve"].instate(["disabled"])
        ui.minimum.set("1")
        ui.extra.set("45")
        assert "-£0.05" in ui.headline.get()
        assert ui.buttons["approve"].instate(["disabled"])
        ui.extra.set("30")
        with Vault.open(path, PASSWORD) as vault:
            vault.withdraw([key], revision=vault.revision(), use="recall")
        click(ui, "approve")
        assert messages == ["status"]
        assert "history changed" in ui.headline.get()
        assert ui.buttons["approve"].instate(["disabled"])
        assert not ui.buttons["withdraw"].instate(["disabled"])


def test_changed_pickup_requires_a_choice_before_dropping_history(root, tmp_path, monkeypatch):
    from tkinter import messagebox

    with practice_owner(tmp_path) as owner:
        ui = OwnerConsole(root, owner)
        settle(ui)
        click(ui, "join")
        ui.owner = replace(
            owner, forecast_options={**owner.forecast_options, "outcome_ids": ["example"]}
        )
        monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: False)
        click(ui, "alternative")
        assert ui.owner.round == owner.round
        monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
        click(ui, "alternative")
        assert ui.owner.round != owner.round
        assert "outcome_ids" not in ui.owner.forecast_options
        assert ui.need is None
