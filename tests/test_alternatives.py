"""Exercise an original pickup and its negotiated alternative over real TLS."""

import asyncio
import json
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from time import time

import pytest
from websockets.exceptions import ConnectionClosedError

from humanai_coordination import alternatives, buyer, live, market
from humanai_coordination.agents import Coordinator, Supplier
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.pickup import PickupFloor
from humanai_coordination.transport import certificate, exchange, listen


class PickupPair:
    def __init__(self, directory, *, primary_cap=28):
        self.directory = directory
        self.coordinator = Identity.generate()
        self.buyers = tuple(Identity.generate() for _ in range(2))
        self.suppliers = tuple(Identity.generate() for _ in range(2))
        now = int(time())
        self.primary = market.Round(
            "separate",
            "diapers",
            "north",
            "GBP",
            now + 300,
            self.coordinator.public_key,
            tuple(owner.public_key for owner in self.buyers),
            tuple(seller.public_key for seller in self.suppliers),
            market.Pickup("north-shop", now + 600, now + 900, 2),
        )
        self.child = replace(
            self.primary,
            round_id="shared",
            expires_at=now + 450,
            pickup=market.Pickup("shared-shop", now + 900, now + 1200, 1, self.primary.round_id),
        )
        self.primary_cap = primary_cap
        self.supply = market.Supply(
            "diapers", "north", "GBP", 100, 19, 4, ((2, 25),), PickupFloor(390, 110)
        )
        self.close_attempts = Counter()
        self.unavailable_closures = set()
        for role in (self.coordinator, *self.suppliers):
            certificate(directory / role.public_key, "127.0.0.1")

    def supplier(self, index):
        return Supplier(
            replace(self.primary, buyers=()),
            self.suppliers[index],
            self.supply,
            self.directory / f"supplier-{index}.db",
        )

    async def handle_supplier(self, index, handler, sender, action):
        if action == {"close": self.primary.round_id}:
            self.close_attempts[index] += 1
            if index in self.unavailable_closures:
                raise ValueError("Simulate a supplier disconnect before persisting closure.")
        return await handler(sender, action)

    @asynccontextmanager
    async def host(self):
        async with AsyncExitStack() as stack:
            routes = {}
            for index, seller in enumerate(self.suppliers):
                supplier = self.supplier(index)
                handler, secondary = alternatives.paired(
                    supplier, alternatives.describe(self.child)
                )

                async def primary(sender, action, position=index, callback=handler):
                    return await self.handle_supplier(position, callback, sender, action)

                routes[seller.public_key] = await stack.enter_async_context(
                    listen(
                        supplier.round,
                        seller,
                        (self.coordinator.public_key,),
                        primary,
                        self.directory / seller.public_key,
                        alternative=secondary,
                    )
                )
            coordinator = Coordinator(
                self.primary, self.coordinator, routes, self.directory / "journal.db"
            )
            handler, secondary = alternatives.paired(
                coordinator, alternatives.describe(self.child)
            )
            self.routes = routes
            self.endpoint = await stack.enter_async_context(
                listen(
                    self.primary,
                    self.coordinator,
                    self.primary.buyers,
                    handler,
                    self.directory / self.coordinator.public_key,
                    alternative=secondary,
                )
            )
            yield

    def role(self, round_, index):
        return replace(round_, buyers=(self.buyers[index].public_key,))

    def need(self, round_, index):
        return market.need(
            round_,
            self.buyers[index],
            quantity=(24, 36)[index],
            reference_unit_minor=34,
            max_unit_minor=self.primary_cap if round_.round_id == self.primary.round_id else 28,
        )

    async def send(self, round_, index, command, confirm=None):
        role = self.role(round_, index)
        return await buyer.contact(
            role,
            self.buyers[index],
            self.endpoint,
            self.need(role, index),
            command,
            confirm=confirm,
        )

    async def approve(self, round_, index):
        status, _ = await self.send(round_, index, "status")
        return await self.send(round_, index, "approve", status["terms"]["proposal_id"])

    async def decline(self, round_, index, confirm):
        role = self.role(round_, index)
        return await buyer.contact(
            role, self.buyers[index], self.endpoint, None, "decline-pickup", confirm=confirm
        )

    async def request_alternative_as_supplier(self, index):
        needs = [self.need(self.child, i) for i in range(len(self.buyers))]
        request = market.request(self.child, self.coordinator, needs)
        seller = self.suppliers[index]
        return await exchange(
            replace(self.child, buyers=()),
            self.coordinator,
            seller.public_key,
            self.routes[seller.public_key],
            {"request": request},
        )

    async def save_alternative(self, index):
        role = self.role(self.primary, index)
        owner = self.buyers[index]
        paths = {
            name: self.directory / name
            for name in ("round.json", "need.json", "route.json", "owner.key", "alternative.json")
        }
        documents = {
            "round.json": role.to_dict(),
            "need.json": self.need(role, index),
            "route.json": {
                "host": self.endpoint.host,
                "port": self.endpoint.port,
                "certificate": str(self.endpoint.certificate),
            },
        }
        for name, document in documents.items():
            paths[name].write_text(json.dumps(document), encoding="utf-8")
        owner.save(paths["owner.key"])
        argv = [
            "status",
            "--round",
            str(paths["round.json"]),
            "--need",
            str(paths["need.json"]),
            "--route",
            str(paths["route.json"]),
            "--key",
            str(paths["owner.key"]),
            "--save-alternative",
            str(paths["alternative.json"]),
        ]
        summary = await live._run(live._parser().parse_args(argv))
        saved = json.loads(paths["alternative.json"].read_text(encoding="utf-8"))
        assert saved == summary["alternative"]
        return market.Round.from_dict(saved)


