"""Real role processes stop when the owner declines or the Twin changes mid-round."""

import json
import subprocess
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path
from time import monotonic, sleep

import pytest
from test_private_market import group

from humanai_coordination import private_cli
from humanai_coordination.messages import Identity


def test_board_refuses_local_evidence_and_disallows_redirected_files(tmp_path):
    d = group()
    board = private_cli.Exchange(tmp_path, d.r, 1)
    for local in [d.needs[0], d.proposals[0]]:
        with pytest.raises(ValueError, match="stay private"):
            board.send(local)
    board.send(d.req)
    board.send(d.req)
    changed = d.hub.sign("request", d.r.round_id, {**d.r.terms, "quantity": 73})
    with pytest.raises(ValueError, match="different"):
        board.send(changed)
    assert list(tmp_path.iterdir()) == [tmp_path / f"request.{d.r.coordinator}.json"]


@pytest.mark.parametrize("same", ["ledger", "board"])
def test_local_and_group_directories_must_be_separate(tmp_path, same, capsys):
    d = group()
    board = tmp_path / "board"
    board.mkdir()
    role = tmp_path / "role.json"
    key = tmp_path / "owner.key"
    if same == "ledger":
        role.write_text(json.dumps(d.store.to_dict()), encoding="utf-8")
        d.seller.save(key)
        args = ["supplier", "--ledger", str(board / "shop.db"), "--store", str(board)]
    else:
        role.write_text(json.dumps(d.r.to_dict()), encoding="utf-8")
        d.hub.save(key)
        args = ["coordinator", "--board", str(board), "--store", str(board)]
    assert private_cli.main([*args, "--round", str(role), "--key", str(key)]) == 1
    assert "separate" in capsys.readouterr().err.lower()
    assert not any(board.iterdir())


def _wait_prompt(owner, log, token):
    stop = monotonic() + 45
    while monotonic() < stop:
        text = log.read_text(encoding="utf-8", errors="replace")
        if "Type " + token + " " in text:
            return
        if owner.poll() is not None:
            pytest.fail(text)
        sleep(0.05)
    pytest.fail("Timed out waiting for the owner prompt.")


@pytest.mark.skipif(find_spec("aitwin") is None, reason="Requires Twin")
@pytest.mark.parametrize("stop", ["decline_vote", "decline_approval", "withdraw_source"])
def test_owner_can_stop_disclosure_at_each_stage(tmp_path, monkeypatch, stop):
    from aitwin.vault import Vault

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_private_processes as demo

    role, jobs, homes = demo._setup(tmp_path)
    home = homes[-1]
    key = Identity.load(home / "identity.key").public_key
    with ExitStack() as stack:
        for folder, args in jobs.items():
            error = stack.enter_context((folder / "stderr").open("wb"))
            child = subprocess.Popen(
                [*demo._CLI, *args],
                cwd=folder,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=error,
            )
            stack.callback(demo._stop, child)
            if folder == home:
                owner = child
                child.stdin.write((demo._VAULT_PASSPHRASE + "\nJOIN\n").encode())
                child.stdin.flush()
            elif folder in homes:
                child.stdin.write((demo._VAULT_PASSPHRASE + "\nJOIN\nVOTE\nAPPROVE\n").encode())
                child.stdin.close()
        _wait_prompt(owner, home / "stderr", "VOTE")
        if stop == "decline_vote":
            owner.stdin.write(b"STOP\n")
        else:
            owner.stdin.write(b"VOTE\n")
            owner.stdin.flush()
            _wait_prompt(owner, home / "stderr", "APPROVE")
            if stop == "withdraw_source":
                record = json.loads((home / "policy.json").read_text(encoding="utf8"))["ids"][0]
                with Vault.open(home / "inventory.vault", demo._VAULT_PASSPHRASE) as vault:
                    assert vault.forget(record)
                owner.stdin.write(b"APPROVE\n")
            else:
                owner.stdin.write(b"STOP\n")
        owner.stdin.close()
        assert owner.wait(timeout=30) == 1
        log = (home / "stderr").read_text(encoding="utf8", errors="replace")
        assert (
            "vault changed" if stop == "withdraw_source" else "Stopped by the owner"
        ) in log, log
        with Vault.open(home / "local" / "order.vault", demo._VAULT_PASSPHRASE) as case:
            assert not case.records()
        assert not list((home / "local").glob("*.json"))
        board = tmp_path / "board"
        assert (board / f"masked-vote.{key}.json").exists() == (stop != "decline_vote")
        assert not (board / f"approval.{key}.json").exists()
        assert not (board / f"reservation.{role.coordinator}.json").exists()
        assert not (tmp_path / "supplier" / "stock.db").exists()
