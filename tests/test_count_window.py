"""Drive real Tk controls, temporary encrypted notes and a local synthetic coordinator."""

import asyncio
import json
from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from test_count_server import pickup as pickup
from test_outcomes import PASSWORD, _update

from humanai_coordination import count_client, count_mask, count_window
from humanai_coordination.count_server import respond


@pytest.fixture
def setup(pickup, tmp_path, monkeypatch):
    pytest.importorskip("aitwin")
    from test_count_client import _save

    agent, owners, joins, _ = pickup
    owner = owners[0]
    path = tmp_path / "vault"
    args = SimpleNamespace(
        vault=path,
        id=_save(path, agent, owner, 24),
        key=tmp_path / "buyer.key",
        route=tmp_path / "route.json",
        session=tmp_path / "count.session",
    )
    owner.save(args.key)
    args.route.write_text(
        json.dumps({"host": "127.0.0.1", "port": 65535, "certificate": "fake.pem"})
    )
    sent, threads = [], set()
    local = count_client._selected

    def read(*args):
        threads.add(get_ident())
        return local(*args)

    async def exchange(role, identity, peer, route, action, *, send_guard):
        threads.add(get_ident())
        assert peer == agent.identity.public_key and identity.public_key == owner.public_key
        assert route.certificate == tmp_path / "fake.pem"
        with send_guard():
            sent.append(action["count_check"]["kind"])
        return _update(agent.identity, role, respond(agent, owner.public_key, action))

    monkeypatch.setattr(count_client, "_selected", read)
    monkeypatch.setattr(count_client, "exchange", exchange)
    return SimpleNamespace(
        args=args, sent=sent, threads=threads, agent=agent, owners=owners, joins=joins
    )


def _others(setup):
    agent = setup.agent
    peers = []
    for i in (1, 2):
        owner = setup.owners[i]
        secret = count_mask.generate()
        payload = {**setup.joins[i]["payload"], "mask_key": count_mask.public(secret)}
        peers.append((owner, secret, payload))
        signed = owner.sign("count-key", agent.round.round_id, payload, agent.identity.public_key)
        respond(agent, owner.public_key, {"count_check": signed})

    def finish(summary, quantity):
        _, state = agent._journal.load()
        keys = [key["payload"]["mask_key"] for key in state["count_check"]["keys"].values()]
        for (owner, secret, data), n in zip(peers, (12, quantity), strict=True):
            payload = {
                **data,
                "roster_id": summary["roster_id"],
                "value": count_mask.masked(secret, summary["handoff_id"], keys, n),
            }
            message = owner.sign(
                "masked-count", agent.round.round_id, payload, agent.identity.public_key
            )
            respond(agent, owner.public_key, {"count_check": message})

    return finish


def _settle(ui):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        ui.root.update()
        if ui.action is None or ui.reviewing:
            return ui.status.cget("text")
        sleep(0.005)
    pytest.fail("The group window did not finish the operation.")


def _click(ui, name):
    button = ui.buttons[name]
    assert not button.instate(["disabled"]), ui.status.cget("text")
    button.invoke()
    return _settle(ui)


def _close(ui):
    start = monotonic()
    ui.buttons["close"].invoke()
    assert monotonic() - start < 1
    while ui.worker.vault is not None and monotonic() - start < 3:
        sleep(0.01)
    assert ui.worker.stopped.is_set()
    assert ui.worker.vault is None


