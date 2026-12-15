"""Connect three local encrypted Twins to an Oscar store over the live agent protocol."""

import argparse
import asyncio
import json
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import check_pickup_distribution as distribution
import oscar_lab
import verify_pickup as practice
from verify_agent_exchange import _json, _require, _write
from verify_live import _buyer, _route, _running

from humanai_coordination import buyer, count_mask, market, outcomes
from humanai_coordination.agents import Coordinator
from humanai_coordination.alternatives import revised
from humanai_coordination.messages import Identity, decode_message, message_id
from humanai_coordination.transport import listen

_SHOP = (str(Path(oscar_lab.__file__).resolve()), "shop", "--database", "store.db")
_POOL = {"expense_minor": 90, "shortfall_units": 6}


def _plan(folder, pk):
    output = subprocess.run(
        [
            sys.executable,
            *_SHOP,
            "plan",
            "--round",
            "round.json",
            "--key",
            "identity.key",
            "--stockrecord",
            str(pk),
            "--supply",
            "policy.json",
        ],
        capture_output=True,
        text=True,
        cwd=folder,
        timeout=50,
    )
    _require(output.returncode == 0, output.stderr[-1000:])
    return json.loads(output.stdout)


def _exchange(buyers, seller, key, pk, started_at, inventories, pool):
    for folder in buyers:
        _buyer(folder, "coordinator.json", "join")
    for folder in buyers:
        old = _buyer(
            folder, "coordinator.json", "status", "--save-alternative", "buyer-alternative.json"
        )
        _require(old["phase"] == "no_deal", "Separate handoffs should cost too much.")
    needs = []
    for folder, units, ids in zip(buyers, practice._UNITS, inventories, strict=True):
        _require(
            _json(folder / "buyer-alternative.json").get("pool") == pool,
            "A revised household round changed the agreed expense policy.",
        )
        needs.append(practice._sign(folder, units, started_at, ids, alternative=True))
        practice._alternative_buyer(folder, "join")
    plan = _plan(seller, pk)
    _require(
        plan["group_units"] == dict(open=72, held=0, collected=0, released=0)
        and plan["allocated"] == 10
        and plan["available_for_groups"] == 90,
        "Unapproved interest changed real shop stock.",
    )
    reviewed = []
    for index, folder in enumerate(buyers):
        status = practice._alternative_buyer(folder, "status")
        terms = status["terms"]
        _require(
            terms["supplier"] == key
            and terms["unit_minor"] == 27
            and terms["quantity"] == practice._UNITS[index],
            "Unexpected offer.",
        )
        if pool:
            charge = terms["pool"]
            _require(
                charge["expense_minor"] == pool["expense_minor"]
                and charge["shortfall_units"] == pool["shortfall_units"]
                and charge["minimum_units"] == terms["quantity"] - pool["shortfall_units"]
                and charge["minimum_saving_minor"] >= 1,
                "An offer failed the household's shared cost review.",
            )
        reviewed.append(terms)
        practice._alternative_buyer(folder, "approve", "--confirm", terms["proposal_id"])
        expected = 82 if index == len(buyers) - 1 else 10
        _require(
            oscar_lab.stock_report()["num_allocated"] == expected, "Allocation timing error."
        )
    held = _plan(seller, pk)
    _require(
        held["group_units"] == dict(open=0, held=72, collected=0, released=0)
        and held["available_for_groups"] == 18,
        "The signed stock hold is missing.",
    )
    booked = next(row for row in held["pickups"] if row["status"] == "held")
    for folder, need, terms in zip(buyers, needs, reviewed, strict=True):
        status = practice._alternative_buyer(folder, "status", "--proof", "proof.json")
        role = market.Round.from_dict(_json(folder / "buyer-alternative.json"))
        proof = _json(folder / "proof.json")
        checked = buyer.inspect_update(role, need, proof)
        if role.approval_keys:
            reservation = proof["payload"]["result"]["reservation"]
            certificate = reservation["payload"]["consent"]
            _require(
                checked["verified_approvals"] == len(buyers)
                and len(certificate["approvals"]) == len(buyers)
                and certificate["plan_id"] == terms["plan_id"] == reviewed[0]["plan_id"]
                and terms["pool"]["allocation_id"] == terms["plan_id"],
                "A household missed or approved a different group plan.",
            )
        _require(
            status == checked
            and checked["terms"] == terms
            and status["receipt_id"] == booked["receipt_id"],
            "Household and store receipts differ.",
        )
    practice._alternative_buyer(
        buyers[0], "status", "--save-handoff", "pending.json", error="not yet recorded a handoff"
    )
    _require(not (buyers[0] / "pending.json").exists(), "An unfinished pickup gained a handoff.")
    return booked["receipt_id"]


