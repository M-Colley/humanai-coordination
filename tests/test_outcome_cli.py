"""Exercise the local owner prompts with a real signed update and encrypted vault."""

import json

import pytest

from humanai_coordination import outcome_cli, outcomes

pytest.importorskip("aitwin")
from aitwin.vault import Vault
from test_outcomes import booking, facts

PASSWORD = "synthetic outcome passphrase"


@pytest.fixture
def files(tmp_path, monkeypatch):
    round_, need, proof = booking(tmp_path)
    path = tmp_path / "owner.vault"
    with Vault.create(path, PASSWORD):
        pass
    monkeypatch.setattr(outcome_cli.getpass, "getpass", lambda _: PASSWORD)
    args = ["record", "--vault", str(path)]
    for key, value in (("round", round_.to_dict()), ("need", need), ("proof", proof)):
        file = tmp_path / f"local-{key}.json"
        file.write_text(json.dumps(value), encoding="utf-8")
        args.extend([f"--{key}", str(file)])
    return args, path, outcomes.preview(round_, need, proof, **facts())


def answer(monkeypatch, decision, **overrides):
    data = {**facts(), **overrides}
    keys = ("observed_at", "received", "paid_minor", "extra_minor", "on_hand", "other_restocked")
    answers = iter([*(str(data[key]) for key in keys), decision])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))


def test_consent_saves_once_and_show_respects_withdrawal(files, monkeypatch, capsys):
    args, path, report = files
    answer(monkeypatch, "SAVE")
    assert outcome_cli.main(args) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    uid = result["id"]
    assert result == {"id": uid, "inserted": True}
    assert report["preview_id"] in output.err
    assert "recall" in output.err and "SAVE" in output.err
    assert "signature" not in output.err and PASSWORD not in output.err
    answer(monkeypatch, "SAVE")
    assert outcome_cli.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"id": uid, "inserted": False}
    show = ["show", "--vault", str(path), "--id", uid]
    assert outcome_cli.main(show) == 0
    assert json.loads(capsys.readouterr().out) == report
    with Vault.open(path, PASSWORD) as vault:
        assert len(vault.records()) == 1
        vault.withdraw([uid], revision=vault.revision(), use="recall")
    assert outcome_cli.main(show) == 1
    output = capsys.readouterr()
    assert not output.out and "recall" in output.err


@pytest.mark.parametrize("decision", ["", "yes", "save", "SAVE later"])
def test_owner_can_exit_without_unlocking_or_saving(files, monkeypatch, capsys, decision):
    args, path, report = files
    monkeypatch.setattr(
        outcome_cli.getpass, "getpass", lambda _: pytest.fail("unexpected unlock")
    )
    answer(monkeypatch, decision)
    assert outcome_cli.main(args) == 1
    output = capsys.readouterr()
    assert not output.out and report["preview_id"] in output.err
    with Vault.open(path, PASSWORD) as vault:
        assert not vault.records()


def test_invalid_amount_does_not_echo_private_input(files, monkeypatch, capsys):
    args, path, _ = files
    answer(monkeypatch, "SAVE", paid_minor="mistaken private input")
    assert outcome_cli.main(args) == 1
    output = capsys.readouterr()
    assert not output.out and "mistaken private input" not in output.err
    with Vault.open(path, PASSWORD) as vault:
        assert not vault.records()


def test_changed_proof_stops_before_consent_or_unlock(files, tmp_path, monkeypatch, capsys):
    args, _, _ = files
    path = tmp_path / "local-proof.json"
    proof = json.loads(path.read_text(encoding="utf-8"))
    proof["signature"] = "0" * 128
    path.write_text(json.dumps(proof), encoding="utf-8")
    monkeypatch.setattr(
        outcome_cli.getpass, "getpass", lambda _: pytest.fail("unexpected unlock")
    )
    answer(monkeypatch, "SAVE")
    assert outcome_cli.main(args) == 1
    output = capsys.readouterr()
    assert not output.out and "SAVE" not in output.err and proof["signature"] not in output.err


def test_show_withholds_report_if_permission_changes_during_verification(
    files, monkeypatch, capsys
):
    args, path, _ = files
    answer(monkeypatch, "SAVE")
    assert outcome_cli.main(args) == 0
    uid = json.loads(capsys.readouterr().out)["id"]
    read = outcomes.read

    def revoke(record):
        report = read(record)
        with Vault.open(path, PASSWORD) as other:
            other.withdraw([uid], revision=other.revision(), use="recall")
        return report

    monkeypatch.setattr(outcomes, "read", revoke)
    assert outcome_cli.main(["show", "--vault", str(path), "--id", uid]) == 1
    output = capsys.readouterr()
    assert not output.out and "vault changed" in output.err
