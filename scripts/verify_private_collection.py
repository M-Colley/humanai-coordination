# SPDX-License-Identifier: MIT
"""Verify a private purchase rehearsal through delivery, recall and group reconciliation.

Run with the Twin group. Three scripted households and two shops use a
loopback TLS relay. Only the coordinator and relay receive exchange paths.
The driver controls all roles under one OS account and checks their synthetic
evidence. It waits for the actual pickup window. No real orders or payments
occur. The supplier signs only a group count. Owners report their own
payments and units. The final report combines private fixture values.
Masked counts reveal the sum. Other purchases or collusion can reveal a
household's count. A matching total assumes honest household reports.
"""

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep, time

import verify_private_network as network
import verify_private_processes as demo
from aitwin.vault import Vault
from verify_agent_exchange import _json, _require
from verify_pickup import _UNITS, _VAULT_PASSPHRASE

from humanai_coordination import buyer, count_mask, handoff, market, outcomes, planning, twin
from humanai_coordination.messages import message_id

_REFERENCE = Path(__file__).resolve().parents[1] / "research" / "private-collection.json"
_RECEIVED = (24, 18, 24)
_VAULT = ("--vault", "inventory.vault", "--password-stdin")


def _client(role):
    return [
        "--key",
        "identity.key",
        "--invite",
        "invite.json",
        "--coordinator",
        role.coordinator,
        "--timeout",
        "25",
    ]


def _run(folder, args, lines=(), *, refused=None):
    result = network._invoke(folder, args, answers="".join(f"{v}\n" for v in lines))
    if refused is not None:
        _require(
            result.returncode == 1 and not result.stdout and refused in result.stderr,
            f"Expected {refused!r} for {args[0]}. {result.stderr[-500:]}",
        )
        return None
    _require(result.returncode == 0, f"{folder.name} failed {args[0]}. {result.stderr[-700:]}")
    return json.loads(result.stdout)


def _files(root):
    return {
        path: path.read_bytes()
        for folder in ("board", "store")
        for path in (root / folder).rglob("*")
        if path.is_file()
    }


def _stock(root, role):
    folder = root / "supplier"
    policy = market.Supply.from_dict(_json(folder / "supply.json"))
    report = planning.plan(role.suppliers[1], policy, folder / "stock.db", [])
    inventory = report["inventory"]
    _require(
        inventory["stock_units"] == 100 and inventory["overcommitted_units"] == 0,
        "Unexpected stock for the synthetic shop.",
    )
    _require(len(report["bookings"]) == 1, "Expected a single reservation.")
    if inventory.get("collected_units"):
        _require(
            "pickup_windows" not in report
            and report["bookings"][0]["status"] == "collected"
            and report["pricing"]["collected_revenue_minor"] == 66 * 27,
            "The completed pickup is still pending or mispriced.",
        )
    else:
        _require(
            report["pickup_windows"][0]["booked_units"] == 72,
            "The pickup schedule does not reflect the hold.",
        )
    return {
        field: inventory.get(field, 0)
        for field in ("booked_units", "collected_units", "released_units", "available_units")
    }


def _handoff(root, role, board):
    """Close once, after booking has expired. Both CLI processes must agree."""
    winner = role.suppliers[1]
    shop, hub = root / "supplier", root / "coordinator"
    receipt = board["receipt"][0]
    confirm = message_id(receipt)
    seller = ["supplier", *_client(role), "--ledger", "stock.db"]
    forward = [
        "coordinator",
        *demo._ROLE,
        "--store",
        str(root / "store"),
        "--board",
        str(root / "board"),
        "--relay-handoff",
    ]
    sleep(max(0, role.pickup.starts_at - time()))
    result = _run(shop, [*seller, "--collected", "66", "--confirm-receipt", confirm])
    _require(_run(hub, forward) == result, "The two pickup reports differ.")
    _run(
        shop,
        [*seller, "--collected", "65", "--confirm-receipt", confirm],
        refused="different count",
    )
    paths = [
        folder / f"handoff.{winner}.json" for folder in (root / "board", root / "store" / winner)
    ]
    signed = demo._signed(paths[0])
    payload = handoff.verify(role, board["reservation"][0], receipt, signed)
    _require(
        demo._signed(paths[1]) == signed
        and result == dict(phase="collected", handoff_id=message_id(signed), **payload)
        and payload["collected"] == 66
        and payload["released"] == 6
        and role.expires_at
        < role.pickup.starts_at
        <= payload["recorded_at"]
        < role.pickup.ends_at,
        "Unexpected signed pickup, count or time.",
    )
    return signed, result, paths, seller, forward