def test_alternative_requires_full_closure_and_recovers_across_restarts(tmp_path):
    pair = PickupPair(tmp_path)

    async def scenario():
        pair.unavailable_closures.add(1)
        async with pair.host():
            with pytest.raises(ConnectionClosedError, match="1008"):
                await pair.send(pair.child, 0, "join")
            with pytest.raises(ConnectionClosedError, match="1008"):
                await pair.request_alternative_as_supplier(1)
            assert (await pair.send(pair.primary, 0, "join"))[0]["phase"] == "collecting"
            blocked, proof = await pair.send(pair.primary, 1, "join")
            assert blocked == {"phase": "no_deal", "approved": False}
            assert "alternative" not in proof["payload"]["result"]
            assert pair.supplier(0).report()["closed_unbooked_units"] == 60
            assert pair.supplier(1).report()["demand"]["open_unbooked_units"] == 60
            with pytest.raises(ConnectionClosedError, match="1008"):
                await pair.send(pair.child, 0, "join")

        pair.unavailable_closures.clear()
        async with pair.host():
            saved = await pair.save_alternative(0)
            assert saved == pair.role(pair.child, 0)
            assert pair.close_attempts == {0: 1, 1: 2}
            assert pair.supplier(1).report()["closed_unbooked_units"] == 60
            assert (await pair.send(saved, 0, "join"))[0]["phase"] == "collecting"

        async with pair.host():
            assert (await pair.send(saved, 0, "status"))[0]["phase"] == "collecting"
            assert (await pair.send(pair.primary, 0, "status"))[0][
                "alternative"
            ] == saved.to_dict()
            review, _ = await pair.send(pair.child, 1, "join")
            assert review["terms"]["pickup"] == pair.child.terms["pickup"]
            assert review["terms"]["unit_minor"] == 28
            assert (await pair.approve(saved, 0))[0]["phase"] == "review"
            booked, proof = await pair.approve(pair.child, 1)
            assert booked["phase"] == "reserved"
            assert booked["group_quantity"] == 60
            assert proof["payload"]["result"]["receipt"]["round_id"] == pair.child.round_id

        async with pair.host():
            assert (await pair.send(pair.child, 1, "status"))[0] == booked
            assert (await pair.send(pair.primary, 1, "status"))[0]["phase"] == "no_deal"
            assert (
                sum(pair.supplier(i).report()["inventory"]["booked_units"] for i in range(2))
                == 60
            )

    asyncio.run(scenario())


def test_primary_receipt_blocks_alternative_after_restart(tmp_path):
    pair = PickupPair(tmp_path, primary_cap=30)

    async def scenario():
        async with pair.host():
            await pair.send(pair.primary, 0, "join")
            review, _ = await pair.send(pair.primary, 1, "join")
            assert review["terms"]["unit_minor"] == 30
            await pair.approve(pair.primary, 0)
            booked, proof = await pair.approve(pair.primary, 1)
            assert booked["phase"] == "reserved"
            role = pair.role(pair.primary, 1)
            assert buyer.inspect_update(role, pair.need(role, 1), proof) == booked

        async with pair.host():
            assert (await pair.send(pair.primary, 1, "status"))[0] == booked
            with pytest.raises(ConnectionClosedError, match="1008"):
                await pair.send(pair.child, 1, "join")
            receipt_sender = proof["payload"]["result"]["receipt"]["sender"]
            winner = pair.primary.suppliers.index(receipt_sender)
            with pytest.raises(ConnectionClosedError, match="1008"):
                await pair.request_alternative_as_supplier(winner)

    asyncio.run(scenario())


