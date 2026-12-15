"""A signed final count follows the original order through both private channels."""

import asyncio

import pytest
from test_private_market import NOW, group
from websockets.exceptions import ConnectionClosedError

from humanai_coordination import count_mask, handoff, ledger, market, private_relay, transport
from humanai_coordination import private_market as trade
from humanai_coordination.cli import _write_message
from humanai_coordination.messages import message_id
from humanai_coordination.private_cli import Exchange
from humanai_coordination.private_client import RelayExchange


@pytest.fixture
def booked(tmp_path, monkeypatch):
    d = group()
    d.key = d.seller.public_key
    d.order = trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals, now=NOW)
    d.receipt = ledger.reserve(
        d.store, d.seller, d.req, d.quotes[1], d.order, d.supply, tmp_path / "db", now=NOW
    )
    monkeypatch.setattr(market, "time", lambda: d.r.pickup.ends_at)
    monkeypatch.setattr(handoff, "time", lambda: d.r.pickup.ends_at)
    d.final = handoff.issue(d.store, d.seller, d.order, d.receipt, collected=66)
    d.board, d.stores, d.tls = (tmp_path / name for name in ("board", "store", "tls"))
    d.board.mkdir()
    (d.stores / d.key).mkdir(parents=True)
    d.shop = Exchange(d.stores / d.key, d.store, 1, store=True)
    d.homes = Exchange(d.board, d.r, 1)
    for box in (d.shop, d.homes):
        box.send(d.order)
    return d


def changed(d, **fields):
    payload = {**d.final["payload"], **fields}
    return d.seller.sign("handoff", d.r.round_id, payload, d.r.coordinator)


def test_supplier_reports_after_expiry_and_households_recover_after_restart(booked):
    d = booked
    transport.certificate(d.tls, "127.0.0.1")

    def start():
        return private_relay.serve(d.r, d.hub, d.board, d.stores, d.tls)

    async def run():
        async with start() as (board, store):
            supplier = RelayExchange(d.store, d.seller, store, 5, store=True)
            assert (
                await asyncio.to_thread(
                    supplier.read, "reservation", d.r.coordinator, closed_ok=True
                )
                == d.order
            )
            await asyncio.to_thread(supplier.send, d.receipt)
            await asyncio.to_thread(supplier.send, d.final)
            await asyncio.to_thread(supplier.send, d.final)
            with pytest.raises(ValueError):
                await asyncio.to_thread(supplier.send, changed(d, collected=65, released=7))
            # Authenticate directly to exercise the relay's audience checks independently.
            for actor, endpoint, kind, key in [
                (d.seller, store, "handoff", d.key),
                (d.seller, store, "receipt", d.key),
                (d.other, store, "handoff", d.key),
                (d.seller, store, "approval", d.a.public_key),
                (d.seller, board, "handoff", d.key),
            ]:
                with pytest.raises((ValueError, ConnectionClosedError)):
                    await transport.exchange(
                        d.store,
                        actor,
                        d.r.coordinator,
                        endpoint,
                        {"kinds": [kind], "keys": [key]},
                        protocol="private-store" if endpoint == store else "private-board",
                    )
        assert not d.homes._file("handoff", d.key).exists()
        receipt = d.shop.read("receipt", d.key, closed_ok=True)
        final = d.shop.read("handoff", d.key, closed_ok=True)
        assert handoff.verify(d.r, d.order, receipt, final)["collected"] == 66
        d.homes.send(receipt)
        d.homes.send(final)
        async with start() as (board, _):
            for role, actor in zip(d.clients, d.owners, strict=True):
                owner = RelayExchange(role, actor, board, 5)
                row = await asyncio.to_thread(owner.read, "handoff", d.key, closed_ok=True)
                assert row == d.final
                assert handoff.verify(role, d.order, receipt, row)["released"] == 6

    asyncio.run(run())


def test_publication_requires_the_selected_suppliers_exact_receipt_and_time(booked):
    d = booked
    supplier = private_relay._Channel(d.shop, d.key)
    board = private_relay._Channel(d.homes)

    async def run():
        with pytest.raises(ValueError):
            await supplier(d.key, {"put": d.final})
        d.shop.send(d.receipt)
        for invalid in (
            changed(d, receipt_id="0" * 64),
            changed(d, collected=65),
            changed(d, recorded_at=d.r.pickup.starts_at - 1),
            changed(d, recorded_at=d.r.pickup.ends_at + 1),
            changed(d, household_units=24),
            d.other.sign("handoff", d.r.round_id, d.final["payload"], d.r.coordinator),
            d.seller.sign("handoff", d.r.round_id, d.final["payload"], d.a.public_key),
        ):
            with pytest.raises(ValueError):
                await supplier(d.key, {"put": invalid})
        with pytest.raises(ValueError):
            await board(d.a.public_key, {"put": d.final})
        assert not d.shop._file("handoff", d.key).exists()
        assert await supplier(d.key, {"put": d.final}) == {"stored": message_id(d.final)}
        # Even a correctly signed file in the coordinator's board must match the receipt.
        d.homes.send(d.receipt)
        _write_message(d.homes._file("handoff", d.key), changed(d, released=0))
        with pytest.raises(ValueError):
            await board(d.a.public_key, {"kinds": ["handoff"], "keys": [d.key]})

    asyncio.run(run())


