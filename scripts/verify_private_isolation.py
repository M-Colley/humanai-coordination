"""Run three buyers, one shop and a coordinator in separate Linux containers.

The trusted host creates synthetic credentials and verifies all evidence. Each
container sees one role's private files and the same read-only application.
Only the coordinator holds the relay directories. No port is published.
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
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import verify_private_processes as demo
from aitwin.vault import Vault
from verify_agent_exchange import _json, _require, _transfer

from humanai_coordination import private_case, transport
from humanai_coordination.messages import Identity, decode_message

_ROOT = Path(__file__).resolve().parents[1]
_REFERENCE = _ROOT / "research" / "private-isolation.json"
_IMAGE = "python:3.12-slim"
_HOST = "coordinator"
_BOARD, _STORE = 8765, 8766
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
        "inventory.vault","policy.json","local/order.vault","stock.db","supply.json")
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


def _setup(root):
    role, jobs, owners = demo._setup(root)
    hub = root / "coordinator"
    transport.certificate(hub / "tls", _HOST)
    for channel in ("board", "store"):
        (root / channel).rename(hub / channel)
        jobs[hub][jobs[hub].index("--" + channel) + 1] = channel
    # The trusted host distributes each file and an independent public key.
    # Keep the original round templates outside all client mounts.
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
        (folder / "round.json").rename(root / f"{folder.name}.json")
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
        else ("python", "-c", "import time; time.sleep(300)")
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
            intended.update(("inventory.vault", "policy.json", "local/order.vault"))
        _require(
            view["uid"] != 0
            and view["roles"] == [folder.name]
            and set(view["visible"]) == intended,
            "Check the private role boundary.",
        )
        if folder.name != "coordinator":
            expected = "supply.json" if folder.name == "supplier" else "policy.json"
            _require(
                view["configs"] == ["identity.key", "invite.json", expected],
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


def _execute(container, args, password):
    data = "\n".join((password, *demo._STEPS, "")) if password else ""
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


def _evidence(root, role, reports, passwords):
    for channel in ("board", "store"):
        (root / "coordinator" / channel).rename(root / channel)
    # Restore fixture templates for comparison after all containers have exited.
    recipients = set()
    for folder in (*passwords, root / "supplier"):
        key = Identity.load(folder / "identity.key").public_key
        expected = (root / "issued" / f"{key}.json").read_bytes()
        _require((folder / "invite.json").read_bytes() == expected, "Changed invitation.")
        recipients.add(key)
        (root / f"{folder.name}.json").rename(folder / "round.json")
    _require(recipients == set(role.approval_keys + role.suppliers), "Unexpected recipients.")
    board = demo._inspect(root, role, reports)
    rows = demo._booked(root)
    _require(
        len(rows) == 1 and rows[0][0] == 72 and decode_message(rows[0][1]) == board["receipt"][0],
        "Expected one matching booking.",
    )
    for folder, quantity, extra in zip(passwords, demo._UNITS, demo._EXTRA, strict=True):
        with Vault.open(folder / "local" / "order.vault", passwords[folder]) as case:
            decision = private_case.decision(case)
            invitation, request, proof = private_case.evidence(case)
            _require(decision[:2] == (invitation, request), "Inconsistent local decision.")
            demo._owner(folder, board, quantity, extra, reports[folder], (*decision, proof))
    return {
        "protocol": "private-isolation-v1",
        "synthetic": True,
        "roles": len(reports),
        "signed_client_invitations": len(recipients),
        "separate_vault_passwords": len(passwords),
        "household_board_messages": sum(map(len, board.values())),
        "supplier_messages": len(demo._PUBLIC),
        "verified_owner_receipts": len(passwords),
        "ledger_entries": len(rows),
        "quantity": rows[0][0],
        "unit_minor": board["quote"][0]["payload"]["unit_minor"],
        "fee_rule": reports[root / "coordinator"]["fee_rule"],
    }


def verify(root):
    app = _app(root)
    role, jobs, passwords = _setup(root)
    network = "humanai-" + secrets.token_hex(10)
    with ExitStack() as stack:
        network_id = _docker("network", "create", "--internal", network)
        stack.callback(_docker, "network", "rm", network_id)
        containers = {folder: _start(stack, network, app, folder) for folder in jobs}
        _ready(containers[root / "coordinator"])
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {
                pool.submit(_execute, containers[folder], args, passwords.get(folder)): folder
                for folder, args in jobs.items()
            }
            reports = {futures[f]: f.result() for f in as_completed(futures)}
        isolation = _inspect_isolation(network, app, containers)
    return {**_evidence(root, role, reports, passwords), **isolation}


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
