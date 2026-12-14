"""Rehearse private forecasts and authenticated live agents in separate processes."""

import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time

from verify_agent_exchange import (
    _BUYER_TERMS,
    _ITEM,
    _SUPPLIER_POLICIES,
    _json,
    _new_role,
    _require,
    _write,
)

from humanai_coordination.buyer import inspect_update
from humanai_coordination.market import Round
from humanai_coordination.messages import Identity, decode_message

_HOST = "127.0.0.1"
_LIVE = "humanai_coordination.live"
_HOUSEHOLD = "humanai_coordination.household"
_ROLE = ("--round", "round.json", "--key", "identity.key")


def _invoke(directory, module, command, *arguments, error=None):
    result = subprocess.run(
        [sys.executable, "-m", module, command, *map(str, arguments)],
        cwd=directory,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=35,
        check=False,
    )
    if error is None:
        _require(result.returncode == 0, f"{command} failed. {result.stderr.strip()}")
        return result.stdout
    _require(
        result.returncode == 1 and error in result.stderr and not result.stdout,
        f"{command} did not reject the invalid operation.",
    )
    return None


def _server_port(directory, command, process, output, errors):
    deadline = monotonic() + 20
    while monotonic() < deadline and process.poll() is None:
        with output.open("rb") as stream:
            line = stream.readline(1024)
        if line.endswith(b"\n"):
            port = json.loads(line)["port"]
            _require(
                type(port) is int and 0 < port <= 65535,
                f"{command} did not publish a real local port.",
            )
            return port
        sleep(0.02)
    raise ValueError(
        f"The {directory.name} {command} did not start. "
        f"{errors.read_text(encoding='utf-8', errors='replace')[-1500:]}"
    )


@contextmanager
def _running(directory, command, log, *arguments, program=("-m", _LIVE)):
    output, errors = (directory / f"{log}.{suffix}" for suffix in ("stdout", "stderr"))
    with output.open("xb") as out, errors.open("xb") as err:
        process = subprocess.Popen(
            [
                sys.executable,
                *program,
                command,
                *_ROLE,
                "--tls",
                "tls",
                *arguments,
                "--port",
                "0",
            ],
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
        )
    try:
        yield _server_port(directory, command, process, output, errors)
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def _route(port, certificate):
    return {"host": _HOST, "port": port, "certificate": certificate}


def _buyer(directory, route, action, *arguments, error=None):
    result = _invoke(
        directory,
        _LIVE,
        action,
        *_ROLE,
        "--need",
        "need.json",
        "--route",
        route,
        *arguments,
        error=error,
    )
    return None if result is None else json.loads(result)


def _plan(directory):
    return json.loads(
        _invoke(
            directory, _LIVE, "plan", *_ROLE, "--supply", "policy.json", "--ledger", "stock.db"
        )
    )


def _check_forecast(review, units):
    _require(
        review["status"] == "ready"
        and review["quantity"] == units
        and review["quantity_range"] == [units, units],
        "The private inventory did not forecast its expected unit need.",
    )


def _file_forecast(directory, rows, units, policy):
    _write(directory / "inventory.json", {"sku": _ITEM["sku"], "counts": rows})
    options = (
        "--round",
        "round.json",
        "--inventory",
        "inventory.json",
        *(
            item
            for name, value in policy.items()
            for item in (f"--{name.replace('_', '-')}", value)
        ),
    )
    review = json.loads(_invoke(directory, _HOUSEHOLD, "preview", *options))
    _check_forecast(review, units)
    _invoke(
        directory,
        _HOUSEHOLD,
        "approve",
        *options,
        "--confirm",
        review["preview_id"],
        "--key",
        "identity.key",
        "--output",
        "need.json",
    )