def _pickup_round(folder):
    return revised(
        market.Round.from_dict(_json(folder / "round.json")), _json(folder / "option.json")
    )


async def _relay(coordinator, seller, buyers, supplier, final):
    """Restart both services and collect the same signed count through three buyer agents."""
    group = _pickup_round(coordinator)
    hub = Identity.load(coordinator / "identity.key")
    async with listen(
        supplier.round, supplier.identity, (hub.public_key,), supplier.handle, seller / "tls"
    ) as shop:
        agent = Coordinator(
            group, hub, {supplier.identity.public_key: shop}, coordinator / "journal.db.pickup"
        )
        async with listen(
            group, hub, group.buyers, agent.handle, coordinator / "tls"
        ) as endpoint:
            for folder in buyers:
                role = market.Round.from_dict(_json(folder / "buyer-alternative.json"))
                owner = Identity.load(folder / "identity.key")
                need = decode_message((folder / "alternative-need.json").read_bytes())
                _, proof = await buyer.contact(role, owner, endpoint, need, "status")
                statement = await buyer.collection(role, owner, endpoint, need, proof)
                _require(statement == final, "A household received different supplier evidence.")
                _write(folder / "handoff.json", statement)
    return shop


def _check_accounts(buyers, observed, unit_price, handout):
    from aitwin.vault import Vault

    gains, notes, charges = [], [], []
    for folder, units, received in zip(buyers, practice._UNITS, handout, strict=True):
        role = market.Round.from_dict(_json(folder / "buyer-alternative.json"))
        need = decode_message((folder / "alternative-need.json").read_bytes())
        proof = _json(folder / "proof.json")
        charge = buyer.inspect_update(role, need, proof)["terms"].get("pool")
        stamp = observed.timestamp()
        fields = dict(
            received=received,
            paid_minor=unit_price * received,
            extra_minor=charge["share_minor"] if charge else practice._SHARED_COST,
            observed_at=observed.isoformat(),
            on_hand=units // 3 + received,
            handoff=decode_message((folder / "handoff.json").read_bytes()),
            now=stamp,
        )
        preview = outcomes.preview(role, need, proof, **fields)
        path = folder / "inventory.vault"
        with Vault.open(path, practice._VAULT_PASSPHRASE) as vault:
            note, inserted = outcomes.save(
                vault, role, need, proof, confirm=preview["preview_id"], **fields
            )
        with Vault.open(path, practice._VAULT_PASSPHRASE) as vault:
            result = outcomes.read(vault.get(note), now=stamp)
        if charge:
            charges.append(charge)
        gains.append(result["net_vs_reference_minor"])
        notes.append(note)
        _require(
            result == preview
            and result.get("pool") == charge
            and result["extra_minor"] == fields["extra_minor"]
            and result["quoted_unit_minor"] == unit_price
            and inserted
            and result["handoff"]["collected"] == sum(handout)
            and result["received"] == received,
            "The encrypted household account is inconsistent.",
        )
    return gains, notes, charges


