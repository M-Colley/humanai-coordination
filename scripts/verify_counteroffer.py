"""Test a pre-agreed pickup alternative with synthetic owners over loopback TLS."""

import argparse
import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from humanai_coordination import buyer, market
from humanai_coordination.agents import Coordinator, Supplier
from humanai_coordination.messages import Identity
from humanai_coordination.pickup import PickupFloor, buyer_limit
from humanai_coordination.transport import certificate, listen

if __package__:
    from .verify_agent_exchange import _BUYER_TERMS, _ITEM, _SUPPLIER_POLICIES, _require
else:
    from verify_agent_exchange import _BUYER_TERMS, _ITEM, _SUPPLIER_POLICIES, _require


class Rehearsal:
    """Only synthetic actors. The same supplier shares one stock ledger across both rounds."""

    def __init__(self, root, supplier_gain):
        self.supplier_gain = supplier_gain
        self.root = root
        self.owners = [Identity.generate() for _ in _BUYER_TERMS]
        self.coordinator = Identity.generate()
        self.seller = Identity.generate()
        for identity in (self.coordinator, self.seller):
            certificate(root / identity.public_key, "127.0.0.1")

    async def attempt(self, handoffs, pickup):
        now = int(time())
        round_ = market.Round(
            "pickup-single" if handoffs == 1 else "pickup-separate",
            **_ITEM,
            expires_at=now + 300,
            coordinator=self.coordinator.public_key,
            buyers=tuple(b.public_key for b in self.owners),
            suppliers=(self.seller.public_key,),
            pickup=market.Pickup(
                site="synthetic-pickup",
                starts_at=now + 600,
                ends_at=now + 3_600,
                handoffs=handoffs,
                previous_round_id="pickup-separate" if handoffs == 1 else None,
            ),
        )
        # The supplier expects the same volume from direct orders in the alternative.
        stock, cost, margin, tiers = _SUPPLIER_POLICIES[0]
        quantity = 72  # Public threshold for the supplier’s offer.
        direct_unit = tiers[0][1]
        handling = 110
        outside = quantity * (direct_unit - cost) - 3 * handling
        policy = market.Supply(
            **_ITEM,
            stock=stock,
            unit_cost_minor=cost,
            minimum_margin_minor=margin,
            tiers=((quantity, tiers[-1][1]),),
            pickup_floor=PickupFloor(outside, handling, self.supplier_gain),
        )
        price = policy.price(round_, quantity)
        seller = Supplier(replace(round_, buyers=()), self.seller, policy, self.root / "stock.db")
        outcome = {"round": round_.round_id, "handoffs": handoffs, "reserved_units": 0}
        households = []
        for owner, (q, _, limit), extra in zip(self.owners, _BUYER_TERMS, pickup, strict=True):
            role = replace(round_, buyers=(owner.public_key,))
            cap = buyer_limit(q, direct_unit, limit, extra)
            if cap is None:
                return {**outcome, "phase": "declined_locally"}
            need = market.need(
                role, owner, quantity=q, reference_unit_minor=direct_unit, max_unit_minor=cap
            )
            households.append((role, owner, need))
        quotes = []

        async def supplier_action(sender, action):
            reply = await seller.handle(sender, action)
            if "quote" in reply:
                quotes.append(reply["quote"]["payload"]["unit_minor"])
            return reply

        async with AsyncExitStack() as stack:
            route = await stack.enter_async_context(
                listen(
                    seller.round,
                    self.seller,
                    (round_.coordinator,),
                    supplier_action,
                    self.root / self.seller.public_key,
                )
            )
            hub = Coordinator(
                round_,
                self.coordinator,
                {self.seller.public_key: route},
                self.root / f"{round_.round_id}.db",
            )
            endpoint = await stack.enter_async_context(
                listen(
                    round_,
                    self.coordinator,
                    round_.buyers,
                    hub.handle,
                    self.root / round_.coordinator,
                )
            )

            async def act(index, command, confirm=None):
                role, owner, need = households[index]
                result, _ = await buyer.contact(
                    role, owner, endpoint, need, command, confirm=confirm
                )
                return result

            for i in range(len(households)):
                await act(i, "join")
            reviews = [await act(i, "status") for i in range(len(households))]
            _require(quotes == [price], "Expected one supplier offer at the calculated price.")
            outcome["quoted_unit_minor"] = quotes[0]
            if all(row["phase"] == "no_deal" for row in reviews):
                report = seller.report()
                _require(
                    report["inventory"]["booked_units"] == 0, "An unapproved round booked stock."
                )
                _require(report["demand"]["open_unbooked_units"] == 0, "Unresolved demand.")
                return {**outcome, "phase": "no_deal"}
            _require(all(row["phase"] == "review" for row in reviews), "Incomplete review.")
            _require(
                all(row["terms"]["pickup"] == round_.terms["pickup"] for row in reviews),
                "A proposal changed the agreed pickup.",
            )
            gains = [
                row["terms"]["savings_minor"] - extra
                for row, extra in zip(reviews, pickup, strict=True)
            ]
            _require(min(gains) > 0, "At least one household fails its benefit test.")
            # Each scripted owner approves only their own reviewed proposal for this round.
            for i, row in enumerate(reviews):
                await act(i, "approve", row["terms"]["proposal_id"])
            results = [await act(i, "status") for i in range(len(households))]
            _require(all(r["phase"] == "reserved" for r in results), "Missing reservation.")
            _require(len({r["receipt_id"] for r in results}) == 1, "The receipts differ.")
            report = seller.report()
            gross = report["pricing"]["estimated_booked_margin_minor"]
            seller_gain = gross - handoffs * handling - outside
            _require(seller_gain >= self.supplier_gain, "The supplier fails its benefit test.")
            _require(len(report["bookings"]) == 1, "Expected one booking.")
            return {
                **outcome,
                "phase": "reserved",
                "reserved_units": report["inventory"]["booked_units"],
                "receipts_verified": len(results),
                "household_net_gains_minor": gains,
                "supplier_net_gain_minor": seller_gain,
            }


