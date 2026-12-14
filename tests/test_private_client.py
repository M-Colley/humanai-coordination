"""Recipient checks, owner withdrawal, exact retry and signed slot reads."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_private_market import NOW, group

from humanai_coordination import market, private_cli, private_relay, transport
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.private_client import RelayExchange


@pytest.fixture
def d(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "time", lambda: NOW)
    d = group()
    d.tls = tmp_path / "tls"
    d.board = tmp_path / "board"
    d.store_root = tmp_path / "store"
    d.board.mkdir()
    d.store_root.mkdir()
    transport.certificate(d.tls, "127.0.0.1")
    return d


def serve(d, action):
    async def run():
        async with private_relay.serve(d.r, d.hub, d.board, d.store_root, d.tls) as (
            board,
            store,
        ):
            box = RelayExchange(d.clients[0], d.a, board, 5)
            await asyncio.to_thread(action, box, store)

    asyncio.run(run())


def test_check_permission_after_authentication_before_preparing_approval(d, monkeypatch):
    events = []
    original = d.hub.sign

    def hello(*args, **kwargs):
        msg = original(*args, **kwargs)
        if msg["kind"] == "hello":
            events.append("hello")
        return msg

    monkeypatch.setattr(d.hub, "sign", hello)

    @contextmanager
    def withdrawn():
        assert events == ["hello"]
        events.append("withdrawn")
        raise ValueError("Permission withdrawn during the connection.")
        yield

    def run(box, shop):
        with pytest.raises(ValueError, match="withdrawn"):
            box.send(lambda: pytest.fail("Signed without permission."), send_guard=withdrawn)

    serve(d, run)
    assert events == ["hello", "withdrawn"] and not list(d.board.iterdir())


@pytest.mark.parametrize("fault", ["other role", "other key", "wrong terms", "wrong port"])
def test_never_prepare_a_message_for_an_unverified_peer(d, fault):
    def run(box, store):
        if fault == "other role":
            with pytest.raises(ValueError):
                RelayExchange(d.clients[0], d.b, box.endpoint, 5)
            return
        if fault == "other key":
            box.round = replace(box.round, coordinator=Identity.generate().public_key)
        if fault == "wrong terms":
            box.round = replace(box.round, pool=market.CostPool(89, 6))
        if fault == "wrong port":
            box.endpoint = store
        with pytest.raises((ValueError, ConnectionError)):
            box.send(lambda: pytest.fail("Prepared a message for the wrong relay."))

    serve(d, run)
    assert not list(d.board.iterdir())


@pytest.mark.parametrize("withdraw", [True, False])
def test_lost_ack_rechecks_permission_and_never_signs_a_second_decision(d, monkeypatch, withdraw):
    original = transport.exchange
    actions = []
    prepared = []
    guards = []

    @contextmanager
    def guard():
        guards.append(True)
        if withdraw and actions:
            raise ValueError("Withdrawn before retry.")
        yield

    def decision():
        prepared.append(True)
        return d.approvals[0]

    async def interrupted(*args, **kwargs):
        reply = await original(*args, **kwargs)
        actions.append(reply["payload"]["result"])
        if len(actions) == 1:
            raise ConnectionResetError
        return reply

    monkeypatch.setattr(transport, "exchange", interrupted)

    def run(box, store):
        if withdraw:
            with pytest.raises(ValueError, match="Withdrawn"):
                box.send(decision, send_guard=guard)
        else:
            box.send(decision, send_guard=guard)

    serve(d, run)
    assert len(prepared) == 1 and len(guards) == 3
    assert actions == [{"stored": message_id(d.approvals[0])}] * (1 if withdraw else 2)
    assert len(list(d.board.iterdir())) == 1


def test_guard_excludes_transport_signing_and_detects_withdrawal_during_it(d, monkeypatch):
    original = d.a.sign
    locked = False
    withdrawn = False

    @contextmanager
    def guard():
        nonlocal locked
        if withdrawn:
            raise ValueError("Revoked while signing.")
        locked = True
        try:
            yield
        finally:
            locked = False

    def sign(kind, *args, **kwargs):
        nonlocal withdrawn
        if kind == "deliver":
            assert not locked
            withdrawn = True
        return original(kind, *args, **kwargs)

    monkeypatch.setattr(d.a, "sign", sign)

    def run(box, store):
        with pytest.raises(ValueError, match="Revoked while signing"):
            box.send(lambda: d.approvals[0], send_guard=guard)

    serve(d, run)
    assert withdrawn and not list(d.board.iterdir())


def test_reject_private_fields_before_network_publication(d, monkeypatch):
    calls = []

    async def fake(role, owner, peer, endpoint, action, *, send_guard, protocol):
        with send_guard():
            calls.append(action())
        pytest.fail("Unexpected publication.")

    monkeypatch.setattr(transport, "exchange", fake)

    def run(home, store):
        shop = RelayExchange(d.store, d.seller, store, 5, store=True)
        for actor, agent, row in [(d.a, home, d.approvals[0]), (d.seller, shop, d.quotes[1])]:
            extra = actor.sign(
                row["kind"], d.r.round_id, {**row["payload"], "note": "private"}, d.r.coordinator
            )
            with pytest.raises(ValueError):
                agent.send(extra)
        for row in (d.needs[0], d.proposals[0], d.invitations[1]):
            with pytest.raises(ValueError):
                home.send(row)

    serve(d, run)
    assert not calls


def test_bad_ack_or_returned_slot_fails(d, monkeypatch):
    async def wrong(*args, **kwargs):
        action = args[4]
        if callable(action):
            action()
            return {"payload": {"result": {"stored": "0" * 64}}}
        return {"payload": {"result": {"messages": [d.invitations[1]]}}}

    monkeypatch.setattr(transport, "exchange", wrong)
    box = RelayExchange(d.clients[0], d.a, None, 5)
    with pytest.raises(ValueError, match="acknowledged"):
        box.send(d.invitations[0])
    with pytest.raises(ValueError, match="different"):
        box.read("demand-enrollment", d.a.public_key)


def test_supplier_cannot_use_a_link_to_another_store(d):
    wrong = d.store_root / d.other.public_key
    wrong.mkdir()
    try:
        (d.store_root / d.seller.public_key).symlink_to(wrong, target_is_directory=True)
    except OSError:
        pytest.skip("Creating a symlink requires host support.")
    with pytest.raises(ValueError, match="supplier messages"):
        private_cli._shop(
            SimpleNamespace(store=d.store_root, timeout=1), d.r, d.seller.public_key
        )
