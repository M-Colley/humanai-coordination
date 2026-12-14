"""Practice a completed pickup with disposable local households and a TLS coordinator."""

import asyncio
import json
from argparse import Namespace
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import time

from . import count_client, count_window, handoff, ledger, market, outcomes
from .agents import Coordinator
from .messages import Identity, message_id
from .pickup import PickupFloor
from .transport import certificate, listen


def _booking(folder, owners):
    """Prepare the signed shopping history before the interactive count check."""
    hub, shop = Identity.generate(), Identity.generate()
    start = int(time()) - 3600
    group = market.Round(
        "practice-count",
        "diapers-size-4",
        "demo-pickup",
        "GBP",
        start + 300,
        hub.public_key,
        tuple(owner.public_key for owner in owners),
        (shop.public_key,),
        market.Pickup("market-square", start + 600, start + 1800, 1),
    )
    needs = [
        market.need(
            group, owner, quantity=n, reference_unit_minor=29, max_unit_minor=27, now=start
        )
        for owner, n in zip(owners, (24, 18, 30), strict=True)
    ]
    request = market.request(group, hub, needs, now=start)
    policy = market.Supply(
        group.sku,
        group.region,
        group.currency,
        100,
        19,
        4,
        ((12, 29), (60, 25)),
        PickupFloor(390, 110, shortfall_units=6),
    )
    seller = replace(group, buyers=())
    stock = folder / "stock.db"
    quote = ledger.quote(seller, shop, request, policy, stock, now=start)
    offers = market.propose(group, hub, needs, request, [quote], now=start)
    approvals = [
        market.approve(group, owner, need, offer, confirm=message_id(offer), now=start)
        for owner, need, offer in zip(owners, needs, offers, strict=True)
    ]
    reservation = market.finalize(group, hub, needs, offers, approvals, now=start)
    receipt = ledger.reserve(seller, shop, request, quote, reservation, policy, stock, now=start)
    statement = handoff.issue(seller, shop, reservation, receipt, collected=66, now=start + 900)
    # The shop is offline once the coordinator has the signed final handoff.
    agent = Coordinator(group, hub, {shop.public_key: None}, folder / "coordinator.db")
    version, state = agent._journal.load()
    state.update(
        phase="reserved",
        needs={need["sender"]: need for need in needs},
        offers={offer["recipient"]: offer for offer in offers},
        approvals={approval["sender"]: approval for approval in approvals},
        reservation=dict(request=request, quote=quote, reservation=reservation),
        receipt=receipt,
        handoff=statement,
    )
    agent._journal.save(version, state)
    return agent


def _save_outcome(agent, vault, owner, received):
    key = owner.public_key
    role = replace(agent.round, buyers=(key,))
    _, state = agent._journal.load()
    need = state["needs"][key]
    result = agent._response(state, key)
    proof = agent.identity.sign(
        "update",
        role.round_id,
        {"delivery": message_id(result["approval"]), "result": result},
        key,
    )
    actual = dict(
        handoff=state["handoff"],
        observed_at=datetime.fromtimestamp(role.pickup.ends_at, UTC).isoformat(),
        received=received,
        paid_minor=received * state["receipt"]["payload"]["unit_minor"],
        extra_minor=30,
        on_hand=received + 4,
    )
    preview = outcomes.preview(role, need, proof, **actual)
    uid, _ = outcomes.save(vault, role, need, proof, confirm=preview["preview_id"], **actual)
    return uid


async def _serve(folder, discrepancy, ready, closed):
    from aitwin.vault import Vault

    owners = [Identity.generate() for _ in range(3)]
    agent = _booking(folder, owners)
    args = Namespace(
        practice=True,
        practice_passphrase=token_hex(24),
        key=folder / "owner.key",
        session=folder / "owner.session",
        vault=folder / "owner.vault",
        route=folder / "route.json",
    )
    owners[0].save(args.key)
    with Vault.create(args.vault, args.practice_passphrase) as vault:
        args.id = _save_outcome(agent, vault, owners[0], 24)
    tls = folder / "tls"
    certificate(tls, "127.0.0.1")
    with ExitStack() as stack:
        peers = []
        for i, received in ((1, 17 if discrepancy else 18), (2, 24)):
            vault = stack.enter_context(Vault.create(folder / f"peer-{i}.vault", token_hex(24)))
            uid = _save_outcome(agent, vault, owners[i], received)
            peers.append((vault, uid, owners[i], folder / f"peer-{i}.session"))

        async def simulate(action):
            for vault, uid, peer, session in peers:
                await count_client.check_group(
                    vault, uid, peer, endpoint, session, action=action, confirm=lambda _: True
                )

        async def handle(sender, action):
            result = await agent.handle(sender, action)
            if (
                sender == owners[0].public_key
                and result.get("status") == "ready"
                and result["submitted"] < len(peers)
            ):
                # Let the two scripted peers finish before returning the current status.
                await simulate("submit")
                result = await agent.handle(sender, action)
            return result

        async with listen(
            agent.round, agent.identity, agent.round.buyers, handle, tls
        ) as endpoint:
            route = dict(host=endpoint.host, port=endpoint.port, certificate="tls/public.pem")
            args.route.write_text(json.dumps(route), encoding="utf-8")
            await simulate("enroll")
            ready.set_result(args)
            await asyncio.wrap_future(closed)


def launch(discrepancy=False) -> int:
    """Keep Tk on the main thread and the coordinator alive until the window closes."""
    with (
        TemporaryDirectory(prefix="humanai-count-") as directory,
        ThreadPoolExecutor(max_workers=1) as worker,
    ):
        ready, closed = Future(), Future()
        service = worker.submit(asyncio.run, _serve(Path(directory), discrepancy, ready, closed))
        try:
            # If initialization fails, propagate its exception instead of waiting for a window.
            wait((ready, service), return_when=FIRST_COMPLETED)
            if service.done():
                service.result()
            return count_window.launch(ready.result())
        finally:
            closed.set_result(None)
            service.result()
