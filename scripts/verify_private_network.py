"""Rehearse a private pickup across two TLS channels and recover after a relay restart.

Three households and two suppliers receive one signed invitation each.
Only the coordinator and its relay receive exchange paths. The test driver
runs every role on loopback under one account and inspects all synthetic
evidence. This exercise makes no purchases or external requests.
"""

import argparse
import json
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import verify_private_processes as demo
from aitwin.vault import Vault
from verify_agent_exchange import _json, _new_role, _require, _transfer, _write
from verify_live import _HOST, _ROLE, _route
from verify_live import _invoke as _command
from verify_pickup import _UNITS, _VAULT_PASSPHRASE

from humanai_coordination import ledger, market, private_case, private_sum, transport
from humanai_coordination.messages import decode_message, message_id

_REFERENCE = Path(__file__).resolve().parents[1] / "research" / "private-network.json"
_RELAY = ("--relay", "peer.json")


def _setup(root):
    role, jobs, owners = demo._setup(root)
    hub, shop, rival = root / "coordinator", root / "supplier", root / "rival"
    # Place the more expensive quote first to distinguish a comparison from first-match selection.
    role = replace(role, suppliers=(_new_role(rival), *role.suppliers))
    policy = _json(shop / "supply.json")
    policy["tiers"][-1]["unit_minor"] = 28
    _write(rival / "supply.json", policy)
    # The harness answers the interactive owner's prompts while launching that child.
    # Start both suppliers before any household can wait for their quotes.
    jobs = {rival: jobs[shop].copy(), **jobs}
    fingerprint = transport.certificate(hub / "tls", _HOST)
    (hub / "round.json").write_text(json.dumps(role.to_dict()), encoding="utf-8")
    for folder, args in jobs.items():
        if folder == hub:
            continue
        # Remove the disposable file-mode fixture before distributing invitations.
        (folder / "round.json").unlink(missing_ok=True)
        tail = args.index("--vault" if folder in owners else "--ledger")
        jobs[folder] = [
            args[0],
            "--key",
            "identity.key",
            "--timeout",
            "90",
            "--invite",
            "invite.json",
            "--coordinator",
            role.coordinator,
            *args[tail:],
        ]
        _require(
            not any(Path(arg).is_absolute() for arg in jobs[folder]),
            "A client received an exchange path.",
        )
    return role, jobs, owners, fingerprint


def _distribute(root, role, owners, fingerprint, board, store):
    """Issue one pinned endpoint per recipient. Verify terms independently in each role."""
    hub = root / "coordinator"
    module = "humanai_coordination.private_invite"
    summary = json.loads(
        _command(
            hub,
            module,
            "issue",
            *_ROLE,
            "--host",
            _HOST,
            "--board-port",
            board,
            "--store-port",
            store,
            "--comparison-minor",
            29,
            "--certificate",
            "tls/public.pem",
            "--output",
            "invitations",
        )
    )
    _require(
        summary["files"] == 5 and summary["coordinator"] == role.coordinator,
        "The coordinator signed the wrong number of invitations.",
    )
    invitations = {}
    # Route using public keys alone. Only the recipient opens its own signing key.
    peers = dict(zip(owners, role.buyers, strict=True))
    peers[root / "rival"], peers[root / "supplier"] = role.suppliers
    for folder, key in peers.items():
        owner = folder in owners
        _transfer(hub / "invitations" / f"{key}.json", folder, "invite.json")
        reviewed = json.loads(
            _command(
                folder,
                module,
                "inspect",
                "--key",
                "identity.key",
                "--invite",
                "invite.json",
                "--coordinator",
                role.coordinator,
            )
        )
        local = replace(role, buyers=(key,)) if owner else replace(role, buyers=(), pool=None)
        _require(
            reviewed["round"] == local.to_dict()
            and reviewed["host"] == _HOST
            and reviewed["port"] == (board if owner else store)
            and reviewed["certificate_sha256"] == fingerprint
            and reviewed["channel"] == ("household" if owner else "supplier")
            and reviewed["public_agreement"] == summary["public_agreement"]
            and reviewed.get("household_agreement")
            == (summary["household_agreement"] if owner else None)
            and reviewed.get("comparison_minor") == (29 if owner else None),
            "The signed invitation differs from the expected terms or endpoint.",
        )
        invitations[folder] = reviewed["round"]
    return invitations