def _twin_forecast(directory, rows, units, policy):
    from aitwin.capture import observation
    from aitwin.vault import Vault

    from humanai_coordination import twin

    round_ = Round.from_dict(_json(directory / "round.json"))
    owner = Identity.load(directory / "identity.key")
    vault_path = directory / "inventory.vault"
    need_path = directory / "need.json"
    descriptions = [f"On hand {row['on_hand']} restocked {row['restocked']}" for row in rows]
    with Vault.create(vault_path, "synthetic live rehearsal vault") as vault:
        ids = [
            vault.add(
                observation(
                    description,
                    tags=["stock-count", round_.sku],
                    uses=["recall"],
                    occurred_at=f"{row['date']}T00:00:00+00:00",
                )
            )
            for row, description in zip(rows, descriptions, strict=True)
        ]
        original = twin.preview(vault, round_, owner.public_key, ids, **policy)
        _check_forecast(original, units)
        affected = ids[1]
        withdrawal = vault.withdraw([affected], revision=vault.revision(), use="recall")
        _require(withdrawal["changed_ids"] == [affected], "Could not withdraw the recall grant.")
        try:
            twin.publish(
                vault, round_, owner, ids, need_path, confirm=original["preview_id"], **policy
            )
        except ValueError:
            _require(not need_path.exists(), "A rejected vault preview published a need.")
        else:
            raise ValueError("A withdrawn vault observation contributed to a signed need.")
        restored = vault.get(affected)
        del restored["id"]
        restored["uses"] = ["recall"]
        vault.replace(affected, restored, expected_revision=vault.revision())
        current = twin.preview(vault, round_, owner.public_key, ids, **policy)
        _check_forecast(current, units)
        _require(
            current["preview_id"] != original["preview_id"],
            "The changed vault revision did not invalidate the old approval ID.",
        )
        twin.publish(
            vault, round_, owner, ids, need_path, confirm=current["preview_id"], **policy
        )
    encrypted = vault_path.read_bytes()
    _require(
        not (directory / "inventory.json").exists()
        and all(description.encode() not in encrypted for description in descriptions),
        "A twin forecast persisted readable stock observations.",
    )


def _forecast(directory, prices, day, twin_inventory):
    units, reference, cap = prices
    rate = units // 6
    rows = [
        {
            "date": (day - timedelta(days=3 * count)).isoformat(),
            "on_hand": rate * (1 + 3 * count),
            "restocked": 0,
        }
        for count in range(3, -1, -1)
    ]
    policy = {
        "target_days": 7,
        "pack_size": 6,
        "reference_unit_minor": reference,
        "max_unit_minor": cap,
    }
    forecast = _twin_forecast if twin_inventory else _file_forecast
    forecast(directory, rows, units, policy)
    need = decode_message((directory / "need.json").read_bytes())
    _require(
        need["payload"]
        == {"quantity": units, "reference_unit_minor": reference, "max_unit_minor": cap},
        "The signed need leaked information from the local forecast.",
    )


def _setup(root, twin_inventory):
    coordinator = root / "coordinator"
    buyers = [root / f"buyer-{number}" for number in range(1, 4)]
    suppliers = [root / f"supplier-{number}" for number in range(1, 3)]
    coordinator_key = _new_role(coordinator)
    buyer_keys = [_new_role(buyer) for buyer in buyers]
    supplier_keys = [_new_role(supplier) for supplier in suppliers]
    common = {
        "round_id": "synthetic-live-exchange",
        **_ITEM,
        "expires_at": int(time()) + 300,
        "coordinator": coordinator_key,
        "suppliers": supplier_keys,
    }
    _write(coordinator / "round.json", {**common, "buyers": buyer_keys})
    for directory in (coordinator, *suppliers):
        _invoke(directory, _LIVE, "cert", "tls", "--host", _HOST)
    for directory, policy in zip(suppliers, _SUPPLIER_POLICIES, strict=True):
        _write(directory / "round.json", {**common, "buyers": []})
        stock, cost, margin, tiers = policy
        _write(
            directory / "policy.json",
            {
                **_ITEM,
                "stock": stock,
                "unit_cost_minor": cost,
                "minimum_margin_minor": margin,
                "tiers": [
                    {"minimum_quantity": units, "unit_minor": price} for units, price in tiers
                ],
            },
        )
    day = datetime.now(UTC).date()
    for directory, public_key, prices in zip(buyers, buyer_keys, _BUYER_TERMS, strict=True):
        _write(directory / "round.json", {**common, "buyers": [public_key]})
        copyfile(coordinator / "tls" / "public.pem", directory / "coordinator.pem")
        _forecast(directory, prices, day, twin_inventory)
    return coordinator, buyers, suppliers, supplier_keys