async def negotiate(pickup=(30, 30, 30), *, opt_in=(True, True, True), supplier_gain=1):
    """Rehearse a fresh signed round only after the first option closes without a deal."""
    with TemporaryDirectory(prefix="synthetic-pickup-") as folder:
        study = Rehearsal(Path(folder), supplier_gain)
        if len(opt_in) != len(study.owners) or any(type(v) is not bool for v in opt_in):
            raise ValueError("Each synthetic owner must decide on the pickup alternative.")
        first = await study.attempt(3, (0, 0, 0))
        attempts = [first]
        if first["phase"] == "no_deal" and all(opt_in):
            attempts.append(await study.attempt(1, pickup))
        return attempts


async def experiment():
    return {
        "synthetic": True,
        "currency": "GBP",
        "shared_pickup": await negotiate(),
        "one_household_breaks_even": await negotiate((30, 54, 30)),
        "no_permission_to_retry": await negotiate(opt_in=(True, False, True)),
        "supplier_requires_50p": await negotiate(supplier_gain=50),
        "supplier_requires_77p": await negotiate(supplier_gain=77),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    results = asyncio.run(experiment())
    if args.check:
        first, pooled = results["shared_pickup"]
        _require(
            first["phase"] == "no_deal" and first["quoted_unit_minor"] == 30, "Initial offer."
        )
        _require(
            pooled["reserved_units"] == 72 and pooled["quoted_unit_minor"] == 26, "New offer."
        )
        _require(pooled["household_net_gains_minor"] == [42, 24, 60], "Household costs.")
        _require(pooled["supplier_net_gain_minor"] == 4, "Supplier costs.")
        _require(results["one_household_breaks_even"][-1]["phase"] == "no_deal", "Cost limit.")
        _require(results["no_permission_to_retry"] == [first], "No permission for shared pickup.")
        _require(
            results["supplier_requires_50p"][-1]["supplier_net_gain_minor"] == 76,
            "Repriced pickup.",
        )
        _require(results["supplier_requires_77p"][-1]["phase"] == "no_deal", "Supplier limit.")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
