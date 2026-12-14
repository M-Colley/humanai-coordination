"""Exercise count revocation while the owner window negotiates on loopback TLS."""

from dataclasses import replace

import pytest
from test_outcome_dialog import click, settle
from test_pool_ui import shared_offer

from humanai_coordination import stock_book
from humanai_coordination.agents import Coordinator
from humanai_coordination.console import OwnerConsole
from humanai_coordination.pickup_practice import practice_owner

pytest.importorskip("aitwin")


@pytest.mark.parametrize("picker", [False, True])
@pytest.mark.parametrize("decision", ["join", "approve", None])
def test_recheck_count_grants_on_authenticated_transport(
    tmp_path, monkeypatch, root, picker, decision
):
    with practice_owner(tmp_path, encrypted=True, pool=True) as owner:
        if picker:
            book = stock_book.read(owner.source, owner.round.sku)
            owner = replace(
                owner, source=stock_book.select(owner.source, owner.round.sku, book, (0, 1, 2, 3))
            )
        seen = []
        handle = Coordinator.handle

        async def observe(self, sender, action):
            if sender == owner.identity.public_key and action.get("message"):
                seen.append(action["message"]["kind"])
            return await handle(self, sender, action)

        monkeypatch.setattr(Coordinator, "handle", observe)
        if decision == "join":
            ui = OwnerConsole(root, owner)
            settle(ui)
        else:
            ui = shared_offer(root, owner)
        seen.clear()
        sign = owner.identity.sign
        revoked = []

        def challenge(kind, *args, **kwargs):
            if (
                decision
                and kind == "deliver"
                and args[1]["action"].get("message")
                and not revoked
            ):
                source = owner.source

                def revoke():
                    source.vault.withdraw(
                        [source.ids[0]], revision=source.vault.revision(), use="recall"
                    )

                source.executor.submit(revoke).result()
                revoked.append(True)
            return sign(kind, *args, **kwargs)

        monkeypatch.setattr(owner.identity, "sign", challenge)
        click(ui, decision or "approve")
        if decision:
            assert revoked
            assert not seen
            assert "No new decision" in ui.status.get()
            assert ui.buttons[decision].instate(["disabled"])
            if decision == "join":
                assert "new file" in ui.status.get()
            else:
                click(ui, "status")
                assert "withdraw" in ui.status.get().lower()
                assert ui.buttons["approve"].instate(["disabled"])
                click(ui, "withdraw")
                assert ui.summary["phase"] == "withdrawn"
                assert "withdraw" in ui.headline.get().lower()
        else:
            assert seen == ["approval"]
            assert ui.summary["phase"] == "reserved"


@pytest.mark.parametrize("decision", ["cancel", "use", "saved"])
def test_live_picker_controls_the_source_before_network_access(
    root, tmp_path, monkeypatch, decision
):
    import json
    from tkinter import simpledialog

    from humanai_coordination import console, stock_picker

    with practice_owner(tmp_path, encrypted=True, pool=True) as owner:
        owner.identity.save(tmp_path / "key")
        (tmp_path / "round").write_text(json.dumps(owner.round.to_dict()))
        (tmp_path / "route").write_text(
            json.dumps({"host": "127.0.0.1", "port": 12345, "certificate": "local.pem"})
        )
        args = [
            "--vault",
            str(tmp_path / "practice.vault"),
            "--choose-counts",
            "--round",
            str(tmp_path / "round"),
            "--route",
            str(tmp_path / "route"),
            "--key",
            str(tmp_path / "key"),
            "--need",
            str(owner.need_path),
            "--pack-size",
            "6",
            "--target-days",
            "9",
            "--reference-unit-minor",
            "29",
            "--max-unit-minor",
            "28",
            "--extra-pickup-minor",
            "0",
        ]
        opened = []
        if decision == "saved":
            owner.sign_need(owner.preview_need()["preview_id"])

        def pick(parent, source, sku):
            assert parent == root and source.ids == () and sku == owner.round.sku
            opened.append("pick")
            if decision == "use":
                return stock_book.select(source, sku, stock_book.read(source, sku), (0, 1, 2, 3))

        original = console.OwnerConsole

        def window(*args, **kwargs):
            ui = original(*args, **kwargs)
            settle(ui)
            assert ui.preview["quantity"] == 24
            assert ui.owner.source.ids == owner.source.ids
            opened.append("forecast")

        monkeypatch.setattr(
            simpledialog, "askstring", lambda *a, **kw: "disposable synthetic inventory"
        )
        monkeypatch.setattr("tkinter.Tk", lambda: root)
        monkeypatch.setattr(stock_picker, "choose_counts", pick)
        monkeypatch.setattr(console, "OwnerConsole", window)
        monkeypatch.setattr(root, "mainloop", lambda: None)
        assert console.main(args) == (1 if decision == "saved" else 0)
        assert opened == {"saved": [], "cancel": ["pick"], "use": ["pick", "forecast"]}[decision]
        assert owner.need_path.exists() == (decision == "saved")