def _counts(folder):
    with Vault.open(folder / "inventory.vault", _VAULT_PASSPHRASE) as vault:
        return len(vault.records())


def _owner(folder, report, signed, quantity, received, travel):
    local, need, _, _, proof = demo._case(folder / "local")
    terms = report["terms"]
    _require(
        buyer.inspect_update(local, need, proof) == report
        and report["verified_approvals"] == 3
        and terms["quantity"] == quantity
        and terms["unit_minor"] == 27
        and terms["fee_rule"] == "weighted",
        "Wrong household terms or approval evidence.",
    )
    observed = datetime.fromtimestamp(signed["payload"]["recorded_at"], UTC)
    policy = _json(folder / "policy.json")
    with Vault.open(folder / "inventory.vault", _VAULT_PASSPHRASE) as vault:
        latest = vault.get(policy["ids"][-1])
    # Charge a day's ordinary depletion if the live pickup crosses UTC midnight.
    elapsed = (observed.date() - datetime.fromisoformat(latest["occurred_at"]).date()).days
    _require(elapsed in (0, 1), "Unexpected delay between the rehearsal counts.")
    on_hand = received + (3 - elapsed) * (quantity // 6)
    paid = received * terms["unit_minor"]
    extra = terms["pool"]["share_minor"] + travel
    preview = outcomes.preview(
        local,
        need,
        proof,
        handoff=signed,
        observed_at=observed.isoformat(),
        received=received,
        paid_minor=paid,
        extra_minor=extra,
        on_hand=on_hand,
    )
    lines = [_VAULT_PASSPHRASE, observed.isoformat(), received, paid, extra, on_hand, 0]
    return lines, preview


def _save(role, owners, reports, signed, path):
    """A tampered handoff and a declined review must leave the owner's vault intact."""
    command = ["record", *_client(role), *_VAULT, "--evidence", "local"]
    before = {folder: _counts(folder) for folder in owners}
    saved = {}
    for folder, qty, n, travel in zip(owners, _UNITS, _RECEIVED, demo._EXTRA, strict=True):
        lines, expected = _owner(folder, reports[folder], signed, qty, n, travel)
        approve = [*lines, "SAVE", _VAULT_PASSPHRASE]
        if folder == owners[-1]:
            original = path.read_bytes()
            changed = _json(path)
            changed["payload"].update(collected=65, released=7)
            try:
                path.write_text(json.dumps(changed), encoding="utf-8")
                _run(folder, command, approve, refused="relay declined")
            finally:
                path.write_bytes(original)
            _run(folder, command, [*lines, "STOP"], refused="Cancelled before saving")
            _require(_counts(folder) == before[folder], "A rejected pickup created a note.")
        record = _run(folder, command, approve)
        _require(
            record["inserted"] is True and _counts(folder) == before[folder] + 1,
            "The first save did not add exactly one record.",
        )
        saved[folder] = (record["id"], expected, approve)
    return saved


def _retry(root, role, owners, saved, result, seller, forward):
    """Reopen the ledger and all vaults from fresh processes over a restarted relay."""
    hub, shop = root / "coordinator", root / "supplier"
    _require(
        _run(shop, [*seller, "--recover-handoff"]) == result and _run(hub, forward) == result,
        "The shop or coordinator changed the signed handoff on restart.",
    )
    confirm = ["--confirm-receipt", result["receipt_id"]]
    _require(
        _run(shop, [*seller, *confirm, "--collected", "66"]) == result,
        "Repeated collection changed the original count or timestamp.",
    )
    for folder in owners:
        uid, _, lines = saved[folder]
        count = _counts(folder)
        retry = _run(folder, ["record", *_client(role), *_VAULT, "--evidence", "local"], lines)
        _require(
            retry == {"id": uid, "inserted": False} and _counts(folder) == count,
            "The second review replaced or duplicated a receipt.",
        )
        demo._case(folder / "local")


def _reconcile(root, role, saved, result):
    """Request fresh consent in each household and compare the signed transcripts."""

    def check(folder):
        args = [
            "reconcile",
            *_client(role),
            *_VAULT,
            "--id",
            saved[folder][0],
            "--session",
            "local/check.json",
        ]
        return _run(folder, args, [_VAULT_PASSPHRASE, "ENROLL", "SHARE"])

    previous = _files(root)
    with ThreadPoolExecutor(max_workers=len(saved)) as pool:
        decisions = list(pool.map(check, saved))
    report = decisions[0]
    _require(
        all(d == report for d in decisions)
        and report["status"] == "matched"
        and report["members"] == 3
        and report["collected"] == 66
        and report["handoff_id"] == result["handoff_id"]
        and market._key(report["transcript_id"]) != market._key(report["roster_id"]),
        "The households obtained inconsistent reconciliation reports.",
    )
    expected = {}
    keys, values = [], []
    for key in role.approval_keys:
        for kind in ("collection-key", "collection-count"):
            path = root / "board" / f"{kind}.{key}.json"
            message = demo._signed(path)
            data = message["payload"]
            fields = {"handoff_id", "mask_key"}
            if kind == "collection-key":
                keys.append(data["mask_key"])
            else:
                _require(data["mask_key"] == keys[-1], "A household used a different count key.")
                values.append(data["value"])
                fields.update({"roster_id", "value"})
                _require(data["roster_id"] == report["roster_id"], "Wrong reconciliation roster.")
            _require(
                message["kind"] == kind
                and message["sender"] == key
                and message["recipient"] is None
                and message["round_id"] == role.round_id
                and data["handoff_id"] == report["handoff_id"]
                and set(data) == fields,
                "Unexpected household signature or disclosure.",
            )
            expected[path] = path.read_bytes()
    _require(
        count_mask.roster_id(result["handoff_id"], keys) == report["roster_id"]
        and count_mask.matches(values, result["collected"]),
        "The six signed messages do not reproduce the roster and aggregate.",
    )
    _require(check(next(iter(saved))) == report, "A household retry changed the transcript.")
    _require(
        _files(root) == previous | expected,
        "Reconciliation changed the booking or published an unexpected message.",
    )


def _recall(folder, role, saved):
    """Check the saved outcome offline and use it in a new local stock preview."""
    uid, expected, _ = saved
    result = subprocess.run(
        [sys.executable, "-m", "humanai_coordination.outcome_cli", "show", *_VAULT, "--id", uid],
        cwd=folder,
        capture_output=True,
        input=f"{_VAULT_PASSPHRASE}\n",
        timeout=45,
        encoding="utf-8",
        check=True,
    )
    restored = json.loads(result.stdout)
    _require(restored == expected, "Recall differs from the approved pickup outcome.")
    policy = _json(folder / "policy.json")
    now = int(time())
    followup = replace(
        role,
        round_id="local-followup",
        buyers=(restored["buyer"],),
        expires_at=now + 600,
        pickup=replace(role.pickup, starts_at=now + 720, ends_at=now + 3600),
    )
    with Vault.open(folder / "inventory.vault", _VAULT_PASSPHRASE) as vault:
        original = vault.get(policy["ids"][-1])
        previous = datetime.fromisoformat(original["occurred_at"]).date()
        current = datetime.fromisoformat(restored["observed_at"]).date()
        # One count per UTC date. Replace the earlier same-day tally in this
        # selection, while preserving it in the encrypted inventory history.
        if current == previous:
            policy["ids"].pop()
        policy["ids"].append(uid)
        policy.update(target_days=15 - (current - previous).days, as_of=current)
        plain = twin.preview(vault, followup, restored["buyer"], **policy)
        replay = twin.preview(vault, followup, restored["buyer"], outcome_ids=[uid], **policy)
    scenario = replay["pickup_history"]["scenarios"][0]
    _require(
        plain["status"] == replay["status"] == "ready"
        and plain["quantity"] == replay["quantity"]
        and scenario["source_review"] == restored["preview_id"]
        and scenario["trip_minor"] == restored["extra_minor"]
        and scenario["received"] == restored["received"]
        and scenario["net_vs_reference_minor"] == restored["net_vs_reference_minor"],
        "Local replay did not use the selected count and travel costs.",
    )
    return replay["quantity"], plain["max_unit_minor"], replay["max_unit_minor"]


def verify(root, window=45):
    role, jobs, owners, fingerprint = network._setup(root)
    hub = root / "coordinator"
    # Only the rehearsal deadline changes. Every CLI checks the real clock.
    expires = int(time()) + window
    role = replace(
        role,
        expires_at=expires,
        pickup=replace(role.pickup, starts_at=expires + 1, ends_at=expires + 3600),
    )
    (hub / "round.json").write_text(json.dumps(role.to_dict()), encoding="utf-8")
    with network._relay(root, "initial") as ports:
        invitations = network._distribute(root, role, owners, fingerprint, *ports)
        network._before_join(root, owners[-1], jobs[owners[-1]])
        reports = demo._run(jobs, None)
        board = network._inspect(root, role, reports)
        initial = _files(root)
        before = _stock(root, role)
        _require(
            before
            == dict(booked_units=72, collected_units=0, released_units=0, available_units=28),
            "Unexpected stock after booking.",
        )
        signed, result, paths, seller, forward = _handoff(root, role, board)
        saved = _save(role, owners, reports, signed, paths[0])
        final = _stock(root, role)
        _require(
            final
            == dict(booked_units=0, collected_units=66, released_units=6, available_units=34),
            "Unexpected stock after collection.",
        )
    # Lose both public copies and issue fresh signed routes to ephemeral
    # listener ports. Only the supplier's own ledger can restore the handoff.
    expected = initial | {path: path.read_bytes() for path in paths}
    _require(_files(root) == expected, "Saving a household note leaked extra files.")
    # The two receipt copies are missing as well. Recover the complete chain.
    receipts = [path.with_name(path.name.replace("handoff.", "receipt.")) for path in paths]
    for i, path in enumerate([*paths, *receipts]):
        path.rename(root / f"lost-{i}.json")
    (hub / "invitations").rename(hub / "initial-invitations")
    for folder in invitations:
        (folder / "invite.json").rename(folder / "initial-invite.json")
    with network._relay(root, "restarted") as ports:
        _require(
            network._distribute(root, role, owners, fingerprint, *ports) == invitations,
            "A restarted relay changed the signed agreement.",
        )
        _retry(root, role, owners, saved, result, seller, forward)
        _require(_files(root) == expected, "Recovery changed the original signed messages.")
        _reconcile(root, role, saved, result)
    _require(
        _stock(root, role) == final and len(demo._booked(root)) == 1,
        "A retry changed the supplier ledger.",
    )
    previews = [saved[folder][1] for folder in owners]
    received = [row["received"] for row in previews]
    gains = [row["net_vs_reference_minor"] for row in previews]
    fees = [row["pool"]["share_minor"] for row in previews]
    next_round = [_recall(folder, role, saved[folder]) for folder in owners]
    _require(
        sum(received) == result["collected"]
        and gains == [42, 30, 5]
        and fees == [30, 24, 36]
        and next_round == [(24, 29, 28), (18, 29, 28), (36, 28, 27)],
        f"Unexpected synthetic outcomes or local forecasts. {next_round}",
    )
    return {
        "protocol": "private-collection-v1",
        "synthetic": True,
        "single_account_loopback": True,
        "scripted_decisions": True,
        "payments": 0,
        "concurrent_booking_processes": len(jobs) + 1,
        "signed_invitations": len(invitations),
        "wrong_chime_blocked": True,
        "declined_join_blocked": True,
        "quotes_pence": [28, 27],
        "selected_pence": 27,
        "verified_approvals_per_household": 3,
        "fee_rule": "weighted",
        "shares_pence": fees,
        "collection_after_booking_expiry": True,
        "stock_after_booking": before,
        "stock_after_pickup": final,
        "conflicting_count_rejected": True,
        "tampered_handoff_rejected": True,
        "cancelled_before_saving": True,
        "recovery": {
            "relay_restarted": True,
            "restored_identical_handoffs": len(paths),
            "restored_identical_receipts": len(receipts),
            "supplier_bookings": 1,
            "household_retries_without_duplicates": len(saved),
        },
        "masked_reconciliation": {
            "status": "matched",
            "members": len(saved),
            "board_messages": 6,
            "collected": result["collected"],
            "same_transcript": True,
            "replayed_count_unchanged": True,
        },
        "offline_outcomes_recalled": len(previews),
        "received_units": received,
        "net_vs_30p_pence": gains,
        "local_followup": {
            "target_days_from_initial_count": 15,
            "units": [r[0] for r in next_round],
            "cap_before_replay_pence": [r[1] for r in next_round],
            "cap_after_replay_pence": [r[2] for r in next_round],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare with the published report")
    parser.add_argument(
        "--window", type=int, default=45, help="seconds for booking before pickup"
    )
    args = parser.parse_args()
    if not 15 <= args.window <= 600:
        parser.error("Use a booking window between 15 and 600 seconds.")
    with TemporaryDirectory(prefix="humanai-collection-") as folder:
        report = verify(Path(folder), args.window)
    if args.check:
        _require(report == _json(_REFERENCE), "Private collection rehearsal results changed.")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