def test_withdrawn_household_cannot_revive_an_alternative(tmp_path):
    pair = PickupPair(tmp_path)

    async def scenario():
        async with pair.host():
            await pair.send(pair.primary, 0, "join")
            withdrawn, _ = await pair.send(pair.primary, 0, "withdraw")
            assert withdrawn["phase"] == "withdrawn"
            assert (await pair.send(pair.primary, 1, "join"))[0] == {
                "phase": "no_deal",
                "approved": False,
            }

        async with pair.host():
            assert (await pair.send(pair.primary, 0, "join"))[0] == withdrawn
            assert "alternative" not in (await pair.send(pair.primary, 1, "status"))[0]
            for index in range(len(pair.buyers)):
                with pytest.raises(ConnectionClosedError, match="1008"):
                    await pair.send(pair.child, index, "join")

    asyncio.run(scenario())


def test_alternative_rejects_changed_pickup_and_old_signed_needs(tmp_path):
    pair = PickupPair(tmp_path)

    async def scenario():
        async with pair.host():
            await pair.send(pair.primary, 0, "join")
            available, _ = await pair.send(pair.primary, 1, "join")
            child = market.Round.from_dict(available["alternative"])
            changed = replace(child, pickup=replace(child.pickup, site="different-shop"))
            with pytest.raises(ValueError, match="different round terms"):
                await pair.send(changed, 1, "join")

            old = pair.need(pair.primary, 1)
            changed_need = pair.need(changed, 1)
            for need in (old, changed_need):
                with pytest.raises(ConnectionClosedError, match="1008"):
                    await exchange(
                        child,
                        pair.buyers[1],
                        pair.coordinator.public_key,
                        pair.endpoint,
                        {"need_id": message_id(need), "message": need},
                    )
            assert (await pair.send(child, 1, "join"))[0]["phase"] == "collecting"

    asyncio.run(scenario())


def test_primary_does_not_advertise_an_expired_alternative(tmp_path):
    pair = PickupPair(tmp_path)
    pair.child = replace(pair.child, expires_at=int(time()) - 1)

    async def scenario():
        async with pair.host():
            await pair.send(pair.primary, 0, "join")
            summary, proof = await pair.send(pair.primary, 1, "join")
            assert pair.close_attempts == {0: 1, 1: 1}
            assert summary == {"phase": "no_deal", "approved": False}
            assert "alternative" not in proof["payload"]["result"]

    asyncio.run(scenario())


def test_early_opt_out_ends_alternative_even_after_restart(tmp_path):
    pair = PickupPair(tmp_path)

    async def scenario():
        async with pair.host():
            await pair.send(pair.primary, 0, "join")
            invitation, _ = await pair.send(pair.primary, 1, "join")
            child = market.Round.from_dict(invitation["alternative"])
            waiting, _ = await pair.send(pair.child, 0, "join")
            assert waiting["phase"] == "collecting"
            refusal, proof = await pair.decline(child, 1, child.round_id)
            assert refusal["phase"] == "opted_out"
            assert proof["payload"]["result"] == {"declined": refusal["decline_id"]}

        async with pair.host():
            assert (await pair.decline(child, 1, child.round_id))[0] == refusal
            status, _ = await pair.send(pair.child, 0, "status")
            assert status == {"phase": "no_deal", "approved": False}
            for index in range(len(pair.buyers)):
                assert "alternative" not in (await pair.send(pair.primary, index, "status"))[0]
            for index in range(len(pair.suppliers)):
                report = pair.supplier(index).report()
                assert report["inventory"]["booked_units"] == 0
                assert report["demand"]["open_unbooked_units"] == 0

    asyncio.run(scenario())


def test_rejects_wrong_confirmation_stale_refusal_and_refusal_after_joining(tmp_path):
    pair = PickupPair(tmp_path)

    async def scenario():
        async with pair.host():
            await pair.send(pair.primary, 0, "join")
            invitation, _ = await pair.send(pair.primary, 1, "join")
            child = market.Round.from_dict(invitation["alternative"])
            with pytest.raises(ValueError, match="Confirm the exact alternative"):
                await pair.decline(child, 1, pair.primary.round_id)

            stale = replace(child, pickup=replace(child.pickup, site="previous-shop"))
            for old in (pair.primary, stale):
                notice = pair.buyers[1].sign(
                    "decline-pickup",
                    old.round_id,
                    {"agreement": market._agreement(old)},
                    pair.coordinator.public_key,
                )
                with pytest.raises(ConnectionClosedError, match="1008"):
                    await exchange(
                        child,
                        pair.buyers[1],
                        pair.coordinator.public_key,
                        pair.endpoint,
                        {"decline": notice},
                    )

            assert (await pair.send(pair.child, 0, "join"))[0]["phase"] == "collecting"
            with pytest.raises(ConnectionClosedError, match="1008"):
                await pair.decline(pair.child, 0, pair.child.round_id)
            assert (await pair.send(child, 1, "join"))[0]["phase"] == "review"

    asyncio.run(scenario())
