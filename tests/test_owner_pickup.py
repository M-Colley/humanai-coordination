"""Exercise the owner decision through the same window, keys and TLS path as practice."""

import json
import os
import sys
from dataclasses import replace
from time import monotonic, sleep

import pytest

from humanai_coordination.console import OwnerConsole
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


def finish(ui):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        ui.root.update()
        if not ui._busy:
            return
        sleep(0.01)
    pytest.fail("Owner worker did not complete.")


def click(ui, action):
    button = ui.buttons[action]
    assert not button.instate(["disabled"]), (action, ui.status.get())
    button.invoke()
    finish(ui)


@pytest.mark.parametrize("approve", [True, False])
def test_interactive_counteroffer_separates_join_and_final_approval(tmp_path, root, approve):
    with practice_owner(tmp_path) as owner:
        ui = OwnerConsole(root, owner)
        finish(ui)
        assert ui.preview["quantity"] == 24
        click(ui, "join")
        assert ui.summary["phase"] == "no_deal"
        assert "1 supplier handoff" in ui.details.get("1.0", "end")
        first_need = ui.need
        click(ui, "alternative")
        assert not ui.owner.need_path.exists()
        assert ui.need is None and ui.preview is None
        assert ui.buttons["join"].instate(["disabled"])
        assert ui.buttons["preview"].instate(["disabled"])
        ui.extra.set("30")
        click(ui, "preview")
        assert ui.preview["minimum_net_saving_minor"] == 18
        ui.extra.set("31")
        assert ui.preview is None and ui.buttons["join"].instate(["disabled"])
        ui.extra.set("30")
        click(ui, "preview")
        click(ui, "join")
        assert ui.need["payload"]["agreement"] != first_need["payload"]["agreement"]
        assert ui.summary["phase"] == "review"
        assert ui.summary["terms"]["pickup"]["handoffs"] == 1
        assert "Net saving £0.42" in ui.headline.get()
        for invalid in ("", "-3", "30p", "72", "10.5", "1000000000000000"):
            ui.extra.set(invalid)
            assert ui.buttons["approve"].instate(["disabled"])
        ui.extra.set("30")
        ui.minimum.set("43")
        assert ui.buttons["approve"].instate(["disabled"])
        ui.minimum.set("42")
        if not approve:
            click(ui, "withdraw")
            assert ui.summary["phase"] == "withdrawn"
            assert ui.buttons["approve"].instate(["disabled"])
            return
        click(ui, "approve")
        assert ui.summary["phase"] == "reserved"
        assert "4p" in ui.summary["simulation"]
        assert not ui.buttons["status"].instate(["disabled"])
        assert (
            json.loads((tmp_path / "need.json.pickup-round.json").read_text())
            == ui.owner.round.to_dict()
        )
        # Reopen with no remembered cost, then retrieve the exact signed receipt first.
        restored = replace(ui.owner, forecast_options={})
        import tkinter as tk

        reopened = OwnerConsole(tk.Toplevel(root), restored, restored.existing_need())
        finish(reopened)
        assert reopened.summary is None
        click(reopened, "status")
        assert reopened.summary["receipt_id"] == ui.summary["receipt_id"]
        assert not reopened.cost_inputs[0].instate(["disabled"])
        reopened.extra.set("30")
        assert "Net saving £0.42" in reopened.headline.get()
        assert reopened.buttons["approve"].instate(["disabled"])


def test_decline_before_joining_shares_no_second_need(tmp_path, root):
    with practice_owner(tmp_path) as owner:
        ui = OwnerConsole(root, owner)
        finish(ui)
        click(ui, "join")
        click(ui, "alternative")
        assert ui.buttons["withdraw"].cget("text") == "Decline new round"
        click(ui, "withdraw")
        assert ui.summary["phase"] == "opted_out"
        assert not ui.owner.need_path.exists() and ui.need is None
        assert all(button.instate(["disabled"]) for button in ui.buttons.values())
        assert "alternative" not in owner.contact(owner.existing_need(), "status", None)


def test_encrypted_selection_rechecks_access_before_second_need(tmp_path):
    pytest.importorskip("aitwin")
    from aitwin.vault import Vault

    with practice_owner(tmp_path, encrypted=True) as first:
        original = first.sign_need(first.preview_need()["preview_id"])
        result = first.contact(original, "join", None)
        child = first.alternative(result["alternative"]).with_costs(30, 1)
        preview = child.preview_need()
        assert not (tmp_path / "counts.json").exists()
        with Vault.open(tmp_path / "practice.vault", "disposable synthetic inventory") as other:
            other.withdraw([child.source.ids[0]], revision=other.revision(), use="recall")
        with pytest.raises(ValueError, match="recall"):
            child.sign_need(preview["preview_id"])
        assert not child.need_path.exists()
        assert first.existing_need() == original
