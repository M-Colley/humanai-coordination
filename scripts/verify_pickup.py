"""Rehearse two signed pickup offers with private Twin stock forecasts."""

import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import time

from verify_agent_exchange import _ITEM, _json, _new_role, _require, _write
from verify_live import _HOST, _LIVE, _buyer, _check_forecast, _invoke, _plan, _route, _running

from humanai_coordination import twin
from humanai_coordination.buyer import inspect_update
from humanai_coordination.market import Round, _agreement
from humanai_coordination.messages import Identity, decode_message, message_id

_UNITS = (24, 18, 30)
_VAULT_PASSPHRASE = "synthetic pickup rehearsal vault"
_SHARED_COST = 30
_STOCK = 100
_DIRECT_UNIT = 29
_COST = 19
_HANDLING = 110
_OUTSIDE_SURPLUS = 390
_BASE = "synthetic-separate-pickup"
_OPTION = "synthetic-shared-pickup"


def _inventory(directory, units, day):
    from aitwin.capture import observation
    from aitwin.vault import Vault

    rate = units // 6
    path = directory / "inventory.vault"
    with Vault.create(path, _VAULT_PASSPHRASE) as vault:
        ids = []
        for count in range(3, -1, -1):
            date = day - timedelta(days=3 * count)
            on_hand = rate * (3 + 3 * count)
            ids.append(
                vault.add(
                    observation(
                        f"On hand {on_hand} restocked 0",
                        tags=["stock-count", _ITEM["sku"]],
                        uses=["recall"],
                        occurred_at=f"{date.isoformat()}T00:00:00+00:00",
                    )
                )
            )
    _require(b"On hand " not in path.read_bytes(), "Readable stock notes reached the vault file.")
    return ids


