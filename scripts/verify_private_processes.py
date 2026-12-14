"""Run a synthetic private pickup with one real CLI process per role.

The test harness controls every temporary directory so it can verify local
evidence and compare the separate exchanges. A deployment needs independent
access controls. No retailer, purchase or payment is involved.
"""

import argparse
import json
import sqlite3
import subprocess
import sys
import wave
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

import numpy as np
from aitwin import intentions
from aitwin.capture import encode_episode
from aitwin.vault import Vault, VaultError
from PIL import Image, ImageDraw
from verify_agent_exchange import _ITEM, _json, _new_role, _require, _write
from verify_pickup import _UNITS, _VAULT_PASSPHRASE, _inventory

from humanai_coordination import buyer, ledger, market, private_case, private_sum
from humanai_coordination.messages import decode_message, message_id, verify_message

_STEPS = ("JOIN", "VOTE", "APPROVE")
_EXTRA = (0, 0, 31)
_CLI = (sys.executable, "-m", "humanai_coordination.private_cli")
_ROLE = ("--round", "round.json", "--key", "identity.key", "--timeout", "90")
_PUBLIC = {"request", "quote", "reservation", "receipt"}
_FIELDS = {
    "demand-enrollment": {"public_key", "context"},
    "masked-demand": {"transcript", "masked"},
    "masked-vote": {"context", "slots"},
    "demand-commitment": {"quote_id", "comparison_minor", "commitment", "fee_rule"},
    "approval": {"proposal_id", "plan_id", "offer_id"},
}
_REFERENCE = Path(__file__).resolve().parents[1] / "research" / "private-processes.json"