def _review(coordinator, buyers, suppliers, supplier_key, port):
    for directory in buyers:
        _write(directory / "coordinator.json", _route(port, "coordinator.pem"))
    for directory in buyers:
        _buyer(directory, "coordinator.json", "join")
    offers, savings = [], []
    for directory, (units, reference, cap) in zip(buyers, _BUYER_TERMS, strict=True):
        status = _buyer(directory, "coordinator.json", "status")
        _require(
            status["phase"] == "review" and not status["approved"],
            "A live buyer lacked a pending offer before approval.",
        )
        detail = status["terms"]
        _require(
            detail["supplier"] == supplier_key
            and detail["quantity"] == units
            and detail["unit_minor"] == 25 <= cap
            and detail["total_minor"] == 25 * units
            and detail["savings_minor"] == (reference - 25) * units,
            "A buyer did not receive the expected lowest common quote.",
        )
        offers.append(detail["proposal_id"])
        savings.append(detail["savings_minor"])
    for supplier in suppliers:
        plan = _plan(supplier)
        _require(
            plan["inventory"]["booked_units"] == 0
            and plan["demand"]["open_unbooked_units"] == 72,
            "A supplier booked the live inquiry before approvals.",
        )
    _buyer(
        buyers[0],
        "coordinator.json",
        "approve",
        "--confirm",
        "0" * 64,
        error="Approve the exact reviewed proposal",
    )
    status = _buyer(buyers[0], "coordinator.json", "approve", "--confirm", offers[0])
    _require(
        status["phase"] == "review"
        and status["approved"]
        and (coordinator / "journal.db").is_file(),
        "The first approval did not persist in the coordinator journal.",
    )
    return offers, savings


def _after_restart(buyers, offers, port):
    route = "coordinator-restarted.json"
    for directory in buyers:
        _write(directory / route, _route(port, "coordinator.pem"))
    before = _buyer(buyers[0], route, "status")
    _require(
        before["phase"] == "review"
        and before["approved"]
        and before["terms"]["proposal_id"] == offers[0],
        "The restarted coordinator lost the first approved proposal.",
    )
    for directory, confirmation in zip(buyers[1:], offers[1:], strict=True):
        _buyer(directory, route, "approve", "--confirm", confirmation)
    receipts = set()
    for directory in buyers:
        summary = _buyer(directory, route, "status", "--proof", "proof.json")
        round_ = Round.from_dict(_json(directory / "round.json"))
        need = decode_message((directory / "need.json").read_bytes())
        independently_verified = inspect_update(round_, need, _json(directory / "proof.json"))
        _require(
            summary == independently_verified
            and summary["phase"] == "reserved"
            and summary["approved"]
            and summary["group_quantity"] == 72,
            "A buyer could not independently verify the final receipt.",
        )
        receipts.add(summary["receipt_id"])
    _require(len(receipts) == 1, "The buyers received different signed supplier receipts.")


