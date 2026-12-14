import json
import os
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep, time

import pytest

from humanai_coordination import buyer, ledger, market
from humanai_coordination.console import OwnerConsole, _Owner
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import Endpoint


@pytest.fixture
def display():
    tk = pytest.importorskip("tkinter")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        pytest.skip("Run under xvfb-run or provide a graphical display.")
    root = tk.Tk()
    root.withdraw()
    try:
        yield root
    finally:
        root.destroy()


@pytest.fixture
def owner_setup(tmp_path):
    owner, coordinator, supplier, second_buyer = (Identity.generate() for _ in range(4))
    round_ = market.Round(
        round_id="weekend",
        sku="diapers",
        region="north",
        currency="GBP",
        expires_at=int(time()) + 3600,
        coordinator=coordinator.public_key,
        buyers=(owner.public_key, second_buyer.public_key),
        suppliers=(supplier.public_key,),
    )
    today = datetime.now(UTC).date()
    counts = [
        {"date": (today - timedelta(days=days)).isoformat(), "on_hand": stock, "restocked": added}
        for days, stock, added in ((9, 20, 0), (6, 14, 0), (3, 16, 8), (0, 10, 0))
    ]
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"sku": round_.sku, "counts": counts}), encoding="utf-8")
    session = _Owner(
        replace(round_, buyers=(owner.public_key,)),
        owner,
        Endpoint("127.0.0.1", 65535, tmp_path / "unused.pem"),
        tmp_path / "need.json",
        inventory,
        dict(target_days=10, pack_size=4, reference_unit_minor=31, max_unit_minor=27),
    )
    return session, round_, coordinator, supplier, second_buyer


def finish(display, console):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        display.update()
        if not console._busy:
            return
        sleep(0.01)
    pytest.fail("The owner console did not finish its worker action.")


def test_tk_reviews_need_and_requires_distinct_approval_for_verified_receipt(
    display, owner_setup, monkeypatch, tmp_path
):
    session, round_, coordinator, supplier, second_buyer = owner_setup
    calls = []
    thread = threading.get_ident()
    second_need = market.need(
        round_, second_buyer, quantity=16, reference_unit_minor=34, max_unit_minor=29
    )
    supply = market.Supply("diapers", "north", "GBP", 60, 17, 3, ((2, 27), (24, 22)))
    state = {}

    async def contact(buyer_round, caller, _, need, action, *, confirm):
        assert threading.get_ident() != thread
        assert session.existing_need() == need
        calls.append(action)
        if action == "join":
            assert caller.public_key == need["sender"]
            needs = [need, second_need]
            request = market.request(round_, coordinator, needs)
            quote = market.quote(round_, supplier, request, supply)
            offers = market.propose(round_, coordinator, needs, request, [quote])
            state.update(needs=needs, request=request, quote=quote, offers=offers)
            result = {"phase": "review", "proposal": offers[0], "approval": None}
        else:
            assert action == "approve" and confirm == message_id(state["offers"][0])
            decisions = [
                market.approve(round_, agent, signed_need, offer, confirm=message_id(offer))
                for agent, signed_need, offer in zip(
                    (caller, second_buyer), state["needs"], state["offers"], strict=True
                )
            ]
            reservation = market.finalize(
                round_, coordinator, state["needs"], state["offers"], decisions
            )
            receipt = ledger.reserve(
                round_,
                supplier,
                state["request"],
                state["quote"],
                reservation,
                supply,
                tmp_path / "stock.sqlite3",
            )
            state["receipt_id"] = message_id(receipt)
            result = {
                "phase": "reserved",
                "proposal": state["offers"][0],
                "approval": decisions[0],
                "reservation": reservation,
                "receipt": receipt,
            }
        update = coordinator.sign(
            "update", round_.round_id, {"delivery": "0" * 64, "result": result}, caller.public_key
        )
        return buyer.inspect_update(buyer_round, need, update), update

    monkeypatch.setattr(buyer, "contact", contact)
    app = OwnerConsole(display, session)
    display.geometry("540x414")
    display.deiconify()
    finish(display, app)
    assert calls == [] and not session.need_path.exists()
    assert "Estimated range 12 to 12 units" in app.headline.get()
    sharing = app.disclosure.cget("text")
    assert "The coordinator receives your public key" in sharing
    assert "group total" in sharing and "changes after withdrawal" in sharing
    assert app.disclosure.winfo_viewable()
    assert app.buttons["approve"].instate(["disabled"])
    app.buttons["join"].invoke()
    finish(display, app)
    assert "Total £2.64  |  £0.22 each  |  Estimated savings £1.08" in app.headline.get()
    assert app.headline_label.winfo_viewable()
    assert app.headline_label.winfo_rooty() < app.buttons["approve"].winfo_rooty()
    assert calls == ["join"]
    assert not (tmp_path / "stock.sqlite3").exists()
    app.buttons["approve"].invoke()
    finish(display, app)
    assert app.status.get() == "The supplier's signed stock reservation is verified."
    assert state["receipt_id"] in app.details.get("1.0", "end")
    assert (tmp_path / "stock.sqlite3").exists()
    assert app.buttons["withdraw"].instate(["disabled"])
    assert app.buttons["approve"].instate(["disabled"])
    assert calls == ["join", "approve"]


