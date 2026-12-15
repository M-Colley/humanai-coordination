"""Test count enrollment and separate submission from real encrypted owner notes."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from humanai_coordination import collection_review, count_client, outcome_cli, outcomes
from humanai_coordination.count_server import respond
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import certificate, listen

pytest.importorskip("aitwin")
from aitwin.vault import Vault
from test_count_server import pickup as pickup
from test_outcomes import PASSWORD, _update, facts


def _save(path, agent, owner, received, *, statement=True):
    _, state = agent._journal.load()
    key = owner.public_key
    role = replace(agent.round, buyers=(key,))
    need = state["needs"][key]
    result = {
        "phase": "reserved",
        "proposal": state["offers"][key],
        "approval": state["approvals"][key],
        "reservation": state["reservation"]["reservation"],
        "receipt": state["receipt"],
    }
    proof = _update(agent.identity, role, result)
    fields = facts(starts_at=300, received=received, paid_minor=27 * received)
    if statement:
        fields["handoff"] = state["handoff"]
    review = outcomes.preview(role, need, proof, **fields)
    with Vault.create(path, PASSWORD) as vault:
        uid, _ = outcomes.save(vault, role, need, proof, confirm=review["preview_id"], **fields)
    return uid


@pytest.fixture
def household(pickup, tmp_path, monkeypatch):
    agent, owners, joins, counts = pickup
    owner = owners[0]
    path = tmp_path / "vault"
    uid = _save(path, agent, owner, 24)
    session = tmp_path / "one.session"
    actions = []

    async def relay(role, identity, peer, route, action, *, send_guard):
        assert peer == agent.identity.public_key and identity == owner
        with send_guard():
            actions.append(action)
        return _update(agent.identity, role, respond(agent, identity.public_key, action))

    monkeypatch.setattr(count_client, "exchange", relay)
    with Vault.open(path, PASSWORD) as vault:
        yield (vault, uid, owner, None, session), actions, agent, owners, joins


def _run(args, action, confirm=lambda prompt: True):
    return asyncio.run(count_client.check_group(*args, action=action, confirm=confirm))


def _start(household):
    args, _, agent, owners, joins = household
    _run(args, "enroll")
    for i in (1, 2):
        respond(agent, owners[i].public_key, {"count_check": joins[i]})


def test_no_release_until_consent_and_full_enrollment(household, tmp_path):
    args, sent, agent, owners, joins = household
    vault, uid, owner, _, session = args
    with pytest.raises(ValueError, match="Enroll"):
        _run(args, "submit")
    with pytest.raises(ValueError, match="Cancelled"):
        _run(args, "enroll", confirm=lambda prompt: "yes")
    assert not session.exists() and not sent
    for identity in (owners[1], Identity.generate()):
        with pytest.raises(ValueError, match="own saved outcome"):
            _run((vault, uid, identity, None, session), "enroll")
    path = tmp_path / "another"
    local = _save(path, agent, owner, 24, statement=False)
    with Vault.open(path, PASSWORD) as opened, pytest.raises(ValueError, match="signed handoff"):
        _run((opened, local, owner, None, session), "enroll")
    assert not sent
    prompts = []
    result, _ = _run(args, "enroll", lambda prompt: prompts.append(prompt) or True)
    assert result["status"] == "waiting_keys" and "public key" in prompts[0]
    assert _run(args, "submit", lambda _: pytest.fail("Premature prompt"))[0] == result
    _start(household)
    with pytest.raises(ValueError, match="Cancelled"):
        _run(args, "submit", lambda prompt: prompts.append(prompt) or False)
    assert "24 received units" in prompts[-1] and "Small groups" in prompts[-1]
    assert {next(iter(action.values()))["kind"] for action in sent} == {"count-key"}
    assert not agent._journal.load()[1]["count_check"]["submissions"]
    assert not session.with_name(session.name + ".sent").exists()


@pytest.mark.parametrize("stage", ["enroll", "submit"])
def test_revocation_while_reviewing_blocks_release(household, tmp_path, stage):
    args, sent, agent, *_ = household
    if stage == "submit":
        _start(household)

    def revoke(prompt):
        with Vault.open(tmp_path / "vault", PASSWORD) as vault:
            vault.withdraw([args[1]], revision=vault.revision(), use="recall")
        return True

    with pytest.raises(ValueError, match="vault changed"):
        _run(args, stage, revoke)
    assert not sent or all(q["count_check"]["kind"] == "count-key" for q in sent)
    before = len(sent)
    with pytest.raises(ValueError, match="recall"):
        _run(args, "status")
    assert len(sent) == before


def test_modified_session_or_changed_outcome_stops_before_signing(household, tmp_path):
    args, sent, agent, *_ = household
    _, _, owner, _, session = args
    _start(household)
    before = len(sent)
    path = tmp_path / "changed"
    other = _save(path, agent, owner, 20)
    with (
        Vault.open(path, PASSWORD) as opened,
        pytest.raises(ValueError, match="different outcome"),
    ):
        _run((opened, other, owner, None, session), "submit")
    state = json.loads(session.read_text())
    state["payload"]["secret"] = "00" * 32
    session.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="signature"):
        _run(args, "submit")
    assert len(sent) == before


@pytest.mark.parametrize("after_commit", [False, True])
def test_lost_response_never_changes_a_masked_submission(household, monkeypatch, after_commit):
    args, _, agent, *_ = household
    _start(household)
    relay = count_client.exchange
    requests = []

    async def interrupted(*args, **kwargs):
        message = args[-1]["count_check"]
        if message["kind"] == "masked-count":
            requests.append(message)
            if len(requests) == 1:
                if after_commit:
                    await relay(*args, **kwargs)
                raise ConnectionError
        return await relay(*args, **kwargs)

    monkeypatch.setattr(count_client, "exchange", interrupted)
    with pytest.raises(ConnectionError):
        _run(args, "submit")
    with Vault.open(Path(args[-1]).with_name("vault"), PASSWORD) as reopened:
        held = reopened.get(args[1])
        assert collection_review.status(held, outcomes.read(held))["status"] == "pending"
        with pytest.raises(ValueError, match="held for review"):
            outcomes.for_forecast(held)
    report, reply = _run(args, "submit")
    assert report["status"] == "waiting_counts"
    assert report["submission_id"] == message_id(requests[0])
    assert len(requests) == (1 if after_commit else 2)
    assert all(msg == requests[0] for msg in requests)
    assert count_client.verify_saved(*args[:3], args[-1], reply) == report
    lock = Path(str(args[-1]) + ".sent")
    lock.write_bytes(b"{}")
    with pytest.raises(ValueError):
        _run(args, "status")


@pytest.mark.parametrize(
    "field,value",
    [
        ("members", True),
        ("submitted", 3),
        ("enrolled", 1),
        ("keys", []),
        ("handoff_id", "b" * 64),
        ("mask_key", "c" * 64),
        ("submission_id", "d" * 64),
        ("status", "matched"),
        ("status", "discrepancy"),
        ("unrequested", 12),
    ],
)
def test_signed_but_inconsistent_summary_is_rejected(household, field, value):
    args, _, agent, *_ = household
    _start(household)
    report, reply = _run(args, "submit")
    assert report["submitted"] == 1
    result = {**reply["payload"]["result"], field: value}
    role = replace(agent.round, buyers=(args[2].public_key,))
    with pytest.raises(ValueError):
        count_client.verify_saved(*args[:3], args[-1], _update(agent.identity, role, result))


@pytest.mark.parametrize(("reported", "expected"), [(24, "matched"), (23, "discrepancy")])
def test_cli_through_authenticated_transport_and_offline_verification(
    pickup, tmp_path, monkeypatch, capsys, reported, expected
):
    agent, owners, *_ = pickup
    certificate(tmp_path / "tls", "127.0.0.1")
    monkeypatch.setattr(outcome_cli.getpass, "getpass", lambda _: PASSWORD)
    prompts = []

    def decide(prompt):
        prompts.append(prompt)
        return "SHARE" if "SHARE" in prompt else "ENROLL"

    monkeypatch.setattr(outcome_cli, "_prompt", decide)
    clients = []
    for i, (owner, n) in enumerate(zip(owners[:3], (reported, 18, 24), strict=True)):
        key = tmp_path / f"key-{i}"
        owner.save(key)
        path = tmp_path / f"vault-{i}"
        uid = _save(path, agent, owner, n)
        clients.append(
            [
                "--id",
                uid,
                "--vault",
                str(path),
                "--key",
                str(key),
                "--session",
                str(tmp_path / f"session-{i}"),
            ]
        )
    route = tmp_path / "route.json"
    proof = tmp_path / "proof.json"
    prior = tmp_path / "prior.json"

    async def run():
        async with listen(
            agent.round, agent.identity, agent.round.buyers, agent.handle, tmp_path / "tls"
        ) as endpoint:
            route.write_text(
                json.dumps(
                    dict(host=endpoint.host, port=endpoint.port, certificate="tls/public.pem")
                )
            )
            for action in ["enroll", "submit", "status"]:
                for i, args in enumerate(clients):
                    command = ["check-group", *args, "--route", str(route), "--action", action]
                    if action == "enroll" and i == 2:
                        command += ["--proof", str(prior)]
                    if action == "status" and i == 0:
                        command += ["--proof", str(proof)]
                    assert await asyncio.to_thread(outcome_cli.main, command) == 0
                    output = capsys.readouterr()
                    result = json.loads(output.out)
                    assert "secret" not in output.out and "paid_minor" not in output.out
                    if action == "status":
                        assert result["status"] == expected and result["submitted"] == 3

    asyncio.run(run())
    assert len(prompts) == 6
    for args in clients:
        with Vault.open(args[3], PASSWORD) as vault:
            record = vault.get(args[1])
            state = collection_review.status(record, outcomes.read(record))
            assert state["status"] == expected
            if expected == "matched":
                assert outcomes.for_forecast(record)["handoff"]["collected"] == 66
                assert state["reported_total"] == 66
            else:
                assert state["reported_total"] is None
                with pytest.raises(ValueError, match="held for review"):
                    outcomes.for_forecast(record)
    assert outcome_cli.main(["verify-group", *clients[2], "--proof", str(prior)]) == 0
    historical = capsys.readouterr()
    assert json.loads(historical.out)["status"] == "ready"
    assert "at the time" in historical.err
    assert "still local" not in historical.err
    assert "choosing Submit" not in historical.err
    offline = ["verify-group", *clients[0], "--proof", str(proof)]
    assert outcome_cli.main(offline) == 0
    assert json.loads(capsys.readouterr().out)["status"] == expected
    assert outcome_cli.main(["verify-group", *clients[1], "--proof", str(proof)]) == 1
    assert not capsys.readouterr().out
    # A later independent correction changes the current observation. The
    # signed original count must still verify offline without being sent again.
    with Vault.open(clients[0][3], PASSWORD) as vault:
        uid = clients[0][1]
        record = vault.get(uid)
        fields = dict(record["features"][outcomes._FEATURE]["actual"])
        fields.update(received=reported - 1, paid_minor=(reported - 1) * 27)
        preview = collection_review.preview(record, fields)
        collection_review.resolve(
            vault, uid, owners[0], vault.revision(), confirm=preview["preview_id"], fields=fields
        )
        with pytest.raises(ValueError, match="corrected outcome"):
            count_client._selected(vault, uid, owners[0])
        revision = vault.revision()
    assert outcome_cli.main(offline) == 0
    assert json.loads(capsys.readouterr().out)["status"] == expected
    with Vault.open(clients[0][3], PASSWORD) as vault:
        assert vault.revision() == revision
    tampered = json.loads(proof.read_bytes())
    tampered["payload"]["result"]["status"] = (
        "matched" if expected == "discrepancy" else "discrepancy"
    )
    proof.write_text(json.dumps(tampered))
    assert outcome_cli.main(offline) == 1
    assert not capsys.readouterr().out


def test_private_check_warns_of_mismatch_before_enrollment(pickup, tmp_path, monkeypatch, capsys):
    agent, owners, *_ = pickup
    path = tmp_path / "vault"
    uid = _save(path, agent, owners[0], 17)
    key = tmp_path / "owner.key"
    owners[0].save(key)
    monkeypatch.setattr(outcome_cli.getpass, "getpass", lambda _: PASSWORD)
    monkeypatch.setattr(
        count_client, "exchange", lambda *a: pytest.fail("private check contacted coordinator")
    )
    before = agent._journal.load()
    assert (
        outcome_cli.main(["inspect-group", "--vault", str(path), "--id", uid, "--key", str(key)])
        == 0
    )
    output = capsys.readouterr()
    assert "already conflicts" in output.err
    assert json.loads(output.out) == {
        "received": 17,
        "collected": 66,
        "minimum_if_matched": 18,
        "maximum_if_matched": 24,
        "uniquely_determined_if_matched": False,
        "compatible_with_total": False,
    }
    assert agent._journal.load() == before


def test_bounds_match_all_distributions_and_warn_for_unique_counts(household):
    from itertools import product

    args, *_ = household
    _, check = count_client._selected(*args[:3])
    for a, b, c in product(range(1, 5), repeat=3):
        deliveries = list(product(range(a + 1), range(b + 1), range(c + 1)))
        for collected in range(a + b + c + 1):
            possible = {x for x, y, z in deliveries if x + y + z == collected}
            for n in range(min(a, collected) + 1):
                current = replace(
                    check, collected=collected, received=n, reserved=a, group_reserved=a + b + c
                )
                result = current.bounds()
                assert (
                    set(range(result["minimum_if_matched"], result["maximum_if_matched"] + 1))
                    == possible
                )
                assert result["compatible_with_total"] == (n in possible)
                assert result["uniquely_determined_if_matched"] == (len(possible) == 1)
                if n in possible and len(possible) == 1:
                    assert "infer your exact count" in current.bounds_text()


def test_concurrent_closure_does_not_overwrite_enrollment(pickup, monkeypatch):
    agent, owners, joins, _ = pickup
    peer = Identity.generate().public_key
    agent.routes[peer] = None

    async def notify(round_, caller, supplier, endpoint, message):
        assert supplier == peer and message == {"close": agent.round.round_id}
        await agent.handle(owners[0].public_key, {"count_check": joins[0]})
        return {"payload": {"result": {"closed": agent.round.round_id}}}

    monkeypatch.setattr("humanai_coordination.agents.exchange", notify)
    asyncio.run(agent._close_inquiries())
    _, state = agent._journal.load()
    assert state["count_check"]["keys"] == {owners[0].public_key: joins[0]}
    assert state["notified"] == [peer]


@pytest.mark.parametrize("stage", ["challenge", "acknowledgment"])
def test_recheck_recall_at_transport_boundary(household, tmp_path, monkeypatch, stage):
    from humanai_coordination import transport

    _start(household)
    args, _, agent, *_ = household
    vault, uid, owner, _, session = args
    original = agent.identity.sign
    withdrawn = False

    def revoke():
        nonlocal withdrawn
        with Vault.open(tmp_path / "vault", PASSWORD) as other:
            other.withdraw([uid], revision=other.revision(), use="recall")
        withdrawn = True

    def sign(kind, *args):
        if kind == "hello" and approved and stage == "challenge":
            revoke()
        return original(kind, *args)

    approved = False

    def confirm(prompt):
        nonlocal approved
        approved = True
        return True

    async def relay(sender, action):
        result = await agent.handle(sender, action)
        if action["count_check"]["kind"] == "masked-count" and stage == "acknowledgment":
            revoke()
        return result

    monkeypatch.setattr(agent.identity, "sign", sign)
    monkeypatch.setattr(count_client, "exchange", transport.exchange)
    certificate(tmp_path / "tls", "127.0.0.1")

    async def exercise():
        async with listen(
            agent.round, agent.identity, agent.round.buyers, relay, tmp_path / "tls"
        ) as endpoint:
            with pytest.raises(
                ValueError,
                match=("vault changed" if stage == "challenge" else "may have arrived"),
            ):
                await count_client.check_group(
                    vault, uid, owner, endpoint, session, action="submit", confirm=confirm
                )

    asyncio.run(exercise())
    submitted = agent._journal.load()[1]["count_check"]["submissions"]
    assert withdrawn and bool(submitted) == (stage == "acknowledgment")


def test_existing_direct_session_requires_consent_to_add_local_review(household):
    args, sent, *_ = household
    vault, uid, *_ = args
    _start(household)
    original = vault.get(uid)
    with pytest.raises(ValueError, match="no earlier submission"):
        _run(args, "link", lambda _: pytest.fail("Cannot submit a count while linking"))
    assert not any(item["count_check"]["kind"] == "masked-count" for item in sent)
    report, _ = _run(args, "submit")
    assert report["status"] == "waiting_counts"
    # Restore the old note alongside the already submitted session.
    vault.replace(uid, {k: v for k, v in original.items() if k != "id"})
    old_revision = vault.revision()
    with pytest.raises(count_client.EarlierSubmission, match="predates"):
        _run(args, "status")
    with pytest.raises(ValueError, match="Cancelled"):
        _run(args, "link", lambda _: False)
    assert vault.revision() == old_revision
    restored, _ = _run(args, "link")
    assert restored == report
    assert vault.revision() != old_revision
    with pytest.raises(ValueError, match="held for review"):
        outcomes.for_forecast(vault.get(uid))
    assert sum(item["count_check"]["kind"] == "masked-count" for item in sent) == 1


def test_early_signed_proof_stays_readable_after_later_approval(household):
    args, *_ = household
    report, reply = _run(args, "enroll")
    _start(household)
    _run(args, "submit")
    assert count_client.verify_saved(*args[:3], args[-1], reply) == report


def test_orphan_submission_blocks_new_enrollment(household):
    args, sent, *_ = household
    session = args[-1]
    Path(str(session) + ".sent").write_bytes(b"placeholder")
    with pytest.raises(ValueError, match="Restore"):
        _run(args, "enroll")
    assert not sent and not session.exists()


def test_signed_match_must_be_possible_for_this_household(household, tmp_path):
    args, _, agent, *_ = household
    _, _, owner, _, session = args
    path = tmp_path / "other"
    uid = _save(path, agent, owner, 16)
    with Vault.open(path, PASSWORD) as opened:
        changed = (opened, uid, owner, None, session)
        _start((changed, *household[1:]))
        _, reply = _run(changed, "submit")
        role = replace(agent.round, buyers=(owner.public_key,))
        result = {**reply["payload"]["result"], "status": "matched", "submitted": 3}
        false_match = _update(agent.identity, role, result)
        with pytest.raises(ValueError, match="conflicts"):
            count_client.verify_saved(opened, uid, owner, session, false_match)