def _supplier_results(suppliers, coordinator, buyers):
    winner, loser = map(_plan, suppliers)
    _require(
        winner["inventory"]["booked_units"] == 72
        and winner["inventory"]["available_units"] == 28
        and winner["pricing"]["estimated_booked_margin_minor"] == 432,
        "The winning supplier's planner disagrees with the receipt.",
    )
    with closing(sqlite3.connect(suppliers[0] / "stock.db")) as db:
        _require(
            db.execute("SELECT count(*), sum(quantity) FROM reservations").fetchone() == (1, 72),
            "The supplier did not retain exactly one reservation after repeated buyer status reads.",
        )
    _require(
        loser["inventory"]["booked_units"] == 0
        and loser["inventory"]["available_units"] == 80
        and loser["demand"]["open_unbooked_units"] == 0
        and loser["closed_unbooked_units"] == 72,
        "The unselected supplier counted the closed inquiry as open demand or booked stock.",
    )
    buyer_seeds = [(directory / "identity.key").read_bytes() for directory in buyers]
    forbidden = (
        *buyer_seeds,
        (coordinator / "identity.key").read_bytes(),
        *(
            Round.from_dict(_json(directory / "round.json")).buyers[0].encode()
            for directory in buyers
        ),
        b'"restocked"',
        b'"on_hand"',
        b"On hand ",
        b"stock-count",
        b'"reference_unit_minor"',
        b'"max_unit_minor"',
        b'"proposal_id"',
        b'"need_id"',
    )
    for directory in suppliers:
        _require(
            all(
                not any(secret in path.read_bytes() for secret in forbidden)
                for path in directory.rglob("*")
                if path.is_file()
            ),
            "Supplier storage contains private buyer or coordinator material.",
        )


def verify(root, *, twin_inventory=False):
    coordinator, buyers, suppliers, supplier_keys = _setup(root, twin_inventory)
    with ExitStack() as processes:
        routes = {}
        for directory, key in zip(suppliers, supplier_keys, strict=True):
            port = processes.enter_context(
                _running(
                    directory,
                    "supplier",
                    "supplier",
                    "--supply",
                    "policy.json",
                    "--ledger",
                    "stock.db",
                )
            )
            filename = f"{directory.name}.pem"
            copyfile(directory / "tls" / "public.pem", coordinator / filename)
            routes[key] = _route(port, filename)
        _write(coordinator / "suppliers.json", routes)
        coordinator_args = ("--routes", "suppliers.json", "--journal", "journal.db")
        with _running(coordinator, "coordinator", "initial", *coordinator_args) as port:
            offers, savings = _review(coordinator, buyers, suppliers, supplier_keys[0], port)
        with _running(coordinator, "coordinator", "restart", *coordinator_args) as port:
            _after_restart(buyers, offers, port)
        _supplier_results(suppliers, coordinator, buyers)
    report = {
        "protocol": "live-household-coordination-v1",
        "synthetic": True,
        "participating_households": len(buyers),
        "reserved_units": 72,
        "all_in_unit_minor": 25,
        "currency": _ITEM["currency"],
        "household_savings_minor": savings,
        "total_household_savings_minor": sum(savings),
        "supplier_modeled_margin_minor": 432,
        "checks": {
            "inventory_forecasts_signed_after_exact_local_review": True,
            "lowest_quote_same_unit_price_for_every_buyer": True,
            "supplier_plan_distinguishes_open_inquiry_from_booking": True,
            "wrong_proposal_confirmation_rejected": True,
            "restart_preserved_the_exact_approved_proposal": True,
            "all_buyers_independently_verified_one_receipt": True,
            "one_reservation_survived_repeated_status_polls": True,
            "unselected_supplier_closed_the_inquiry": True,
            "supplier_files_omit_private_buyer_material": True,
        },
    }
    if twin_inventory:
        report["protocol"] = "live-twin-coordination-v1"
        report["inventory_source"] = "encrypted_twin_vault"
        report["checks"].update(
            inventory_observations_remained_in_encrypted_twin_vaults=True,
            withdrawing_recall_prevented_publication=True,
            restored_recall_required_a_fresh_preview=True,
        )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="run the required rehearsal checks")
    parser.add_argument(
        "--twin", action="store_true", help="derive needs from encrypted twin vaults"
    )
    args = parser.parse_args(argv)
    try:
        with TemporaryDirectory(prefix="humanai-live-agent-exchange-") as folder:
            report = verify(Path(folder), twin_inventory=args.twin)
    except (ImportError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"Live coordination rehearsal failed. {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