def _listen(process, output, errors):
    deadline = monotonic() + 25
    while monotonic() < deadline and process.poll() is None:
        with output.open("rb") as stream:
            line = stream.readline(1024)
        if line.endswith(b"\n"):
            info = json.loads(line)
            ports = info["board_port"], info["store_port"]
            _require(
                info["host"] == _HOST
                and ports[0] != ports[1]
                and all(type(p) is int and 0 < p < 65536 for p in ports),
                "Expected separate local listeners.",
            )
            return ports
        sleep(0.03)
    error = errors.read_text(encoding="utf-8", errors="replace")
    raise RuntimeError(f"The local relay failed to start. {error[-1200:]}")


@contextmanager
def _relay(root, label):
    hub = root / "coordinator"
    output, errors = (hub / f"{label}.{suffix}" for suffix in ("stdout", "stderr"))
    command = [
        sys.executable,
        "-m",
        "humanai_coordination.private_relay",
        *_ROLE,
        "--board",
        str(root / "board"),
        "--store",
        str(root / "store"),
        "--tls",
        "tls",
        "--host",
        _HOST,
        "--board-port",
        "0",
        "--store-port",
        "0",
    ]
    with output.open("xb") as out, errors.open("xb") as err:
        process = subprocess.Popen(
            command, cwd=hub, stdin=subprocess.DEVNULL, stdout=out, stderr=err
        )
    try:
        yield _listen(process, output, errors)
        _require(process.poll() is None, "The relay exited unexpectedly.")
    finally:
        demo._stop(process)


def _inspect(root, role, reports):
    """Verify every board and supplier file, including the rejected offer."""
    hub = role.coordinator
    other, winner = role.suppliers
    senders = {
        "request": (hub,),
        "quote": (winner, other),
        "reservation": (hub,),
        "receipt": (winner,),
        **dict.fromkeys(demo._FIELDS, role.approval_keys),
    }
    visible = set()

    def read(folder, kind, key):
        path = folder / f"{kind}.{key}.json"
        visible.add(path)
        signed = demo._signed(path)
        _require(
            (signed["kind"], signed["round_id"], signed["sender"]) == (kind, role.round_id, key),
            "A message was delivered under the wrong name.",
        )
        if kind in demo._FIELDS:
            _require(set(signed["payload"]) == demo._FIELDS[kind], "Unexpected household fields.")
        if kind in demo._PUBLIC:
            _require(signed["payload"]["quantity"] == 72, "A public quantity changed.")
        return signed

    board = {
        kind: [read(root / "board", kind, key) for key in keys] for kind, keys in senders.items()
    }
    request, order, receipt = (board[kind][0] for kind in ("request", "reservation", "receipt"))
    total = private_sum.total(role, 29, board["demand-enrollment"], board["masked-demand"])
    _require(total == 72, "The group request changed.")
    ballots = [row["payload"]["slots"] for row in board["masked-vote"]]
    unanimous = [
        sum(int(value, 16) for value in column) % (1 << 128) == 0
        for column in zip(*ballots, strict=True)
    ]
    _require(unanimous == [False, True, True], "The masked fee decisions changed.")
    for key, price, quote in zip((winner, other), (27, 28), board["quote"], strict=True):
        channel = root / "store" / key
        _require(
            read(channel, "request", hub) == request
            and read(channel, "quote", key) == quote
            and market._quote(role, request, quote)["unit_minor"] == price,
            "A supplier saw a different request or issued the wrong price.",
        )
    store = root / "store" / winner
    claims = ledger.verify_receipt(role, order, receipt)
    _require(
        read(store, "reservation", hub) == order
        and read(store, "receipt", winner) == receipt
        and claims["quote_id"] == message_id(board["quote"][0])
        and claims["request_id"] == message_id(request),
        "The receipt differs from the agreed request and selected quote.",
    )
    decline = read(root / "store" / other, "not-selected", hub)
    _require(
        decline["recipient"] == other
        and decline["payload"] == {"quote_id": message_id(board["quote"][1])}
        and reports[root / "rival"] == {"phase": "not_selected"}
        and not (root / "rival" / "stock.db").exists(),
        "The rival supplier did not receive an unambiguous decline.",
    )
    actual = {p for name in ("board", "store") for p in (root / name).rglob("*") if p.is_file()}
    _require(actual == visible, "Unexpected files on the relay.")
    markers = (
        _VAULT_PASSPHRASE.encode(),
        b"reference_unit_minor",
        b"max_unit_minor",
        b"extra_pickup_minor",
        b"share_minor",
        b"stock-count",
        b"opening",
    )
    for path in visible:
        raw = path.read_bytes()
        _require(not any(s in raw for s in markers), "Found a private field on the relay.")
    for name in ("coordinator", "supplier"):
        result = reports[root / name]
        _require(
            result["phase"] == "reserved"
            and result["quantity"] == total
            and result["receipt_id"] == message_id(receipt),
            "A booking report did not match the receipt.",
        )
    _require(reports[root / "coordinator"]["fee_rule"] == "weighted", "Wrong agreement.")
    records = demo._booked(root)
    _require(
        len(records) == 1 and records[0][0] == 72 and decode_message(records[0][1]) == receipt,
        "Expected exactly one matching supplier allocation.",
    )
    return board


