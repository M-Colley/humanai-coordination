"""Authenticated relay behavior for independent household and shop clients."""

import asyncio
from dataclasses import replace

import pytest
from test_private_market import NOW, group
from websockets.exceptions import WebSocketException

from humanai_coordination import (
    consent,
    ledger,
    market,
    private_channels,
    private_relay,
    transport,
)
from humanai_coordination import private_market as trade
from humanai_coordination.cli import _write_message
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.private_cli import Exchange


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "time", lambda: NOW)
    d = group()
    d.board = tmp_path / "board"
    d.store_root = tmp_path / "store"
    d.tls = tmp_path / "tls"
    d.board.mkdir()
    d.store_root.mkdir()
    d.box = Exchange(d.board, d.r, 1)
    d.channel = private_relay._Channel(d.box)
    return d


def get(kind, *keys):
    return {"kinds": [kind], "keys": list(keys)}


def test_exact_retries_partial_batches_and_immutable_slots(setup):
    d = setup
    a, b, c = (actor.public_key for actor in d.owners)

    async def run():
        for row in (d.invitations[0], d.invitations[2], d.invitations[0]):
            assert await d.channel(row["sender"], {"put": row}) == {"stored": message_id(row)}
        answer = await d.channel(b, get("demand-enrollment", c, b, a))
        assert answer == {"messages": [d.invitations[2], d.invitations[0]]}
        assert await d.channel(b, get("masked-demand", c)) == {"messages": []}
        conflict = d.a.sign("demand-enrollment", d.r.round_id, d.invitations[1]["payload"])
        with pytest.raises(ValueError):
            await d.channel(a, {"put": conflict})
        assert d.box.read("demand-enrollment", a) == d.invitations[0]

    asyncio.run(run())
    assert len(list(d.board.iterdir())) == 2


def test_household_cannot_publish_private_or_unexpected_data(setup):
    d = setup
    a = d.a.public_key
    invite = d.invitations[0]
    votes = d.tickets[0].vote(message_id(d.quotes[1]), (True, True, True))
    rows = [invite, d.counts[0], votes, d.commitments[0], d.approvals[0]]
    invalid = [
        d.needs[0],
        d.proposals[0],
        d.req,
        d.quotes[1],
        d.invitations[1],
        d.a.sign(invite["kind"], "another", invite["payload"]),
        d.a.sign(invite["kind"], d.r.round_id, invite["payload"], d.r.coordinator),
        d.a.sign("approval", d.r.round_id, d.approvals[0]["payload"]),
        d.a.sign("masked-vote", d.r.round_id, {**votes["payload"], "slots": ["0" * 32] * 2}),
        d.a.sign("masked-demand", d.r.round_id, {**d.counts[0]["payload"], "masked": True}),
        d.a.sign(
            "approval",
            d.r.round_id,
            {**d.approvals[0]["payload"], "proposal_id": "personal note"},
            d.r.coordinator,
        ),
        {**invite, "signature": "0" * 128},
        *[
            d.a.sign(
                row["kind"], d.r.round_id, {**row["payload"], "note": "private"}, row["recipient"]
            )
            for row in rows
        ],
    ]

    async def run():
        for item in invalid:
            with pytest.raises(ValueError):
                await d.channel(a, {"put": item})
        assert not list(d.board.iterdir())
        for row in rows:
            assert await d.channel(a, {"put": row}) == {"stored": message_id(row)}
            assert await d.channel(d.b.public_key, get(row["kind"], a)) == {"messages": [row]}

    asyncio.run(run())


def test_read_only_authorized_slots_and_recheck_saved_files(setup):
    d = setup
    a, b = d.a.public_key, d.b.public_key
    path = d.box._file("demand-enrollment", a)
    _write_message(path, d.invitations[1])

    async def run():
        for action in [
            get("demand-enrollment", a),
            get("masked-vote", b, b),
            get("masked-demand", *([a] * 17)),
            get("approval", d.r.coordinator),
            get("need", a),
            get("reservation", a),
            get("quote", *d.r.suppliers),
            get("receipt", "unrecognized"),
            get("not-selected", d.r.coordinator),
            {"kinds": [None], "keys": [a]},
            {"kinds": [], "keys": [a]},
            {"kinds": ["approval"], "keys": []},
            {"kinds": ["approval"], "keys": [{}]},
            {"kinds": ["approval", "masked-demand"], "keys": [a]},
            {"put": d.invitations[0], "unexpected": True},
        ]:
            with pytest.raises(ValueError):
                await d.channel(b, action)
        for actor in (d.seller, d.hub, Identity.generate()):
            with pytest.raises(ValueError):
                await d.channel(actor.public_key, get("masked-demand", a))

    asyncio.run(run())


