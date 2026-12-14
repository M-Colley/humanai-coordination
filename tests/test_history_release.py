"""Withdraw selected history after review but before a signed action leaves the window."""

import asyncio
from dataclasses import replace
from time import time

import pytest
from test_outcomes import PASSWORD, booking, facts

from humanai_coordination import market, outcomes
from humanai_coordination.console import OwnerConsole, _Owner
from humanai_coordination.messages import Identity
from humanai_coordination.owner_source import stock_notes
from humanai_coordination.transport import certificate, listen


@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize("withdraw_at", ["join", "status", "approval", None])
def test_owner_rechecks_selected_history_at_publication(
    root, tmp_path, monkeypatch, withdraw_at, pooled
):
    Vault = pytest.importorskip("aitwin.vault").Vault
    owner, hub, shop, peer = (Identity.generate() for _ in range(4))
    prior = booking(tmp_path, owner=owner, coordinator=hub, supplier=shop)
    fields = facts()
    report = outcomes.preview(*prior, **fields)
    path = tmp_path / "owner.vault"
    with Vault.create(path, PASSWORD) as vault:
        uid, _ = outcomes.save(vault, *prior, confirm=report["preview_id"], **fields)

    start = int(time()) + 3600
    local = replace(
        prior[0],
        round_id="next",
        pool=market.CostPool(10, 2) if pooled else None,
        expires_at=start - 300,
        pickup=market.Pickup("market", start, start + 1800, 1),
    )
    group = replace(local, buyers=(owner.public_key, peer.public_key))
    needs = [
        market.need(group, agent, quantity=24, reference_unit_minor=29, max_unit_minor=27)
        for agent in (owner, peer)
    ]
    request = market.request(group, hub, needs)
    supply = market.Supply(group.sku, group.region, "GBP", 100, 19, 4, ((12, 26),))
    quote = market.quote(group, shop, request, supply)
    proposal = market.propose(group, hub, needs, request, [quote])[0]
    certificate(tmp_path / "tls", "127.0.0.1")
    delivered = []
    withdrawn = False

    def revoke():
        nonlocal withdrawn
        with Vault.open(path, PASSWORD) as other:
            other.withdraw([uid], revision=other.revision(), use="recall")
        withdrawn = True

    original = hub.sign

    def challenge(kind, *args, **kwargs):
        # Each command authenticates the peer before sending its signed message.
        if kind == "hello" and (
            (withdraw_at == "join" and not delivered)
            or (withdraw_at == "approval" and delivered == ["need", "status"])
        ):
            revoke()
        return original(kind, *args, **kwargs)

    async def handle(sender, action):
        message = action["message"]
        kind = message["kind"] if message else "status"
        delivered.append(kind)
        if kind == "status" and withdraw_at == "status":
            # buyer.contact fetches the current proposal before signing approval.
            revoke()
        return dict(
            phase="review", proposal=proposal, approval=message if kind == "approval" else None
        )

    monkeypatch.setattr(hub, "sign", challenge)

    async def run():
        async with listen(group, hub, local.buyers, handle, tmp_path / "tls") as route:
            with stock_notes(path, [uid], PASSWORD) as source:
                session = _Owner(
                    local,
                    owner,
                    route,
                    tmp_path / "need",
                    None,
                    {"outcome_ids": [uid], "extra_pickup_minor": 30},
                    source,
                )
                ui = OwnerConsole(root, session, needs[0])

                async def click(action):
                    assert not ui.buttons[action].instate(["disabled"]), ui.status.get()
                    ui.buttons[action].invoke()
                    async with asyncio.timeout(12):
                        while ui._busy:
                            root.update()
                            await asyncio.sleep(0.01)

                await click("join")
                if withdraw_at != "join":
                    await click("approve")
                if withdraw_at is None:
                    assert ui.summary["approved"]
                else:
                    assert "No new decision" in ui.status.get()
                    assert ui.buttons["approve"].instate(["disabled"])

    asyncio.run(run())
    assert withdrawn == (withdraw_at is not None)
    expected = [] if withdraw_at == "join" else ["need", "status"]
    if withdraw_at is None:
        expected.append("approval")
    assert delivered == expected
