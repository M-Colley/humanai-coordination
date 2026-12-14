"""Exercise real TLS connections, competing agents and independent owner decisions."""

import asyncio
import json
import ssl
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from time import time

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from humanai_coordination import market
from humanai_coordination.agents import Coordinator, Supplier
from humanai_coordination.buyer import contact, inspect_update
from humanai_coordination.messages import Identity, decode_message, message_id
from humanai_coordination.transport import certificate, exchange, listen


class Pool:
    def __init__(self, root, *, limit=30):
        self.root = root
        self.coord = Identity.generate()
        self.buyers = [Identity.generate() for _ in range(3)]
        suppliers = [Identity.generate() for _ in range(2)]
        self.round = market.Round(
            "pool01",
            "diapers",
            "north",
            "GBP",
            int(time()) + 300,
            self.coord.public_key,
            tuple(x.public_key for x in self.buyers),
            tuple(s.public_key for s in suppliers),
        )
        self.needs = [
            market.need(self.round, b, quantity=n, reference_unit_minor=34, max_unit_minor=limit)
            for b, n in zip(self.buyers, (24, 18, 30), strict=True)
        ]
        self.sellers = [
            Supplier(
                replace(self.round, buyers=()),
                s,
                market.Supply("diapers", "north", "GBP", 100, 18, 4, ((2, p + 3), (60, p))),
                root / f"s{i}.db",
            )
            for i, (s, p) in enumerate(zip(suppliers, (25, 27), strict=True))
        ]
        self.routes = {}
        for n in ("s0", "s1", "coordinator"):
            certificate(root / n, "127.0.0.1")

    @asynccontextmanager
    async def host(self, *, lose_receipt=False):
        async with AsyncExitStack() as stack:
            for index, seller in enumerate(self.sellers):
                handler = seller.handle
                if lose_receipt and index == 0:

                    async def drop_after_commit(sender, action):
                        result = await self.sellers[0].handle(sender, action)
                        if "receipt" in result:
                            raise ValueError("simulate dropped receipt")
                        return result

                    handler = drop_after_commit
                self.routes[seller.identity.public_key] = await stack.enter_async_context(
                    listen(
                        seller.round,
                        seller.identity,
                        (self.round.coordinator,),
                        handler,
                        self.root / f"s{index}",
                    )
                )
            agent = Coordinator(self.round, self.coord, self.routes, self.root / "journal.db")
            self.route = await stack.enter_async_context(
                listen(
                    self.round,
                    self.coord,
                    self.round.buyers,
                    agent.handle,
                    self.root / "coordinator",
                )
            )
            yield

    async def send(self, index, command, confirm=None):
        owner = self.buyers[index]
        return await contact(
            replace(self.round, buyers=(owner.public_key,)),
            owner,
            self.route,
            self.needs[index],
            command,
            confirm=confirm,
        )

    async def join(self):
        for i in range(3):
            summary, _ = await self.send(i, "join")
            if i < 2:
                assert summary["phase"] == "collecting"
        return summary

    async def approve(self, index):
        preview, _ = await self.send(index, "status")
        return await self.send(index, "approve", preview["terms"]["proposal_id"])


def test_withdrawal_forces_new_quote_and_fresh_approvals(tmp_path):
    pool = Pool(tmp_path)

    async def scenario():
        async with pool.host():
            terms = await pool.join()
            assert terms["terms"]["unit_minor"] == 25
            assert pool.sellers[0].report()["demand"]["open_unbooked_units"] == 72
            first, _ = await pool.approve(0)
            assert first["approved"]
            withdrawn, proof = await pool.send(2, "withdraw")
            assert withdrawn["phase"] == "withdrawn"
            assert pool.buyers[0].public_key not in json.dumps(proof)
            assert (await pool.send(2, "join"))[0] == withdrawn
        async with pool.host():
            updated, _ = await pool.send(0, "status")
            assert updated["terms"]["unit_minor"] == 28 and not updated["approved"]
            assert pool.sellers[1].report()["demand"]["open_unbooked_units"] == 42
            with pytest.raises(ValueError, match="exact reviewed"):
                await pool.send(0, "approve", first["terms"]["proposal_id"])
            assert (await pool.approve(1))[0]["phase"] == "review"
            assert pool.sellers[0].report()["inventory"]["booked_units"] == 0
            summary, proof = await pool.approve(0)
            assert summary["phase"] == "reserved" and summary["group_quantity"] == 42
            assert summary["terms"]["total_minor"] == 672
            assert summary["terms"]["savings_minor"] == 144
            assert (await pool.send(1, "status"))[0]["receipt_id"] == summary["receipt_id"]
            assert inspect_update(pool.round, pool.needs[0], proof) == summary
            with pytest.raises(ValueError):
                inspect_update(pool.round, pool.needs[1], proof)
            assert pool.sellers[0].report()["inventory"]["available_units"] == 58
            other = pool.sellers[1].report()
            assert other["closed_unbooked_units"] == 42
            assert other["demand"]["open_unbooked_units"] == 0
            assert (await pool.send(2, "status"))[0]["phase"] == "withdrawn"
            with pytest.raises(ConnectionClosed):
                await pool.send(1, "withdraw")

    asyncio.run(scenario())


