# SPDX-License-Identifier: MIT
"""Exercise station commands in separate processes under one local account.

The harness scripts every decision, can inspect all synthetic roles and uses
real clock deadlines. It makes no payments. Its cross-household results are
for this fixture only. Keep real household notes and costs on their stations.
"""

import argparse
import json
import secrets
import shutil
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep, time

import verify_private_network as network
import verify_private_processes as demo
from aitwin.vault import Vault
from station import BUYERS, HUB, SELLERS
from verify_agent_exchange import _json, _require

from humanai_coordination import collection_review, outcomes, private_invite, twin

STATION = [
    sys.executable,
    "-B",
    "-W",
    "error",
    str(Path(__file__).resolve().with_name("station.py")),
]
EXPECTED = Path(__file__).resolve().parents[1] / "research" / "stations.json"


def invoke(root, command, name, *extra, lines="", refuse=None):
    proc = subprocess.run(
        [*STATION, command, name, *extra],
        cwd=root,
        encoding="utf-8",
        input=lines,
        capture_output=True,
        timeout=100,
    )
    if refuse:
        _require(
            proc.returncode == 1 and not proc.stdout and refuse in proc.stderr,
            f"{command} {name} did not reject {refuse!r}. {proc.stderr[-400:]}",
        )
        return None
    _require(
        proc.returncode == 0, f"{command} {name} exited {proc.returncode}. {proc.stderr[-1200:]}"
    )
    return json.loads(proc.stdout)


def available_ports():
    with socket.socket() as a, socket.socket() as b:
        for sock in (a, b):
            sock.bind(("127.0.0.1", 0))
        ports = a.getsockname()[1], b.getsockname()[1]
    return ports


@contextmanager
def running(root, hub, ports):
    out, err = root / hub / "out", root / hub / "err"
    with out.open("xb") as stdout, err.open("xb") as stderr:
        relay = subprocess.Popen(
            [*STATION, "relay", hub],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
        )

    try:
        _require(network._listen(relay, out, err) == ports, "Relay bound different ports.")
        yield
        _require(relay.poll() is None, "Relay exited.")
    finally:
        demo._stop(relay)


