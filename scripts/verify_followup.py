"""Follow three synthetic households from initial reservation to the next signed order."""

import argparse
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import verify_pickup as first
from verify_agent_exchange import _json, _require

from humanai_coordination import buyer, ledger, market, outcomes, twin
from humanai_coordination.messages import Identity, decode_message, message_id

_TRIPS = (90, 30, 30)
_LATER = "following-week"


def _at(day, hour):
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(hour=hour)


def _report(directory, day, units, trip):
    from aitwin.vault import Vault

    role = market.Round.from_dict(_json(directory / "buyer-alternative.json"))
    need = decode_message((directory / "alternative-need.json").read_bytes())
    proof = _json(directory / "reserved-proof.json")
    count = _at(day + timedelta(days=1), 12)
    rate = units // 6
    fields = dict(
        observed_at=count.isoformat(),
        now=count.timestamp(),
        received=units,
        paid_minor=units * 26,
        extra_minor=trip,
        on_hand=8 * rate,
    )
    report = outcomes.preview(role, need, proof, **fields)
    path = directory / "inventory.vault"
    with Vault.open(path, first._VAULT_PASSPHRASE) as vault:
        # The fixture creates exactly four stock notes in each disposable vault.
        ids = [note["id"] for note in vault.records()]
        _require(len(ids) == 4, "Unexpected initial inventory.")
        saved, inserted = outcomes.save(
            vault, role, need, proof, confirm=report["preview_id"], **fields
        )
        _require(inserted, "The first receipt was already counted.")
    _require(b"pickup_outcome_v1" not in path.read_bytes(), "Found an exposed outcome record.")
    return ids, saved, report["net_vs_reference_minor"]


def _forecast(directory, group, ids, saved, units, day, now):
    from aitwin.capture import observation
    from aitwin.vault import Vault

    owner = Identity.load(directory / "identity.key")
    role = replace(group, buyers=(owner.public_key,))
    policy = dict(
        target_days=9,
        pack_size=6,
        reference_unit_minor=29,
        max_unit_minor=28,
        extra_pickup_minor=30,
        now=now,
    )
    path = directory / "inventory.vault"
    with Vault.open(path, first._VAULT_PASSPHRASE) as vault:
        later = vault.add(
            observation(
                f"On hand {units // 2} restocked 0",
                tags=["stock-count", role.sku],
                uses=["recall"],
                occurred_at=_at(day, 8).isoformat(),
            )
        )
        counts = [*ids, saved, later]
        no_cost_memory = twin.preview(vault, role, owner.public_key, counts, **policy)
        with_cost_memory = twin.preview(
            vault, role, owner.public_key, counts, outcome_ids=[saved], **policy
        )
        for preview in (no_cost_memory, with_cost_memory):
            _require(
                preview["quantity"] == units
                and preview["daily_usage"] == units // 6
                and preview["status"] == "ready",
                "The receipt distorted measured consumption.",
            )
        need_path = directory / "later-need.json"
        twin.publish(
            vault,
            role,
            owner,
            counts,
            need_path,
            outcome_ids=[saved],
            confirm=with_cost_memory["preview_id"],
            **policy,
        )
        need = decode_message(need_path.read_bytes())
        _require(
            set(need["payload"])
            == {"quantity", "max_unit_minor", "agreement", "reference_unit_minor"},
            "The second request included private history.",
        )

    def check_withdrawal():
        with Vault.open(path, first._VAULT_PASSPHRASE) as vault:
            vault.withdraw([saved], revision=vault.revision(), use="recall")
        blocked = directory / "blocked.json"
        with Vault.open(path, first._VAULT_PASSPHRASE) as vault:
            try:
                twin.publish(
                    vault,
                    role,
                    owner,
                    counts,
                    blocked,
                    outcome_ids=[saved],
                    confirm=with_cost_memory["preview_id"],
                    **policy,
                )
            except ValueError as exc:
                _require(
                    "recall" in str(exc) and not blocked.exists(), "Wrong withdrawal behavior."
                )
            else:
                raise ValueError("A withdrawn outcome led to another request.")
            fresh = twin.preview(vault, role, owner.public_key, ids, **policy)
            _require(fresh["status"] == "stale_count", "Old counts were treated as current.")

    return owner, role, need, no_cost_memory["max_unit_minor"], check_withdrawal


