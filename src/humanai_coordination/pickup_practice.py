"""Practice an owner-controlled pickup change with synthetic agents on loopback."""

import asyncio
import json
from contextlib import AsyncExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from time import time

from . import buyer, household, market
from .agents import Coordinator, Supplier
from .alternatives import describe, paired
from .console import _Owner
from .messages import Identity
from .pickup import PickupFloor, buyer_limit
from .transport import certificate, listen


@dataclass(frozen=True, kw_only=True)
class PracticeOwner(_Owner):
    session: "PickupPractice"
    synthetic = True

    @property
    def simulated_time(self):
        return self.session.simulated_time

    def contact_with_proof(self, need, action, confirm):
        return asyncio.run(self.session.exchange(self, need, action, confirm))


class PickupPractice:
    def __init__(self, folder, *, pool=False, unanimous=False):
        self.folder = folder
        self.owner = Identity.generate()
        self.peers = [Identity.generate(), Identity.generate()]
        self.supplier = Identity.generate()
        self.hub = Identity.generate()
        self.simulated_time = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
        deadline = int(time()) + 1800
        self.group = market.Round(
            "practice-separate",
            "diapers-size-4",
            "demo-pickup",
            "GBP",
            deadline,
            self.hub.public_key,
            (self.owner.public_key, *(peer.public_key for peer in self.peers)),
            (self.supplier.public_key,),
            market.Pickup("market-square", deadline + 1800, deadline + 5400, 3),
        )
        if unanimous:
            self.group = replace(self.group, approval_keys=tuple(sorted(self.group.buyers)))
        self.child = replace(
            self.group,
            round_id="practice-shared",
            pool=market.CostPool(90, 6) if pool else None,
            pickup=replace(self.group.pickup, handoffs=1, previous_round_id=self.group.round_id),
        )
        self.supply = market.Supply(
            self.group.sku,
            self.group.region,
            "GBP",
            100,
            19,
            4,
            ((12, 29), (60, 25)),
            PickupFloor(390, 110, shortfall_units=6 if pool else 0),
        )
        for key in (self.hub, self.supplier):
            certificate(folder / key.public_key, "127.0.0.1")

    def participant(self, source=None):
        return PracticeOwner(
            round=replace(self.group, buyers=(self.owner.public_key,)),
            identity=self.owner,
            route=None,
            need_path=self.folder / "need.json",
            inventory_path=None if source else self.folder / "counts.json",
            forecast_options=dict(
                target_days=9,
                pack_size=6,
                reference_unit_minor=29,
                max_unit_minor=28,
                extra_pickup_minor=0,
                minimum_gain_minor=1,
            ),
            session=self,
            source=source,
        )

    def _peers(self, owner):
        shared = owner.round.round_id == self.child.round_id
        for peer, units, limit in zip(self.peers, (18, 30), (28, 27), strict=True):
            role = replace(self.child if shared else self.group, buyers=(peer.public_key,))
            # The pool assigns the common cost during proposal review.
            cap = buyer_limit(units, 29, limit, 30 if shared and not role.pool else 0)
            need = market.need(
                role, peer, quantity=units, reference_unit_minor=29, max_unit_minor=cap
            )
            yield role, peer, need

    async def exchange(self, owner, need, action, confirm):
        seller = Supplier(
            replace(self.group, buyers=()), self.supplier, self.supply, self.folder / "stock.db"
        )
        async with AsyncExitStack() as stack:

            async def start(agent, peers):
                option = replace(self.child, pool=None) if agent is seller else self.child
                handler, alternate = paired(agent, describe(option))
                return await stack.enter_async_context(
                    listen(
                        agent.round,
                        agent.identity,
                        peers,
                        handler,
                        self.folder / agent.identity.public_key,
                        alternative=alternate,
                    )
                )

            route = await start(seller, (self.group.coordinator,))
            hub = Coordinator(
                self.group,
                self.hub,
                {self.supplier.public_key: route},
                self.folder / "coordinator.db",
            )
            endpoint = await start(hub, self.group.buyers)
            if action == "join":
                for role, peer, request in self._peers(owner):
                    await buyer.contact(role, peer, endpoint, request, "join")
            outcome, proof = await owner.exchange(endpoint, need, action, confirm)
            if outcome["phase"] == "review" and action == "join":
                for role, peer, request in self._peers(owner):
                    review, _ = await buyer.contact(role, peer, endpoint, request, "status")
                    if review["phase"] == "review" and not review["approved"]:
                        await buyer.contact(
                            role,
                            peer,
                            endpoint,
                            request,
                            "approve",
                            confirm=review["terms"]["proposal_id"],
                        )
                outcome, proof = await buyer.contact(
                    owner.round, owner.identity, endpoint, need, "status"
                )
            booked = seller.report()["inventory"]["booked_units"]
            if outcome["phase"] == "reserved":
                margin = seller.report()["pricing"]["estimated_booked_margin_minor"]
                change = margin - owner.round.pickup.handoffs * 110 - 390
                if pool := owner.round.pool:
                    unit_margin = outcome["terms"]["unit_minor"] - self.supply.unit_cost_minor
                    minimum = change - pool.shortfall_units * unit_margin
                    outcome["simulation"] = (
                        f"The supplier reserved {booked} units. Estimated gain after handling "
                        f"is {change}p at full collection or {minimum}p if "
                        f"{pool.shortfall_units} units remain."
                    )
                else:
                    outcome["simulation"] = (
                        f"The supplier reserved {booked} units. Estimated gain after "
                        f"handling compared with three individual sales is {change}p."
                    )
            elif outcome["phase"] == "review":
                outcome["simulation"] = (
                    "You can withdraw before reservation. The group would need a new round."
                    if owner.round.approval_keys
                    else "The other households approved. You can still withdraw."
                )
            elif "alternative" in outcome:
                outcome["simulation"] = (
                    "Separate handoffs would cost 30p per unit. A single handoff could reduce the price."
                )
            else:
                outcome["simulation"] = f"The supplier has reserved {booked} units."
            return outcome, proof


@contextmanager
def practice_owner(folder, encrypted=False, *, pool=False, unanimous=False):
    session = PickupPractice(folder, pool=pool, unanimous=unanimous)
    today = datetime.now(UTC).date()
    counts = tuple(
        household.StockCount(today - timedelta(days=d), 12 + 4 * d, 0) for d in (9, 6, 3, 0)
    )
    if not encrypted:
        inventory = household.Inventory(session.group.sku, counts)
        (folder / "counts.json").write_text(
            json.dumps(asdict(inventory), default=str), encoding="utf-8"
        )
        yield session.participant()
        return
    try:
        from aitwin.capture import observation
        from aitwin.vault import Vault
    except ImportError:
        raise ValueError(
            "Run uv run --locked --group twin humanai-practice --pickup --twin."
        ) from None
    from .owner_source import stock_notes

    path = folder / "practice.vault"
    password = "disposable synthetic inventory"
    with Vault.create(path, password) as vault:
        ids = [
            vault.add(
                observation(
                    f"On hand {c.on_hand} restocked 0",
                    uses=["recall"],
                    tags=["stock-count", session.group.sku],
                    occurred_at=f"{c.date}T00:00:00+00:00",
                )
            )
            for c in counts
        ]
    with stock_notes(path, ids, password) as source:
        yield session.participant(source)
