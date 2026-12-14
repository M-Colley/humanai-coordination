# SPDX-License-Identifier: MIT
"""Replay one signed pickup and test whether experience changes the next deal.

All decisions are scripted. Five local processes handle the first order. The
second exercise runs separate agent objects in one process with a simulated
clock. The combined report contains synthetic private values for replication.
"""

import argparse
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import verify_private_processes as v
from aitwin import intentions
from aitwin.capture import observation
from aitwin.vault import Vault
from verify_agent_exchange import _json, _require
from verify_private import _policy, _rejected, _wire

from humanai_coordination import (
    buyer,
    handoff,
    ledger,
    market,
    outcomes,
    planning,
    private_sum,
    twin,
)
from humanai_coordination import private_market as trade
from humanai_coordination.messages import Identity, message_id


@dataclass
class Home:
    folder: Path
    owner: Identity
    policy: dict
    record: str
    gain: int

    def open(self):
        return Vault.open(self.folder / "inventory.vault", v._VAULT_PASSPHRASE)

    def forecast(self, group, now, *, costs):
        role = replace(group, buyers=(self.owner.public_key,))
        with self.open() as vault:
            result = twin.preview(
                vault,
                role,
                self.owner.public_key,
                **self.policy,
                outcome_ids=[self.record] if costs else None,
                now=now,
            )
            _require(result["status"] == "ready", "Expected a timely pickup.")
            return result


def collect(folder, args, signed, received, travel, observed, later):
    role, need, _, _, proof = v._case(folder / "local")
    costs = buyer.inspect_update(role, need, proof)["terms"]
    rate = costs["quantity"] // 6
    details = dict(
        observed_at=observed.isoformat(),
        now=observed.timestamp(),
        handoff=signed,
        received=received,
        paid_minor=received * costs["unit_minor"],
        extra_minor=costs["pool"]["share_minor"] + travel,
        on_hand=received + 2 * rate,
    )
    report = outcomes.preview(role, need, proof, **details)
    key = Identity.load(folder / "identity.key")
    policy = _json(folder / "policy.json")
    with Vault.open(folder / "inventory.vault", v._VAULT_PASSPHRASE) as vault:
        uid, added = outcomes.save(
            vault, role, need, proof, confirm=report["preview_id"], **details
        )
        _require(added, "A new result must be saved once.")
        if "--reminder" in args:
            task = args[args.index("--reminder") + 1]
            intentions.finish(vault, task, revision=vault.revision())
            _rejected(
                lambda: vault.get(task),
                "The completed reminder is still present.",
                exception=KeyError,
            )
    home = Home(folder, key, policy, uid, report["net_vs_reference_minor"])
    with home.open() as vault:
        _require(
            outcomes.read(vault.get(uid), now=later.timestamp()) == report, "Changed receipt."
        )
        count = report["on_hand"] - 4 * rate
        latest = vault.add(
            observation(
                f"On hand {count} restocked 0",
                uses=["recall"],
                tags=["stock-count", role.sku],
                occurred_at=later.isoformat(),
            )
        )
        policy["ids"].extend([uid, latest])
    return home