def _reminder(directory):
    """Teach a cupboard and chime, then change both the image and the sound."""
    for name, offset in [("train", 0), ("probe", 1)]:
        with Image.new("RGB", (128, 128), (38, 64, 53)) as image:
            draw = ImageDraw.Draw(image)
            for x in range(3):
                for y in range(4):
                    left, top = 4 + x * 40 + offset, 4 + y * 30
                    draw.rectangle((left, top, left + 34, top + 24), fill=(198, 174, 139))
            image.save(directory / f"{name}.png")
    for name, hz in [("train", 250), ("probe", 275), ("wrong", 1250)]:
        tone = 6000 * np.sin(np.arange(4000) * 2 * np.pi * hz / 8000)
        with wave.open(str(directory / f"{name}.wav"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(tone.astype("<i2").tobytes())
    with Vault.open(directory / "inventory.vault", _VAULT_PASSPHRASE) as vault:
        row = encode_episode(
            directory / "train.png",
            directory / "train.wav",
            visual_memory=True,
            audio_memory=True,
        )
        source = vault.add({**row, "uses": ["recall"]})
        options = dict(
            targets=[source], mode="paired", text="Check the diaper supply by the cupboard"
        )
        plan = intentions.plan(vault, **options)
        return intentions.save(vault, confirm=plan["preview_id"], **options)


def _setup(root):
    board, store = root / "board", root / "store"
    for channel in (board, store):
        channel.mkdir(mode=0o700)
    hub, shop = root / "coordinator", root / "supplier"
    owners = [root / f"buyer-{n}" for n in range(1, 4)]
    coordinator, supplier = _new_role(hub), _new_role(shop)
    keys = tuple(_new_role(directory) for directory in owners)
    now = int(time())
    role = market.Round(
        **_ITEM,
        round_id="masked-trip",
        expires_at=now + 600,
        coordinator=coordinator,
        buyers=keys,
        suppliers=(supplier,),
        approval_keys=keys,
        pickup=market.Pickup("market", now + 720, now + 3600, 1),
        pool=market.CostPool(90, 6),
    )
    _write(hub / "round.json", role.to_dict())
    _write(shop / "round.json", replace(role, buyers=(), pool=None).to_dict())
    _write(
        shop / "supply.json",
        {
            **_ITEM,
            "stock": 100,
            "unit_cost_minor": 19,
            "minimum_margin_minor": 4,
            "tiers": [
                {"minimum_quantity": 12, "unit_minor": 29},
                {"minimum_quantity": 60, "unit_minor": 25},
            ],
            "pickup_floor": {
                "outside_surplus_minor": 390,
                "handling_minor": 110,
                "minimum_gain_minor": 1,
                "shortfall_units": 6,
            },
        },
    )
    day = datetime.fromtimestamp(now, UTC).date()
    for folder, key, units, extra in zip(owners, keys, _UNITS, _EXTRA, strict=True):
        _write(folder / "round.json", replace(role, buyers=(key,)).to_dict())
        _write(
            folder / "policy.json",
            dict(
                ids=_inventory(folder, units, day),
                target_days=9,
                pack_size=6,
                max_unit_minor=29,
                reference_unit_minor=30,
                extra_pickup_minor=extra,
                minimum_gain_minor=1,
            ),
        )
    task = _reminder(owners[-1])
    shared = ["--board", str(board), "--comparison-minor", "29"]
    seller = ["--store", str(store)]
    jobs = {
        shop: ["supplier", *_ROLE, *seller, "--ledger", "stock.db", "--supply", "supply.json"],
        hub: ["coordinator", *_ROLE, *shared, *seller],
    }
    for folder in owners:
        jobs[folder] = [
            "owner",
            *_ROLE,
            *shared,
            "--vault",
            "inventory.vault",
            "--policy",
            "policy.json",
            "--password-stdin",
            "--evidence",
            "local",
        ]
    jobs[owners[-1]].extend(["--reminder", task, "--image", "probe.png", "--audio", "probe.wav"])
    return role, jobs, owners


def _controls(root, folder, args):
    """Neither a failed cue nor a matching cue without consent should publish anything."""
    for clip, reason in [("wrong.wav", "did not match"), ("probe.wav", "Stopped by the owner")]:
        test = [*args[:-1], clip]
        reply = subprocess.run(
            [*_CLI, *test],
            cwd=folder,
            capture_output=True,
            input=f"{_VAULT_PASSPHRASE}\nSTOP\n",
            encoding="utf-8",
            timeout=45,
            check=False,
        )
        _require(
            reply.returncode == 1 and reason in reply.stderr and not reply.stdout,
            f"Unexpected response for {clip}: {reply.stderr}",
        )
        _require(
            not (folder / "local").exists()
            and not any((root / "board").iterdir())
            and not any((root / "store").iterdir()),
            "Disclosure before enrollment consent.",
        )


def _stop(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    if process.stdin and not process.stdin.closed:
        process.stdin.close()


def _answer(process, token):
    """Prompt only when the household process is ready for a specific decision."""
    for raw in process.stderr:
        line = raw.decode("utf-8", errors="replace")
        sys.stderr.write(line.rstrip("\r\n") + "\n")
        sys.stderr.flush()
        if f"Type {token} to proceed." in line:
            return sys.stdin.readline().strip()
    raise RuntimeError(f"The owner exited before the {token} decision.")


def _run(jobs, participant):
    """Capture signed reports in memory. Show only the live participant's prompts."""
    with ExitStack() as stack:
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(jobs)))
        pending = {}
        for folder, args in jobs.items():
            process = subprocess.Popen(
                [*_CLI, *args],
                cwd=folder,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE,
            )
            stack.callback(_stop, process)
            data = None
            if participant == folder:
                process.stdin.write(f"{_VAULT_PASSPHRASE}\n".encode())
                process.stdin.flush()
                for token in _STEPS:
                    line = _answer(process, token)
                    process.stdin.write((line + "\n").encode())
                    process.stdin.flush()
                    if line != token:
                        _, error = process.communicate(timeout=45)
                        _require(
                            process.returncode == 1 and b"Stopped by the owner" in error,
                            "The owner did not stop.",
                        )
                        return None
            elif args[0] == "owner":
                data = "\n".join((_VAULT_PASSPHRASE, *_STEPS, "")).encode()
            future = pool.submit(process.communicate, data, timeout=120)
            pending[future] = (folder, process)
        reports = {}
        for future in as_completed(pending, timeout=120):
            folder, process = pending[future]
            output, error = future.result()
            if process.returncode:
                detail = error.decode("utf-8", errors="replace")
                raise RuntimeError(
                    f"Process {folder.name} exited {process.returncode}. {detail[-1200:]}"
                )
            reports[folder] = json.loads(output)
        return reports


def _signed(path):
    return verify_message(decode_message(path.read_bytes()))


def _exchange(channel, role, *, store=False):
    """Check every shared file, including nested supplier exchanges."""
    rows = defaultdict(list)
    for path in sorted(channel.rglob("*")):
        if path.is_dir():
            continue
        row = _signed(path)
        kind = row["kind"]
        payload = row["payload"]
        expected = channel / role.suppliers[0] if store else channel
        _require(
            row["round_id"] == role.round_id
            and path == expected / f"{kind}.{row['sender']}.json",
            "Unexpected exchange path or round.",
        )
        if kind in _PUBLIC:
            _require(payload.get("quantity") == 72, "A public message used an individual count.")
        else:
            _require(
                not store
                and kind in _FIELDS
                and set(payload) == _FIELDS[kind]
                and row["sender"] in role.approval_keys,
                "Unexpected private message or fields.",
            )
        rows[kind].append(row)
    expected = {k: 1 for k in _PUBLIC}
    if not store:
        expected.update({k: 3 for k in _FIELDS})
    _require({k: len(v) for k, v in rows.items()} == expected, "Unexpected exchange contents.")
    return rows


def _inspect(root, role, reports):
    board = _exchange(root / "board", role)
    store = _exchange(root / "store", role, store=True)
    _require(all(board[k] == store[k] for k in _PUBLIC), "Shop and household messages differ.")
    total = private_sum.total(role, 29, board["demand-enrollment"], board["masked-demand"])
    request = store["request"][0]
    quote = store["quote"][0]
    _require(
        total == 72 and market._quote(role, request, quote)["unit_minor"] == 27,
        "The masked aggregate or price changed.",
    )
    slots = [row["payload"]["slots"] for row in board["masked-vote"]]
    unanimous = [
        sum(int(value, 16) for value in col) % (1 << 128) == 0 for col in zip(*slots, strict=True)
    ]
    _require(unanimous == [False, True, True], "Unexpected masked vote totals.")
    order = store["reservation"][0]
    receipt = store["receipt"][0]
    claims = ledger.verify_receipt(role, order, receipt)
    _require(
        claims["quantity"] == 72
        and claims["request_id"] == message_id(request)
        and claims["quote_id"] == message_id(quote),
        "Receipt is for a different offer.",
    )
    for name in ("coordinator", "supplier"):
        report = reports[root / name]
        _require(
            report["phase"] == "reserved"
            and report["quantity"] == 72
            and report["receipt_id"] == message_id(receipt),
            "Unexpected group receipt.",
        )
        if name == "coordinator":
            _require(report["fee_rule"] == "weighted", "Coordinator selected the wrong fee.")
    return board


def _case(directory):
    """Read signed evidence and check for known plaintext in all case files."""
    with Vault.open(directory / "order.vault", _VAULT_PASSPHRASE) as vault:
        role, need, proposal, approval = private_case.decision(vault)
        invitation, request, proof = private_case.evidence(vault)
        _require(
            (role, need) == (invitation, request), "The case contains conflicting decisions."
        )
    messages = (need, proposal, approval, proof)
    markers = (
        _VAULT_PASSPHRASE.encode(),
        b"reference_unit_minor",
        b"extra_pickup_minor",
        b"masked-trip",
        *(item["signature"].encode() for item in messages),
    )
    for path in directory.iterdir():
        _require(
            path.is_file()
            and not path.is_symlink()
            and path.name
            in {"order.vault", "order.vault-shm", "order.vault-wal", "order.vault-journal"},
            "Unexpected file in the encrypted evidence directory.",
        )
        raw = path.read_bytes()
        _require(not any(marker in raw for marker in markers), "Readable evidence reached disk.")
    return role, *messages


def _owner(folder, board, quantity, extra, original, case):
    role, need, proposal, approval, proof = case
    _require(role == market.Round.from_dict(_json(folder / "round.json")), "Wrong invitation.")
    report = buyer.inspect_update(role, need, proof)
    result = proof["payload"]["result"]
    _require(
        report == original
        and report["phase"] == "reserved"
        and report["verified_approvals"] == 3
        and report["group_quantity"] == 72,
        "The local proof differs from the owner's signed decision.",
    )
    _require(
        result["proposal"] == proposal
        and result["approval"] == approval
        and result["proposal"]["payload"]["request"] == board["request"][0]
        and result["proposal"]["payload"]["quote"] == board["quote"][0]
        and result["approval"] in board["approval"]
        and result["reservation"] == board["reservation"][0]
        and result["receipt"] == board["receipt"][0],
        "The private proof and shared evidence disagree.",
    )
    terms = report["terms"]
    _require(
        terms["quantity"] == quantity
        and terms["fee_rule"] == "weighted"
        and terms["unit_minor"] == 27
        and terms["comparison_minor"] == 29
        and need["payload"]["reference_unit_minor"] == 30,
        "Unexpected household terms.",
    )
    pool = terms["pool"]
    return pool["share_minor"], pool["minimum_saving_minor"] - extra


def _booked(root):
    path = root / "supplier" / "stock.db"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reservations'"
        ).fetchone():
            return []
        return db.execute("SELECT quantity,receipt FROM reservations").fetchall()