def _sign(directory, units, started_at, ids, *, alternative=False):
    from aitwin.vault import Vault

    name = "buyer-alternative.json" if alternative else "round.json"
    output = "alternative-need.json" if alternative else "need.json"
    round_ = Round.from_dict(_json(directory / name))
    owner = Identity.load(directory / "identity.key")
    # A pooled expense is allocated when the quote arrives. It is separate
    # from any personal travel expense in the inventory forecast.
    extra_cost = _SHARED_COST if alternative and round_.pool is None else 0
    policy = {
        "target_days": 9,
        "pack_size": 6,
        "reference_unit_minor": _DIRECT_UNIT,
        "max_unit_minor": 28,
        "extra_pickup_minor": extra_cost,
        # Both synthetic decisions use the inventory snapshot clock, even across midnight.
        "now": started_at,
    }
    path = directory / "inventory.vault"
    before = path.read_bytes()
    with Vault.open(path, _VAULT_PASSPHRASE) as vault:
        review = twin.preview(vault, round_, owner.public_key, ids, **policy)
        _check_forecast(review, units)
        _require(
            review.get("pool") == round_.to_dict().get("pool"),
            "The household forecast changed the shared expense policy.",
        )
        twin.publish(
            vault, round_, owner, ids, directory / output, confirm=review["preview_id"], **policy
        )
    _require(
        path.read_bytes() == before, "Approving a pickup changed the selected Twin inventory."
    )
    need = decode_message((directory / output).read_bytes())
    protected_units = units - round_.pool.shortfall_units if round_.pool else units
    expected_cap = min(28, (_DIRECT_UNIT * protected_units - extra_cost - 1) // protected_units)
    _require(
        need["round_id"] == round_.round_id
        and need["sender"] == owner.public_key
        and need["payload"]
        == {
            "quantity": units,
            "reference_unit_minor": 29,
            "max_unit_minor": expected_cap,
            "agreement": _agreement(round_),
        },
        "The signed pickup need differs from its private review or reveals extra data.",
    )
    return need


def _setup(root, *, pool=None, unanimous=False):
    coordinator = root / "coordinator"
    supplier = root / "supplier"
    buyers = [root / f"buyer-{number}" for number in range(1, 4)]
    coordinator_key, supplier_key = _new_role(coordinator), _new_role(supplier)
    owners = [_new_role(directory) for directory in buyers]
    now = int(time())
    pickup = {"site": "community-centre", "starts_at": now + 720, "ends_at": now + 3600}
    original = {
        **_ITEM,
        "round_id": _BASE,
        "expires_at": now + 300,
        "coordinator": coordinator_key,
        "suppliers": [supplier_key],
        "pickup": {**pickup, "handoffs": 3},
    }
    if unanimous:
        original["approval_keys"] = sorted(owners)
    alternative = {
        "round_id": _OPTION,
        "expires_at": now + 600,
        "pickup": {**pickup, "handoffs": 1, "previous_round_id": _BASE},
    }
    for directory, buyer_keys in ((coordinator, owners), (supplier, [])):
        _write(directory / "round.json", {**original, "buyers": buyer_keys})
        option = (
            dict(alternative, pool=pool) if directory == coordinator and pool else alternative
        )
        _write(directory / "option.json", option)
        _invoke(directory, _LIVE, "cert", "tls", "--host", _HOST)
    copyfile(supplier / "tls" / "public.pem", coordinator / "supplier.pem")
    _write(
        supplier / "policy.json",
        {
            **_ITEM,
            "stock": _STOCK,
            "unit_cost_minor": _COST,
            "minimum_margin_minor": 4,
            "tiers": [
                {"minimum_quantity": 12, "unit_minor": 29},
                {"minimum_quantity": 60, "unit_minor": 25},
            ],
            "pickup_floor": {
                "outside_surplus_minor": _OUTSIDE_SURPLUS,
                "handling_minor": _HANDLING,
                "minimum_gain_minor": 1,
            },
        },
    )
    day = datetime.fromtimestamp(now, UTC).date()
    inventories, original_needs = [], []
    for directory, owner, units in zip(buyers, owners, _UNITS, strict=True):
        _write(directory / "round.json", {**original, "buyers": [owner]})
        copyfile(coordinator / "tls" / "public.pem", directory / "coordinator.pem")
        ids = _inventory(directory, units, day)
        inventories.append(ids)
        original_needs.append(_sign(directory, units, now, ids))
    return coordinator, supplier, supplier_key, buyers, now, inventories, original_needs


def _alternative_buyer(directory, action, *arguments, error=None):
    result = _invoke(
        directory,
        _LIVE,
        action,
        "--round",
        "buyer-alternative.json",
        "--need",
        "alternative-need.json",
        "--route",
        "coordinator.json",
        "--key",
        "identity.key",
        *arguments,
        error=error,
    )
    return None if result is None else json.loads(result)


def _original_round(buyers, supplier):
    for directory in buyers[:2]:
        joined = _buyer(directory, "coordinator.json", "join")
        _require(
            joined["phase"] == "collecting",
            "The original round advanced before the whole cohort joined.",
        )
    _buyer(
        buyers[0],
        "coordinator.json",
        "status",
        "--save-alternative",
        "unavailable.json",
        error="No alternative is available",
    )
    _require(not (buyers[0] / "unavailable.json").exists(), "An early alternative was saved.")
    outcome = _buyer(buyers[2], "coordinator.json", "join")
    _require(outcome["phase"] == "no_deal", "The initial three-handoff price was not declined.")
    report = _plan(supplier)
    _require(
        report["closed_unbooked_units"] == 72
        and report["demand"]["open_unbooked_units"] == 0
        and report["inventory"]["booked_units"] == 0
        and not report.get("pickup_windows"),
        "The declined pickup left open demand or a booking.",
    )
    for directory in buyers:
        status = _buyer(
            directory,
            "coordinator.json",
            "status",
            "--save-alternative",
            "buyer-alternative.json",
            "--proof",
            "original-proof.json",
        )
        original = Round.from_dict(_json(directory / "round.json"))
        adopted = Round.from_dict(_json(directory / "buyer-alternative.json"))
        need = decode_message((directory / "need.json").read_bytes())
        verified = inspect_update(original, need, _json(directory / "original-proof.json"))
        _require(
            verified == status
            and status["phase"] == "no_deal"
            and adopted.to_dict() == verified["alternative"]
            and adopted.buyers == original.buyers
            and adopted.suppliers == original.suppliers
            and adopted.round_id == _OPTION
            and adopted.pickup.previous_round_id == original.round_id
            and adopted.pickup.handoffs == 1,
            "The saved alternative differs from the buyer's verified option.",
        )


def _shared_round(buyers, supplier, supplier_key, needs):
    for directory in buyers:
        _alternative_buyer(directory, "join")
    offers, benefits = [], []
    for directory, units in zip(buyers, _UNITS, strict=True):
        status = _alternative_buyer(directory, "status")
        terms = status.get("terms", {})
        _require(
            status["phase"] == "review"
            and not status["approved"]
            and terms["supplier"] == supplier_key
            and terms["quantity"] == units
            and terms["unit_minor"] == 26
            and terms["total_minor"] == units * 26
            and terms["savings_minor"] == units * 3
            and terms["pickup"] == _json(directory / "buyer-alternative.json")["pickup"],
            "A household lacked the exact pickup offer and price for review.",
        )
        offers.append(terms["proposal_id"])
        benefits.append(terms["savings_minor"] - _SHARED_COST)
    report = _plan(supplier)
    windows = report.get("pickup_windows", [])
    _require(
        report["inventory"]["booked_units"] == 0
        and report["demand"]["open_unbooked_units"] == 72
        and len(windows) == 1
        and windows[0]["open_units"] == 72
        and windows[0]["open_handoffs"] == 1
        and windows[0]["booked_handoffs"] == 0,
        "The supplier must await all approvals before booking.",
    )
    _alternative_buyer(
        buyers[0],
        "approve",
        "--confirm",
        "0" * 64,
        error="Approve the exact reviewed proposal",
    )
    for index, (directory, proposal) in enumerate(zip(buyers, offers, strict=True)):
        status = _alternative_buyer(directory, "approve", "--confirm", proposal)
        expected = "review" if index < len(buyers) - 1 else "reserved"
        _require(
            status["approved"] and status["phase"] == expected,
            "Pickup approval changed the wrong state.",
        )
        if expected == "review":
            _require(
                _plan(supplier)["inventory"]["booked_units"] == 0,
                "Partial approval booked stock.",
            )
    receipt_ids = set()
    for directory, need in zip(buyers, needs, strict=True):
        status = _alternative_buyer(directory, "status", "--proof", "reserved-proof.json")
        round_ = Round.from_dict(_json(directory / "buyer-alternative.json"))
        verified = inspect_update(round_, need, _json(directory / "reserved-proof.json"))
        _require(
            status == verified
            and status["phase"] == "reserved"
            and status["group_quantity"] == 72,
            "A household could not verify its signed pickup receipt.",
        )
        receipt_ids.add(verified["receipt_id"])
        _require(
            _alternative_buyer(directory, "join") == status,
            "Retry changed a verified pickup receipt.",
        )
    _require(len(receipt_ids) == 1, "The households received different pickup receipts.")
    return benefits


def _supplier_result(supplier, buyers):
    report = _plan(supplier)
    windows = report.get("pickup_windows", [])
    _require(
        report["closed_unbooked_units"] == 72
        and report["demand"]["open_unbooked_units"] == 0
        and report["inventory"]["booked_units"] == 72
        and report["inventory"]["available_units"] == 28
        and len(windows) == 1
        and windows[0]["booked_units"] == 72
        and windows[0]["booked_handoffs"] == 1
        and windows[0]["open_units"] == windows[0]["open_handoffs"] == 0,
        "The planner disagrees with the closed original and exact new booking.",
    )
    with closing(sqlite3.connect(supplier / "stock.db")) as db:
        rows = db.execute("SELECT round_id, quantity FROM reservations").fetchall()
        _require(
            rows == [(_OPTION, 72)], "Supplier ledger did not keep exactly one pickup booking."
        )
    forbidden = (
        b"On hand ",
        b"stock-count",
        b'"extra_pickup_minor"',
        b'"max_unit_minor"',
        *(_json(directory / "round.json")["buyers"][0].encode() for directory in buyers),
        *((directory / "identity.key").read_bytes() for directory in buyers),
    )
    files = (path.read_bytes() for path in supplier.rglob("*") if path.is_file())
    _require(
        not any(secret in contents for contents in files for secret in forbidden),
        "The supplier received private household material.",
    )
    booking = report["bookings"][0]
    _require(
        booking["pickup"]["handoffs"] == 1 and booking["estimated_handling_minor"] == _HANDLING,
        "Supplier costs disagree with the signed number of booked handoffs.",
    )
    return booking["estimated_surplus_after_handling_minor"] - _OUTSIDE_SURPLUS, windows[0]


def verify(root):
    coordinator, supplier, supplier_key, buyers, started_at, inventories, original_needs = _setup(
        root
    )
    with _running(
        supplier,
        "supplier",
        "host",
        "--supply",
        "policy.json",
        "--ledger",
        "stock.db",
        "--alternative",
        "option.json",
    ) as port:
        _write(coordinator / "suppliers.json", {supplier_key: _route(port, "supplier.pem")})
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
            for directory in buyers:
                _write(directory / "coordinator.json", _route(port, "coordinator.pem"))
            _original_round(buyers, supplier)
            needs = [
                _sign(directory, units, started_at, ids, alternative=True)
                for directory, units, ids in zip(buyers, _UNITS, inventories, strict=True)
            ]
            _require(
                all(
                    message_id(old) != message_id(new)
                    for old, new in zip(original_needs, needs, strict=True)
                ),
                "The household reused a signed need from the original pickup.",
            )
            benefits = _shared_round(buyers, supplier, supplier_key, needs)
        supplier_benefit, window = _supplier_result(supplier, buyers)
    _require(
        benefits == [42, 24, 60] and supplier_benefit == 4,
        "The measured pickup gains differ from the fixture.",
    )
    return {
        "protocol": "live-pickup-coordination-v1",
        "synthetic": True,
        "inventory_source": "encrypted_twin_vault",
        "currency": "GBP",
        "original_outcome": "no_deal",
        "original_handoffs": 3,
        "original_closed_units": 72,
        "shared_outcome": "reserved",
        "shared_handoffs": 1,
        "booked_handoffs": window["booked_handoffs"],
        "open_handoffs": window["open_handoffs"],
        "reserved_units": 72,
        "all_in_unit_minor": 26,
        "household_net_benefit_minor": benefits,
        "total_household_net_benefit_minor": sum(benefits),
        "supplier_net_benefit_minor": supplier_benefit,
        "verified_receipts": 1,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="run the pickup rehearsal checks")
    parser.parse_args(argv)
    try:
        with TemporaryDirectory(prefix="humanai-live-pickup-") as directory:
            report = verify(Path(directory))
    except (ImportError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"Live pickup rehearsal failed. {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
