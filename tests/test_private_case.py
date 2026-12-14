"""Verify the encrypted household case through reservation, recovery and collection."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from humanai_coordination import handoff, ledger, market, outcome_cli, outcomes, private_case
from humanai_coordination import private_market as trade
from humanai_coordination.messages import message_id

pytest.importorskip("aitwin")
from aitwin.vault import Vault
from test_private_market import NOW, group

PASSWORD = "synthetic private pickup"
OWNER = "synthetic household password"


@pytest.fixture
def booking(tmp_path):
    d = group()
    d.order = trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals, now=NOW)
    d.receipt = ledger.reserve(
        d.store, d.seller, d.req, d.quotes[1], d.order, d.supply, tmp_path / "shop.db", now=NOW
    )
    d.signed = (d.clients[0], d.needs[0], d.proposals[0], d.approvals[0])
    d.proof = trade.proof(d.clients[0], d.a, *d.signed[1:], d.order, d.receipt)
    d.path = tmp_path / "order.vault"
    return d


def test_reopen_and_recover_once_with_no_cleartext_files(booking):
    d = booking
    with Vault.create(d.path, PASSWORD) as case:
        assert private_case.prepare(case, *d.signed) is None
        assert len(case.records()) == 1
        assert case.records()[0]["uses"] == []
        with pytest.raises(ValueError):
            private_case.prepare(case, *d.signed)
        with pytest.raises(ValueError):
            private_case.evidence(case)
    with Vault.open(d.path, PASSWORD) as case:
        decision = private_case.decision(case)
        assert decision == d.signed
        decision[1]["payload"].clear()
        assert private_case.finish(case, d.proof)
        revision = case.revision()
    with Vault.open(d.path, PASSWORD) as case:
        assert not private_case.finish(case, deepcopy(d.proof))
        assert case.revision() == revision
        assert private_case.evidence(case) == (d.clients[0], d.needs[0], d.proof)
        assert [row["uses"] for row in case.records()] == [[], []]
    encrypted = d.path.read_bytes()
    for token in (PASSWORD, "diapers", "private-proposal", d.a.public_key, d.proof["signature"]):
        assert token.encode() not in encrypted
    assert not list(d.path.parent.glob("*.json"))
    with pytest.raises(ValueError):
        Vault.open(d.path, "incorrect")


def test_reject_invalid_invitation_consent_and_foreign_vault(booking):
    d = booking
    role, need, proposal, approval = d.signed
    bad = d.a.sign("approval", role.round_id, d.approvals[1]["payload"], role.coordinator)
    ordinary = d.hub.sign("proposal", role.round_id, proposal["payload"], d.a.public_key)
    invalid = [
        (r, need, proposal, approval)
        for r in (role.to_dict(), d.r, d.store, d.clients[1], replace(role, pool=None))
    ]
    invalid += [
        (role, need, ordinary, approval),
        (role, need, proposal, bad),
        (role, need, proposal, d.approvals[1]),
    ]
    with Vault.create(d.path, PASSWORD) as case:
        for fields in invalid:
            with pytest.raises(ValueError):
                private_case.prepare(case, *fields)
        assert not case.records()
        case.add({"uses": ["recall"]})
        with pytest.raises(ValueError):
            private_case.prepare(case, *d.signed)
        with pytest.raises(ValueError):
            private_case.decision(case)


def test_another_verified_order_for_same_need_cannot_replace_case(booking, tmp_path):
    d = booking
    supply = replace(d.supply, tiers=((1, 26),))
    quote = market.quote(d.store, d.seller, d.req, supply, now=NOW)
    quotes = [d.quotes[0], quote]
    points = [trade.commit(t, n, d.req, quotes, now=NOW) for t, n in d.members]
    offers = [trade.proposal(t, n, d.req, quotes, points, now=NOW) for t, n in d.members]
    approvals = [
        market.approve(t.round, t.owner, n, p, confirm=message_id(p), now=NOW)
        for (t, n), p in zip(d.members, offers, strict=True)
    ]
    order = trade.finalize(d.r, d.hub, 29, d.req, quotes, points, approvals, now=NOW)
    receipt = ledger.reserve(
        d.store, d.seller, d.req, quote, order, supply, tmp_path / "other.db", now=NOW
    )
    other = trade.proof(d.clients[0], d.a, d.needs[0], offers[0], approvals[0], order, receipt)
    with Vault.create(d.path, PASSWORD) as case:
        private_case.prepare(case, *d.signed)
        with pytest.raises(ValueError, match="different private decision"):
            private_case.finish(case, other)
        assert private_case.finish(case, d.proof)
        with pytest.raises(ValueError):
            private_case.finish(case, other)
        assert private_case.evidence(case)[2] == d.proof


def test_validate_evidence_again_after_edit(booking):
    d = booking
    with Vault.create(d.path, PASSWORD) as case:
        private_case.prepare(case, *d.signed)
        altered = deepcopy(d.proof)
        altered["payload"]["result"]["receipt"]["signature"] = "00" * 64
        signed = d.a.sign("private-receipt", d.r.round_id, altered["payload"], d.a.public_key)
        with pytest.raises(ValueError, match="signature"):
            private_case.finish(case, signed)
        assert private_case.finish(case, d.proof)
        decision, proof = case.records()
        forged = deepcopy(proof)
        forged["features"][next(iter(forged["features"]))] = signed
        case.replace(forged.pop("id"), forged)
        with pytest.raises(ValueError, match="signature"):
            private_case.evidence(case)
        case.replace(proof.pop("id"), proof)
        decision["uses"] = ["recall"]
        case.replace(decision.pop("id"), decision)
        with pytest.raises(ValueError, match="recall"):
            private_case.evidence(case)


def test_concurrent_recovery_stores_exactly_one_proof(booking, monkeypatch):
    d = booking
    with Vault.create(d.path, PASSWORD) as case:
        private_case.prepare(case, *d.signed)
        append = case.add_checked

        def race(*args, **kwargs):
            with Vault.open(d.path, PASSWORD) as retry:
                assert private_case.finish(retry, d.proof)
            return append(*args, **kwargs)

        monkeypatch.setattr(case, "add_checked", race)
        assert not private_case.finish(case, d.proof)
        assert len(case.records()) == 2
        assert private_case.evidence(case)[2] == d.proof


def test_cli_does_not_copy_a_removed_receipt_after_review(booking, tmp_path, monkeypatch, capsys):
    d = booking
    with Vault.create(d.path, PASSWORD) as case:
        private_case.prepare(case, *d.signed)
        private_case.finish(case, d.proof)
        proof_id = case.records()[1]["id"]
    target = tmp_path / "owner.vault"
    with Vault.create(target, OWNER):
        pass
    passwords = iter([PASSWORD, OWNER])
    monkeypatch.setattr(outcome_cli.getpass, "getpass", lambda _: next(passwords))
    answers = iter(["1970-01-01T00:05:00+00:00", "24", "648", "30", "28", "0", "SAVE"])

    def answer(_):
        value = next(answers)
        if value == "SAVE":
            with Vault.open(d.path, PASSWORD) as case:
                assert case.forget(proof_id)
        return value

    monkeypatch.setattr("builtins.input", answer)
    assert outcome_cli.main(["record", "--vault", str(target), "--case", str(d.path)]) == 1
    output = capsys.readouterr()
    assert not output.out and "vault changed" in output.err
    with Vault.open(target, OWNER) as vault:
        assert vault.records() == []


def test_cli_imports_encrypted_case_with_optional_signed_handoff(
    booking, tmp_path, monkeypatch, capsys
):
    d = booking
    with Vault.create(d.path, PASSWORD) as case:
        private_case.prepare(case, *d.signed)
        private_case.finish(case, d.proof)
        revision = case.revision()
    target = tmp_path / "owner.vault"
    with Vault.create(target, OWNER):
        pass
    path = tmp_path / "handoff.json"
    signed = handoff.issue(d.store, d.seller, d.order, d.receipt, collected=72, now=260)
    path.write_text(json.dumps(signed), encoding="utf-8")
    passwords = iter([PASSWORD, OWNER])
    monkeypatch.setattr(outcome_cli.getpass, "getpass", lambda _: next(passwords))
    answers = iter(["1970-01-01T00:05:00+00:00", "24", "648", "30", "28", "0", "SAVE"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    args = ["record", "--vault", str(target), "--case", str(d.path), "--handoff", str(path)]
    assert outcome_cli.main(args) == 0
    output = capsys.readouterr()
    assert PASSWORD not in output.err and d.proof["signature"] not in output.err
    with Vault.open(target, OWNER) as vault:
        report = outcomes.read(vault.get(json.loads(output.out)["id"]))
        assert report["handoff"]["collected"] == 72
        assert report["receipt_id"] == message_id(d.receipt)
    with Vault.open(d.path, PASSWORD) as case:
        assert case.revision() == revision


def test_cli_refuses_aliases_and_mixed_modes_before_unlock(tmp_path, monkeypatch):
    monkeypatch.setattr(outcome_cli, "_unlock", lambda _: pytest.fail("unexpected unlock"))
    path, link = tmp_path / "case.vault", tmp_path / "alias.vault"
    path.touch()
    link.hardlink_to(path)
    command = ["record", "--vault", str(path)]
    for case in (path, link):
        assert outcome_cli.main([*command, "--case", str(case)]) == 1
    for option in ("--proof", "--need", "--round"):
        assert outcome_cli.main([*command, option, "a.json"]) == 1
        assert outcome_cli.main([*command, "--case", "other.vault", option, "a.json"]) == 1