def pickup(root, flags, reports, secret, fare, shares, started):
    role = _json(root / HUB / "round.json")
    receipt = reports[HUB]["receipt_id"]
    group = [24, 18, 24 if fare == 31 else 22]
    sleep(max(0, role["pickup"]["starts_at"] - time()))

    def collect(n, confirm=receipt, refuse=None):
        return invoke(
            root,
            "collect",
            "shop",
            *flags("shop"),
            "--confirm-receipt",
            confirm,
            "--collected",
            str(n),
            refuse=refuse,
        )

    collect(66, "0" * 64, "exact supplier receipt")
    signed = collect(66)
    _require(
        signed["phase"] == "collected"
        and signed["receipt_id"] == receipt
        and signed["collected"] == 66
        and signed["released"] == 6
        and role["expires_at"]
        < role["pickup"]["starts_at"]
        <= signed["recorded_at"]
        < role["pickup"]["ends_at"],
        "Wrong final supplier statement.",
    )
    collect(65, refuse="different count")
    _require(
        signed
        == invoke(root, "relay-handoff", HUB)
        == invoke(root, "recover-handoff", "shop", *flags("shop"))
        == invoke(root, "relay-handoff", HUB)
        == collect(66),
        "Retry changed the signed handoff.",
    )
    observed = datetime.fromtimestamp(signed["recorded_at"], UTC)
    elapsed = (observed.date() - started).days
    _require(elapsed in (0, 1), "Unexpected delay before pickup.")

    def record(name):
        i = BUYERS.index(name)
        count = group[i]
        paid = count * reports[name]["terms"]["unit_minor"]
        extra = shares[i] + (fare if name == "C" else 0)
        on_hand = (3 - elapsed) * (demo._UNITS[i] // 6) + count
        values = (observed.isoformat(), count, paid, extra, on_hand, 0)
        lines = secret[name] + "".join(f"{value}\n" for value in values)
        command = (root, "record", name, *flags(name), "--password-stdin")
        if name == "C":
            invoke(*command, lines=lines + "STOP\n", refuse="Cancelled before saving")
        answer = lines + "SAVE\n" + secret[name]
        result = invoke(*command, lines=answer)
        _require(result["inserted"], "New household outcome was not saved.")
        if name == "C":
            retry = invoke(*command, lines=answer)
            _require(retry == dict(id=result["id"], inserted=False), "Duplicate outcome.")
        recalled = subprocess.run(
            [
                sys.executable,
                "-B",
                "-W",
                "error",
                "-m",
                "humanai_coordination.outcome_cli",
                "show",
                "--vault",
                "inventory.vault",
                "--id",
                result["id"],
                "--password-stdin",
            ],
            cwd=root / name,
            input=secret[name],
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=45,
        )
        summary = json.loads(recalled.stdout)
        _require(
            summary["received"] == count
            and summary["on_hand"] == on_hand
            and summary["handoff"]["receipt_id"] == receipt
            and summary["net_vs_reference_minor"] == 30 * count - paid - extra,
            "The encrypted household account did not reproduce the reported costs and units.",
        )
        return result["id"], summary

    with ThreadPoolExecutor(3) as pool:
        records = list(pool.map(record, BUYERS))
    saved = {k: row[0] for k, row in zip(BUYERS, records, strict=True)}

    def reconcile(name, cancel=False):
        return invoke(
            root,
            "reconcile",
            name,
            *flags(name),
            "--id",
            saved[name],
            "--password-stdin",
            lines=secret[name] + ("STOP\n" if cancel else "ENROLL\nSHARE\n"),
            refuse="Cancelled before enrollment" if cancel else None,
        )

    board = root / HUB / "board"
    reconcile("A", cancel=True)
    _require(not list(board.glob("collection-*.json")), "Unexpected household disclosure.")
    with ThreadPoolExecutor(3) as pool:
        checks = list(pool.map(reconcile, BUYERS))
    expected = "matched" if sum(group) == signed["collected"] else "discrepancy"
    _require(
        checks[0] == checks[1] == checks[2] == reconcile("A")
        and checks[0]["handoff_id"] == signed["handoff_id"]
        and checks[0]["status"] == expected
        and checks[0]["reported_total"] == sum(group)
        and checks[0]["members"] == len(BUYERS)
        and len(list(board.glob("collection-*.json"))) == 6,
        "Reconciliation or retry did not reproduce the expected transcript.",
    )
    recorded = {k: row[1] for k, row in zip(BUYERS, records, strict=True)}
    return (
        saved,
        recorded,
        dict(
            signed_collected=signed["collected"],
            signed_released=signed["released"],
            identical_handoff_on_recovery=True,
            wrong_receipt_blocked=True,
            different_count_blocked=True,
            save_declined_before_retry=True,
            enrollment_declined_before_retry=True,
            encrypted_outcomes=len(saved),
            reported_units=group,
            reported_total=checks[0]["reported_total"],
            reported_net_pence=[row["net_vs_reference_minor"] for row in recorded.values()],
            reconciliation=expected,
            identical_transcripts=3,
        ),
    )


def _archive(root):
    """Compare all signed messages, encrypted decisions and private retry files bytewise."""
    folders = [root / HUB / "board", root / HUB / "store", *(root / k / "local" for k in BUYERS)]
    return {
        path: path.read_bytes()
        for folder in folders
        for path in folder.rglob("*")
        if path.is_file()
    }


def _review_dispute(root, keys, secret, saved, recorded, flags, coordinator):
    """Script a physical recount per household with both relays offline."""

    def review(name, answers="", refuse=None):
        return invoke(
            root,
            "review",
            name,
            "--id",
            saved[name],
            "--password-stdin",
            lines=secret[name] + answers,
            refuse=refuse,
        )

    def blocked(name):
        invoke(
            root,
            "preview",
            name,
            *flags(name),
            lines="\n" + secret[name],
            refuse="held for review",
        )

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(blocked, BUYERS))
    c = root / "C"
    old = recorded["C"]
    role = private_invite.inspect(demo._signed(c / "next.json"), coordinator, keys["C"]).role
    with Vault.open(c / "inventory.vault", secret["C"].strip()) as vault:
        before = vault.revision()
        # Exercise both paths separately. A combined preview might fail on the first alone.
        for use in ("stock", "history"):
            policy = _json(c / "policy.json")
            if use == "stock":
                policy["ids"][-1] = saved["C"]
            else:
                policy["outcome_ids"] = [saved["C"]]
            try:
                twin.preview(vault, role, keys["C"], **policy)
            except ValueError as exc:
                _require("held for review" in str(exc), f"Unexpected {use} refusal. {exc}")
            else:
                raise AssertionError(f"A disputed pickup influenced the {use} forecast.")
    held = review("C", "VIEW\n")
    _require(
        held["status"] == "discrepancy"
        and held["decision"] == "held"
        and held["reported_total"] == 64
        and held["received"] == old["received"] == 22
        and held["net_vs_reference_minor"] == -3,
        "The offline review lost the initial disagreement.",
    )
    # The independent fixture gives C 24 diapers and a receipt for 648p, with 69p expenses.
    confirmed = (old["observed_at"], 24, 648, 69, old["on_hand"] + 2, 0)
    correction = "CORRECT\n" + "".join(f"{v}\n" for v in confirmed)
    review("C", correction + "STOP\n", refuse="Cancelled before local review")
    with Vault.open(c / "inventory.vault", secret["C"].strip()) as vault:
        _require(vault.revision() == before, "A cancelled review changed the inventory.")
    _require(review("C", "VIEW\n") == held, "Cancelling changed the reported outcome.")
    invoke(
        root,
        "run",
        "C",
        *flags("C"),
        lines="39\n" + secret["C"] * 2 + "JOIN\n",
        refuse="held for review",
    )
    _require(not list(c.glob("local-*")), "A held pickup started a new case.")

    def resolve(name):
        answer = correction if name == "C" else "KEEP\n"
        decision = review(name, answer + "CONFIRM\n")
        _require(decision == review(name), "Local confirmation did not persist.")
        with Vault.open(root / name / "inventory.vault", secret[name].strip()) as vault:
            note = vault.get(saved[name])
            local = outcomes.read(note)
            signed = collection_review.status(note, local)
        original = recorded[name]
        expected = (
            confirmed if name == "C" else tuple(original[field] for field in outcomes._FIELDS)
        )
        _require(
            decision["status"] == "discrepancy"
            and decision["reported_total"] == 64
            and decision["original_received"] == original["received"]
            and decision["decision"] == ("corrected" if name == "C" else "confirmed")
            and signed["original_preview_id"] == original["preview_id"]
            and signed["decision"] == decision["decision"]
            and local["handoff"] == original["handoff"]
            and tuple(local[field] for field in outcomes._FIELDS) == expected
            and all(
                decision[k] == local[k] for k in ("received", "on_hand", "net_vs_reference_minor")
            ),
            "Local review changed the signed supplier evidence or lost the checked household details.",
        )
        return decision

    with ThreadPoolExecutor(3) as pool:
        reviewed = list(pool.map(resolve, BUYERS))
    invoke(
        root,
        "reconcile",
        "C",
        "--invite",
        str(c / "invite.json"),
        "--coordinator",
        keys[HUB],
        "--id",
        saved["C"],
        "--password-stdin",
        lines=secret["C"] + "ENROLL\nSHARE\n",
        refuse="corrected outcome",
    )
    return dict(
        offline=True,
        held_previews_blocked=len(BUYERS),
        stock_and_history_blocked_separately=True,
        cancelled_review_unchanged=True,
        enrollment_still_blocked_after_cancellation=True,
        decisions=[row["decision"] for row in reviewed],
        locally_checked_units=[row["received"] for row in reviewed],
        locally_checked_net_pence=[row["net_vs_reference_minor"] for row in reviewed],
        corrected_C_paid_pence=confirmed[2],
        corrected_C_expenses_pence=confirmed[3],
        corrected_C_inventory_change=reviewed[2]["on_hand"] - old["on_hand"],
        original_reconciliation=reviewed[2]["status"],
        original_reported_total=reviewed[2]["reported_total"],
        corrected_count_resend_blocked=True,
    )


