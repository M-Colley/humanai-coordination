"""Exercise the reviewed pool offer, private safeguards and actual expenses in Tk."""

import pytest
from test_outcome_dialog import change, click, settle

from humanai_coordination import outcomes, practice
from humanai_coordination.console import OwnerConsole
from humanai_coordination.pickup_practice import practice_owner


def shared_offer(root, owner):
    ui = OwnerConsole(root, owner)
    settle(ui)
    assert ui.owner.round.pool is None
    click(ui, "join")
    assert ui.summary["phase"] == "no_deal"
    assert "£0.90" in ui.details.get("1.0", "end")
    click(ui, "alternative")
    assert "£0.90" in ui.pickup_info.get()
    assert "6 units" in ui.pickup_info.get()
    assert "beyond your share" in ui.extra_label.cget("text")
    assert ui.buttons["join"].instate(["disabled"])
    ui.extra.set("0")
    click(ui, "preview")
    assert "18 units" in ui.headline.get()
    assert "£0.18 remains before your share" in ui.headline.get()
    assert "Minimum net saving" not in ui.headline.get()
    click(ui, "join")
    assert ui.summary["phase"] == "review" and not ui.summary["approved"]
    terms = ui.summary["terms"]
    assert terms["unit_minor"] == 27
    assert terms["pool"]["share_minor"] == 30
    assert terms["pool"]["minimum_saving_minor"] == 6
    assert terms["pool"]["allocation_id"] in ui.details.get("1.0", "end")
    assert "£0.30" in ui.headline.get()
    assert "£0.18" in ui.headline.get()
    assert "£0.06" in ui.headline.get()
    return ui


def test_pool_review_blocks_losses_before_a_signed_decision(root, tmp_path, monkeypatch):
    with practice_owner(tmp_path, pool=True) as owner:
        ui = shared_offer(root, owner)
        ui.extra.set("6")
        assert "Below your minimum gain" in ui.headline.get()
        assert ui.buttons["approve"].instate(["disabled"])
        ui.run("approve")
        assert not ui._busy and not ui.summary["approved"]
        ui.extra.set("5")
        assert not ui.buttons["approve"].instate(["disabled"])
        ui.minimum.set("2")
        assert ui.buttons["approve"].instate(["disabled"])
        from humanai_coordination import market

        signed = []
        approve = market.approve

        def inspect(*args, **kwargs):
            signed.append((kwargs["extra_pickup_minor"], kwargs["minimum_gain_minor"]))
            return approve(*args, **kwargs)

        monkeypatch.setattr(market, "approve", inspect)
        ui.extra.set("4")
        click(ui, "approve")
        assert signed == [(4, 2)]
        assert ui.summary["phase"] == "reserved" and ui.summary["approved"]
        assert "76p at full collection or 28p" in ui.summary["simulation"]
        assert ui.summary["terms"]["pool"]["share_minor"] == 30
        assert ui.buttons["approve"].instate(["disabled"])


def test_live_owner_passes_revised_private_values_to_buyer(root, tmp_path, monkeypatch):
    from humanai_coordination import buyer
    from humanai_coordination.console import _Owner

    with practice_owner(tmp_path, pool=True) as owner:
        ui = shared_offer(root, owner)
        session = ui.owner
        ui.owner = _Owner(
            session.round,
            session.identity,
            session.route,
            session.need_path,
            session.inventory_path,
            session.forecast_options,
        )
        attempts = []

        async def inspect(*args, **kwargs):
            attempts.append((args[-1], kwargs))
            raise OSError("No live connection in the rehearsal.")

        monkeypatch.setattr(buyer, "contact", inspect)
        confirm = ui.summary["terms"]["proposal_id"]
        ui.extra.set("3")
        ui.minimum.set("3")
        click(ui, "approve")
        assert attempts == [
            ("approve", dict(confirm=confirm, extra_pickup_minor=3, minimum_gain_minor=3))
        ]


def test_saved_pool_need_uses_partial_delivery_before_resending(root, tmp_path):
    from tkinter import Toplevel

    with practice_owner(tmp_path, pool=True) as owner:
        ui = shared_offer(root, owner)
        reopened = OwnerConsole(Toplevel(root), ui.owner, ui.need)
        # The saved 28p limit leaves 18p at 18 units, before the share.
        reopened.extra.set("18")
        assert reopened.buttons["join"].instate(["disabled"])
        reopened.extra.set("17")
        assert not reopened.buttons["join"].instate(["disabled"])
        click(reopened, "status")
        assert reopened.summary["terms"] == ui.summary["terms"]
        assert reopened.buttons["approve"].instate(["disabled"])


def test_pool_replay_checks_history_against_total_expenses(root, tmp_path):
    with practice_owner(tmp_path, pool=True) as owner:
        ui = shared_offer(root, owner)
        # A remembered trip cost 10p and delivered 16 units. The current 30p share
        # plus a personal 2p expense consumes the entire 32p gross saving.
        ui.history = dict(scenarios=[dict(projected_units=16, trip_minor=10, excess_minor=0)])
        ui.extra.set("2")
        assert "£0.00 (below target)" in ui.headline.get()
        assert ui.buttons["approve"].instate(["disabled"])
        ui.extra.set("1")
        assert not ui.buttons["approve"].instate(["disabled"])
        click(ui, "withdraw")
        assert ui.summary["phase"] == "withdrawn"


def test_changed_share_retains_prior_personal_cost(root, tmp_path):
    with practice_owner(tmp_path, pool=True) as owner:
        ui = shared_offer(root, owner)
        scenario = dict(projected_units=16, trip_minor=28, share_minor=25, excess_minor=0)
        ui.history = {"scenarios": [scenario]}
        ui.extra.set("1")
        assert ui.buttons["approve"].instate(["disabled"])
        scenario["share_minor"] = 27
        ui.extra.set("0")
        assert not ui.buttons["approve"].instate(["disabled"])


def test_pool_report_records_the_all_in_cost_once(root, tmp_path):
    pytest.importorskip("aitwin")
    with practice_owner(tmp_path, encrypted=True, pool=True) as owner:
        ui = shared_offer(root, owner)
        ui.extra.set("3")
        click(ui, "approve")
        click(ui, "outcome")
        dialog = ui.outcome_dialog
        assert dialog.entries["paid_minor"].get() == "648"
        assert dialog.entries["extra_minor"].get() == "33"
        assert "£0.30" in dialog.notice.cget("text")
        change(dialog, "received", "17")
        dialog.review_button.invoke()
        assert "shortage exceeded" in dialog.status.cget("text")
        dialog.review_button.invoke()
        change(dialog, "received", "24")
        change(dialog, "extra_minor", "51")
        dialog.review_button.invoke()
        assert "£0.51" in dialog.status.cget("text")
        assert "-£0.03" in dialog.status.cget("text")
        dialog.save_button.invoke()
        settle(ui, dialog)
        assert "Saved for recall" in dialog.status.cget("text")
        source = ui.owner.source
        note = source.executor.submit(source.vault.get, dialog.note.get()).result()
        report = outcomes.read(note, now=dialog.simulated_time.timestamp())
        assert report["extra_minor"] == 51 and report["net_vs_reference_minor"] == -3
        assert report["pool"] == ui.summary["terms"]["pool"]
        dialog.close_button.invoke()


def test_pool_is_a_pickup_option(capsys):
    with pytest.raises(SystemExit):
        practice.main(["--pool"])
    assert "--pool requires --pickup" in capsys.readouterr().err