@pytest.mark.parametrize(("quantity", "result"), [(30, "totals match"), (29, "totals differ")])
def test_separate_decisions_and_signed_status(root, setup, quantity, result):
    ui = count_window.CountWindow(root, setup.args, PASSWORD)
    assert "enrollment" in _settle(ui)
    assert "reported 24" in ui.outcome.cget("text") and "66 units" in ui.outcome.cget("text")
    assert "between 18 and 24" in ui.outcome.cget("text")
    assert "Small groups" in ui.details.get("1.0", "end")
    assert ui.buttons["submit"].instate(["disabled"])
    assert ui.buttons["status"].instate(["disabled"])
    _click(ui, "enroll")
    assert ui.reviewing and not setup.sent and not setup.args.session.exists()
    assert "public key" in ui.details.get("1.0", "end")
    assert "Cancelled" in _click(ui, "decline")
    assert not setup.sent and not setup.args.session.exists()
    _click(ui, "enroll")
    assert "Waiting for every" in _click(ui, "accept")
    assert setup.sent == ["count-key"] and setup.args.session.exists()
    assert ui.buttons["submit"].instate(["disabled"])
    assert "1 of 3" in ui.progress.cget("text")

    finish = _others(setup)
    assert "Everyone" in _click(ui, "status")
    _click(ui, "submit")
    text = ui.details.get("1.0", "end")
    assert ui.reviewing and "24 received" in text and "cannot be changed" in text
    assert ui.summary["roster_id"] in text and "Small groups" in text
    ui._escape(None)
    assert "Cancelled" in _settle(ui)
    assert set(setup.sent) == {"count-key"}
    assert not count_client._lock_path(setup.args.session).exists()
    _click(ui, "submit")
    assert "Waiting for the remaining" in _click(ui, "accept")
    assert setup.sent.count("masked-count") == 1
    assert ui.buttons["submit"].instate(["disabled"])
    finish(ui.summary, quantity)
    assert result in _click(ui, "status")
    assert "3 of 3 counts" in ui.progress.cget("text")
    assert ui.buttons["submit"].instate(["disabled"])
    assert len(setup.threads) == 1 and get_ident() not in setup.threads
    _close(ui)


def test_lost_reply_reopens_with_existing_session(root, setup, monkeypatch):
    from tkinter import Toplevel

    _others(setup)
    exchange = count_client.exchange

    async def lost(*args, **kwargs):
        reply = await exchange(*args, **kwargs)
        if args[-1]["count_check"]["kind"] == "masked-count":
            raise ConnectionError("private server details")
        return reply

    monkeypatch.setattr(count_client, "exchange", lost)
    ui = count_window.CountWindow(Toplevel(root), setup.args, PASSWORD)
    _settle(ui)
    _click(ui, "enroll")
    _click(ui, "accept")
    _click(ui, "submit")
    message = _click(ui, "accept")
    assert "refresh status" in message and "private" not in message
    assert ui.buttons["submit"].instate(["disabled"])
    _close(ui)
    restored = count_window.CountWindow(root, setup.args, PASSWORD)
    assert "resume" in _settle(restored)
    assert restored.buttons["enroll"].instate(["disabled"])
    assert "confirmed" in _click(restored, "status")
    assert setup.sent.count("masked-count") == 1
    assert restored.buttons["submit"].instate(["disabled"])
    _close(restored)