def test_lost_receipt_is_recovered_after_both_agents_restart(tmp_path):
    pool = Pool(tmp_path)

    async def scenario():
        async with pool.host(lose_receipt=True):
            await pool.join()
            replies = await asyncio.gather(*(pool.approve(i) for i in range(3)))
            assert sorted(r[0]["phase"] for r in replies) == ["reserving", "review", "review"]
            assert pool.sellers[0].report()["inventory"]["booked_units"] == 72
        async with pool.host():
            status, _ = await pool.send(0, "status")
            assert status["phase"] == "reserved"
            assert (await pool.send(0, "join"))[0] == status
            assert (await pool.send(0, "approve", status["terms"]["proposal_id"]))[0] == status
            with pytest.raises(ValueError):
                await pool.send(0, "approve", "b" * 64)
            assert pool.sellers[0].report()["inventory"]["booked_units"] == 72

    asyncio.run(scenario())


def test_no_feasible_quote_and_no_partial_booking(tmp_path):
    pool = Pool(tmp_path, limit=24)

    async def scenario():
        async with pool.host():
            assert (await pool.join())["phase"] == "no_deal"
            for seller in pool.sellers:
                assert seller.report()["inventory"]["booked_units"] == 0
                assert seller.report()["closed_unbooked_units"] == 72

    asyncio.run(scenario())


@pytest.mark.parametrize("observed_units", [0, 72])
def test_closed_inquiry_rejects_late_quote_after_supplier_restart(tmp_path, observed_units):
    pool = Pool(tmp_path, limit=24)
    request = market.request(pool.round, pool.coord, pool.needs)
    seller = pool.sellers[0]
    peer = seller.identity.public_key

    async def scenario():
        async with pool.host():
            if observed_units:
                assert (await pool.join())["phase"] == "no_deal"
            else:
                reply = await exchange(
                    pool.round,
                    pool.coord,
                    peer,
                    pool.routes[peer],
                    {"close": pool.round.round_id},
                )
                assert reply["payload"]["result"] == {"closed": pool.round.round_id}

        reopened = Supplier(seller.round, seller.identity, seller.supply, seller.path)
        pool.sellers[0] = reopened
        async with pool.host():
            reply = await exchange(
                pool.round, pool.coord, peer, pool.routes[peer], {"request": request}
            )
            assert reply["payload"]["result"] == {"declined": message_id(request)}
            report = reopened.report()
            assert report["closed_unbooked_units"] == observed_units
            assert report["demand"]["open_unbooked_units"] == 0

    asyncio.run(scenario())


def test_delayed_larger_inquiry_cannot_replace_post_withdrawal_demand(tmp_path):
    pool = Pool(tmp_path)
    older = market.request(pool.round, pool.coord, pool.needs)
    current = market.request(pool.round, pool.coord, pool.needs[:2])
    seller = pool.sellers[0]
    peer = seller.identity.public_key

    async def scenario():
        async with pool.host():
            assert (await pool.join())["phase"] == "review"
            assert seller.report()["demand"]["open_unbooked_units"] == 72
            assert (await pool.send(2, "withdraw"))[0]["phase"] == "withdrawn"
            assert seller.report()["demand"]["open_unbooked_units"] == 42

        reopened = Supplier(seller.round, seller.identity, seller.supply, seller.path)
        pool.sellers[0] = reopened
        async with pool.host():
            reply = await exchange(
                pool.round, pool.coord, peer, pool.routes[peer], {"request": older}
            )
            assert reply["payload"]["result"] == {"declined": message_id(older)}
            report = reopened.report()
            assert report["closed_unbooked_units"] == 0
            assert report["demand"]["open_unbooked_units"] == 42
            assert [(row["request_id"], row["quantity"]) for row in report["requests"]] == [
                (message_id(current), 42)
            ]

    asyncio.run(scenario())


