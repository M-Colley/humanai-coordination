"""Rehearse a private pickup with three Twin vaults and two supplier ledgers.

The actors share one Python process. Only synthetic data enters this experiment.
The report combines private measurements for replication. Agents never exchange it.
"""

import argparse
import json
import sys
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import verify_pickup as fixture
from aitwin.capture import observation
from aitwin.vault import Vault
from verify_agent_exchange import _ITEM, _json, _require

from humanai_coordination import (
    buyer,
    handoff,
    ledger,
    market,
    outcomes,
    planning,
    private_market,
    private_sum,
    twin,
)
from humanai_coordination.messages import Identity, decode_message, message_id, verify_message
from humanai_coordination.pickup import PickupFloor

_START = datetime(2026, 1, 7, 9, tzinfo=UTC)
_NOW = int(_START.timestamp())
_COLLECT = _START + timedelta(days=1)
_LATER = _START + timedelta(days=5)
_DIRECT = 29
_POLICY = dict(
    target_days=9,
    pack_size=6,
    reference_unit_minor=_DIRECT,
    max_unit_minor=28,
    extra_pickup_minor=0,
)


def _accept(interactive, prompt):
    if not interactive:
        return True
    print(prompt, "[y/N]", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() == "y"


def _rejected(action, error, *, exception=ValueError):
    try:
        action()
    except exception:
        return
    raise ValueError(error)


def _wire(message):
    """Detach each shared envelope through the bounded signed message codec."""
    return verify_message(decode_message(json.dumps(message, separators=(",", ":"))))


class _Household:
    def __init__(self, directory, owner, group, units):
        directory.mkdir()
        self.owner = owner
        self.role = replace(group, buyers=(owner.public_key,))
        self.ids = fixture._inventory(directory, units, _START.date())
        self.path = directory / "inventory.vault"
        with self.open() as vault:
            self.revision = vault.revision()
            review = twin.preview(
                vault, self.role, owner.public_key, self.ids, now=_NOW, **_POLICY
            )
            _require(
                review["status"] == "ready" and review["quantity"] == units,
                "Check the local stock history.",
            )
            # Keep the ordinary signed need in memory for local review and receipt checks.
            with vault.guard_revision(self.revision):
                self.need = market.need(
                    self.role,
                    owner,
                    quantity=review["quantity"],
                    reference_unit_minor=review["reference_unit_minor"],
                    max_unit_minor=review["max_unit_minor"],
                    now=_NOW,
                )
        self.quantity = review["quantity"]
        self.ticket = private_sum.Ticket(self.role, owner, _DIRECT, now=_NOW)

    def open(self):
        return Vault.open(self.path, fixture._VAULT_PASSPHRASE)

    def contribute(self, enrollments):
        with self.open() as vault, vault.guard_revision(self.revision):
            return _wire(self.ticket.contribute(enrollments, self.quantity, now=_NOW))

    def commit(self, request, quotes):
        with self.open() as vault, vault.guard_revision(self.revision):
            return _wire(private_market.commit(self.ticket, self.need, request, quotes, now=_NOW))

    def review(self, request, quotes, commitments):
        self.proposal = private_market.proposal(
            self.ticket, self.need, request, quotes, commitments, now=_NOW
        )
        self.terms = market.review(self.role, self.need, self.proposal)
        return self.terms

    def approve(self, extra=0):
        with self.open() as vault, vault.guard_revision(self.revision):
            return _wire(
                market.approve(
                    self.role,
                    self.owner,
                    self.need,
                    self.proposal,
                    confirm=self.terms["proposal_id"],
                    extra_pickup_minor=extra,
                    now=_NOW,
                )
            )

    def outcome(self, approval, reservation, receipt, signed_count, received):
        proof = private_market.proof(
            self.role, self.owner, self.need, self.proposal, approval, reservation, receipt
        )
        verified = buyer.inspect_update(self.role, self.need, proof)
        _require(
            verified["receipt_id"] == message_id(receipt) and verified["verified_approvals"] == 3,
            "A household could not verify the booking.",
        )
        fields = dict(
            observed_at=_COLLECT.isoformat(),
            now=_COLLECT.timestamp(),
            received=received,
            paid_minor=received * self.terms["unit_minor"],
            extra_minor=self.terms["pool"]["share_minor"],
            on_hand=received + 2 * (self.quantity // 6),
            handoff=signed_count,
        )
        tally = outcomes.preview(self.role, self.need, proof, **fields)
        with self.open() as vault:
            save_args = (vault, self.role, self.need, proof)
            identifier, created = outcomes.save(*save_args, confirm=tally["preview_id"], **fields)
            again = outcomes.save(*save_args, confirm=tally["preview_id"], **fields)
            _require(
                created and again == (identifier, False), "The same pickup was counted twice."
            )
        with self.open() as vault:
            recalled = outcomes.read(vault.get(identifier), now=_LATER.timestamp())
            _require(recalled == tally, "An encrypted outcome changed after reopening.")
        _require(
            b"pickup_outcome_v1" not in self.path.read_bytes(), "Readable outcome in vault file."
        )
        return tally["net_vs_reference_minor"], self.followup(identifier, tally)

    def followup(self, identifier, tally):
        # This later forecast stays local. The earlier owner key ties the outcome to this buyer.
        now = int(_LATER.timestamp())
        role = replace(
            self.role,
            round_id="later",
            expires_at=now + 3600,
            pickup=replace(self.role.pickup, starts_at=now + 7200, ends_at=now + 10800),
        )
        remaining = tally["on_hand"] - 4 * (self.quantity // 6)
        with self.open() as vault:
            latest = vault.add(
                observation(
                    f"On hand {remaining} restocked 0",
                    tags=["stock-count", role.sku],
                    uses=["recall"],
                    occurred_at=_LATER.isoformat(),
                )
            )
            args = (vault, role, self.owner.public_key, [*self.ids, identifier, latest])
            baseline = twin.preview(*args, now=now, **_POLICY)
            selected = twin.preview(*args, now=now, outcome_ids=[identifier], **_POLICY)
            _require(
                selected["status"] == "ready" and baseline["quantity"] == selected["quantity"],
                "The household could not separate stock use from remembered costs.",
            )
            tomorrow = now + 86400
            delayed_role = replace(
                role,
                round_id="one-more-day",
                expires_at=tomorrow + 3600,
                pickup=replace(role.pickup, starts_at=tomorrow + 7200, ends_at=tomorrow + 10800),
            )
            delayed = twin.preview(
                vault,
                delayed_role,
                self.owner.public_key,
                args[-1],
                now=tomorrow,
                outcome_ids=[identifier],
                **_POLICY,
            )
            _require(
                delayed["status"] != "delayed" or delayed["preview_id"] is None,
                "A pickup after projected stock depletion was approvable.",
            )
            vault.withdraw([identifier], revision=vault.revision(), use="recall")
            _rejected(
                lambda: twin.preview(*args, now=now, outcome_ids=[identifier], **_POLICY),
                "A withdrawn pickup influenced a later decision.",
            )
        return (
            selected["quantity"],
            baseline["max_unit_minor"],
            selected["max_unit_minor"],
            delayed["status"],
        )


def _policy(price):
    return market.Supply(
        **_ITEM,
        stock=100,
        unit_cost_minor=19,
        minimum_margin_minor=4,
        tiers=((12, 29), (60, price)),
        pickup_floor=PickupFloor(390, 110, shortfall_units=6),
    )


def _check_limits(home, request, quotes, original):
    # Hold one scripted buyer's ticket and offer fixed. Send no extra message.
    def commit(cap):
        changed = market.need(
            home.role,
            home.owner,
            quantity=home.quantity,
            reference_unit_minor=31,
            max_unit_minor=cap,
            now=_NOW,
        )
        return private_market.commit(home.ticket, changed, request, quotes, now=_NOW)

    _require(
        commit(27) == original,
        "A private price change altered the otherwise identical signed amount commitment.",
    )
    _rejected(
        lambda: commit(26),
        "A lower local price limit failed to veto the offer.",
        exception=market.NoAffordablePlan,
    )


def _order(root, homes, group, hub, shops, interactive):
    enrollments = [_wire(h.ticket.enrollment) for h in homes]
    parts = [h.contribute(enrollments) for h in homes]
    _rejected(
        lambda: private_market.request(group, hub, 30, enrollments, parts, now=_NOW),
        "A different public benchmark was accepted.",
    )
    _rejected(
        lambda: private_market.request(group, hub, _DIRECT, enrollments, parts[:-1], now=_NOW),
        "A missing household contribution was accepted.",
    )
    request = _wire(private_market.request(group, hub, _DIRECT, enrollments, parts, now=_NOW))
    total = request["payload"]["quantity"]
    checked = [h.ticket.verify_total(parts, now=_NOW) for h in homes]
    _require(checked == [total] * len(homes) and total == 72, "The owners disagreed on quantity.")
    seller = replace(group, buyers=(), pool=None)
    offers = [
        (shop, _policy(price), root / f"shop-{i}.db")
        for i, (shop, price) in enumerate(zip(shops, (25, 28), strict=True))
    ]
    quotes = [
        _wire(ledger.quote(seller, shop, request, supply, path, now=_NOW))
        for shop, supply, path in offers
    ]
    _require(
        [q["payload"]["unit_minor"] for q in quotes] == [27, 28], "Unexpected quoted prices."
    )
    shop, supply, path = offers[0]

    def inventory():
        return planning.plan(shop.public_key, supply, path, [(seller, request)] * 2, now=_NOW)

    pending = inventory()
    _require(
        pending["inventory"]["booked_units"] == 0
        and pending["demand"]["open_unbooked_units"] == total,
        "Duplicate requests inflated demand or reserved stock before approval.",
    )
    first = homes[0]
    _rejected(
        lambda: private_market.preview(first.ticket, first.need, request, quotes[:1], now=_NOW),
        "A coordinator hid a competing supplier's price.",
    )
    preview = private_market.preview(first.ticket, first.need, request, quotes, now=_NOW)
    if not _accept(
        interactive,
        f"Both shops saw the total of {total}. The lower price is {preview['unit_minor']}p. "
        f"Your share of travel costs is {preview['share_minor']}p. Release a masked "
        "commitment to your quantity and charge so the group can check both totals?",
    ):
        return {"phase": "commitment_declined", "booked_units": 0}
    commitments = [h.commit(request, quotes) for h in homes]
    _check_limits(homes[1], request, quotes, commitments[1])
    reviews = [h.review(request, quotes, commitments) for h in homes]
    _require(
        len({review["plan_id"] for review in reviews}) == 1
        and all(r["supplier"] == shop.public_key and r["unit_minor"] == 27 for r in reviews),
        "Households disagree on the selected offer or expense plan.",
    )
    shares = [r["pool"]["share_minor"] for r in reviews]
    minima = [r["pool"]["minimum_saving_minor"] for r in reviews]
    _require(
        shares == [30, 18, 42] and minima == [6, 6, 6],
        "Unexpected allocation for the known synthetic inputs.",
    )

    def finalize(decisions):
        return private_market.finalize(
            group, hub, _DIRECT, request, quotes, commitments, decisions, now=_NOW
        )

    _rejected(
        lambda: homes[0].approve(6),
        "An extra six pence left this owner without a saving.",
        exception=market.NoAffordablePlan,
    )
    others = [h.approve() for h in homes[1:]]
    _rejected(lambda: finalize(others), "Two approvals produced a reservation.")
    _require(inventory()["inventory"]["booked_units"] == 0, "An incomplete group reserved stock.")
    if not _accept(
        interactive,
        "You need 24 units. The group needs 72. Offers are 27p and 28p each. "
        "Your proposed charge is 30p. At 18 units your saving before extra costs is 6p. "
        "At 6p extra the agent refuses. For this simulation, approve 27p with zero extra cost?",
    ):
        return {"phase": "approval_declined", "booked_units": 0}
    approvals = [homes[0].approve(), *others]
    changed = {**approvals[1]["payload"], "plan_id": "0" * 64}
    wrong = homes[1].owner.sign("approval", group.round_id, changed, group.coordinator)
    _rejected(
        lambda: finalize([approvals[0], wrong, approvals[2]]),
        "A different signed plan was accepted.",
    )
    reservation = _wire(finalize(approvals))

    def reserve(packet, now):
        return ledger.reserve(seller, shop, request, quotes[0], packet, supply, path, now=now)

    missing = deepcopy(reservation["payload"])
    missing["consent"]["approvals"].pop()
    forged = hub.sign("reservation", group.round_id, missing, shop.public_key)
    _rejected(lambda: reserve(forged, _NOW), "The supplier accepted a coordinator-only change.")
    _require(inventory()["inventory"]["booked_units"] == 0, "An invalid request changed stock.")
    receipt = _wire(reserve(reservation, _NOW))
    retry = reserve(reservation, group.expires_at + 1)
    booked = inventory()
    _require(
        receipt == retry
        and booked["inventory"]["booked_units"] == total
        and booked["demand"]["open_unbooked_units"] == 0,
        "The retry changed the receipt or stock.",
    )
    signed_count = _wire(
        handoff.issue(seller, shop, reservation, receipt, collected=66, now=_COLLECT.timestamp())
    )
    collection = handoff.verify(
        seller, reservation, receipt, signed_count, now=_COLLECT.timestamp()
    )
    _require(collection["released"] == 6, "A handoff reported the wrong shortfall.")
    disclosures = _audit(
        homes,
        [
            *enrollments,
            *parts,
            request,
            *quotes,
            *commitments,
            *approvals,
            reservation,
            receipt,
            signed_count,
        ],
    )
    if not _accept(
        interactive,
        "The store signed a count of 66 units. You received 24 and spent 648p on items and 30p on pickup. "
        "Save this outcome in a temporary Twin, reuse it four days later and then withdraw recall permission?",
    ):
        return {"phase": "outcome_declined", "booked_units": total, "outcomes_written": 0}

    actual = (24, 12, 30)
    _require(
        sum(actual) == collection["collected"],
        "The synthetic distribution disagrees with the signed count.",
    )
    gains, later = zip(
        *(
            h.outcome(approval, reservation, receipt, signed_count, n)
            for h, approval, n in zip(homes, approvals, actual, strict=True)
        ),
        strict=True,
    )
    next_units, before, after, delayed = zip(*later, strict=True)
    _require(
        delayed == ("ready", "delayed", "ready"),
        "A one-day delay changed the expected late pickup warning.",
    )
    floor = supply.pickup_floor
    shop_gain = (
        sum(actual) * (reviews[0]["unit_minor"] - supply.unit_cost_minor)
        - floor.handling_minor
        - floor.outside_surplus_minor
    )
    _require(gains == (18, 6, 18) and shop_gain == 28, "Unexpected synthetic pickup gains.")
    _require(
        before == (28, 28, 28) and after == (27, 27, 27),
        "Unexpected effect of replaying pickup costs.",
    )
    return {
        "phase": "verified",
        "households": len(homes),
        "stock_notes_per_household": 4,
        "local_units": [h.quantity for h in homes],
        "public_comparison_minor": _DIRECT,
        "verified_totals": checked,
        "quotes_minor": [q["payload"]["unit_minor"] for q in quotes],
        "selected_unit_minor": reviews[0]["unit_minor"],
        "shares_minor": shares,
        "minimum_gains_before_private_expenses_minor": minima,
        "refused_extra_minor": 6,
        "commitment_unchanged_at_same_quantity_with_other_affordable_limits": True,
        "negative_checks": {
            "different_benchmark_rejected": True,
            "below_offer_price_cap_rejected": True,
            "missing_contribution_rejected": True,
            "missing_supplier_price_rejected": True,
            "below_minimum_rejected": True,
            "missing_approval_rejected": True,
            "different_plan_rejected": True,
            "supplier_rejected_removed_signature": True,
        },
        "supplier": {
            "open_demand_before_approval": pending["demand"]["open_unbooked_units"],
            "held_before_approval": pending["inventory"]["booked_units"],
            "held_after_retry": booked["inventory"]["booked_units"],
            "available_after_retry": booked["inventory"]["available_units"],
            "identical_receipt_after_expiry": receipt == retry,
            "signed_collected": collection["collected"],
            "signed_released": collection["released"],
            "modeled_gain_minor": shop_gain,
        },
        "approvals_verified_per_buyer": 3,
        "reported_units": list(actual),
        "household_gains_minor": list(gains),
        "outcomes_verified_after_reopen": len(later),
        "later_decision": {
            "days": 5,
            "units": list(next_units),
            "if_waiting_one_more_day": list(delayed),
            "caps_without_pickup_costs_minor": list(before),
            "caps_with_selected_costs_minor": list(after),
            "withdrawals_checked": len(later),
        },
        "shared_payload_fields": disclosures,
    }


def _audit(homes, packets):
    """Check actual shared fields and identities in the synthetic application transcript."""
    request = {"currency", "expires_at", "pickup", "quantity", "region", "roster_id", "sku"}
    quote = request | {"unit_minor", "request_id"}
    booking = quote | {"quote_id"}
    permitted = {
        "demand-enrollment": {"context", "public_key"},
        "masked-demand": {"masked", "transcript"},
        "demand-commitment": {"comparison_minor", "commitment", "quote_id", "fee_rule"},
        "approval": {"plan_id", "offer_id", "proposal_id"},
        "request": request,
        "quote": quote,
        "reservation": booking | {"consent"},
        "receipt": booking | {"reservation_id"},
        "handoff": {"collected", "released", "recorded_at", "receipt_id"},
    }
    fields = {}
    for message in packets:
        kind, payload = message["kind"], message["payload"]
        _require(
            kind in permitted and set(payload) == permitted[kind],
            f"Unexpected public {kind} fields.",
        )
        if "fee_rule" in payload:
            _require(payload["fee_rule"] == "benchmark", "The benchmark rule changed.")
        if "quantity" in payload:
            _require(
                payload["quantity"] == 72 and payload["pickup"] == homes[0].role.terms["pickup"],
                "Unexpected quantity or pickup terms in a shared packet.",
            )
        if "consent" in payload:
            proof = payload["consent"]
            _require(
                set(proof) == {"plan_id", "approvals"}
                and len(proof["approvals"]) == len(homes)
                and all(
                    len(pair) == 2 and all(isinstance(v, str) for v in pair)
                    for pair in proof["approvals"]
                ),
                "Unexpected data in reservation approvals.",
            )
        fields[kind] = sorted(payload)
    _require(set(fields) == set(permitted), "The application transcript was incomplete.")
    body = json.dumps(packets, sort_keys=True)
    for home in homes:
        hidden = [
            *home.ids,
            message_id(home.need),
            home.need["signature"],
            home.proposal["signature"],
            home.proposal["payload"]["plan"]["opening"],
        ]
        _require(
            not any(secret in body for secret in hidden), "A local note or signed need escaped."
        )
    return fields


def verify(root, *, interactive=False):
    hub = Identity.generate()
    shops = [Identity.generate(), Identity.generate()]
    owners = [Identity.generate() for _ in fixture._UNITS]
    keys = tuple(owner.public_key for owner in owners)
    group = market.Round(
        **_ITEM,
        round_id="private-pickup",
        expires_at=_NOW + 600,
        coordinator=hub.public_key,
        buyers=keys,
        approval_keys=keys,
        suppliers=tuple(shop.public_key for shop in shops),
        pickup=market.Pickup(
            "community-centre", int(_COLLECT.timestamp()), int(_COLLECT.timestamp()) + 3600, 1
        ),
        pool=market.CostPool(90, 6),
    )
    header = {"synthetic": True, "protocol": "private-pickup-v1", "currency": group.currency}
    if not _accept(
        interactive,
        "Synthetic practice on this computer. You control the first of three households. "
        "Allow four temporary stock notes to forecast your need for diapers?",
    ):
        return {**header, "phase": "forecast_declined", "booked_units": 0}
    homes = [
        _Household(root / f"home-{i}", owner, group, n)
        for i, (owner, n) in enumerate(zip(owners, fixture._UNITS, strict=True))
    ]
    if not _accept(
        interactive,
        f"Your agent suggests {homes[0].quantity} units at a maximum of 28p. "
        "The group compares against 29p. Each participant receives your public key. "
        "Quantities can be inferred from small group totals or collusion. Share a masked count?",
    ):
        return {**header, "phase": "enrollment_declined", "booked_units": 0}
    result = _order(root, homes, group, hub, shops, interactive)
    if interactive and result["phase"] == "verified":
        # Show this owner only their own results and the supplier's public totals.
        later = result["later_decision"]
        return {
            **header,
            "phase": "verified",
            "verified_approvals": result["approvals_verified_per_buyer"],
            "agreed_price_minor": result["selected_unit_minor"],
            "own_charge_minor": result["shares_minor"][0],
            "group_collected": result["supplier"]["signed_collected"],
            "own_received": result["reported_units"][0],
            "own_gain_minor": result["household_gains_minor"][0],
            "later_units": later["units"][0],
            "cap_before_replay_minor": later["caps_without_pickup_costs_minor"][0],
            "cap_after_replay_minor": later["caps_with_selected_costs_minor"][0],
            "withdrawal_checked": True,
        }
    return {**header, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--interactive",
        action="store_true",
        help="make decisions for the first simulated household",
    )
    mode.add_argument(
        "--check", action="store_true", help="compare with the published synthetic result"
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-private-") as folder:
        result = verify(Path(folder), interactive=args.interactive)
    if args.check:
        expected = _json(Path(__file__).resolve().parents[1] / "research" / "private.json")
        _require(result == expected, "The private pickup changed from the recorded fixture.")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
