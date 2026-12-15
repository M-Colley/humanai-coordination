"""Exercise one-shot household collection with local consent and signed evidence."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from humanai_coordination import (
    collection_review,
    count_client,
    handoff,
    ledger,
    outcomes,
    private_case,
    private_cli,
    private_reconcile,
    stock_book,
)
from humanai_coordination import private_market as trade
from humanai_coordination.messages import message_id

pytest.importorskip("aitwin")
from aitwin.vault import Vault
from test_private_market import NOW, group

PASSWORD = "station test passphrase"


@pytest.fixture
def booked(tmp_path):
    d = group()
    d.db = tmp_path / "shop.db"
    d.order = trade.finalize(d.r, d.hub, 29, d.req, d.quotes, d.commitments, d.approvals, now=NOW)
    d.receipt = ledger.reserve(
        d.store, d.seller, d.req, d.quotes[1], d.order, d.supply, d.db, now=NOW
    )
    d.proofs = [
        trade.proof(client, owner, need, proposal, approval, d.order, d.receipt)
        for client, owner, need, proposal, approval in zip(
            d.clients, d.owners, d.needs, d.proposals, d.approvals, strict=True
        )
    ]
    d.signed = handoff.issue(d.store, d.seller, d.order, d.receipt, collected=66, now=260)
    d.root = tmp_path
    d.board = tmp_path / "board"
    d.board.mkdir()
    d.store_root = tmp_path / "shops"
    d.shop = d.store_root / d.seller.public_key
    d.shop.mkdir(parents=True)
    for directory in (d.shop, d.board):
        private_cli.Exchange(directory, d.r, 1, store=directory == d.shop).send(d.order)
    private_cli.Exchange(d.board, d.r, 1).send(d.signed)
    return d


def _save(vault, d, i, qty):
    fields = dict(
        observed_at="1970-01-01T00:05:00+00:00",
        received=qty,
        paid_minor=qty * 27,
        extra_minor=33,
        on_hand=qty + 1,
        handoff=d.signed,
    )
    source = d.clients[i], d.needs[i], d.proofs[i]
    preview = outcomes.preview(*source, **fields)
    return outcomes.save(vault, *source, confirm=preview["preview_id"], **fields)[0]


def _yes(token, prompt):
    return True


def _home(d, i):
    return d.root / f"household-{i}.vault"


def _session(d, i):
    return d.root / f"local-{i}"


def _check(d, i, qty, *, confirm=_yes):
    path = _home(d, i)
    with (Vault.open if path.exists() else Vault.create)(path, PASSWORD) as vault:
        uid = _save(vault, d, i, qty)
        return private_reconcile.check(
            vault,
            uid,
            d.owners[i],
            private_cli.Exchange(d.board, d.clients[i], 5),
            _session(d, i),
            confirm=confirm,
        )


@pytest.mark.parametrize("third,expected", [(24, "matched"), (23, "discrepancy")])
def test_reconcile_every_client_recomputes_same_result_and_retries(booked, third, expected):
    d = booked
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda item: _check(d, *item), enumerate([24, 18, third])))
    assert results[0] == results[1] == results[2]
    assert results[0]["status"] == expected
    assert results[0]["collected"] == 66
    assert results[0]["reported_total"] == 42 + third
    for i in range(3):
        with Vault.open(_home(d, i), PASSWORD) as vault:
            (record,) = vault.records()
            state = collection_review.status(record, outcomes.read(record))
            assert state["status"] == expected
            assert state["transcript_id"] == results[0]["transcript_id"]
            assert state["reported_total"] == 42 + third
            rows = stock_book._read(vault, d.r.sku).rows
            if expected == "matched":
                assert rows[0].uid == record["id"]
            else:
                assert not rows
                with pytest.raises(ValueError, match="held for review"):
                    outcomes.for_forecast(record)
    assert len(results[0]["transcript_id"]) == 64
    before = {path: path.read_bytes() for path in d.board.iterdir()}
    assert len(before) == 8
    assert _check(d, 2, third) == results[0]
    assert before == {path: path.read_bytes() for path in d.board.iterdir()}
    for path, raw in before.items():
        if path.name.startswith("collection-"):
            fields = json.loads(raw)["payload"]
            assert set(fields) <= {"handoff_id", "roster_id", "mask_key", "value"}
            assert fields["handoff_id"] == message_id(d.signed)
            assert b"extra_minor" not in raw and b"secret" not in raw


@pytest.mark.parametrize("published", [False, True])
def test_ambiguous_delivery_persists_a_hold_until_exact_retry(booked, monkeypatch, published):
    d = booked
    original = private_cli.Exchange.send
    attempted = []

    def interrupt(board, message, **kwargs):
        if message["kind"] != "collection-count" or message["sender"] != d.a.public_key:
            return original(board, message, **kwargs)
        attempted.append(message)
        if published:
            original(board, message, **kwargs)
        raise ConnectionError("Connection lost")

    with monkeypatch.context() as scoped:
        scoped.setattr(private_cli.Exchange, "send", interrupt)
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(_check, d, i, n) for i, n in enumerate([24, 18, 24])]
            with pytest.raises(ConnectionError, match="lost"):
                jobs[0].result()
            with Vault.open(_home(d, 0), PASSWORD) as vault:
                (record,) = vault.records()
                state = collection_review.status(record, outcomes.read(record))
                assert state["status"] == "pending"
                assert state["submission_id"] == message_id(attempted[0])
                assert not stock_book._read(vault, d.r.sku).rows
            scoped.undo()
            recovered = _check(d, 0, 24)
            assert jobs[1].result() == jobs[2].result() == recovered
    slot = d.board / f"collection-count.{d.a.public_key}.json"
    assert json.loads(slot.read_bytes()) == attempted[0]
    with Vault.open(_home(d, 0), PASSWORD) as vault:
        (record,) = vault.records()
        assert outcomes.for_forecast(record)["received"] == 24
        revision = vault.revision()
    assert _check(d, 0, 24) == recovered
    with Vault.open(_home(d, 0), PASSWORD) as vault:
        assert vault.revision() == revision


def test_enrollment_and_count_require_separate_decisions(booked):
    d = booked
    with pytest.raises(ValueError, match="before enrollment"):
        _check(d, 0, 24, confirm=lambda *_: False)
    assert not _session(d, 0).exists()
    assert not list(d.board.glob("collection-*"))

    def consent(token, prompt):
        if token == "SHARE":
            assert ("24 units" in prompt or "18 units" in prompt) and "learn the sum" in prompt
            return False
        return token == "ENROLL"

    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(_check, d, i, q, confirm=consent) for i, q in enumerate([24, 18, 24])]
        for future in jobs:
            with pytest.raises(ValueError, match="before sharing"):
                future.result()
    assert len(list(d.board.glob("collection-key.*"))) == 3
    assert not list(d.board.glob("collection-count.*"))
    # A check for the earlier direct protocol cannot reuse these masking keys.
    with Vault.open(_home(d, 0), PASSWORD) as vault:
        _, check = count_client._selected(vault, vault.records()[0]["id"], d.a)
        with pytest.raises(ValueError, match="local-count-session"):
            check.session(_session(d, 0))


@pytest.mark.parametrize("stage", ["ENROLL", "SHARE"])
def test_withdrawal_during_review_stops_publication(booked, stage):
    d = booked
    if stage == "SHARE":
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [
                pool.submit(_check, d, i, q, confirm=lambda token, _: token == "ENROLL")
                for i, q in enumerate([24, 18, 24])
            ]
            for job in jobs:
                with pytest.raises(ValueError, match="before sharing"):
                    job.result()
    home = _home(d, 0)
    with (Vault.open if home.exists() else Vault.create)(home, PASSWORD) as vault:
        uid = _save(vault, d, 0, 24)

        def withdraw(token, prompt):
            if token == stage:
                assert vault.forget(uid)
            return True

        with pytest.raises(ValueError, match="vault changed"):
            private_reconcile.check(
                vault,
                uid,
                d.a,
                private_cli.Exchange(d.board, d.clients[0], 2),
                _session(d, 0),
                confirm=withdraw,
            )
    assert not list(d.board.glob("collection-count.*"))
    if stage == "ENROLL":
        assert not _session(d, 0).exists()
        assert not list(d.board.glob("collection-key.*"))


def test_withdrawal_while_waiting_stops_before_displaying_count(booked, monkeypatch):
    from humanai_coordination import count_mask

    d = booked
    board = private_cli.Exchange(d.board, d.clients[0], 2)
    for other in d.owners[1:]:
        fields = dict(
            mask_key=count_mask.public(count_mask.generate()),
            handoff_id=message_id(d.signed),
        )
        board.send(other.sign("collection-key", d.r.round_id, fields))
    prompts = []
    with Vault.create(_home(d, 0), PASSWORD) as vault:
        uid = _save(vault, d, 0, 24)
        read = board.households

        def withdraw(*args, **kwargs):
            entries = read(*args, **kwargs)
            assert vault.forget(uid)
            return entries

        def accept(token, summary):
            prompts.append(token)
            return True

        monkeypatch.setattr(board, "households", withdraw)
        with pytest.raises(ValueError, match="vault changed"):
            private_reconcile.check(vault, uid, d.a, board, _session(d, 0), confirm=accept)
    assert prompts == ["ENROLL"]
    assert not list(d.board.glob("collection-count.*"))


def test_wrong_board_statement_stops_before_enrollment(booked):
    d = booked
    slot = d.board / f"handoff.{d.seller.public_key}.json"
    other = handoff.issue(d.store, d.seller, d.order, d.receipt, collected=65, now=260)
    slot.write_text(json.dumps(other), encoding="utf8")
    with pytest.raises(ValueError, match="different signed supplier statement"):
        _check(d, 0, 24)
    assert not _session(d, 0).exists()
    assert not list(d.board.glob("collection-*"))


def test_even_a_signed_count_from_a_different_roster_is_rejected(booked):
    d = booked
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda item: _check(d, *item), enumerate([24, 18, 24])))
    other = d.owners[1]
    slot = d.board / f"collection-count.{other.public_key}.json"
    fields = json.loads(slot.read_text(encoding="utf8"))["payload"]
    fields["roster_id"] = "1" * 64
    changed = other.sign("collection-count", d.r.round_id, fields)
    slot.write_text(json.dumps(changed), encoding="utf8")
    with pytest.raises(ValueError, match="roster"):
        _check(d, 0, 24)


def _args(d, role, key, mode):
    path = d.root / mode
    path.mkdir(exist_ok=True)
    (path / "round.json").write_text(json.dumps(role.to_dict()), encoding="utf8")
    key.save(path / "key")
    return [
        mode,
        "--round",
        str(path / "round.json"),
        "--key",
        str(path / "key"),
        "--timeout",
        "1",
    ]


def test_receipt_recovery_after_cancellation_reports_only_the_original_booking(booked, capsys):
    d = booked
    (d.board / f"handoff.{d.seller.public_key}.json").unlink()
    shop = [
        *_args(d, d.store, d.seller, "supplier"),
        "--store",
        str(d.store_root),
        "--ledger",
        str(d.db),
    ]
    hub = [
        *_args(d, d.r, d.hub, "coordinator"),
        "--board",
        str(d.board),
        "--store",
        str(d.store_root),
    ]
    for cmd in (
        [*shop, "--collected", "0", "--confirm-receipt", message_id(d.receipt)],
        [*hub, "--relay-handoff"],
    ):
        assert private_cli.main(cmd) == 0
        assert json.loads(capsys.readouterr().out)["released"] == 72
    for cmd in (shop, hub):
        assert private_cli.main([*cmd, "--recover-receipt"]) == 0
        output = capsys.readouterr()
        assert "original reservation" in output.err
        assert json.loads(output.out) == dict(
            phase="receipt_recovered", original_quantity=72, receipt_id=message_id(d.receipt)
        )


def test_private_supplier_recovers_and_household_controls_saving(booked, monkeypatch, capsys):
    d = booked
    (d.board / f"handoff.{d.seller.public_key}.json").unlink()
    monkeypatch.setattr(handoff, "time", lambda: 260)
    supplier = [
        *_args(d, d.store, d.seller, "supplier"),
        "--store",
        str(d.store_root),
        "--ledger",
        str(d.db),
    ]
    coordinator = [
        *_args(d, d.r, d.hub, "coordinator"),
        "--board",
        str(d.board),
        "--store",
        str(d.store_root),
        "--relay-handoff",
    ]
    for missing in (["--collected", "66"], ["--confirm-receipt", message_id(d.receipt)]):
        assert private_cli.main(supplier + missing) == 1
        assert "Specify both" in capsys.readouterr().err
    assert (
        private_cli.main(
            [*supplier, "--collected", "66", "--confirm-receipt", message_id(d.receipt)]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report == dict(
        phase="collected", handoff_id=message_id(d.signed), **d.signed["payload"]
    )
    assert private_cli.main(coordinator) == 0
    assert json.loads(capsys.readouterr().out) == report
    for directory in (d.shop, d.board):
        for kind in ("receipt", "handoff"):
            (directory / f"{kind}.{d.seller.public_key}.json").unlink()
    for args in ([*supplier, "--recover-handoff"], coordinator):
        assert private_cli.main(args) == 0
        assert json.loads(capsys.readouterr().out) == report
    target = _home(d, 0)
    with Vault.create(target, PASSWORD):
        pass
    case_path = d.root / "private" / "order.vault"
    case_path.parent.mkdir()
    with Vault.create(case_path, PASSWORD) as case:
        private_case.prepare(case, d.clients[0], d.needs[0], d.proposals[0], d.approvals[0])
        private_case.finish(case, d.proofs[0])
    args = [
        *_args(d, d.clients[0], d.a, "record"),
        "--board",
        str(d.board),
        "--vault",
        str(target),
        "--evidence",
        str(case_path.parent),
        "--password-stdin",
    ]
    for reply, status in [("STOP", 1), ("SAVE", 0), ("SAVE", 0)]:
        answers = iter(
            [PASSWORD, "1970-01-01T00:05:00+00:00", "24", "648", "30", "28", "0", reply, PASSWORD]
        )
        monkeypatch.setattr("builtins.input", lambda *_: next(answers))
        assert private_cli.main(args) == status
        output = capsys.readouterr()
        assert PASSWORD not in output.err
        assert "66 collected" in output.err
        with Vault.open(target, PASSWORD) as vault:
            if status:
                assert not vault.records()
            else:
                assert len(vault.records()) == 1
                assert (
                    outcomes.read(vault.get(json.loads(output.out)["id"]))["handoff"]
                    == d.signed["payload"]
                )


@pytest.mark.parametrize("when", ["wait", "input"])
def test_withdrawn_case_stays_out_of_later_previews(booked, monkeypatch, capsys, when):
    d = booked
    folder = d.root / "local"
    folder.mkdir()
    path = folder / "order.vault"
    with Vault.create(path, PASSWORD) as case:
        private_case.prepare(case, d.clients[0], d.needs[0], d.proposals[0], d.approvals[0])
        private_case.finish(case, d.proofs[0])
    with Vault.create(_home(d, 0), PASSWORD):
        pass

    def withdraw():
        with Vault.open(path, PASSWORD) as case:
            assert case.forget(case.records()[-1]["id"])

    def read(*args, **kwargs):
        if when == "wait":
            withdraw()
        return d.signed

    answers = iter([PASSWORD, "1970-01-01T00:05:00+00:00", "24", "648", "30", "28", "0"])

    def answer(prompt):
        value = next(answers)
        if when == "input" and value == "648":
            withdraw()
        return value

    args = [
        *_args(d, d.clients[0], d.a, "record"),
        "--board",
        str(d.board),
        "--vault",
        str(_home(d, 0)),
        "--evidence",
        str(folder),
        "--password-stdin",
    ]
    monkeypatch.setattr(private_cli.Exchange, "read", read)
    monkeypatch.setattr("builtins.input", answer)
    assert private_cli.main(args) == 1
    error = capsys.readouterr().err
    assert "vault changed" in error
    assert "preview_id" not in error and "SAVE" not in error
    if when == "wait":
        assert "Approved share" not in error and "66 collected" not in error
    with Vault.open(_home(d, 0), PASSWORD) as vault:
        assert not vault.records()