def test_wrong_certificate_round_identity_and_replayed_delivery(tmp_path):
    pool = Pool(tmp_path)

    async def scenario():
        async with pool.host():
            owner = pool.buyers[0]
            action = {"message": pool.needs[0], "need_id": message_id(pool.needs[0])}

            async def send(
                *,
                endpoint=pool.route,
                round_=pool.round,
                sender=owner,
                peer=pool.round.coordinator,
            ):
                return await exchange(round_, sender, peer, endpoint, action)

            with pytest.raises(ssl.SSLCertVerificationError):
                await send(
                    endpoint=replace(pool.route, certificate=tmp_path / "s0" / "public.pem")
                )
            with pytest.raises(ValueError):
                await send(round_=replace(pool.round, sku="another"))
            with pytest.raises(ValueError):
                await send(peer=pool.round.suppliers[0])
            with pytest.raises(ConnectionClosed):
                await send(sender=Identity.generate())
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cafile=str(pool.route.certificate))
            async with connect(pool.route.uri, ssl=context, proxy=None) as ws:
                greeting = decode_message(await ws.recv())
                packet = owner.sign(
                    "deliver",
                    pool.round.round_id,
                    {"hello": message_id(greeting), "action": action},
                    pool.round.coordinator,
                )
                await ws.send(json.dumps(packet))
                assert (
                    decode_message(await ws.recv())["payload"]["result"]["phase"] == "collecting"
                )
            async with connect(pool.route.uri, ssl=context, proxy=None) as ws:
                await ws.recv()
                await ws.send(json.dumps(packet))
                with pytest.raises(ConnectionClosed):
                    await ws.recv()

    asyncio.run(scenario())


def test_withdrawal_is_acknowledged_during_a_slow_quote(tmp_path):
    pool = Pool(tmp_path)

    async def scenario():
        waiting, release = asyncio.Event(), asyncio.Event()
        handler = pool.sellers[0].handle

        async def slow(sender, action):
            if "request" in action and action["request"]["payload"]["quantity"] == 72:
                waiting.set()
                await release.wait()
            return await handler(sender, action)

        pool.sellers[0].handle = slow
        async with pool.host():
            await pool.send(0, "join")
            await pool.send(1, "join")
            joining = asyncio.create_task(pool.send(2, "join"))
            await asyncio.wait_for(waiting.wait(), timeout=4)
            try:
                status, _ = await asyncio.wait_for(pool.send(0, "withdraw"), timeout=1)
                assert status["phase"] == "withdrawn"
            finally:
                release.set()
                await joining
            current, _ = await pool.send(1, "status")
            assert current["terms"]["unit_minor"] == 28
            assert pool.sellers[0].report()["demand"]["open_unbooked_units"] == 48

    asyncio.run(scenario())


def test_partial_supplier_outage_never_silently_excludes_a_better_quote(tmp_path):
    pool = Pool(tmp_path)
    original = pool.sellers[0].handle

    async def unavailable(sender, action):
        raise ValueError("temporarily offline")

    async def scenario():
        pool.sellers[0].handle = unavailable
        async with pool.host():
            result = await pool.join()
            assert result == {"phase": "awaiting_quotes", "approved": False}
            assert pool.sellers[1].report()["demand"]["open_unbooked_units"] == 72
        pool.sellers[0].handle = original
        async with pool.host():
            current, _ = await pool.send(1, "status")
            assert current["terms"]["unit_minor"] == 25
            assert current["terms"]["supplier"] == pool.sellers[0].identity.public_key

    asyncio.run(scenario())


def test_quote_arriving_at_deadline_returns_signed_expiry(tmp_path, monkeypatch):
    from humanai_coordination import agents

    pool = Pool(tmp_path)
    original = pool.sellers[0].handle

    async def at_deadline(sender, action):
        response = await original(sender, action)
        monkeypatch.setattr(agents, "time", lambda: pool.round.expires_at)
        return response

    async def scenario():
        pool.sellers[0].handle = at_deadline
        async with pool.host():
            assert (await pool.join())["phase"] == "expired"
            result, proof = await pool.send(0, "status")
            assert result == {"phase": "expired", "approved": False}
            assert inspect_update(pool.round, pool.needs[0], proof) == result
            assert pool.sellers[0].report()["inventory"]["booked_units"] == 0

    asyncio.run(scenario())