def _invoke(folder, args, *, answers=""):
    return subprocess.run(
        [*demo._CLI, *args],
        cwd=folder,
        capture_output=True,
        input=answers,
        encoding="utf-8",
        timeout=45,
        check=False,
    )


def _before_join(root, home, args):
    for cue, reason in [("wrong.wav", "did not match"), ("probe.wav", "Stopped by the owner")]:
        reply = _invoke(home, [*args[:-1], cue], answers=f"{_VAULT_PASSPHRASE}\nSTOP\n")
        _require(
            reply.returncode == 1 and reason in reply.stderr and not reply.stdout,
            f"Unexpected response before joining. {reply.stderr}",
        )
        _require(
            not (home / "local").exists()
            and not any(
                path.is_file() for name in ("board", "store") for path in (root / name).rglob("*")
            ),
            "A signed message was published before approval to join.",
        )


def _repair(root, role, owners, cases, reports):
    """Simulate losing both shared receipt copies and stopping after local approval."""
    shop, hub = root / "supplier", root / "coordinator"
    stock = shop / "stock.db"
    before = stock.read_bytes()
    winner = role.suppliers[1]
    name = f"receipt.{winner}.json"
    files = [root / "store" / winner / name, root / "board" / name]
    originals = {path: path.read_bytes() for path in files}
    for i, path in enumerate(files):
        path.rename(root / f"lost-{i}.json")
    for folder in owners:
        case = folder / "interrupted"
        case.mkdir(mode=0o700)
        with Vault.create(case / "order.vault", _VAULT_PASSPHRASE) as vault:
            private_case.prepare(vault, *cases[folder][:4])
    supplier = ["supplier", *demo._ROLE, *_RELAY, "--ledger", "stock.db", "--recover-receipt"]
    coordinator = [
        "coordinator",
        *demo._ROLE,
        "--board",
        str(root / "board"),
        "--store",
        str(root / "store"),
        "--recover-receipt",
    ]
    recover = ["recover", *demo._ROLE, "--evidence", "interrupted", "--password-stdin", "--relay"]
    with _relay(root, "restart") as (board, store):
        for folder in (*owners, shop):
            _transfer(hub / "tls" / "public.pem", folder, "public.pem")
            _write(folder / "peer.json", _route(store if folder == shop else board, "public.pem"))
        for folder, args in ((shop, supplier), (hub, coordinator)):
            retry = _invoke(folder, args)
            _require(
                retry.returncode == 0
                and json.loads(retry.stdout)["receipt_id"] == reports[folder]["receipt_id"],
                f"{folder.name} could not recover the same receipt. {retry.stderr}",
            )
        _require(
            all(path.read_bytes() == original for path, original in originals.items()),
            "A recovered public receipt changed.",
        )
        home = owners[-1]
        transport.certificate(root / "untrusted", _HOST)
        _transfer(root / "untrusted" / "public.pem", home, "wrong.pem")
        _write(home / "wrong.json", {**_json(home / "peer.json"), "certificate": "wrong.pem"})
        refused = _invoke(home, [*recover, "wrong.json"], answers=f"{_VAULT_PASSPHRASE}\n")
        _require(
            refused.returncode == 1
            and not refused.stdout
            and "certificate" in refused.stderr.lower(),
            "An untrusted certificate passed.",
        )
        with Vault.open(home / "interrupted" / "order.vault", _VAULT_PASSPHRASE) as vault:
            _require(len(vault.records()) == 1, "An untrusted relay changed the decision.")
        for folder in owners:
            retry = _invoke(folder, [*recover, "peer.json"], answers=f"{_VAULT_PASSPHRASE}\n")
            _require(
                retry.returncode == 0 and json.loads(retry.stdout) == reports[folder],
                f"Household recovery changed the result. {retry.stderr}",
            )
            restored = demo._case(folder / "interrupted")
            _require(restored == cases[folder], "A recovered local signature changed.")
    _require(before == stock.read_bytes(), "Recovery changed the supplier ledger.")


