"""Measure what changes in a signed request after a private Twin edit.

Run uv run --locked --group twin python scripts/verify_disclosure.py --check

SPDX-License-Identifier: MIT
Copyright (c) 2026 M-Colley
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from aitwin.capture import observation
from aitwin.model import PersonalModel
from aitwin.vault import Vault

from humanai_coordination import market, twin
from humanai_coordination.messages import Identity, decode_message
from humanai_coordination.pickup import buyer_limit

NOW = datetime(2026, 1, 16, 12, tzinfo=UTC)
SKU = "diapers-size-4"
COST = 30
DIRECT = 29
UNITS = (24, 18, 30)


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def memory(vault, tree):
    uid = vault.add(
        observation(
            f"I enjoyed the forest stream beside the {tree}.",
            reaction="positive",
            tags=[tree],
            uses=["recall", "create"],
            occurred_at=NOW.isoformat(),
        )
    )
    brief = PersonalModel(vault.records()).brief("a stream in a forest")
    require(brief["evidence_ids"] == [uid], "Unexpected creation source.")
    require(brief["scene"]["controls"]["tree"] == tree, "The new brief used the wrong tree.")
    return uid


def stock(vault, quantity):
    return [
        vault.add(
            observation(
                f"On hand {quantity // 6 * (3 + days)} restocked 0",
                tags=["stock-count", SKU],
                uses=["recall"],
                occurred_at=(NOW - timedelta(days=days)).isoformat(),
            )
        )
        for days in (9, 6, 3, 0)
    ]


def exercise(root, owner, hub, supplier, quantity, ceiling, pool):
    now = int(NOW.timestamp())
    role = market.Round(
        f"tally-{quantity}",
        SKU,
        "north",
        "GBP",
        now + 60,
        hub.public_key,
        (owner.public_key,),
        (supplier.public_key,),
        market.Pickup("shop", now + 600, now + 1200, 1),
        pool,
    )
    options = dict(
        target_days=9,
        pack_size=6,
        reference_unit_minor=DIRECT,
        max_unit_minor=ceiling,
        minimum_gain_minor=1,
        now=now,
        extra_pickup_minor=COST,
    )
    root.mkdir()
    with Vault.create(root / "twin.vault", "synthetic test passphrase") as vault:
        ids = stock(vault, quantity)

        def preview():
            return twin.preview(vault, role, owner.public_key, ids, **options)["preview_id"]

        def sign(label, review):
            path = root / label
            twin.publish(vault, role, owner, ids, path, confirm=review, **options)
            return path.read_bytes()

        def blocked(label, review, expected):
            try:
                sign(label, review)
            except ValueError as exc:
                require(expected in str(exc), str(exc))
                require(not (root / label).exists(), "A rejected export left a file.")
            else:
                raise RuntimeError("An outdated approval authorized a new export.")

        forest = memory(vault, "birch")
        old = preview()
        before = sign("first", old)
        require(vault.forget(forest), "Failed to remove the original experience.")
        memory(vault, "pine")
        blocked("stale", old, "current vault")
        new = preview()
        after = sign("second", new)
        require(before == after, "An unrelated memory changed a signed request.")
        packet = decode_message(after)
        payload = packet["payload"]
        require(
            set(payload) == {"agreement", "quantity", "reference_unit_minor", "max_unit_minor"},
            "Unexpected signed fields.",
        )
        require(
            payload["quantity"] == quantity and payload["reference_unit_minor"] == DIRECT,
            "Unexpected demand.",
        )
        options["extra_pickup_minor"] = 60
        blocked("unreviewed_cost", new, "current vault")
        changed = decode_message(sign("higher_cost", preview()))["payload"]
        covered = quantity - (pool.shortfall_units if pool else 0)
        expected = buyer_limit(covered, DIRECT, ceiling, 60)
        require(
            expected < payload["max_unit_minor"]
            and changed == {**payload, "max_unit_minor": expected},
            "A higher cost must lower the signed limit and preserve the other terms.",
        )
        options["extra_pickup_minor"] = COST
        require(vault.forget(ids[1]), "Could not forget a selected count.")
        blocked("revoked", new, "unavailable")
        return after, payload["max_unit_minor"], expected


def compatible(quantity, ceiling, observed):
    # This observer assumes a known 1p gain target and no history adjustment.
    # Enumerate every nonnegative cost for which any positive price could work.
    candidates = set()
    for cost in range(DIRECT * quantity + 1):
        limit = buyer_limit(quantity, DIRECT, ceiling, cost)
        feasible = [
            price for price in range(1, ceiling + 1) if quantity * (DIRECT - price) - cost >= 1
        ]
        require(limit == max(feasible, default=None), "Net-gain inequality disagrees.")
        if limit == observed:
            candidates.add(cost)
    require(COST in candidates, "The actual cost was excluded.")
    return candidates


def interval(values):
    lo, hi = min(values), max(values)
    require(len(values) == hi - lo + 1, "Report disjoint costs separately.")
    return [lo, hi]


def measure(root, pool):
    root.mkdir()
    shortfall = pool.shortfall_units if pool else 0
    owner, hub, supplier = (Identity.generate() for _ in range(3))
    scenarios = []
    packets = {}
    for ceiling in (28, 27):
        candidates = []
        requests = []
        for units in UNITS:
            packet, price, changed = exercise(
                root / f"{units}-{ceiling}", owner, hub, supplier, units, ceiling, pool
            )
            require(
                packet == packets.setdefault(units, packet),
                "The assumed ceiling changed the message.",
            )
            costs = compatible(units - shortfall, ceiling, price)
            candidates.append(costs)
            requests.append(
                dict(
                    units=units,
                    forecast_units_before_share=units - shortfall,
                    signed_limit_pence=price,
                    compatible_costs_pence=interval(costs),
                    signed_limit_with_60p_travel=changed,
                )
            )
        shared = set.intersection(*candidates)
        scenarios.append(
            dict(
                owner_ceiling_pence=ceiling,
                requests=requests,
                constant_cost_intersection_pence=interval(shared),
                compatible_constant_costs=len(shared),
            )
        )
    return dict(
        synthetic=True,
        shortfall_units=shortfall,
        direct_unit_pence=DIRECT,
        actual_travel_pence=COST,
        minimum_gain_pence=1,
        memory_change="birch to pine",
        paired_requests_compared=2 * len(UNITS),
        identical_signed_bytes_after_fresh_approval=True,
        identical_signed_bytes_across_ceilings_at_30p=True,
        stale_preview_blocked=True,
        forgotten_tally_blocked=True,
        scenarios=scenarios,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="twin-disclosure-") as temp:
        report = dict(
            protocol="twin-need-disclosure-v2",
            synthetic=True,
            separate=measure(Path(temp) / "individual", None),
            pooled=measure(Path(temp) / "pool", market.CostPool(90, 6)),
        )
    if args.check:
        base = Path(__file__).resolve()
        expected = base.with_name("disclosure.json")
        if not expected.exists():
            expected = base.parents[1] / "research" / "disclosure.json"
        require(report == json.loads(expected.read_text(encoding="utf8")), "Changed findings.")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