def test_reject_household_details_before_sending_a_shop_result(booked, monkeypatch):
    d = booked

    async def inspect(role, owner, peer, endpoint, action, **options):
        action()
        pytest.fail("Unexpected household information sent to the network.")

    monkeypatch.setattr(transport, "exchange", inspect)
    supplier = RelayExchange(d.store, d.seller, None, 5, store=True)
    for invalid in (
        changed(d, home=d.a.public_key),
        changed(d, receipt_id="private note"),
        changed(d, collected=True),
        changed(d, released=-1),
        changed(d, recorded_at=d.r.pickup.ends_at + 1),
    ):
        with pytest.raises(ValueError):
            supplier.send(invalid)


@pytest.mark.parametrize("kind", ["receipt", "handoff"])
def test_signed_files_reached_by_symlink_are_never_accepted(booked, tmp_path, kind, monkeypatch):
    d = booked
    supplier = private_relay._Channel(d.shop, d.key)
    external = tmp_path / "external.json"
    _write_message(external, d.receipt if kind == "receipt" else d.final)
    if kind == "handoff":
        d.shop.send(d.receipt)
    slot = d.shop._file(kind, d.key)
    try:
        slot.symlink_to(external)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Windows without link privileges can still exercise the refusal path.
        slot.write_bytes(external.read_bytes())
        original = type(slot).is_symlink
        monkeypatch.setattr(type(slot), "is_symlink", lambda p: p == slot or original(p))
    with pytest.raises(ValueError, match="original message file"):
        asyncio.run(supplier(d.key, {"put": d.final}))


def test_late_collection_relays_only_masked_counts_to_households(booked):
    d = booked
    d.homes.send(d.receipt)
    d.homes.send(d.final)
    transport.certificate(d.tls, "127.0.0.1")
    secrets = [count_mask.generate() for _ in d.owners]
    keys = [count_mask.public(secret) for secret in secrets]
    digest = message_id(d.final)
    roster = count_mask.roster_id(digest, keys)
    enrollments, counts = [], []
    for actor, secret, key, received in zip(d.owners, secrets, keys, [24, 18, 24], strict=True):
        fields = {"handoff_id": digest, "mask_key": key}
        enrollments.append(actor.sign("collection-key", d.r.round_id, fields))
        value = count_mask.masked(secret, digest, keys, received)
        counts.append(
            actor.sign(
                "collection-count", d.r.round_id, dict(fields, roster_id=roster, value=value)
            )
        )

    async def run():
        async with private_relay.serve(d.r, d.hub, d.board, d.stores, d.tls) as (board, store):
            homes = [
                RelayExchange(role, actor, board, 5)
                for role, actor in zip(d.clients, d.owners, strict=True)
            ]
            for messages in (enrollments, counts):
                kind = messages[0]["kind"]
                for home, row in zip(homes, messages, strict=True):
                    await asyncio.to_thread(home.send, row)
                rows = await asyncio.to_thread(homes[0].households, kind, closed_ok=True)
                assert rows == sorted(messages, key=lambda message: message["sender"])
                with pytest.raises(ConnectionClosedError):
                    await transport.exchange(
                        d.store,
                        d.seller,
                        d.r.coordinator,
                        store,
                        {"kinds": [kind], "keys": [d.a.public_key]},
                        protocol="private-store",
                    )
            assert count_mask.matches(
                [row["payload"]["value"] for row in rows], d.final["payload"]["collected"]
            )

    asyncio.run(run())


def test_collection_requires_a_published_verified_handoff_and_strict_fields(booked):
    d = booked
    d.homes.send(d.receipt)
    board = private_relay._Channel(d.homes)
    fields = {
        "handoff_id": message_id(d.final),
        "mask_key": count_mask.public(count_mask.generate()),
    }
    count = dict(fields, roster_id="1" * 64, value=0)

    async def publish(kind, payload, recipient=None):
        row = d.a.sign(kind, d.r.round_id, payload, recipient)
        await board(d.a.public_key, {"put": row})

    async def run():
        with pytest.raises(ValueError):
            await publish("collection-key", fields)
        d.homes.send(d.final)
        for kind, payload in (("collection-key", fields), ("collection-count", count)):
            with pytest.raises(ValueError):
                await publish(kind, payload, d.r.coordinator)
            for changes in ({"mask_key": "0" * 64}, {"received": 24}, {"handoff_id": "1" * 64}):
                with pytest.raises(ValueError):
                    await publish(kind, {**payload, **changes})
        for changes in (
            {"roster_id": "private"},
            {"value": True},
            {"value": -1},
            {"value": count_mask._MODULUS},
        ):
            with pytest.raises(ValueError):
                await publish("collection-count", {**count, **changes})
        await publish("collection-key", fields)
        # Replacing a previously verified local handoff invalidates stored reports on read.
        slot = d.homes._file("handoff", d.key)
        slot.unlink()
        _write_message(slot, changed(d, collected=61))
        with pytest.raises(ValueError):
            await board(d.b.public_key, {"kinds": ["collection-key"], "keys": [d.a.public_key]})

    asyncio.run(run())