def verify(root, interactive=False):
    role, jobs, owners, fingerprint = _setup(root)
    active = owners[-1]
    with _relay(root, "initial") as ports:
        invitations = _distribute(root, role, owners, fingerprint, *ports)
        _before_join(root, active, jobs[active])
        if interactive:
            print(
                "You represent household C in a synthetic pickup. Two shops quote over local TLS. "
                "Complete all three decisions within 90 seconds. Any other answer stops the "
                "rehearsal. The final report compares all three synthetic households. "
                "No payment occurs.",
                file=sys.stderr,
                flush=True,
            )
        inputs = {folder: set(folder.iterdir()) for folder in owners}
        reports = demo._run(jobs, active if interactive else None)
    if reports is None:
        _require(
            not demo._booked(root) and not (root / "rival" / "stock.db").exists(),
            "The declined rehearsal reserved stock.",
        )
        return {"synthetic": True, "phase": "stopped", "booked_units": 0}
    board = _inspect(root, role, reports)
    # The initial clients relied only on signed invitations. Use the separately
    # reviewed configuration to exercise the alternate recovery path.
    for folder, invitation in invitations.items():
        _require(
            all(
                not (folder / name).exists() for name in ("round.json", "public.pem", "peer.json")
            ),
            "A client required a separate endpoint or round file.",
        )
        _write(folder / "round.json", invitation)
    cases = {}
    results = []
    for folder, quantity, extra in zip(owners, _UNITS, demo._EXTRA, strict=True):
        _require(
            set(folder.iterdir()) == inputs[folder] | {folder / "local", folder / "round.json"},
            "Unexpected household output files.",
        )
        cases[folder] = demo._case(folder / "local")
        results.append(
            demo._owner(folder, board, quantity, extra, reports[folder], cases[folder])
        )
    _require(results == [(30, 24), (24, 12), (36, 5)], "The fee or household gain changed.")
    _repair(root, role, owners, cases, reports)
    _require(board == _inspect(root, role, reports), "The shared transcript changed on recovery.")
    return {
        "protocol": "private-network-v1",
        "synthetic": True,
        "phase": "reserved",
        "single_account_loopback": True,
        "tls_listeners": 2,
        "concurrent_processes": len(jobs) + 1,
        "clients_without_exchange_paths": len(jobs) - 1,
        "verified_signed_invitations": len(invitations),
        "wrong_chime_blocked": True,
        "declined_join_blocked": True,
        "group_units": 72,
        "quotes_in_invitation_order_pence": [28, 27],
        "selected_unit_pence": 27,
        "other_supplier_declined": True,
        "fee_rule": "weighted",
        "unanimous_support": {"benchmark": False, "weighted": True, "equal": True},
        "shares_pence": [fee for fee, _ in results],
        "minimum_net_pence": [gain for _, gain in results],
        "verified_approvals_per_owner": 3,
        "board_messages": sum(len(v) for v in board.values()),
        "supplier_messages": 7,
        "checked_private_markers_found": False,
        "ledger_entries": 1,
        "recovery": {
            "relay_restarted": True,
            "used_separate_endpoint_files": True,
            "public_receipts_restored": 2,
            "untrusted_certificate_rejected": True,
            "identical_encrypted_case_contents": len(cases),
            "unchanged_supplier_ledger": True,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="compare the result with the reference report"
    )
    mode.add_argument(
        "--interactive", action="store_true", help="make household C's three decisions"
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-network-") as tmp:
        report = verify(Path(tmp), args.interactive)
    if args.check:
        _require(report == _json(_REFERENCE), "The network rehearsal changed.")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
