"""Verify unanimous household consent through live TLS agents and a lost receipt."""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from verify_agent_exchange import _json, _require
from websockets.exceptions import ConnectionClosedError

from humanai_coordination import buyer, ledger, market, transport
from humanai_coordination.agents import Coordinator, Supplier, _booking
from humanai_coordination.messages import MAX_MESSAGE_BYTES, Identity, _canonical, message_id

_HOST = "127.0.0.1"


@dataclass(frozen=True)
class _Household:
    role: market.Round
    owner: Identity
    need: dict

    async def contact(self, route, command, *, confirm=None):
        return await buyer.contact(
            self.role, self.owner, route, self.need, command, confirm=confirm
        )


def _household(group, owner, index):
    role = market.Round.from_dict(replace(group, buyers=(owner.public_key,)).to_dict())
    need = market.need(
        role,
        owner,
        quantity=90 if index % 2 == 0 else 110,
        reference_unit_minor=29 + index % 2,
        max_unit_minor=28 + index % 2,
    )
    return _Household(role, owner, need)


class _Scenario:
    def __init__(self, path, members, *, pooled):
        path.mkdir()
        self.path = path
        self.plan_id = self.lost_receipt = None
        self.hub, self.seller = Identity.generate(), Identity.generate()
        owners = [Identity.generate() for _ in range(members)]
        keys = tuple(o.public_key for o in owners)
        deadline = int(time()) + 3600
        # Exercise the longest slug fields, including the revised pickup route.
        self.group = market.Round(
            round_id=path.name.ljust(64, "a"),
            sku="diapers".ljust(64, "b"),
            region="north".ljust(64, "c"),
            currency="GBP",
            expires_at=deadline,
            coordinator=self.hub.public_key,
            buyers=keys,
            suppliers=(self.seller.public_key,),
            pickup=market.Pickup("s" * 64, deadline + 60, deadline + 900, 1, "p" * 64)
            if pooled
            else None,
            pool=market.CostPool(members * 100, 6) if pooled else None,
            approval_keys=tuple(sorted(keys)),
        )
        self.households = [_household(self.group, o, i) for i, o in enumerate(owners)]
        self.units = sum(h.need["payload"]["quantity"] for h in self.households)
        for name in ("shop", "hub"):
            transport.certificate(path / name, _HOST)

    @asynccontextmanager
    async def agents(self, *, lose_receipt=False):
        """Reopen both agents from the same role configurations and durable stores."""
        group = market.Round.from_dict(self.group.to_dict())
        shop = market.Round.from_dict(replace(group, buyers=(), pool=None).to_dict())
        supply = market.Supply(shop.sku, shop.region, shop.currency, 10_000, 19, 4, ((1, 27),))
        supplier = Supplier(shop, self.seller, supply, self.path / "stock.db")

        async def respond(sender, action):
            result = await supplier.handle(sender, action)
            if lose_receipt and self.lost_receipt is None and "receipt" in result:
                self.lost_receipt = message_id(result["receipt"])
                # The server closes this connection after the supplier has committed.
                raise ValueError("Simulated loss of the first signed receipt.")
            return result

        async with transport.listen(
            shop, self.seller, (group.coordinator,), respond, self.path / "shop"
        ) as endpoint:
            hub = Coordinator(
                group, self.hub, {self.seller.public_key: endpoint}, self.path / "group.db"
            )
            async with transport.listen(
                group, self.hub, group.buyers, hub.handle, self.path / "hub"
            ) as route:
                yield hub, supplier, route

    async def partial(self, route, supplier):
        for h in self.households:
            await h.contact(route, "join")
        approvals = []
        for h in self.households[:-1]:
            summary, evidence = await self.approve(h, route)
            _require(summary["phase"] == "review", "The round advanced before unanimity.")
            approvals.append(evidence["payload"]["result"]["approval"])
        _require(
            supplier.report()["inventory"]["booked_units"] == 0,
            "The supplier held stock before the last decision.",
        )
        return approvals

    async def approve(self, h, route):
        summary, _ = await h.contact(route, "status")
        _require(summary["phase"] == "review", "The buyer has no current offer.")
        terms = summary["terms"]
        if self.plan_id is None:
            self.plan_id = terms["plan_id"]
        _require(terms["plan_id"] == self.plan_id, "Households reviewed different plans.")
        return await h.contact(route, "approve", confirm=terms["proposal_id"])

    def check_persisted(self, hub, supplier):
        _, state = hub._journal.load()
        _require(
            state["phase"] == "reserving" and _booking(self.group, state) == len(self.households),
            "The restarted coordinator could not verify the pending booking.",
        )
        packet = state["reservation"]
        reservation = packet["reservation"]
        consent = reservation["payload"]["consent"]
        _require(
            consent
            == {
                "plan_id": self.plan_id,
                "approvals": [
                    [
                        state["approvals"][k]["payload"]["proposal_id"],
                        state["approvals"][k]["signature"],
                    ]
                    for k in self.group.approval_keys
                ],
            },
            "The persisted certificate differs from the signed decisions.",
        )
        # Even a valid coordinator signature must not authorize a substituted approval.
        altered = deepcopy(reservation["payload"])
        altered["consent"]["approvals"][0][1] = consent["approvals"][1][1]
        forged = self.hub.sign(
            "reservation", self.group.round_id, altered, self.seller.public_key
        )
        # This is a detached journal snapshot. Preserve the durable packet for the retry.
        packet["reservation"] = forged
        try:
            _booking(self.group, state)
        except ValueError:
            pass
        else:
            raise ValueError("The journal accepted a substituted approval.")
        try:
            ledger._validated_reservation(
                supplier.round, self.seller, packet["request"], packet["quote"], forged
            )
        except ValueError:
            return
        raise ValueError("The supplier accepted a substituted approval.")

    async def complete(self):
        async with self.agents(lose_receipt=True) as (_, supplier, route):
            await self.partial(route, supplier)
            last, _ = await self.approve(self.households[-1], route)
            _require(
                last["phase"] == "reserving"
                and self.lost_receipt is not None
                and supplier.report()["inventory"]["booked_units"] == self.units,
                "The lost reply did not leave exactly one pending reservation.",
            )

        sizes = []
        total_charges = 0
        async with self.agents() as (hub, supplier, route):
            self.check_persisted(hub, supplier)
            for h in self.households:
                summary, update = await h.contact(route, "status")
                _require(
                    summary["phase"] == "reserved"
                    and summary["verified_approvals"] == len(self.households)
                    and summary["terms"]["plan_id"] == self.plan_id
                    and summary["terms"]["quantity"] == h.need["payload"]["quantity"]
                    and summary["receipt_id"] == self.lost_receipt
                    and summary["group_quantity"] == self.units,
                    "A household did not verify the original plan, unanimous approval and receipt.",
                )
                if self.group.pool:
                    total_charges += summary["terms"]["pool"]["share_minor"]
                sizes.append(len(_canonical(update)))
            _require(
                supplier.report()["inventory"]["booked_units"] == self.units,
                "Recovering the receipt changed the stock commitment.",
            )
        _require(max(sizes) < MAX_MESSAGE_BYTES, "An update exceeds the transport budget.")
        _require(
            total_charges == (self.group.pool.expense_minor if self.group.pool else 0),
            "The charges seen by the buyers differ from the agreed group cost.",
        )
        return {
            "households": len(self.households),
            "booked_units": self.units,
            "sum_of_expense_shares_minor": total_charges,
            "buyers_verifying_every_approval": len(sizes),
            "largest_signed_update_bytes": max(sizes),
            "no_hold_before_unanimity": True,
            "recovered_same_receipt_after_restart": True,
            "journal_and_supplier_rejected_substituted_approval": True,
        }


