"""Robust cost proposals across buyer-only and supplier-only views of one agreement."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from humanai_coordination import household, market
from humanai_coordination.agents import Coordinator
from humanai_coordination.alternatives import describe, revised
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import certificate, exchange, listen

NOW = 1_800_000_000
UNITS = (24, 18, 30)


@pytest.fixture
def group():
    hub, shop = Identity.generate(), Identity.generate()
    people = [Identity.generate() for _ in UNITS]
    round_ = market.Round(
        "journey",
        "diapers",
        "north",
        "GBP",
        NOW + 300,
        hub.public_key,
        tuple(o.public_key for o in people),
        (shop.public_key,),
        market.Pickup("shop", NOW + 600, NOW + 900, 1),
        market.CostPool(90, 6),
    )
    return round_, hub, shop, people


def needs(role, owners):
    return [
        market.need(role, owner, quantity=q, reference_unit_minor=29, max_unit_minor=28, now=NOW)
        for owner, q in zip(owners, UNITS, strict=True)
    ]


def offers(role, hub, shop, owners, price=27):
    orders = needs(role, owners)
    supplier = replace(role, buyers=(), pool=None)
    request = market.request(role, hub, orders, now=NOW)
    supply = market.Supply(role.sku, role.region, role.currency, 100, 19, 4, ((10, price),))
    quote = market.quote(supplier, shop, request, supply, now=NOW)
    proposals = market.propose(role, hub, orders, request, [quote], now=NOW)
    return orders, proposals


def approve(role, people, orders, proposals):
    return [
        market.approve(role, p, n, o, confirm=message_id(o), now=NOW)
        for p, n, o in zip(people, orders, proposals, strict=True)
    ]


def test_signed_shares_and_common_approval_keep_buyer_terms_from_shop(group):
    role, hub, shop, people = group
    orders, proposals = offers(*group)
    details = []
    for person, order, proposal, fee in zip(people, orders, proposals, (30, 18, 42), strict=True):
        local = replace(role, buyers=(person.public_key,))
        review = market.review(local, order, proposal)
        share = review["pool"]
        assert share["expense_minor"] == 90 and share["shortfall_units"] == 6
        assert share["minimum_units"] == review["quantity"] - 6
        assert share["share_minor"] == fee and share["minimum_saving_minor"] == 6
        assert review["savings_minor"] == review["quantity"] * 2
        details.append(share)
    assert len({d["allocation_id"] for d in details}) == 1
    signed = approve(role, people, orders, proposals)
    packet = market.finalize(role, hub, orders, proposals, signed, now=NOW)
    terms = proposals[0]["payload"]
    public = json.dumps([terms["request"], terms["quote"], packet])
    assert not any(k in public for k in (*role.buyers, *details[0], "pool"))
    assert all("pool" not in n["payload"] for n in orders)


def test_offer_fails_even_at_acceptable_price_if_someone_could_lose(group):
    with pytest.raises(market.NoAffordablePlan):
        offers(*group, price=28)
    role, *others = group
    with pytest.raises(market.NoAffordablePlan):
        offers(replace(role, pool=market.CostPool(106, 6)), *others)
    with pytest.raises(market.NoAffordablePlan):
        offers(replace(role, pool=market.CostPool(1, 18)), *others)


def test_roles_and_options_bind_the_pool_only_between_households(group):
    role, _, _, owners = group
    assert market.Round.from_dict(role.to_dict()) == role
    assert market._agreement(role, supplier=True) == market._agreement(replace(role, pool=None))
    changed = replace(role, pool=market.CostPool(89, 6))
    assert market._agreement(role) != market._agreement(changed)
    with pytest.raises(ValueError, match="agreed pickup"):
        market._needs(changed, needs(role, owners))
    original = replace(
        role, pool=None, round_id="earlier", pickup=replace(role.pickup, handoffs=3)
    )
    revised_role = replace(role, pickup=replace(role.pickup, previous_round_id="earlier"))
    assert revised(original, describe(revised_role)) == revised_role
    assert (
        revised(
            replace(original, pickup=role.pickup, pool=role.pool),
            describe(replace(revised_role, pool=None)),
        ).pool
        is None
    )
    for bad in (dict(buyers=()), dict(pickup=None), dict(pickup=original.pickup)):
        with pytest.raises(ValueError):
            replace(role, **bad)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"expense_minor": 1, "shortfall_units": False},
        {"expense_minor": 1, "shortfall_units": -1},
        {"expense_minor": 1, "shortfall_units": 10001},
        {"expense_minor": 0, "shortfall_units": 1, "extra": True},
        {"expense_minor": True, "shortfall_units": 1},
        {"expense_minor": 100000000001, "shortfall_units": 1},
    ],
)
def test_malformed_pool_is_rejected(group, bad):
    role, *_ = group
    with pytest.raises(ValueError):
        market.Round.from_dict({**role.to_dict(), "pool": bad})


def _resign(hub, offer, **changes):
    payload = offer["payload"]
    return hub.sign(
        "proposal",
        offer["round_id"],
        {**payload, "pool": {**payload["pool"], **changes}},
        offer["recipient"],
    )


@pytest.mark.parametrize(
    "change",
    [
        dict(share_minor=31),
        dict(share_minor=True),
        dict(share_minor=-1),
        dict(share_minor=36, minimum_saving_minor=0),
        dict(allocation_id="abc"),
        dict(minimum_units=19),
        dict(shortfall_units=5),
        dict(expense_minor=91),
        dict(minimum_saving_minor=7),
    ],
)
def test_signed_but_inconsistent_offer_is_rejected_locally(group, change):
    role, hub, *_ = group
    orders, proposals = offers(*group)
    with pytest.raises(ValueError):
        market.review(role, orders[0], _resign(hub, proposals[0], **change))


def test_private_minimum_only_controls_consent(group):
    role, _, _, people = group
    orders, proposals = offers(*group)
    params = role, people[0], orders[0], proposals[0]
    confirm = message_id(proposals[0])
    standard = market.approve(*params, confirm=confirm, now=NOW)
    assert standard == market.approve(
        *params, confirm=confirm, now=NOW, extra_pickup_minor=3, minimum_gain_minor=3
    )
    with pytest.raises(market.NoAffordablePlan):
        market.approve(
            *params, confirm=confirm, now=NOW, extra_pickup_minor=3, minimum_gain_minor=4
        )
    with pytest.raises(ValueError):
        market.approve(*params, confirm=confirm, now=NOW, extra_pickup_minor=-1)


@pytest.mark.parametrize("attack", ["reassign", "reduce", "change_id"])
def test_all_signatures_cannot_authorize_a_different_split(group, attack):
    role, hub, _, people = group
    orders, proposals = offers(*group)
    if attack == "change_id":
        proposals = [_resign(hub, p, allocation_id="e" * 64) for p in proposals]
    else:
        proposals[0] = _resign(hub, proposals[0], share_minor=29, minimum_saving_minor=7)
        if attack == "reassign":
            proposals[1] = _resign(hub, proposals[1], share_minor=19, minimum_saving_minor=5)
    # Each buyer sees a consistent individual quote. Check the complete plan, too.
    approvals = approve(role, people, orders, proposals)
    with pytest.raises(ValueError, match="same computed"):
        market.finalize(role, hub, orders, proposals, approvals, now=NOW)


def test_forecast_covers_shortage_and_binds_expense(group):
    role, _, _, people = group
    end = datetime.fromtimestamp(NOW, UTC).date()
    inventory = household.Inventory(
        role.sku,
        tuple(household.StockCount(end - timedelta(days=d), 12 + 4 * d, 0) for d in (9, 6, 3, 0)),
    )
    policy = dict(
        target_days=9,
        pack_size=6,
        reference_unit_minor=29,
        max_unit_minor=28,
        extra_pickup_minor=18,
        now=NOW,
    )
    forecast = household.preview_need(role, people[0].public_key, inventory, **policy)
    assert forecast["minimum_units"] == 18
    assert forecast["max_unit_minor"] == 27
    assert forecast["minimum_net_saving_minor"] == 18
    changed = replace(role, pool=market.CostPool(89, 6))
    with pytest.raises(ValueError, match="exact current"):
        household.approve_need(
            changed, people[0], inventory, confirm=forecast["preview_id"], **policy
        )
    impossible = replace(role, pool=market.CostPool(90, 24))
    rejected = household.preview_need(impossible, people[0].public_key, inventory, **policy)
    assert rejected["status"] == "unaffordable" and rejected["preview_id"] is None


def test_wrong_cost_pool_stops_before_sending_need(group, tmp_path):
    role, hub, _, people = group
    certificate(tmp_path / "tls", "127.0.0.1")
    disclosures = []

    async def handle(sender, body):
        disclosures.append(body)
        return {}

    async def attempt():
        async with listen(role, hub, role.buyers, handle, tmp_path / "tls") as address:
            for pool in (None, market.CostPool(90, 5)):
                other = replace(role, pool=pool)
                with pytest.raises(ValueError, match="different round terms"):
                    await exchange(
                        other,
                        people[0],
                        hub.public_key,
                        address,
                        {"order": needs(other, people)[0]},
                    )
        assert not disclosures

    asyncio.run(attempt())


@pytest.mark.parametrize("expense,after", [(45, "review"), (90, "no_deal")])
def test_recompute_after_withdrawal_and_restart(group, tmp_path, monkeypatch, expense, after):
    role, hub, shop, people = group
    role = replace(role, pool=market.CostPool(expense, 6))
    orders = needs(role, people)
    supply = market.Supply(role.sku, role.region, role.currency, 100, 19, 4, ((10, 27),))
    monkeypatch.setattr("humanai_coordination.agents.time", lambda: NOW)
    monkeypatch.setattr(market, "time", lambda: NOW)
    inquiries = []

    async def ask(self, supplier, action):
        assert set(action) == {"request"}
        inquiries.append(action["request"]["payload"]["quantity"])
        return market.quote(replace(role, buyers=(), pool=None), shop, action["request"], supply)

    async def closed(self):
        return None

    monkeypatch.setattr(Coordinator, "_ask", ask)
    monkeypatch.setattr(Coordinator, "_close_inquiries", closed)

    async def send(i, message):
        # Each action deliberately creates a new process-equivalent journal client.
        agent = Coordinator(role, hub, {shop.public_key: None}, tmp_path / "hub")
        return await agent.handle(
            people[i].public_key, {"message": message, "need_id": message_id(orders[i])}
        )

    async def trial():
        for i, order in enumerate(orders):
            await send(i, order)
        old = (await send(0, None))["proposal"]
        decision = market.approve(role, people[0], orders[0], old, confirm=message_id(old))
        assert (await send(0, decision))["approval"] == decision
        await send(1, market.withdraw(role, people[1], orders[1]))
        current = await send(0, None)
        assert current["phase"] == after and current["approval"] is None
        if after == "review":
            offer = current["proposal"]
            assert (
                offer["payload"]["pool"]["allocation_id"]
                != old["payload"]["pool"]["allocation_id"]
            )
            assert (
                offer["payload"]["pool"]["share_minor"] != old["payload"]["pool"]["share_minor"]
            )
        else:
            assert current["proposal"] is None
        with pytest.raises(ValueError):
            await send(0, decision)
        assert inquiries == [72, 54]

    asyncio.run(trial())


@pytest.mark.parametrize("pool", [True, False])
@pytest.mark.parametrize("damage", ["approval", "packet", "signature", "intact"])
def test_reservation_retry_revalidates_journal_after_deadline(
    group, tmp_path, monkeypatch, pool, damage
):
    role, hub, shop, people = group
    if not pool:
        role = replace(role, pool=None)
    orders, proposals = offers(role, hub, shop, people)
    approvals = approve(role, people, orders, proposals)
    signed = market.finalize(role, hub, orders, proposals, approvals, now=NOW)
    terms = proposals[0]["payload"]
    packet = dict(request=terms["request"], quote=terms["quote"], reservation=signed)
    journal = tmp_path / "journal"
    service = Coordinator(role, hub, {shop.public_key: None}, journal)
    version, state = service._journal.load()
    state.update(
        phase="reserving",
        reservation=packet,
        needs={n["sender"]: n for n in orders},
        offers={p["recipient"]: p for p in proposals},
        approvals={a["sender"]: a for a in approvals},
    )
    if damage == "approval":
        del state["approvals"][people[1].public_key]
    if damage == "signature":
        signed["signature"] = "0" * 128
    if damage == "packet":
        packet["privileged"] = orders
    service._journal.save(version, state)
    restarted = Coordinator(role, hub, service.routes, journal)
    sent = []

    async def ask(supplier, action):
        sent.append((supplier, action))
        return None

    monkeypatch.setattr(restarted, "_ask", ask)
    monkeypatch.setattr("humanai_coordination.agents.time", lambda: role.expires_at + 1)
    monkeypatch.setattr(market, "time", lambda: role.expires_at + 1)
    version, loaded = restarted._journal.load()
    if damage == "intact":
        asyncio.run(restarted._advance(loaded, version))
        assert sent == [(shop.public_key, packet)]
    else:
        with pytest.raises(ValueError):
            asyncio.run(restarted._advance(loaded, version))
        assert sent == []
        assert restarted._journal.load() == (version, loaded)