@pytest.mark.parametrize("stage", ["review", "network"])
def test_close_unblocks_worker_without_authorizing_another_action(
    root, setup, monkeypatch, stage
):
    started, stopped = Event(), Event()

    async def slow(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(6)
        finally:
            stopped.set()

    monkeypatch.setattr(count_client, "exchange", slow)
    ui = count_window.CountWindow(root, setup.args, PASSWORD)
    _settle(ui)
    _click(ui, "enroll")
    if stage == "network":
        ui.buttons["accept"].invoke()
        assert started.wait(2)
    _close(ui)
    assert stopped.is_set() == (stage == "network")
    assert setup.args.session.exists() == (stage == "network")


def test_denied_enrollment_can_retry_with_the_same_key(root, setup, monkeypatch):
    relay = count_client.exchange
    first = []

    async def denied(*args, **kwargs):
        first.append(args[-1]["count_check"])
        if len(first) == 1:
            raise ValueError("The coordinator refused this request.")
        return await relay(*args, **kwargs)

    monkeypatch.setattr(count_client, "exchange", denied)
    ui = count_window.CountWindow(root, setup.args, PASSWORD)
    _settle(ui)
    _click(ui, "enroll")
    assert "refused" in _click(ui, "accept")
    assert ui.buttons["submit"].instate(["disabled"])
    assert "Waiting" in _click(ui, "status")
    assert first[0] == first[1]
    _close(ui)


def test_withdrawal_during_review_prevents_sharing(root, setup):
    from aitwin.vault import Vault

    ui = count_window.CountWindow(root, setup.args, PASSWORD)
    _settle(ui)
    _click(ui, "enroll")
    with Vault.open(setup.args.vault, PASSWORD) as vault:
        vault.withdraw([setup.args.id], revision=vault.revision(), use="recall")
    assert "vault changed" in _click(ui, "accept")
    assert not setup.sent and not setup.args.session.exists()
    _close(ui)


@pytest.mark.parametrize(("password", "code"), [(None, 0), ("incorrect", 1), (PASSWORD, 0)])
def test_launch_prompts_privately_before_contact(root, setup, monkeypatch, password, code):
    from tkinter import simpledialog

    opened = []
    original = count_window.CountWindow

    def ask(*args, **kwargs):
        assert kwargs["parent"] is root and kwargs["show"] == "*"
        return password

    def collect(*args):
        opened.append(original(*args))
        return opened[-1]

    def operate():
        ui = opened[0]
        _settle(ui)
        assert ui.failed == bool(code)
        if code:
            assert ui.buttons["enroll"].instate(["disabled"])
            assert password not in ui.status.cget("text")
        _close(ui)

    monkeypatch.setattr(simpledialog, "askstring", ask)
    monkeypatch.setattr("tkinter.Tk", lambda: root)
    monkeypatch.setattr(count_window, "CountWindow", collect)
    monkeypatch.setattr(root, "mainloop", operate)
    assert count_window.launch(setup.args) == code
    assert bool(opened) == bool(password)
    assert not setup.sent


def test_synthetic_launch_skips_password_dialog_and_closes_vault(root, setup, monkeypatch):
    from tkinter import simpledialog

    setup.args.practice = True
    setup.args.practice_passphrase = PASSWORD
    opened = []
    original = count_window.CountWindow

    def collect(*args):
        opened.append(original(*args))
        return opened[-1]

    def operate():
        ui = opened[0]
        _settle(ui)
        assert "Synthetic" in root.title()
        assert "disappear" in ui.details.get("1.0", "end")
        ui.close()
        deadline = monotonic() + 3
        while root.winfo_exists() and monotonic() < deadline:
            root.update()
            sleep(0.005)
        assert not root.winfo_exists()

    monkeypatch.setattr(
        simpledialog, "askstring", lambda *a, **kw: pytest.fail("Unexpected prompt")
    )
    monkeypatch.setattr("tkinter.Tk", lambda: root)
    monkeypatch.setattr(count_window, "CountWindow", collect)
    monkeypatch.setattr(root, "mainloop", operate)
    assert count_window.launch(setup.args) == 0
    assert opened[0].worker.closed.is_set()
    assert not setup.sent


def test_earlier_session_can_attach_its_result_without_resubmitting(root, setup, monkeypatch):
    from tkinter import Toplevel

    from aitwin.vault import Vault

    from humanai_coordination import collection_review, outcomes

    # Emulate a v0.12 session with a valid submission and its original unmodified note.
    args = setup.args
    with Vault.open(args.vault, PASSWORD) as vault:
        original = vault.get(args.id)
    finish = _others(setup)
    ui = count_window.CountWindow(Toplevel(root), args, PASSWORD)
    _settle(ui)
    _click(ui, "enroll")
    _click(ui, "accept")
    _click(ui, "submit")
    _click(ui, "accept")
    finish(ui.summary, 29)
    _close(ui)
    with Vault.open(args.vault, PASSWORD) as vault:
        vault.replace(args.id, {k: v for k, v in original.items() if k != "id"})
        before = vault.revision()

    reopened = count_window.CountWindow(root, args, PASSWORD)
    _settle(reopened)
    assert "Review earlier result" in _click(reopened, "status")
    assert reopened.buttons["submit"].cget("text") == "Review earlier result"
    request = reopened.worker.request

    def link(action):
        assert action == "link"
        request(action)

    monkeypatch.setattr(reopened.worker, "request", link)
    _click(reopened, "submit")
    assert reopened.buttons["accept"].cget("text") == "Save local status"
    assert "without sending another count" in reopened.details.get("1.0", "end")
    assert "Cancelled" in _click(reopened, "decline")
    with Vault.open(args.vault, PASSWORD) as vault:
        assert vault.revision() == before
    _click(reopened, "submit")
    assert "totals differ" in _click(reopened, "accept")
    assert reopened.buttons["submit"].instate(["disabled"])
    assert setup.sent.count("masked-count") == 1
    _close(reopened)
    with Vault.open(args.vault, PASSWORD) as vault:
        record = vault.get(args.id)
        assert collection_review.status(record, outcomes.read(record))["decision"] == "held"