def pickup(root):
    group, jobs, folders = v._setup(root)
    reports = v._run(jobs, None)
    board = v._inspect(root, group, reports)
    seller = replace(group, buyers=(), pool=None)
    supplier = Identity.load(root / "supplier" / "identity.key")
    order = board["reservation"][0]
    receipt = board["receipt"][0]
    start = datetime.fromtimestamp(group.expires_at - 600, UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    observed = start + timedelta(days=1, hours=9)
    later = observed + timedelta(days=4)
    units = [24, 18, 24]
    signed = _wire(
        handoff.issue(
            seller,
            supplier,
            order,
            receipt,
            collected=sum(units),
            now=group.pickup.starts_at + 60,
        )
    )
    summary = handoff.verify(seller, order, receipt, signed, now=observed.timestamp())
    _require(summary["released"] == 6, "Unexpected supplier shortfall.")
    # The third household paid the planned 31p plus an unexpected 28p.
    homes = [
        collect(folder, jobs[folder], signed, n, travel, observed, later)
        for folder, n, travel in zip(folders, units, [0, 0, 59], strict=True)
    ]
    gains = [h.gain for h in homes]
    _require(gains == [42, 30, -23], "Unexpected first pickup gains.")
    return (
        group,
        homes,
        supplier,
        int(later.timestamp()),
        dict(
            reserved=72,
            received=units,
            quoted_pence=27,
            travel_including_fees_pence=[30, 24, 95],
            net_pence=gains,
            supplier_net_pence=sum(units) * (27 - 19) - 390 - 110,
            reminder_completed=True,
        ),
    )


def negotiate(root, original, homes, shops, now, *, retry):
    group = replace(
        original,
        round_id="new-market" if retry else "return-trip",
        suppliers=tuple(s.public_key for s, _, _ in shops),
        expires_at=now + 600,
        pickup=replace(original.pickup, starts_at=now + 720, ends_at=now + 3600),
    )
    hub = Identity.load(root / "coordinator" / "identity.key")
    seller = replace(group, buyers=(), pool=None)
    tickets = [
        private_sum.Ticket(replace(group, buyers=(h.owner.public_key,)), h.owner, 29, now=now)
        for h in homes
    ]
    fresh = [h.forecast(group, now, costs=False) for h in homes]
    replay = [h.forecast(group, now, costs=True) for h in homes]
    quantities = [r["quantity"] for r in replay]
    _require(quantities == [r["quantity"] for r in fresh] == [24, 18, 36], "Demand changed.")
    enroll = [_wire(t.enrollment) for t in tickets]
    counts = [
        _wire(t.contribute(enroll, n, now=now)) for t, n in zip(tickets, quantities, strict=True)
    ]
    req = _wire(trade.request(group, hub, 29, enroll, counts, now=now))
    for ticket in tickets:
        _require(
            ticket.verify_total(counts, now=now) == req["payload"]["quantity"] == 78,
            "Wrong demand.",
        )
    quotes = [
        _wire(ledger.quote(seller, s, req, policy, path, now=now)) for s, policy, path in shops
    ]
    winner = trade.best_quote(group, req, quotes)

    def evaluate(t, r):
        need = market.need(
            t.round,
            t.owner,
            quantity=r["quantity"],
            max_unit_minor=r["max_unit_minor"],
            reference_unit_minor=r["reference_unit_minor"],
            now=now,
        )
        options = trade.choices(
            t,
            need,
            req,
            quotes,
            history=r.get("pickup_history"),
            extra_pickup_minor=r["extra_pickup_minor"],
            minimum_gain_minor=r["minimum_gain_minor"],
            now=now,
        )
        return need, options

    # This comparison stays local. Only one set of ballots leaves the agents.
    def votes(options):
        return tuple(row["acceptable"] for row in options)

    comparison = [votes(evaluate(t, r)[1]) for t, r in zip(tickets, fresh, strict=True)]
    common = [
        rule
        for rule, column in zip(private_sum.RULES, zip(*comparison, strict=True), strict=True)
        if all(column)
    ]
    needs, options = zip(
        *(evaluate(t, r) for t, r in zip(tickets, replay, strict=True)), strict=True
    )
    ballots = [
        _wire(t.vote(message_id(winner), votes(rows), now=now))
        for t, rows in zip(tickets, options, strict=True)
    ]

    def select(t):
        return trade.select(t, req, quotes, ballots, now=now)

    report = dict(
        units=quantities,
        quotes_pence=[q["payload"]["unit_minor"] for q in quotes],
        caps_without_costs_pence=[r["max_unit_minor"] for r in fresh],
        caps_with_costs_pence=[r["max_unit_minor"] for r in replay],
        common_without_costs=common,
        booked=0,
    )
    _require(
        common
        and report["caps_without_costs_pence"][-1] == 28
        and report["caps_with_costs_pence"][-1] == 26,
        "Missing change in private limit.",
    )
    if not retry:
        _require(
            report["quotes_pence"] == [27] and not any(votes(options[-1])), "Expected a veto."
        )
        for t in tickets:
            _rejected(
                lambda t=t: select(t),
                "A vetoed plan was accepted.",
                exception=market.NoAffordablePlan,
            )
        _require(len(v._booked(root)) == 1, "The failed attempt changed inventory.")
        return report
    # At the new market the previous personal 59p plus the proposed
    # 60p benchmark share exceed the projected 28 * 4p saving by 7p.
    benchmark = options[-1][0]
    _require(
        benchmark["fee_rule"] == "benchmark"
        and benchmark["lowest_net_minor"] == -7
        and not benchmark["acceptable"],
        "The previous personal expense disappeared when the fee increased.",
    )
    report["benchmark_household_c_projected_net_pence"] = benchmark["lowest_net_minor"]
    rule = select(tickets[0])
    _require(rule == "weighted", "Expected agreement on weighted fees.")
    _require(all(select(t) == rule for t in tickets), "The agents disagree.")
    points = [
        _wire(trade.commit(t, n, req, quotes, rule=rule, now=now))
        for t, n in zip(tickets, needs, strict=True)
    ]
    approvals, offers, gains, fees = [], [], [], []
    for home, t, n, r, choices in zip(homes, tickets, needs, replay, options, strict=True):
        _require(
            home.forecast(group, now, costs=True) == r, "The evidence changed before approval."
        )
        row = next(opt for opt in choices if opt["fee_rule"] == rule)
        offer = _wire(trade.proposal(t, n, req, quotes, points, rule=rule, now=now))
        terms = market.review(t.round, n, offer)
        _require(
            row["acceptable"] and terms["pool"]["share_minor"] == row["share_minor"],
            "The owner rejected the fee.",
        )
        gains.append(row["lowest_net_minor"])
        fees.append(row["share_minor"])
        offers.append(offer)
        approvals.append(
            _wire(
                market.approve(
                    t.round,
                    t.owner,
                    n,
                    offer,
                    confirm=terms["proposal_id"],
                    extra_pickup_minor=r["extra_pickup_minor"],
                    now=now,
                )
            )
        )
    order = _wire(
        trade.finalize(group, hub, 29, req, quotes, points, approvals, rule=rule, now=now)
    )
    supplier, policy, path = shops[-1]
    _require(
        report["quotes_pence"] == [27, 26] and winner["sender"] == supplier.public_key,
        "Wrong shop.",
    )

    def planned():
        return planning.plan(supplier.public_key, policy, path, [(seller, req)] * 2, now=now)

    before = planned()
    receipt = _wire(ledger.reserve(seller, supplier, req, winner, order, policy, path, now=now))
    after = planned()
    _require(
        before["inventory"]["booked_units"] == 0
        and before["demand"]["open_unbooked_units"] == 78
        and after["inventory"]["booked_units"] == 78
        and after["demand"]["open_unbooked_units"] == 0,
        "Wrong demand or allocation.",
    )
    for t, n, o, a in zip(tickets, needs, offers, approvals, strict=True):
        proof = trade.proof(t.round, t.owner, n, o, a, order, receipt)
        check = buyer.inspect_update(t.round, n, proof)
        _require(
            check["verified_approvals"] == 3 and check["receipt_id"] == message_id(receipt),
            "Wrong proof.",
        )
    for home in homes:
        with home.open() as vault:
            vault.withdraw([home.record], revision=vault.revision(), use="recall")
        _rejected(
            lambda home=home: home.forecast(group, now, costs=True), "Reused a withdrawn receipt."
        )
    _require(
        len(v._booked(root)) == 1 and min(gains) > 0 and sum(fees) == 90,
        "Unexpected booking or loss.",
    )
    report.update(
        fee_rule=rule,
        fees_pence=fees,
        lowest_projected_net_pence=gains,
        booked=78,
        supplier_net_at_72_collected_pence=72 * (26 - 19) - 390 - 110,
        withdrawal_blocked_reuse=True,
    )
    return report


def verify(root):
    group, homes, first, now, initial = pickup(root)
    # Cumulative supply includes 50 new units. Preserve the original 72-unit booking.
    first_offer = (first, replace(_policy(27), stock=150), root / "supplier" / "stock.db")
    veto = negotiate(root, group, homes, [first_offer], now, retry=False)
    other = (Identity.generate(), _policy(25), root / "new-supplier.db")
    accepted = negotiate(root, group, homes, [first_offer, other], now + 60, retry=True)
    return {
        "synthetic": True,
        "currency": "GBP",
        "first_pickup": initial,
        "later_attempt": veto,
        "fresh_invitation": accepted,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-repeat-") as tmp:
        result = verify(Path(tmp))
    if args.check:
        expected = _json(Path(__file__).resolve().parents[1] / "research" / "two-pickups.json")
        _require(result == expected, "The repeat pickup changed.")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