def _second_order(root, group, hub, incumbent, competitor, participants, now):
    seller = replace(group, buyers=())
    needs = [row[2] for row in participants]
    request = market.request(group, hub, needs, now=now)
    # The first supplier replenishes 72 units. The second has cheaper group handling.
    supply = market.Supply.from_dict(_json(root / "supplier" / "policy.json"))
    first_quote = ledger.quote(
        seller,
        incumbent,
        request,
        replace(supply, stock=supply.stock + 72),
        root / "supplier" / "stock.db",
        now=now,
    )
    prior_price = first_quote["payload"]["unit_minor"]
    _require(
        prior_price == 26 and all(row[3] >= prior_price for row in participants),
        "The initial offer should fit all price limits without outcome replay.",
    )
    try:
        market.propose(group, hub, needs, request, [first_quote], now=now)
    except ValueError as exc:
        _require("price cap" in str(exc), "Wrong reason for rejecting a repeat price.")
    else:
        raise ValueError("A repeat offer would have lost money for one household.")
    policy = replace(supply, pickup_floor=replace(supply.pickup_floor, handling_minor=30))
    path = root / "second-supplier.db"
    quote = ledger.quote(seller, competitor, request, policy, path, now=now)
    proposals = market.propose(group, hub, needs, request, [first_quote, quote], now=now)
    approvals = []
    for (owner, role, need, _, _), proposal in zip(participants, proposals, strict=True):
        terms = market.review(role, need, proposal)
        _require(
            terms["supplier"] == competitor.public_key and terms["unit_minor"] == 25,
            "The new supplier or price differs from the reviewed offer.",
        )
        approvals.append(
            market.approve(role, owner, need, proposal, confirm=terms["proposal_id"], now=now)
        )
    reservation = market.finalize(group, hub, needs, proposals, approvals, now=now)
    receipt = ledger.reserve(
        seller, competitor, request, quote, reservation, policy, path, now=now
    )
    gains = []
    for (owner, role, need, _, _), proposal, approval, trip in zip(
        participants, proposals, approvals, _TRIPS, strict=True
    ):
        result = dict(
            phase="reserved",
            proposal=proposal,
            approval=approval,
            reservation=reservation,
            receipt=receipt,
        )
        update = hub.sign(
            "update",
            role.round_id,
            {"delivery": message_id(need), "result": result},
            owner.public_key,
        )
        checked = buyer.inspect_update(role, need, update)
        _require(checked["receipt_id"] == message_id(receipt), "Receipt mismatch.")
        gains.append(checked["terms"]["savings_minor"] - trip)
    booked = ledger.verify_receipt(group, reservation, receipt)
    margin = booked["quantity"] * (booked["unit_minor"] - policy.unit_cost_minor)
    return (
        gains,
        margin - policy.pickup_floor.handling_minor - policy.pickup_floor.outside_surplus_minor,
    )


def verify(root):
    initial = first.verify(root)
    folders = [root / f"buyer-{i}" for i in range(1, 4)]
    with_first = market.Round.from_dict(_json(folders[0] / "buyer-alternative.json"))
    from aitwin.vault import Vault

    with Vault.open(folders[0] / "inventory.vault", first._VAULT_PASSPHRASE) as vault:
        day = datetime.fromisoformat(vault.records()[-1]["occurred_at"]).date()
    reports = [
        _report(directory, day, units, trip)
        for directory, units, trip in zip(folders, first._UNITS, _TRIPS, strict=True)
    ]
    measured = [row[2] for row in reports]
    _require(measured == [-18, 24, 60], "The comparison ignored actual pickup costs.")
    later = day + timedelta(days=6)
    now = int(_at(later, 9).timestamp())
    hub = Identity.load(root / "coordinator" / "identity.key")
    incumbent = Identity.load(root / "supplier" / "identity.key")
    competitor = Identity.generate()
    group = replace(
        with_first,
        round_id=_LATER,
        expires_at=now + 900,
        pickup=market.Pickup(with_first.pickup.site, now + 1800, now + 3600, 1),
        suppliers=(incumbent.public_key, competitor.public_key),
        buyers=tuple(Identity.load(path / "identity.key").public_key for path in folders),
    )
    participants = [
        _forecast(path, group, ids, saved, units, later, now)
        for path, (ids, saved, _), units in zip(folders, reports, first._UNITS, strict=True)
    ]
    caps = [row[2]["payload"]["max_unit_minor"] for row in participants]
    _require(caps == [25, 27, 27], "Unexpected learned price limits.")
    gains, supplier = _second_order(root, group, hub, incumbent, competitor, participants, now)
    _require(
        gains == [6, 42, 90] and supplier == 12, "The second offer failed the modeled comparison."
    )
    for row in participants:
        row[4]()
    return {
        "synthetic": True,
        "protocol": "pickup-followup-v1",
        "currency": "GBP",
        "first_estimated_household_gain_minor": initial["household_net_benefit_minor"],
        "first_reported_expenses_minor": list(_TRIPS),
        "first_reported_household_gain_minor": measured,
        "days_to_next_request": 6,
        "next_units": [row[2]["payload"]["quantity"] for row in participants],
        "caps_without_cost_history_minor": [row[3] for row in participants],
        "caps_with_selected_outcomes_minor": caps,
        "repeat_26p_quote_accepted": False,
        "second_reserved_unit_minor": 25,
        "second_modeled_household_gain_minor": gains,
        "second_modeled_supplier_gain_minor": supplier,
        "withdrawals_checked": len(participants),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare with the published fixture")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-followup-") as directory:
        report = verify(Path(directory))
    if args.check:
        expected = _json(Path(__file__).resolve().parents[1] / "research" / "followup.json")
        _require(report == expected, "The follow-up changed from the recorded fixture.")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