def _pool_report(charges, handout, price, gains):
    """Independently enumerate all ways to distribute the signed group quantity."""
    shares = [charge["share_minor"] for charge in charges]
    _require(
        len({charge["allocation_id"] for charge in charges}) == 1
        and sum(shares) == _POOL["expense_minor"]
        and shares == [30, 18, 42],
        "The signed offers did not cover a single balanced expense split.",
    )
    deliveries = list(distribution.splits(sum(handout), practice._UNITS))
    scenarios = [distribution.gains(price, row, shares) for row in deliveries]
    minima = list(map(min, zip(*scenarios, strict=True)))
    equal = list(distribution.gains(price, handout, distribution.EQUAL))
    _require(
        len(deliveries) == 28
        and minima == [charge["minimum_saving_minor"] for charge in charges] == [6, 6, 6]
        and gains == list(distribution.gains(price, handout, shares))
        and min(equal) == -6
        and sum(gains) == sum(equal),
        "The approved split failed the independent distribution comparison.",
    )
    return {
        **_POOL,
        "shares_minor": shares,
        "minimum_units": [charge["minimum_units"] for charge in charges],
        "minimum_savings_minor": minima,
        "distributions_checked": len(deliveries),
        "equal_share_gains_minor": equal,
    }


async def _compare_accounts(coordinator, buyers, notes, closed_shop, handout):
    """Reopen the journal for each household action after the retailer has gone offline."""
    from aitwin.vault import Vault

    from humanai_coordination.count_client import check_group, verify_saved

    group = _pickup_round(coordinator)
    hub = Identity.load(coordinator / "identity.key")
    routes = {group.suppliers[0]: closed_shop}
    journal = coordinator / "journal.db.pickup"
    _, before = Coordinator(group, hub, routes, journal)._journal.load()
    wire = {"keys": {}, "submissions": {}}

    async def visit(folder, uid, received, action):
        agent = Coordinator(group, hub, routes, journal)
        owner = Identity.load(folder / "identity.key")
        session = folder / "count.session"
        approved = False

        def consent(prompt):
            nonlocal approved
            if action == "submit":
                _require(
                    str(received) in prompt.split(),
                    "The local count review differs from the note.",
                )
            approved = True
            return True

        async def receive(sender, packet):
            msg = market._shape(packet, "count_check")["count_check"]
            masked = msg["kind"] == "masked-count"
            extra = ("roster_id", "value") if masked else ()
            market._shape(
                msg["payload"], "need_id", "receipt_id", "handoff_id", "mask_key", *extra
            )
            _require(not masked or approved, "A count left the household before approval.")
            wire["submissions" if masked else "keys"][sender] = msg
            return await agent.handle(sender, packet)

        with Vault.open(folder / "inventory.vault", practice._VAULT_PASSPHRASE) as vault:
            async with listen(group, hub, group.buyers, receive, coordinator / "tls") as endpoint:
                summary, reply = await check_group(
                    vault,
                    uid,
                    owner,
                    endpoint,
                    session,
                    action=action,
                    confirm=consent,
                )
            if action == "status":
                _require(
                    verify_saved(vault, uid, owner, session, reply) == summary,
                    "The owner could not verify the saved reply offline.",
                )
                private = decode_message(session.read_bytes())["payload"]
                packets = json.dumps(wire)
                masked = count_mask.masked(
                    bytes.fromhex(private["secret"]),
                    summary["handoff_id"],
                    reply["payload"]["result"]["keys"],
                    received,
                )
                _require(
                    wire["submissions"][owner.public_key]["payload"]["value"] == masked
                    and all(
                        value not in packets
                        for value in (uid, private["review"], private["secret"])
                    ),
                    "A submission differs from its local mask or reveals private note data.",
                )
        return summary

    verified = 0
    for action in ("enroll", "submit", "status"):
        for folder, uid, received in zip(buyers, notes, handout, strict=True):
            summary = await visit(folder, uid, received, action)
            if action == "status":
                _require(
                    summary["status"] == "matched" and summary["members"] == len(buyers),
                    "A household could not confirm the signed group total.",
                )
                verified += 1
    _, after = Coordinator(group, hub, routes, journal)._journal.load()
    _require(
        after.pop("count_check") == wire
        and after == before
        and all(set(entries) == set(group.buyers) for entries in wire.values()),
        "Expected only enrollment keys and masked submissions in the reopened journal.",
    )
    return dict(
        members=len(buyers), status="matched", verified_households=verified, shop_online=False
    )