def followup(root, keys, secret, saved, started, recorded, fare):
    """Keep all three household stations. A different simulated shop has its own stock."""
    hub, shop = "next-coordinator", "next-shop"
    hub_key = invoke(root, "init", hub, HUB)["public_key"]
    shop_key = invoke(root, "init", shop, "shop")["public_key"]
    ports = available_ports()
    invoke(
        root,
        "invite",
        hub,
        "--buyers",
        *(keys[k] for k in BUYERS),
        "--shops",
        shop_key,
        "--board-port",
        str(ports[0]),
        "--store-port",
        str(ports[1]),
    )
    for name in (*BUYERS, shop):
        key = keys[name] if name in BUYERS else shop_key
        shutil.copyfile(root / hub / "invitations" / (key + ".json"), root / name / "next.json")
    horizon = 15 - (datetime.now(UTC).date() - started).days
    original = _archive(root)

    def flags(name, target=horizon):
        channel = ["--invite", str(root / name / "next.json"), "--coordinator", hub_key]
        if name in BUYERS:
            channel.extend(
                ["--outcome", saved[name], "--target-days", str(target), "--password-stdin"]
            )
        return channel

    review = {}
    if fare == 39:
        review["local_review"] = _review_dispute(
            root, keys, secret, saved, recorded, flags, hub_key
        )
        _require(
            _archive(root) == original, "Review changed the original board or local decisions."
        )

    def expense(name):
        return (str(fare) if name == "C" else "") + "\n"

    def preview(name):
        return invoke(root, "preview", name, *flags(name), lines=expense(name) + secret[name])

    # Short horizons can justify abstention even if other stations want to proceed.
    enough = invoke(root, "preview", "A", *flags("A", target=5), lines="\n" + secret["A"])
    _require(enough["status"] == "enough_stock", "Expected a no-order decision.")
    with ThreadPoolExecutor(3) as pool:
        forecasts = list(pool.map(preview, BUYERS))
    quantities = [row["quantity"] for row in forecasts]
    caps = [row["max_unit_minor"] for row in forecasts]
    history = [row["pickup_history"]["scenarios"][0] for row in forecasts]
    _require(
        quantities == [24, 18, 36]
        and caps == [28, 28, 27]
        and [r["received"] for r in history] == [24, 18, 24]
        and [r["trip_minor"] for r in history] == [recorded[k]["extra_minor"] for k in BUYERS]
        and history[2]["net_vs_reference_minor"] == (3 if fare == 39 else 5),
        "Earlier counts or trip costs did not inform the local forecast.",
    )
    _require(not list((root / hub / "board").iterdir()), "Local preview shared data.")

    def act(name):
        if name == hub:
            return invoke(root, "run", hub)
        if name == shop:
            return invoke(root, "run", shop, *flags(shop))
        lines = expense(name) + secret[name] * 2 + "JOIN\nVOTE\nAPPROVE\n"
        return invoke(root, "run", name, *flags(name), lines=lines)

    with running(root, hub, ports), ThreadPoolExecutor(5) as pool:
        reports = list(pool.map(act, [hub, shop, *BUYERS]))
        _require(
            len({r["receipt_id"] for r in reports}) == 1
            and reports[0]["quantity"] == sum(quantities),
            "Follow-up booking changed.",
        )
        for name, qty, row in zip(BUYERS, quantities, reports[2:], strict=True):
            _require(
                row["terms"]["quantity"] == qty
                and row["terms"]["unit_minor"] == 26
                and row["verified_approvals"] == 3,
                "Unexpected follow-up terms.",
            )
        retry = invoke(
            root,
            "recover",
            "C",
            "--invite",
            str(root / "C" / "next.json"),
            "--coordinator",
            hub_key,
            "--password-stdin",
            lines=secret["C"],
        )
        _require(retry == reports[-1], "Could not reopen the follow-up case.")
    _require(_archive(root) == original, "The first pickup or its retry records changed.")
    # The next aggregate depends on the reviewed counts. Check for direct disclosures
    # of local IDs and review details in both sets of new shared messages.
    markers = [
        *(value.encode() for value in saved.values()),
        *(row["preview_id"].encode() for row in recorded.values()),
        b"local-collection-review",
        b"original_received",
        b"reported_total",
        b"current_preview_id",
    ]
    for folder in (root / hub / "board", root / hub / "store"):
        for path in folder.rglob("*.json"):
            row = demo._signed(path)
            raw = path.read_bytes()
            _require(
                row["kind"] in demo._PUBLIC | demo._FIELDS.keys()
                and not any(marker in raw for marker in markers),
                "A private review marker reached the new exchange.",
            )
    return dict(
        **review,
        offline_previews=4,
        shorter_horizon_abstention=True,
        original_cases_preserved=True,
        original_exchange_preserved=True,
        reused_outcomes=3,
        target_days_from_initial_count=15,
        units=quantities,
        limit_pence=caps,
        unit_pence=26,
        supplier="new synthetic shop",
    )


