"""Run three buyers, one shop and a coordinator in separate Linux containers.

The trusted host creates synthetic credentials and verifies all evidence. Each
container sees one role's private files and the same read-only application.
Only the coordinator holds the relay directories. No port is published.
After booking expires the shop signs a group count. Each household saves
its own synthetic outcome and opts into a check of the masked total.
Use a non-root Linux x86-64 account with access to a local Docker Engine.
"""

import argparse
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time

import verify_private_processes as demo
from aitwin.vault import Vault
from verify_agent_exchange import _json, _require, _transfer

from humanai_coordination import (
    count_mask,
    handoff,
    ledger,
    market,
    outcomes,
    private_case,
    private_channels,
    private_invite,
    private_reconcile,
    transport,
)
from humanai_coordination.messages import Identity, _canonical, decode_message, message_id

_ROOT = Path(__file__).resolve().parents[1]
_REFERENCE = _ROOT / "research" / "private-isolation.json"
_IMAGE = "python:3.12-slim"
_HOST = "coordinator"
_BOARD, _STORE = 8765, 8766
_RECEIVED = (24, 18, 24)
_RELAY = (
    "python",
    "-m",
    "humanai_coordination.private_relay",
    "--round",
    "round.json",
    "--key",
    "identity.key",
    "--board",
    "board",
    "--store",
    "store",
    "--tls",
    "tls",
    "--host",
    "0.0.0.0",
    "--board-port",
    str(_BOARD),
    "--store-port",
    str(_STORE),
)
_PROBE = """
import json, os
from pathlib import Path
print(json.dumps({
    "uid": os.geteuid(),
    "roles": os.listdir("/roles"),
    "configs": sorted(str(p) for p in Path(".").rglob("*")
                      if p.suffix in (".json", ".pem", ".crt", ".cer", ".der", ".key")),
    "namespaces": {k: os.readlink("/proc/self/ns/"+k) for k in ("mnt","net","pid")},
    "visible": [name for name in ("board","store","tls/server.key","identity.key",
        "inventory.vault","policy.json","local/order.vault","stock.db","supply.json",
        "local/check.json","local/check.json.sent")
        if Path(name).exists()],
}))
"""


def _app(root):
    """Resolve only the locked runtime, the Twin group and the built wheel."""
    app = root / "app"
    lock = root / "requirements.txt"

    def uv(*args):
        subprocess.run(
            ["uv", *args], cwd=_ROOT, check=True, timeout=300, stdout=subprocess.DEVNULL
        )

    uv(
        "export",
        "--locked",
        "--no-dev",
        "--group",
        "twin",
        "--no-emit-project",
        "--no-header",
        "--no-annotate",
        "--output-file",
        lock,
    )
    uv("build", "--wheel", "--out-dir", root / "wheels")
    (wheel,) = (root / "wheels").glob("*.whl")
    with lock.open("a", encoding="utf-8") as out:
        out.write(
            f"\n{wheel.as_uri()} --hash=sha256:{hashlib.sha256(wheel.read_bytes()).hexdigest()}\n"
        )
    uv(
        "pip",
        "install",
        "--target",
        app,
        "--link-mode",
        "copy",
        "--require-hashes",
        "--only-binary",
        ":all:",
        "--python-version",
        "3.12",
        "--python-platform",
        "x86_64-manylinux_2_28",
        "-r",
        lock,
    )
    return app