def test_shop_scoped_delivery_and_recovery_after_expiry(tmp_path, setup, monkeypatch):
    d = setup
    shop = d.seller.public_key
    hub = d.hub.public_key
    supplier_box = Exchange(d.store_root, d.store, 1, store=True)
    channel = private_relay._Channel(supplier_box, shop)
    quote = d.quotes[1]
    order = trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals)
    receipt = ledger.reserve(d.store, d.seller, d.req, quote, order, d.supply, tmp_path / "db")

    async def run():
        supplier_box.send(d.req)
        for invalid in [
            get("approval", d.a.public_key),
            get("quote", d.other.public_key),
            get("receipt", shop),
            get("request", hub, hub),
            {"put": d.invitations[0]},
            {"put": d.quotes[0]},
            {"put": receipt},
            {"put": d.seller.sign("quote", d.r.round_id, {**quote["payload"], "extra": 1}, hub)},
            {
                "put": d.seller.sign(
                    "quote", d.r.round_id, {**quote["payload"], "request_id": "a" * 64}, hub
                )
            },
        ]:
            with pytest.raises(ValueError):
                await channel(shop, invalid)
        with pytest.raises(ValueError):
            await channel(d.other.public_key, get("request", hub))
        assert await channel(shop, get("request", hub)) == {"messages": [d.req]}
        assert await channel(shop, {"put": quote}) == {"stored": message_id(quote)}
        supplier_box.send(order)
        d.box.send(order)
        monkeypatch.setattr(market, "time", lambda: d.r.expires_at)
        for box, sender, action in [
            (channel, shop, {"put": quote}),
            (channel, shop, get("request", hub)),
            (d.channel, d.a.public_key, {"put": d.approvals[0]}),
            (d.channel, d.a.public_key, get("masked-demand", d.b.public_key)),
        ]:
            with pytest.raises(ValueError):
                await box(sender, action)
        wait = {"kinds": ["reservation", "not-selected"], "keys": [hub]}
        assert await channel(shop, wait) == {"messages": [order]}
        assert await channel(shop, {"put": receipt}) == {"stored": message_id(receipt)}
        d.box.send(receipt)
        assert await d.channel(d.a.public_key, get("reservation", hub)) == {"messages": [order]}
        assert await d.channel(d.a.public_key, get("receipt", shop)) == {"messages": [receipt]}

    asyncio.run(run())


def test_two_listeners_isolate_participants_and_survive_bad_requests(setup):
    d = setup
    transport.certificate(d.tls, "127.0.0.1")

    async def run():
        async with private_relay.serve(d.r, d.hub, d.board, d.store_root, d.tls) as (
            board,
            store,
        ):

            async def call(owner, endpoint, body):
                role = replace(d.r, buyers=(owner.public_key,)) if owner in d.owners else d.store
                which = "private-board" if endpoint == board else "private-store"
                msg = await transport.exchange(
                    role, owner, d.r.coordinator, endpoint, body, protocol=which
                )
                return msg["payload"]["result"]

            for actor, endpoint, action in [
                (d.seller, board, get("request", d.r.coordinator)),
                (d.a, store, get("request", d.r.coordinator)),
                (Identity.generate(), store, get("request", d.r.coordinator)),
                (d.a, board, {"put": d.proposals[0]}),
                (d.seller, store, {"put": d.quotes[0]}),
            ]:
                with pytest.raises((WebSocketException, ValueError)):
                    await call(actor, endpoint, action)
            waiting = asyncio.create_task(
                call(d.b, board, get("demand-enrollment", d.a.public_key))
            )
            assert await call(d.a, board, {"put": d.invitations[0]}) == {
                "stored": message_id(d.invitations[0])
            }
            assert await waiting == {"messages": [d.invitations[0]]}
            loser = d.other.public_key
            decline = d.hub.sign(
                "not-selected", d.r.round_id, {"quote_id": message_id(d.quotes[0])}, loser
            )
            choice = {"kinds": ["reservation", "not-selected"], "keys": [d.r.coordinator]}
            other = Exchange(d.store_root / loser, d.store, 1, store=True)
            other.send(d.req)
            await call(d.other, store, {"put": d.quotes[0]})
            other.send(decline)
            assert await call(d.other, store, choice) == {"messages": [decline]}
            assert await call(d.seller, store, choice) == {"messages": []}

    asyncio.run(run())