async def _withdrawal(scenario):
    first, second, last = scenario.households
    async with scenario.agents() as (_, supplier, route):
        submitted = await scenario.partial(route, supplier)
        result, _ = await first.contact(route, "withdraw")
        _require(result["phase"] == "withdrawn", "The owner did not verify withdrawal.")
    async with scenario.agents() as (hub, supplier, route):
        # Resubmit a previously valid approval from a remaining participant over fresh TLS.
        try:
            await transport.exchange(
                second.role,
                second.owner,
                second.role.coordinator,
                route,
                {"need_id": message_id(second.need), "message": submitted[1]},
            )
        except ConnectionClosedError as exc:
            if exc.rcvd is None or exc.rcvd.code != 1008:
                raise
        else:
            raise ValueError("A closed round accepted a stale approval.")
        for h in (second, last):
            result, _ = await h.contact(route, "status")
            _require(
                result["phase"] == "no_deal" and not result["approved"], "Offer still active."
            )
        _, state = hub._journal.load()
        _require(
            not state["approvals"]
            and "reservation" not in state
            and supplier.report()["inventory"]["booked_units"] == 0,
            "The withdrawn group retained approvals or a reservation.",
        )
    return {
        "households": len(scenario.households),
        "prior_approvals": len(submitted),
        "phase_after_restart": "no_deal",
        "stale_approval_rejected": True,
        "booked_units": 0,
    }


async def verify(path, members):
    return {
        "protocol": "unanimous-consent-v1",
        "synthetic": True,
        "transport_limit_bytes": MAX_MESSAGE_BYTES,
        "ordinary": await _Scenario(path / "ordinary", members, pooled=False).complete(),
        "pooled_pickup": await _Scenario(path / "pooled", members, pooled=True).complete(),
        "withdrawal": await _withdrawal(_Scenario(path / "withdraw", 3, pooled=True)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="compare with the 100-buyer report")
    mode.add_argument("--quick", action="store_true", help="rehearse with four buyers")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-consent-") as folder:
        report = asyncio.run(verify(Path(folder), 4 if args.quick else 100))
    if args.check:
        reference = Path(__file__).resolve().parents[1] / "research" / "consent.json"
        _require(report == _json(reference), "Consent verification results changed.")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