def _setup(root, window=75):
    role, jobs, owners = demo._setup(root)
    hub = root / "coordinator"
    transport.certificate(hub / "tls", _HOST)
    expires = int(time()) + window
    role = replace(
        role,
        expires_at=expires,
        pickup=replace(role.pickup, starts_at=expires + 1, ends_at=expires + 3600),
    )
    (hub / "round.json").write_text(json.dumps(role.to_dict()), encoding="utf-8")
    for channel in ("board", "store"):
        (root / channel).rename(hub / channel)
        jobs[hub][jobs[hub].index("--" + channel) + 1] = channel
    # The trusted host distributes each file and an independent public key.
    # Each client receives only its signed invitation as the source of terms.
    issued = root / "issued"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "humanai_coordination.private_invite",
            "issue",
            "--round",
            "round.json",
            "--key",
            "identity.key",
            "--certificate",
            "tls/public.pem",
            "--host",
            _HOST,
            "--board-port",
            str(_BOARD),
            "--store-port",
            str(_STORE),
            "--comparison-minor",
            "29",
            "--output",
            str(issued),
        ],
        cwd=hub,
        stdout=subprocess.PIPE,
        check=True,
        timeout=45,
    )
    _require(json.loads(result.stdout)["files"] == 4, "Expected four signed invitations.")
    secrets_by_home = {}
    for folder, args in jobs.items():
        if folder == hub:
            continue
        if folder in owners:
            # Replace the fixture password before granting the role access.
            password = secrets.token_hex(32)
            secrets_by_home[folder] = password
            path = folder / "inventory.vault"
            with Vault.open(path, demo._VAULT_PASSPHRASE) as vault:
                vault.rekey(folder / "new.vault", password)
            (folder / "new.vault").replace(path)
        key = Identity.load(folder / "identity.key").public_key
        _transfer(issued / f"{key}.json", folder, "invite.json")
        (folder / "round.json").unlink()
        for flag in ("--round", "--board", "--store", "--comparison-minor"):
            if flag in args:
                index = args.index(flag)
                del args[index : index + 2]
        args.extend(["--invite", "invite.json", "--coordinator", role.coordinator])
    _require(len(set(secrets_by_home.values())) == 3, "Expected distinct vault credentials.")
    return role, jobs, secrets_by_home