@pytest.mark.parametrize(
    "field",
    [
        {
            "pickup": {
                "site": "shop",
                "starts_at": 250,
                "ends_at": 450,
                "handoffs": True,
                "previous_round_id": None,
            }
        },
        {"quantity": True},
        {"unit_minor": 0},
        {"request_id": "household note"},
        {"stock": 90},
    ],
)
def test_seller_fields_must_match_the_public_terms(setup, field):
    d = setup
    row = d.seller.sign(
        "quote", d.r.round_id, {**d.quotes[1]["payload"], **field}, d.r.coordinator
    )
    with pytest.raises(ValueError):
        private_channels.shop_fields(row, d.store)


def test_service_rejects_configuration_mismatches(setup):
    d = setup
    default = dict(role=d.r, identity=d.hub, board=d.board, store=d.store_root, tls=d.tls)

    async def run():
        for changes in [
            {"role": d.store},
            {"role": d.clients[0]},
            {"identity": d.a},
            {"board_port": -1},
            {"store_port": 65536},
            {"board_port": 24590, "store_port": 24590},
            {"board": d.store_root},
            {"tls": d.board / "credentials"},
        ]:
            with pytest.raises(ValueError):
                async with private_relay.serve(**{**default, **changes}):
                    pytest.fail("Invalid relay opened a listener.")

    asyncio.run(run())


def test_one_hundred_approvals_and_sixteen_key_pages_fit_the_wire(setup):
    """Use all 100 roster keys in a signed reservation with a real TLS exchange."""
    d = setup
    owners = [Identity.generate() for _ in range(100)]
    keys = tuple(owner.public_key for owner in owners)
    group_role = replace(d.r, buyers=keys, approval_keys=keys)
    board = Exchange(d.board, group_role, 1)
    owner_role = replace(group_role, buyers=keys[:1])
    store = replace(group_role, buyers=(), pool=None)
    request = d.hub.sign("request", group_role.round_id, {**group_role.terms, "quantity": 100})
    quote = market.quote(store, d.seller, request, d.supply)
    claims = {**quote["payload"], "quote_id": message_id(quote)}
    offer = consent._offer(d.seller.public_key, claims)
    approvals = {}
    for owner in owners:
        fields = dict(plan_id="b" * 64, offer_id=offer, proposal_id=owner.public_key)
        approval = owner.sign("approval", group_role.round_id, fields, group_role.coordinator)
        approvals[owner.public_key] = approval
    for key in keys[:16]:
        board.send(approvals[key])
    claims["consent"] = consent.certificate(group_role, approvals)
    order = d.hub.sign("reservation", group_role.round_id, claims, d.seller.public_key)
    board.send(order)
    transport.certificate(d.tls, "127.0.0.1")

    async def run():
        async with private_relay.serve(group_role, d.hub, d.board, d.store_root, d.tls) as (
            endpoint,
            _,
        ):

            async def read(command):
                reply = await transport.exchange(
                    owner_role,
                    owners[0],
                    group_role.coordinator,
                    endpoint,
                    command,
                    protocol="private-board",
                )
                return reply["payload"]["result"]["messages"]

            with pytest.raises(WebSocketException):
                await read(get("approval", *keys[:17]))
            assert await read(get("approval", *keys[:16])) == [
                approvals[key] for key in keys[:16]
            ]
            assert await read(get("reservation", group_role.coordinator)) == [order]

    asyncio.run(run())