def test_unconfirmed_send_keeps_signed_file_and_reopen_allows_verified_withdrawal(
    display, owner_setup, monkeypatch
):
    import tkinter as tk

    session, round_, coordinator, _, _ = owner_setup
    calls = []

    async def contact(buyer_round, owner, _, need, action, *, confirm):
        calls.append(action)
        assert confirm is None or action == "join"
        if action == "join":
            raise ConnectionError("Synthetic disconnect after a send may have occurred.")
        result = {"phase": "collecting", "proposal": None, "approval": None}
        if action == "withdraw":
            result = {"phase": "withdrawn", "withdrawal": market.withdraw(round_, owner, need)}
        update = coordinator.sign(
            "update", round_.round_id, {"delivery": "0" * 64, "result": result}, owner.public_key
        )
        return buyer.inspect_update(buyer_round, need, update), update

    monkeypatch.setattr(buyer, "contact", contact)
    first_window = tk.Toplevel(display)
    app = OwnerConsole(first_window, session)
    finish(display, app)
    app.buttons["join"].invoke()
    finish(display, app)
    assert "exchange is unconfirmed" in app.status.get()
    assert session.existing_need() == app.need
    assert app.buttons["approve"].instate(["disabled"])
    first_window.destroy()

    # A launched window with an existing need does not transmit it automatically.
    reopened = replace(session, inventory_path=None, forecast_options={})
    reopened_app = OwnerConsole(tk.Toplevel(display), reopened, reopened.existing_need())
    finish(display, reopened_app)
    assert calls == ["join"]
    reopened_app.buttons["status"].invoke()
    finish(display, reopened_app)
    reopened_app.buttons["withdraw"].invoke()
    finish(display, reopened_app)
    assert calls == ["join", "status", "withdraw"]
    assert reopened_app.summary["phase"] == "withdrawn"
    assert reopened_app.buttons["approve"].instate(["disabled"])


def test_close_pending_window_releases_timer_and_cost_traces_on_tk_thread(
    display, owner_setup, monkeypatch
):
    import tkinter as tk

    owner, *_ = owner_setup
    expires = owner.round.expires_at
    owner = replace(
        owner,
        round=replace(owner.round, pickup=market.Pickup("square", expires, expires + 3600, 1)),
        forecast_options={**owner.forecast_options, "extra_pickup_minor": 0},
    )
    started = threading.Event()
    release = threading.Event()

    def delayed(_):
        started.set()
        release.wait(4)
        return {"reason": "Done"}

    monkeypatch.setattr(_Owner, "preview_need", delayed)
    window = tk.Toplevel(display)
    app = OwnerConsole(window, owner)
    display.update()
    assert started.wait(2)
    pending = app._timer
    variable = app.extra
    assert variable.trace_info()
    try:
        window.destroy()
        assert pending not in display.tk.call("after", "info")
        assert not variable.trace_info()
        assert app.status is None and app.headline is None
    finally:
        release.set()
    assert app._results.get(timeout=2)[0] == "preview"
    display.update()


def test_changed_inventory_requires_another_review_before_sign_or_send(
    display, owner_setup, monkeypatch
):
    session, *_ = owner_setup

    async def no_contact(*_args, **_kwargs):
        pytest.fail("A changed forecast reached the network.")

    monkeypatch.setattr(buyer, "contact", no_contact)
    app = OwnerConsole(display, session)
    finish(display, app)
    inventory = json.loads(session.inventory_path.read_text(encoding="utf-8"))
    inventory["counts"][-1]["on_hand"] = 9
    session.inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    app.buttons["join"].invoke()
    finish(display, app)
    assert "Could not prepare the need" in app.status.get()
    assert not session.need_path.exists()
    assert app.buttons["join"].instate(["disabled"])
    assert not app.buttons["preview"].instate(["disabled"])