def _docker(*args, data=None, timeout=180):
    reply = subprocess.run(
        ["docker", *args],
        input=data,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    if reply.returncode:
        raise RuntimeError(f"Docker {args[0]} failed. {reply.stderr[-1500:]}")
    return reply.stdout.strip()


def _start(stack, network, app, folder):
    # The relay and coordinator can read the same exchange. Other agents
    # have only their own role mount. App dependencies predate the fixtures.
    target = "/roles/" + folder.name
    service = (
        _RELAY
        if folder.name == "coordinator"
        else ("python", "-c", "import time; time.sleep(600)")
    )
    container = _docker(
        "run",
        "--detach",
        "--init",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--network",
        network,
        "--network-alias",
        folder.name,
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=64m",
        "--mount",
        f"type=bind,src={app},dst=/app,readonly",
        "--mount",
        f"type=bind,src={folder},dst={target}",
        "--workdir",
        target,
        "--env",
        "PYTHONPATH=/app",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "OPENBLAS_NUM_THREADS=1",
        _IMAGE,
        *service,
    )
    stack.callback(_docker, "rm", "--force", container)
    return container


def _ready(hub):
    deadline = monotonic() + 30
    while monotonic() < deadline:
        output = _docker("logs", hub)
        if output:
            _require(
                json.loads(output.splitlines()[0])
                == dict(host="0.0.0.0", board_port=_BOARD, store_port=_STORE),
                "Unexpected relay listeners.",
            )
            return
        if _docker("inspect", "--format", "{{.State.Running}}", hub) != "true":
            raise RuntimeError("The isolated relay stopped before reporting its ports.")
        sleep(0.1)
    raise TimeoutError("The isolated relay did not start.")


def _inspect_isolation(network, app, containers):
    (topology,) = json.loads(_docker("network", "inspect", network))
    _require(
        topology["Internal"] and set(topology["Containers"]) == set(containers.values()),
        "Expected a private network containing just the five roles.",
    )
    namespaces = {"mnt": set(), "net": set(), "pid": set()}
    published = 0
    private_mounts = set()
    for folder, container in containers.items():
        (info,) = json.loads(_docker("inspect", container))
        binds = {
            (m["Source"], m["Destination"], m["RW"])
            for m in info["Mounts"]
            if m["Type"] == "bind"
        }
        _require(
            binds == {(str(app), "/app", False), (str(folder), "/roles/" + folder.name, True)}
            and info["HostConfig"]["ReadonlyRootfs"]
            and not info["NetworkSettings"]["Ports"],
            "Unexpected mounts or published ports.",
        )
        published += len(info["NetworkSettings"]["Ports"] or {})
        private_mounts.add(sum(writable for _, _, writable in binds))
        view = json.loads(_docker("exec", container, "python", "-c", _PROBE))
        intended = {"identity.key"}
        if folder.name == "coordinator":
            intended.update(("board", "store", "tls/server.key"))
        elif folder.name == "supplier":
            intended.update(("stock.db", "supply.json"))
        else:
            intended.update(
                (
                    "inventory.vault",
                    "policy.json",
                    "local/order.vault",
                    "local/check.json",
                    "local/check.json.sent",
                )
            )
        _require(
            view["uid"] != 0
            and view["roles"] == [folder.name]
            and set(view["visible"]) == intended,
            "Check the private role boundary.",
        )
        if folder.name != "coordinator":
            expected = (
                ["supply.json"]
                if folder.name == "supplier"
                else ["local/check.json", "policy.json"]
            )
            _require(
                view["configs"] == ["identity.key", "invite.json", *expected],
                "Unexpected client configuration.",
            )
        for name, ids in namespaces.items():
            ids.add(view["namespaces"][name])
    isolated = all(len(ids) == 5 for ids in namespaces.values())
    _require(isolated, "Expected five distinct namespaces of each type.")
    (private_count,) = private_mounts
    return {
        "distinct_mount_pid_and_network_namespaces": isolated,
        "internal_network": topology["Internal"],
        "published_ports": published,
        "private_role_mounts_per_container": private_count,
    }


def _execute(container, args, answers=()):
    data = "".join(f"{line}\n" for line in answers)
    return json.loads(
        _docker(
            "exec",
            "-i",
            container,
            "python",
            "-m",
            "humanai_coordination.private_cli",
            *args,
            data=data,
        )
    )


def _files(hub):
    return {
        path: path.read_bytes()
        for name in ("board", "store")
        for path in (hub / name).rglob("*")
        if path.is_file()
    }


@dataclass(frozen=True)
class _Run:
    reports: dict[Path, dict]
    board: dict[str, list[dict]]
    booking_files: dict[Path, bytes]
    final: dict
    saved: dict[Path, str]
    check: dict


def _exercise(root, role, jobs, passwords, containers):
    """Use only CLI processes inside the role containers for all decisions."""
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        pending = {
            pool.submit(
                _execute,
                containers[folder],
                args,
                (passwords[folder], *demo._STEPS) if folder in passwords else (),
            ): folder
            for folder, args in jobs.items()
        }
        reports = {pending[f]: f.result() for f in as_completed(pending)}
    hub, shop = root / "coordinator", root / "supplier"
    # The common verifier expects report keys relative to the parent of both exchanges.
    board = demo._inspect(hub, role, {hub / folder.name: row for folder, row in reports.items()})
    snapshot = _files(hub)
    client = [
        "--key",
        "identity.key",
        "--invite",
        "invite.json",
        "--coordinator",
        role.coordinator,
        "--timeout",
        "90",
    ]
    sleep(max(0, role.pickup.starts_at - time()))
    final = _execute(
        containers[shop],
        [
            "supplier",
            *client,
            "--ledger",
            "stock.db",
            "--collected",
            str(sum(_RECEIVED)),
            "--confirm-receipt",
            reports[shop]["receipt_id"],
        ],
    )
    forwarded = _execute(
        containers[hub],
        ["coordinator", *demo._ROLE, "--board", "board", "--store", "store", "--relay-handoff"],
    )
    _require(
        final == forwarded
        and final["phase"] == "collected"
        and final["collected"] == 66
        and final["released"] == 6
        and role.expires_at < role.pickup.starts_at <= final["recorded_at"] < role.pickup.ends_at,
        "The supplier and coordinator disagree about the pickup.",
    )
    observed = datetime.fromtimestamp(final["recorded_at"], UTC)
    vault = ["--vault", "inventory.vault", "--password-stdin"]

    def record(folder, received, travel):
        terms = reports[folder]["terms"]
        expense = terms["pool"]["share_minor"] + travel
        password = passwords[folder]
        with Vault.open(folder / "inventory.vault", password) as inventory:
            latest = inventory.get(_json(folder / "policy.json")["ids"][-1])
        elapsed = (observed.date() - datetime.fromisoformat(latest["occurred_at"]).date()).days
        _require(elapsed in (0, 1), "Unexpected inventory date.")
        on_hand = received + (3 - elapsed) * (terms["quantity"] // 6)
        result = _execute(
            containers[folder],
            ["record", *client, *vault, "--evidence", "local"],
            [
                password,
                observed.isoformat(),
                received,
                received * terms["unit_minor"],
                expense,
                on_hand,
                0,
                "SAVE",
                password,
            ],
        )
        _require(result["inserted"] is True, "Expected a new household outcome.")
        return result["id"]

    def reconcile(folder):
        return _execute(
            containers[folder],
            [
                "reconcile",
                *client,
                *vault,
                "--id",
                saved[folder],
                "--session",
                "local/check.json",
            ],
            [passwords[folder], "ENROLL", "SHARE"],
        )

    with ThreadPoolExecutor(max_workers=len(passwords)) as pool:
        ids = pool.map(record, passwords, _RECEIVED, demo._EXTRA)
        saved = dict(zip(passwords, ids, strict=True))
        checks = list(pool.map(reconcile, passwords))
    check = checks[0]
    _require(
        all(row == check for row in checks)
        and check["status"] == "matched"
        and check["members"] == len(passwords)
        and check["collected"] == final["collected"]
        and check["handoff_id"] == final["handoff_id"]
        and market._key(check["transcript_id"]) != market._key(check["roster_id"]),
        "The households did not agree on a single collection transcript.",
    )
    return _Run(reports, board, snapshot, final, saved, check)


def _check_exchange(root, role, run):
    """Reverify the exact change to both exchanges after collection."""
    hub = root / "coordinator"
    board, final, check = run.board, run.final, run.check
    seller = role.suppliers[0]
    expected = run.booking_files.copy()

    def added(folder, kind, key):
        path = folder / f"{kind}.{key}.json"
        row = demo._signed(path)
        expected[path] = path.read_bytes()
        return row

    statement = added(hub / "board", "handoff", seller)
    totals = handoff.verify(role, board["reservation"][0], board["receipt"][0], statement)
    stored = ledger.recover_handoff(
        replace(role, buyers=(), pool=None),
        seller,
        board["reservation"][0],
        root / "supplier" / "stock.db",
    )
    _require(
        added(hub / "store" / seller, "handoff", seller) == statement == stored
        and final == dict(phase="collected", handoff_id=message_id(statement), **totals),
        "The exchange contains a different signed handoff.",
    )
    keys, values = [], []
    transcript = {"collection-key": [], "collection-count": []}
    for key in role.approval_keys:
        for kind, ids in transcript.items():
            row = added(hub / "board", kind, key)
            data = market._read(role, row, kind, (key,), None)
            private_channels.household_fields(row)
            ids.append(message_id(row))
            _require(data["handoff_id"] == final["handoff_id"], "Wrong collection.")
            if kind == "collection-key":
                keys.append(data["mask_key"])
            else:
                _require(
                    data["mask_key"] == keys[-1] and data["roster_id"] == check["roster_id"],
                    "A count belongs to another participant or roster.",
                )
                values.append(data["value"])
    signed_ids = transcript["collection-key"] + transcript["collection-count"]
    digest = hashlib.sha256(private_reconcile._DOMAIN + _canonical(signed_ids)).hexdigest()
    _require(
        _files(hub) == expected
        and digest == check["transcript_id"]
        and count_mask.roster_id(final["handoff_id"], keys) == check["roster_id"]
        and count_mask.matches(values, totals["collected"]),
        "Unexpected shared files or masked total.",
    )
    return totals


def _evidence(root, role, passwords, run):
    reports, board = run.reports, run.board
    totals = _check_exchange(root, role, run)
    # Reconstruct comparison templates only after the role containers have exited.
    recipients = set()
    for folder in (*passwords, root / "supplier"):
        key = Identity.load(folder / "identity.key").public_key
        expected = (root / "issued" / f"{key}.json").read_bytes()
        _require((folder / "invite.json").read_bytes() == expected, "Changed invitation.")
        recipients.add(key)
        invitation = private_invite.inspect(decode_message(expected), role.coordinator, key)
        (folder / "round.json").write_text(
            json.dumps(invitation.role.to_dict()), encoding="utf-8"
        )
    _require(recipients == set(role.approval_keys + role.suppliers), "Unexpected recipients.")
    rows = demo._booked(root)
    _require(
        len(rows) == 1 and rows[0][0] == 72 and decode_message(rows[0][1]) == board["receipt"][0],
        "Expected one matching booking.",
    )
    for folder, quantity, extra, received in zip(
        passwords, demo._UNITS, demo._EXTRA, _RECEIVED, strict=True
    ):
        with Vault.open(folder / "local" / "order.vault", passwords[folder]) as case:
            decision = private_case.decision(case)
            invitation, request, proof = private_case.evidence(case)
            _require(decision[:2] == (invitation, request), "Inconsistent local decision.")
            demo._owner(folder, board, quantity, extra, reports[folder], (*decision, proof))
        with Vault.open(folder / "inventory.vault", passwords[folder]) as inventory:
            local = outcomes.read(inventory.get(run.saved[folder]))
            _require(
                local["handoff"] == totals
                and local["received"] == received
                and local["paid_minor"] == received * 27
                and local["extra_minor"]
                == reports[folder]["terms"]["pool"]["share_minor"] + extra,
                "A household did not retain its own signed pickup evidence.",
            )
    return {
        "protocol": "private-isolation-v2",
        "synthetic": True,
        "roles": len(reports),
        "signed_client_invitations": len(recipients),
        "separate_vault_passwords": len(passwords),
        "household_board_messages": len(list((root / "coordinator" / "board").glob("*.json"))),
        "supplier_messages": len(list((root / "coordinator" / "store").glob("*/*.json"))),
        "verified_owner_receipts": len(passwords),
        "ledger_entries": len(rows),
        "quantity": rows[0][0],
        "unit_minor": board["quote"][0]["payload"]["unit_minor"],
        "fee_rule": reports[root / "coordinator"]["fee_rule"],
        "collected_after_booking_expiry": totals["recorded_at"] > role.expires_at,
        "collected": totals["collected"],
        "released": totals["released"],
        "verified_local_outcomes": len(run.saved),
        "masked_reconciliation": run.check["status"],
        "identical_household_transcripts": True,
    }


def verify(root):
    app = _app(root)
    _docker("pull", _IMAGE)
    role, jobs, passwords = _setup(root)
    network = "humanai-" + secrets.token_hex(10)
    with ExitStack() as stack:
        network_id = _docker("network", "create", "--internal", network)
        stack.callback(_docker, "network", "rm", network_id)
        containers = {folder: _start(stack, network, app, folder) for folder in jobs}
        _ready(containers[root / "coordinator"])
        exercise = _exercise(root, role, jobs, passwords, containers)
        isolation = _inspect_isolation(network, app, containers)
    return {**_evidence(root, role, passwords, exercise), **isolation}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.getuid() == 0:
        parser.error("Use a non-root Linux x86-64 account with a local Docker Engine.")
    with TemporaryDirectory(prefix="humanai-isolation-") as folder:
        report = verify(Path(folder).resolve())
    if args.check:
        _require(report == _json(_REFERENCE), "Isolated results changed.")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