def _finish(folder, pk, receipt_id, now, collected):
    """Exercise staff confirmation at the simulated pickup time."""
    from django.core.management import execute_from_command_line

    output = folder / "final.json"
    args = [
        "manage.py",
        "humanai_shop",
        "finish",
        "--round",
        str(folder / "round.json"),
        "--alternative",
        str(folder / "option.json"),
        "--key",
        str(folder / "identity.key"),
        "--supply",
        str(folder / "policy.json"),
        "--stockrecord",
        str(pk),
        "--confirm",
        receipt_id,
        "--collected",
        str(collected),
        "--output",
        str(output),
    ]
    summary = StringIO()
    with patch("humanai_coordination.handoff.time", return_value=now), redirect_stdout(summary):
        execute_from_command_line(args)
    signed = decode_message(output.read_bytes())
    _require(json.loads(summary.getvalue()) == signed["payload"], "Shop and staff counts differ.")
    return signed


def verify(root, *, pool=False, unanimous=False):
    pool = pool or unanimous
    # Assign the six missed units to the smallest household in the shared cost case.
    handout = (24, 12, 30) if pool else (24, 18, 24)
    expense = _POOL if pool else None
    coordinator, seller, key, buyers, started_at, inventories, _ = practice._setup(
        root, pool=expense, unanimous=unanimous
    )
    _require("pool" not in _json(seller / "option.json"), "The store received the cost policy.")
    policy = _json(seller / "policy.json")
    baseline = market.Supply.from_dict(policy)
    policy["pickup_floor"]["shortfall_units"] = 6
    (seller / "policy.json").write_text(json.dumps(policy), encoding="utf8")
    pk = oscar_lab.create(seller / "store.db")

    from oscar.core.loading import get_model

    from humanai_coordination.oscar_store.supplier import OscarSupplier

    # Represent an unrelated ordinary customer allocation on exactly this SKU.
    stock = get_model("partner", "StockRecord").objects.get(pk=pk)
    stock.allocate(10)
    with _running(
        seller,
        "serve",
        "oscar",
        "--stockrecord",
        str(pk),
        "--supply",
        "policy.json",
        "--alternative",
        "option.json",
        program=_SHOP,
    ) as port:
        _write(coordinator / "suppliers.json", {key: _route(port, "supplier.pem")})
        with _running(
            coordinator,
            "coordinator",
            "host",
            "--routes",
            "suppliers.json",
            "--journal",
            "journal.db",
            "--alternative",
            "option.json",
        ) as port:
            for folder in buyers:
                _write(folder / "coordinator.json", _route(port, "coordinator.pem"))
            receipt_id = _exchange(buyers, seller, key, pk, started_at, inventories, expense)

    # After the services stop, reopen the shop's booking with the supplier's key.
    role = _pickup_round(seller)
    supplier = OscarSupplier(
        role,
        Identity.load(seller / "identity.key"),
        market.Supply.from_dict(_json(seller / "policy.json")),
        pk,
    )
    now = role.pickup.starts_at + 1
    final = _finish(seller, pk, receipt_id, now, sum(handout))
    retry = supplier.finish(confirm=receipt_id, collected=sum(handout), now=now + 1)
    _require(message_id(final) == message_id(retry), "Pickup retry changed the evidence.")
    report = supplier.report(now=now + 1)
    _require(
        report["group_units"] == dict(open=0, held=0, collected=66, released=6),
        "Incorrect final group totals.",
    )
    shop = oscar_lab.stock_report()
    _require(
        shop["num_in_stock"] == 34
        and shop["num_allocated"] == 10
        and shop["net_stock_level"] == 24,
        "The shop failed to preserve the other customer's allocation.",
    )
    day = datetime.fromtimestamp(started_at, UTC).date()
    observed = datetime.combine(
        day + timedelta(days=1), datetime.min.time(), tzinfo=UTC
    ) + timedelta(hours=12)
    # Advance only the handoff timestamp check to the simulated pickup time.
    with patch("humanai_coordination.handoff.time", return_value=now + 2):
        closed_shop = asyncio.run(_relay(coordinator, seller, buyers, supplier, final))
    booking = next(row for row in report["pickups"] if row.get("receipt_id") == receipt_id)
    price = booking["unit_minor"]
    collected = report["group_units"]["collected"]
    reference_price = baseline.price(role, booking["quantity"])
    household_gains, notes, charges = _check_accounts(buyers, observed, price, handout)
    with (
        patch("humanai_coordination.handoff.time", return_value=observed.timestamp()),
        patch("humanai_coordination.outcomes.time", return_value=observed.timestamp()),
    ):
        comparison = asyncio.run(
            _compare_accounts(coordinator, buyers, notes, closed_shop, handout)
        )

    def seller_gain(unit):
        floor = baseline.pickup_floor
        return (
            collected * (unit - baseline.unit_cost_minor)
            - role.pickup.handoffs * floor.handling_minor
            - floor.outside_surplus_minor
        )

    _require(
        seller_gain(reference_price) < 0 < seller_gain(price) and min(household_gains) > 0,
        "Unexpected gains at the same partial pickup.",
    )
    public = (seller / "store.db").read_bytes()
    for folder in buyers:
        present = Identity.load(folder / "identity.key").public_key.encode() in public
        _require(
            present == unanimous, "The stored verification keys differ from the consent mode."
        )
    if unanimous:
        _require(
            all(
                field not in public
                for field in (
                    b'"opening"',
                    b'"commitments"',
                    b'"max_unit_minor"',
                    b'"reference_unit_minor"',
                    b'"stock-count"',
                    b'"minimum_gain_minor"',
                )
            ),
            "A private commitment opening or buyer term reached the store database.",
        )
    if pool:
        _require(len(charges) == len(buyers), "A signed expense share is missing.")
        _require(
            all(
                field not in public
                for field in (
                    b'"pool"',
                    b'"expense_minor"',
                    b'"share_minor"',
                    *((charges[0]["allocation_id"].encode(),) if not unanimous else ()),
                )
            ),
            "The store retained household expense data.",
        )
    return {
        "synthetic": True,
        "protocol": "oscar-consent-v1"
        if unanimous
        else ("oscar-pool-v1" if pool else "oscar-pickup-v1"),
        **(
            {
                "approvals_verified_per_household": len(buyers),
                "store_retained_pinned_keys": True,
                "same_plan_verified": True,
            }
            if unanimous
            else {}
        ),
        "backend": "django-oscar",
        "currency": role.currency,
        "planned_shortfall": supplier.supply.pickup_floor.shortfall_units,
        "unit_price_minor": price,
        "seller_gain_minor": seller_gain(price),
        "household_gains_minor": household_gains,
        "counterfactual_without_shortfall": {
            "unit_price_minor": reference_price,
            "seller_gain_at_same_collection_minor": seller_gain(reference_price),
        },
        "initial_stock": 100,
        "ordinary_allocation": 10,
        "group_request": 72,
        "held_after_approval": 72,
        "net_stock_during_hold": 18,
        "collected": report["group_units"]["collected"],
        "released": report["group_units"]["released"],
        "on_hand_after": shop["num_in_stock"],
        "ordinary_allocation_after": shop["num_allocated"],
        "net_stock_after": shop["net_stock_level"],
        "owner_reported_units": list(handout),
        **({"pool": _pool_report(charges, handout, price, household_gains)} if pool else {}),
        "verified_owner_vaults": len(buyers),
        "signed_handoffs_retrieved": len(buyers),
        "count_check": comparison,
        "same_handoff_on_retry": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--pool",
        action="store_true",
        help="share a fixed pickup expense under a six-unit shortfall",
    )
    parser.add_argument(
        "--unanimous",
        action="store_true",
        help="verify every household approval for a shared expense",
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-store-") as directory:
        try:
            result = verify(Path(directory), pool=args.pool, unanimous=args.unanimous)
        finally:
            from django.db import connections

            connections.close_all()
    if args.check:
        filename = (
            "oscar-consent.json"
            if args.unanimous
            else ("oscar-pool.json" if args.pool else "oscar.json")
        )
        path = Path(__file__).resolve().parents[1] / "research" / filename
        _require(result == _json(path), "Oscar pickup results changed.")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
