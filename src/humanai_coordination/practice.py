"""Run one interactive buying group with disposable identities and loopback services."""

import argparse
import asyncio
import sys
from contextlib import AsyncExitStack, ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from . import buyer, household, market
from .agents import Coordinator, Supplier
from .messages import Identity
from .transport import certificate, listen


class DemoOwner:
    """The window controls one synthetic household. Two simulated households follow scripts."""

    synthetic = True

    def __init__(self, folder):
        self.folder = folder
        self.identity = Identity.generate()
        self.coordinator = Identity.generate()
        peers = [Identity.generate(), Identity.generate()]
        suppliers = [Identity.generate(), Identity.generate()]
        self.group = market.Round(
            "practice",
            "diapers-size-4",
            "demo-pickup",
            "GBP",
            int(time()) + 3600,
            self.coordinator.public_key,
            (self.identity.public_key, *(p.public_key for p in peers)),
            tuple(s.public_key for s in suppliers),
        )
        self.round = replace(self.group, buyers=(self.identity.public_key,))
        self.peers = []
        for owner, quantity, reference, cap in zip(
            peers, (18, 30), (34, 32), (29, 27), strict=True
        ):
            role = replace(self.group, buyers=(owner.public_key,))
            need = market.need(
                role, owner, quantity=quantity, reference_unit_minor=reference, max_unit_minor=cap
            )
            self.peers.append((role, owner, need))
        self.sellers = []
        for i, (supplier, stock, cost, initial, discount) in enumerate(
            zip(suppliers, (100, 80), (19, 22), (29, 30), (25, 27), strict=True)
        ):
            policy = market.Supply(
                self.round.sku,
                self.round.region,
                self.round.currency,
                stock,
                cost,
                4,
                ((12, initial), (60, discount)),
            )
            service = Supplier(
                replace(self.group, buyers=()), supplier, policy, folder / f"supplier-{i}.db"
            )
            self.sellers.append(service)
        for server in (*suppliers, self.coordinator):
            certificate(folder / server.public_key, "127.0.0.1")
        today = datetime.now(UTC).date()
        self.inventory = household.Inventory(
            self.round.sku,
            tuple(
                household.StockCount(today - timedelta(days=n), 4 + 4 * n, 0)
                for n in (9, 6, 3, 0)
            ),
        )
        self.policy = dict(target_days=7, pack_size=6, reference_unit_minor=31, max_unit_minor=28)

    def preview_need(self):
        return household.preview_need(
            self.round, self.identity.public_key, self.inventory, **self.policy
        )

    def sign_need(self, confirm):
        return household.approve_need(
            self.round, self.identity, self.inventory, confirm=confirm, **self.policy
        )

    def contact(self, need, action, confirm):
        return asyncio.run(self._session(need, action, confirm))

    async def _session(self, need, action, confirm):
        async with AsyncExitStack() as stack:
            routes = {}
            for seller in self.sellers:
                key = seller.identity.public_key
                routes[key] = await stack.enter_async_context(
                    listen(
                        seller.round,
                        seller.identity,
                        (self.group.coordinator,),
                        seller.handle,
                        self.folder / key,
                    )
                )
            hub = Coordinator(self.group, self.coordinator, routes, self.folder / "journal.db")
            endpoint = await stack.enter_async_context(
                listen(
                    self.group,
                    self.coordinator,
                    self.group.buyers,
                    hub.handle,
                    self.folder / self.group.coordinator,
                )
            )
            if action == "join":
                for role, peer, other_need in self.peers:
                    await buyer.contact(role, peer, endpoint, other_need, "join")
            result, _ = await buyer.contact(
                self.round, self.identity, endpoint, need, action, confirm=confirm
            )
            if result["phase"] == "review":
                for role, peer, other_need in self.peers:
                    status, _ = await buyer.contact(role, peer, endpoint, other_need, "status")
                    if not status["approved"] and status["phase"] == "review":
                        await buyer.contact(
                            role,
                            peer,
                            endpoint,
                            other_need,
                            "approve",
                            confirm=status["terms"]["proposal_id"],
                        )
                result, _ = await buyer.contact(
                    self.round, self.identity, endpoint, need, "status"
                )
            plan = self.sellers[0].report()
            if result["phase"] == "reserved":
                stock = plan["inventory"]
                margin = plan["pricing"]["estimated_booked_margin_minor"]
                result["simulation"] = (
                    f"The supplier reserved {stock['booked_units']} units and has "
                    f"{stock['available_units']} left. Estimated margin £{margin / 100:.2f}."
                )
            elif result["phase"] == "review":
                units = plan["demand"]["open_unbooked_units"]
                result["simulation"] = (
                    f"Two suppliers quoted for {units} units. Both simulated households "
                    "approved the lower price. Stock remains unreserved until you approve."
                )
            elif result["phase"] == "withdrawn":
                result["simulation"] = (
                    "The remaining households requested 48 units. Both supplier prices "
                    "exceeded a household limit. No stock was reserved."
                )
            return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pickup", action="store_true", help="review an alternative pickup")
    parser.add_argument(
        "--twin",
        action="store_true",
        help="use an encrypted synthetic stock history with --pickup",
    )
    parser.add_argument(
        "--pool", action="store_true", help="review a shared pickup expense with --pickup"
    )
    parser.add_argument(
        "--choose-counts",
        action="store_true",
        help="select encrypted practice counts with --twin",
    )
    parser.add_argument(
        "--unanimous",
        action="store_true",
        help="require each pinned buyer signature for a pickup",
    )
    args = parser.parse_args(argv)
    if args.unanimous and not args.pickup:
        parser.error("--unanimous requires --pickup")
    if args.choose_counts and not args.twin:
        parser.error("--choose-counts requires --twin")
    if args.pool and not args.pickup:
        parser.error("--pool requires --pickup")
    if args.twin and not args.pickup:
        parser.error("--twin requires --pickup")
    try:
        import tkinter as tk
    except ImportError:
        print("The owner window needs Python with Tk support.", file=sys.stderr)
        return 1
    from .console import OwnerConsole

    try:
        with TemporaryDirectory(prefix="humanai-practice-") as temp, ExitStack() as stack:
            if args.pickup:
                from .pickup_practice import practice_owner

                owner = stack.enter_context(
                    practice_owner(
                        Path(temp), encrypted=args.twin, pool=args.pool, unanimous=args.unanimous
                    )
                )
            else:
                owner = DemoOwner(Path(temp))
            root = tk.Tk()
            if args.choose_counts:
                from .stock_picker import choose_counts

                root.withdraw()
                source = choose_counts(root, owner.source, owner.round.sku)
                if source is None:
                    root.destroy()
                    return 0
                owner = replace(owner, source=source)
                root.deiconify()
            OwnerConsole(root, owner)
            root.mainloop()
    except (OSError, ValueError, tk.TclError) as exc:
        print(f"Practice session failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
