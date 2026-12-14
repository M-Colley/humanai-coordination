"""Check signed supplier collection evidence separately from household reports."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_outcomes import PASSWORD, START, booking, facts

from humanai_coordination import handoff, outcome_cli, outcomes
from humanai_coordination.messages import Identity, message_id


def _shop(evidence):
    role, _, proof = evidence
    result = proof["payload"]["result"]
    return replace(role, buyers=()), result["reservation"], result["receipt"]


@pytest.fixture
def pickup(tmp_path):
    supplier = Identity.generate()
    return supplier, booking(tmp_path, supplier=supplier)


def _issue(pickup, collected=50, now=START):
    supplier, evidence = pickup
    role, reservation, receipt = _shop(evidence)
    return handoff.issue(role, supplier, reservation, receipt, collected=collected, now=now)


@pytest.mark.parametrize(
    ("collected", "stamp"), [(0, START - 1), (1, START), (45, START + 1), (72, START + 4000)]
)
def test_supplier_reports_the_group_total_and_releases_the_balance(pickup, collected, stamp):
    supplier, evidence = pickup
    role, reservation, receipt = _shop(evidence)
    message = _issue(pickup, collected, stamp + 0.2)
    assert message["sender"] == supplier.public_key
    assert message["recipient"] == role.coordinator
    assert message["kind"] == "handoff"
    assert message["round_id"] == role.round_id
    assert evidence[1]["sender"] not in json.dumps(message)
    assert handoff.verify(evidence[0], reservation, receipt, message, now=stamp) == {
        "receipt_id": message_id(receipt),
        "collected": collected,
        "released": 72 - collected,
        "recorded_at": stamp,
    }


@pytest.mark.parametrize("units", [-1, True, 1.0, 73])
def test_refuses_invalid_quantity(pickup, units):
    with pytest.raises(ValueError):
        _issue(pickup, units)


def test_requires_a_pickup_and_the_supplier_that_accepted_the_reservation(pickup, tmp_path):
    supplier, evidence = pickup
    other = Identity.generate()
    role, reservation, receipt = _shop(evidence)
    both = replace(role, suppliers=(*role.suppliers, other.public_key))
    message = _issue(pickup)
    wrong = other.sign("handoff", role.round_id, message["payload"], role.coordinator)
    with pytest.raises(ValueError):
        handoff.issue(both, other, reservation, receipt, collected=50, now=START)
    with pytest.raises(ValueError):
        handoff.verify(both, reservation, receipt, wrong, now=START)
    with pytest.raises(ValueError):
        _issue((other, booking(tmp_path, supplier=other, handoffs=None)))
    wrong = supplier.sign("handoff", role.round_id, message["payload"], other.public_key)
    with pytest.raises(ValueError):
        handoff.verify(role, reservation, receipt, wrong, now=START)


@pytest.mark.parametrize(
    "changes",
    [
        {"collected": True, "released": 71},
        {"collected": 71, "released": True},
        {"released": 30},
        {"released": -1, "collected": 73},
        {"receipt_id": "0" * 64},
        {"recorded_at": START - 1},
        {"recorded_at": True},
        {"extra_field": None},
    ],
)
def test_refuses_inconsistent_signed_handoff(pickup, changes):
    supplier, evidence = pickup
    role, reservation, receipt = _shop(evidence)
    payload = {**_issue(pickup)["payload"], **changes}
    bad = supplier.sign("handoff", role.round_id, payload, role.coordinator)
    with pytest.raises(ValueError):
        handoff.verify(role, reservation, receipt, bad, now=START)


def test_early_or_future_collection_fails(pickup):
    with pytest.raises(ValueError):
        _issue(pickup, 1, START - 1)
    with pytest.raises(ValueError):
        handoff.verify(*_shop(pickup[1]), _issue(pickup), now=START - 1)
    with pytest.raises(ValueError):
        outcomes.preview(*pickup[1], handoff=_issue(pickup, now=START + 3601), **facts())


def test_invalid_signed_inputs_fail_independently(pickup):
    supplier, evidence = pickup
    role, reservation, receipt = _shop(evidence)
    message = _issue(pickup)
    for index in range(3):
        inputs = deepcopy([reservation, receipt, message])
        inputs[index]["signature"] = "0" * 128
        with pytest.raises(ValueError):
            handoff.verify(role, *inputs, now=START)
        if index != 2:
            with pytest.raises(ValueError):
                handoff.issue(role, supplier, *inputs[:2], collected=50, now=START)
    with pytest.raises(ValueError):
        handoff.verify(role, reservation, receipt, None, now=START)


@pytest.mark.parametrize("collected", [0, 10, 23])
def test_household_cannot_claim_more_than_the_group_received(pickup, collected):
    message = _issue(pickup, collected)
    with pytest.raises(ValueError):
        outcomes.preview(*pickup[1], handoff=message, **facts())
    fields = facts(received=collected, paid_minor=collected * 26)
    report = outcomes.preview(*pickup[1], handoff=message, **fields)
    assert report["received"] == collected and report["reserved"] == 24
    assert report["handoff"] == message["payload"]


def test_encrypted_import_binds_consent_revalidates_and_preserves_older_reports(pickup, tmp_path):
    Vault = pytest.importorskip("aitwin.vault").Vault
    _, evidence = pickup
    message = _issue(pickup)
    original = outcomes.preview(*evidence, **facts())
    changed = outcomes.preview(*evidence, handoff=message, **facts())
    assert "handoff" not in original
    assert changed["handoff"]["collected"] == 50
    assert changed["received"] == 24
    assert changed["preview_id"] != original["preview_id"]
    with Vault.create(tmp_path / "legacy.vault", PASSWORD) as vault:
        uid, _ = outcomes.save(vault, *evidence, **facts(), confirm=original["preview_id"])
        note = vault.get(uid)
        assert "handoff" not in note["features"]["pickup_outcome_v1"]
        assert outcomes.read(note, now=START + 7200) == original
    with Vault.create(tmp_path / "owner.vault", PASSWORD) as vault:
        with pytest.raises(ValueError):
            outcomes.save(
                vault, *evidence, **facts(), handoff=message, confirm=original["preview_id"]
            )
        assert not vault.records()
        uid, _ = outcomes.save(
            vault, *evidence, **facts(), handoff=message, confirm=changed["preview_id"]
        )
        note = vault.get(uid)
        assert outcomes.read(note, now=START + 7200) == changed
        stored = note["features"]["pickup_outcome_v1"]
        assert stored["handoff"] == message
        stored["handoff"]["signature"] = "0" * 128
        with pytest.raises(ValueError):
            outcomes.read(note, now=START + 7200)
        del stored["handoff"]
        with pytest.raises(ValueError):
            outcomes.read(note, now=START + 7200)


def test_cli_displays_aggregate_separately_and_saves_proof(pickup, tmp_path, monkeypatch, capsys):
    Vault = pytest.importorskip("aitwin.vault").Vault
    _, (role, need, proof) = pickup
    path = tmp_path / "local.vault"
    with Vault.create(path, PASSWORD):
        pass
    args = ["record", "--vault", str(path)]
    message = _issue(pickup)
    for name, value in (
        ("round", role.to_dict()),
        ("need", need),
        ("proof", proof),
        ("handoff", message),
    ):
        target = tmp_path / f"{name}.json"
        target.write_text(json.dumps(value), encoding="utf-8")
        args.extend(["--" + name, str(target)])
    answers = iter([facts()["observed_at"], "24", "624", "30", "28", "0", "SAVE"])
    monkeypatch.setattr(outcome_cli.getpass, "getpass", lambda _: PASSWORD)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert outcome_cli.main(args) == 0
    out = capsys.readouterr()
    assert "group" in out.err.lower() and "household" in out.err.lower()
    assert message["signature"] not in out.err
    uid = json.loads(out.out)["id"]
    assert outcome_cli.main(["show", "--vault", str(path), "--id", uid]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["handoff"] == message["payload"]
    assert shown["received"] == 24