def _signed_bytes(case):
    return tuple(
        json.dumps(verify_message(item), sort_keys=True, separators=(",", ":")).encode()
        for item in case[1:]
    )


def _recover(root, role, cases, reports):
    """Recover both missing shared receipts and three interrupted private decisions."""
    supplier = role.suppliers[0]
    shop, hub = root / "supplier", root / "coordinator"
    ledger_path = shop / "stock.db"
    before = ledger_path.read_bytes()
    store = ["--store", str(root / "store")]
    board = ["--board", str(root / "board")]
    receipt = f"receipt.{supplier}.json"
    steps = [
        (
            shop,
            ["supplier", *_ROLE, *store, "--ledger", "stock.db", "--recover-receipt"],
            root / "store" / supplier / receipt,
        ),
        (
            hub,
            ["coordinator", *_ROLE, *board, *store, "--recover-receipt"],
            root / "board" / receipt,
        ),
    ]
    originals = {}
    for index, (folder, _, path) in enumerate(steps):
        _require(path.resolve().is_relative_to(root.resolve()), "Expected a disposable receipt.")
        originals[folder] = path.read_bytes()
        path.rename(root / f"interrupted-{index}.json")
    for folder, case in cases.items():
        path = folder / "interrupted"
        path.mkdir(mode=0o700)
        with Vault.create(path / "order.vault", _VAULT_PASSPHRASE) as vault:
            private_case.prepare(vault, *case[:4])
        originals[folder] = _signed_bytes(case)
        args = ["recover", *_ROLE, *board, "--evidence", path.name, "--password-stdin"]
        steps.append((folder, args, path))
    for _ in range(2):
        for folder, args, path in steps:
            reply = subprocess.run(
                [*_CLI, *args],
                cwd=folder,
                input=f"{_VAULT_PASSPHRASE}\n" if folder in cases else "",
                capture_output=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            _require(
                reply.returncode == 0,
                f"Receipt recovery failed for {folder.name}. {reply.stderr}",
            )
            result = json.loads(reply.stdout)
            if folder in cases:
                recovered = _case(path)
                _require(
                    recovered[0] == cases[folder][0]
                    and (path / "order.vault").read_bytes()
                    != (folder / "local" / "order.vault").read_bytes()
                    and result == reports[folder],
                    "Recovered case, encryption or local report differs from expectations.",
                )
                actual = _signed_bytes(recovered)
            else:
                actual = path.read_bytes()
            _require(
                actual == originals[folder]
                and result["receipt_id"] == reports[folder]["receipt_id"],
                "A restarted agent changed the signed evidence.",
            )
        _require(ledger_path.read_bytes() == before, "Recovery changed the stock ledger.")


def verify(root, interactive=False):
    role, jobs, owners = _setup(root)
    active = owners[-1]
    _controls(root, active, jobs[active])
    if interactive:
        print(
            "You represent the third synthetic household. The agents use disposable local files. No money moves. Complete all three decisions within 90 seconds. Any other answer ends the practice.",
            file=sys.stderr,
            flush=True,
        )
    inputs = {folder: set(folder.iterdir()) for folder in owners}
    reports = _run(jobs, active if interactive else None)
    if reports is None:
        _require(not _booked(root), "A declined practice reserved inventory.")
        return {"synthetic": True, "phase": "stopped", "booked_units": 0}
    board = _inspect(root, role, reports)
    cases = {}
    for folder in owners:
        _require(
            set(folder.iterdir()) == inputs[folder] | {folder / "local"},
            "Unexpected files beside the owner's input fixtures and private case.",
        )
        directory = folder / "local"
        try:
            with Vault.open(directory / "order.vault", "wrong synthetic passphrase"):
                raise AssertionError("An incorrect passphrase opened the order.")
        except VaultError:
            pass
        cases[folder] = _case(directory)
    _recover(root, role, cases, reports)
    _require(_inspect(root, role, reports) == board, "Recovery altered the shared transcript.")
    records = _booked(root)
    _require(
        len(records) == 1
        and records[0][0] == 72
        and decode_message(records[0][1]) == board["receipt"][0],
        "Expected one matching ledger entry.",
    )
    fees, gains = zip(
        *(
            _owner(folder, board, q, cost, reports[folder], cases[folder])
            for folder, q, cost in zip(owners, _UNITS, _EXTRA, strict=True)
        ),
        strict=True,
    )
    _require(fees == (30, 24, 36) and gains == (24, 12, 5), "Unexpected private charge or gain.")
    return {
        "protocol": "private-pickup-processes-v1",
        "synthetic": True,
        "phase": "reserved",
        "concurrent_roles": len(jobs),
        "owner_vaults": len(owners),
        "encrypted_order_vaults": len(cases),
        "wrong_order_passphrase_rejected": True,
        "plaintext_evidence_markers_found": False,
        "wrong_sound_blocked_before_join": True,
        "owner_decline_blocked_before_join": True,
        "matched_paired_reminder": True,
        "quantity": records[0][0],
        "unit_minor": 27,
        "public_comparison_minor": 29,
        "synthetic_household_quantities": list(_UNITS),
        "private_comparison_minor": 30,
        "personal_costs_minor": list(_EXTRA),
        "fee_rule": "weighted",
        "unanimous_support": {"benchmark": False, "weighted": True, "equal": True},
        "shares_minor": list(fees),
        "minimum_net_savings_minor": list(gains),
        "verified_approvals_per_owner": 3,
        "board_message_counts": {name: len(board[name]) for name in sorted(board)},
        "store_message_types": sorted(_PUBLIC),
        "ledger_entries": len(records),
        "receipt_recovery": {
            "restarted_roles": len(jobs),
            "identical_receipts": True,
            "recovered_decisions_without_proof": len(cases),
            "identical_signed_messages": True,
            "distinct_encrypted_files": True,
            "idempotent_retry": True,
            "unchanged_stock_ledger": True,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="compare with the published synthetic report"
    )
    mode.add_argument(
        "--interactive", action="store_true", help="make one owner's three decisions"
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-private-") as root:
        report = verify(Path(root), args.interactive)
    if args.check:
        _require(report == _json(_REFERENCE), "Private process rehearsal results changed.")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