def exercise(root, fare, fee_rule, shares, window=45):
    started = datetime.now(UTC).date()
    roles = [HUB, *BUYERS, *SELLERS]
    secret = {k: secrets.token_urlsafe(24) + "\n" for k in BUYERS}

    def init(name):
        flag = ["--password-stdin"] if name in BUYERS else []
        return invoke(root, "init", name, name, *flag, lines=secret.get(name, ""))["public_key"]

    with ThreadPoolExecutor(3) as pool:
        keys = dict(zip(roles, pool.map(init, roles), strict=True))
    _require(len(set(keys.values())) == 6, "Repeated public key.")
    ports = available_ports()
    terms = invoke(
        root,
        "invite",
        HUB,
        "--buyers",
        *(keys[k] for k in BUYERS),
        "--shops",
        *(keys[k] for k in SELLERS),
        "--board-port",
        str(ports[0]),
        "--store-port",
        str(ports[1]),
        "--window",
        str(window),
    )
    _require(
        terms["files"] == 5 and terms["coordinator"] == keys[HUB], "Invitation list changed."
    )

    def flags(k, hub=HUB):
        return ["--invite", str(root / k / "invite.json"), "--coordinator", keys[hub]]

    for k in roles[1:]:
        shutil.copyfile(
            root / HUB / "invitations" / (keys[k] + ".json"), root / k / "invite.json"
        )
    invoke(root, "inspect", "A", *flags("A", "shop"), refuse="Station stopped")
    invoke(root, "inspect", "B", *flags("A"), refuse="Station stopped")

    def inspect(k):
        review = invoke(root, "inspect", k, *flags(k))
        _require(review["public_agreement"] == terms["public_agreement"], "Public mismatch.")
        if k in BUYERS:
            _require(
                review["household_agreement"] == terms["household_agreement"], "Buyer mismatch."
            )
        else:
            _require(
                not review["round"]["buyers"]
                and "pool" not in review["round"]
                and "comparison_minor" not in review,
                "Unexpected supplier terms.",
            )
        return review["certificate_sha256"]

    with ThreadPoolExecutor(3) as pool:
        _require(len(set(pool.map(inspect, roles[1:]))) == 1, "Certificate mismatch.")

    def act(k, command="run"):
        args = [] if k == HUB else flags(k)
        lines = secret.get(k, "")
        if k in BUYERS:
            args.append("--password-stdin")
            if command == "run":
                new_expense = str(fare) if k == "C" and fare != 31 else ""
                lines = new_expense + "\n" + lines + "JOIN\nVOTE\nAPPROVE\n"
        return invoke(root, command, k, *args, lines=lines)

    with running(root, HUB, ports):
        with ThreadPoolExecutor(len(roles)) as pool:
            reports = dict(zip(roles, pool.map(act, roles), strict=True))
        _require(
            reports["rival"] == {"phase": "not_selected"}
            and not (root / "rival" / "stock.db").exists(),
            "Rival booked.",
        )
        receipt = reports[HUB]["receipt_id"]
        _require(reports[HUB]["fee_rule"] == fee_rule, "Different rule.")
        for k in ["shop", HUB, *BUYERS]:
            report = reports[k]
            _require(
                report["phase"] == "reserved" and report["receipt_id"] == receipt,
                "Receipt mismatch.",
            )
            if k in BUYERS:
                terms = report["terms"]
                _require(
                    terms["pool"]["share_minor"] == shares[BUYERS.index(k)]
                    and terms["fee_rule"] == fee_rule,
                    "Wrong charge.",
                )
                _require(
                    report["verified_approvals"] == 3
                    and report["group_quantity"] == 72
                    and terms["quantity"] == demo._UNITS[BUYERS.index(k)]
                    and terms["unit_minor"] == 27,
                    "Buyer mismatch.",
                )
            else:
                _require(report["quantity"] == 72, "Total mismatch.")
            retry = act(k, "recover")
            _require(
                retry["receipt_id"] == receipt and (k not in BUYERS or report == retry),
                "Retry changed receipt.",
            )
        saved, recorded, result = pickup(root, flags, reports, secret, fare, shares, started)
    return dict(
        protocol="synthetic-stations-v3",
        single_account_loopback=True,
        separate_public_keys=6,
        household_passwords=3,
        offline_reviews=5,
        wrong_coordinator_blocked=True,
        wrong_recipient_blocked=True,
        household_receipts=3,
        approvals_per_household=3,
        units=72,
        unit_pence=27,
        fee_rule=fee_rule,
        fee_shares=shares,
        private_cost_C=fare,
        lowest_gain_C=24 * 3 - shares[-1] - fare,
        rival_declined=True,
        identical_receipt_on_recovery=5,
        pickup=result,
        followup=followup(root, keys, secret, saved, started, recorded, fare),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--window", type=int, default=45, help="Real booking seconds before pickup"
    )
    args = parser.parse_args()
    if not 15 <= args.window <= 180:
        parser.error("Use a booking window between 15 and 180 seconds.")
    report = []
    for scenario in ((31, "weighted", [30, 24, 36]), (39, "equal", [30, 30, 30])):
        with TemporaryDirectory() as folder:
            report.append(exercise(Path(folder).resolve(), *scenario, args.window))
    if args.check:
        _require(report == _json(EXPECTED), "Station measurements changed.")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
