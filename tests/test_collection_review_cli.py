# SPDX-License-Identifier: MIT
"""Review a held pickup without publishing or disclosing the signing identities."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from humanai_coordination import collection_review, handoff, outcomes, private_cli

pytest.importorskip("aitwin")
from aitwin.vault import Vault
from test_outcomes import START, booking, facts
from test_private_reconcile import PASSWORD, _home, _save
from test_private_reconcile import booked as booked

_STAMP = "1970-01-01T00:05:00+00:00"
_REVISED = (_STAMP, "24", "648", "40", "31", "0")


def prepare(d, total=64):
    d.path = _home(d, 2)
    d.key = d.root / "identity.key"
    d.c.save(d.key)
    with Vault.create(d.path, PASSWORD) as vault:
        d.count = 25 if total == 66 else 22
        if total == "direct":
            evidence = booking(d.root, owner=d.c, supplier=d.seller, coordinator=d.hub)
            result = evidence[2]["payload"]["result"]
            signed = handoff.issue(
                evidence[0],
                d.seller,
                result["reservation"],
                result["receipt"],
                collected=66,
                now=START,
            )
            fields = facts(
                received=22, paid_minor=594, extra_minor=33, on_hand=23, handoff=signed
            )
            preview = outcomes.preview(*evidence, **fields)
            d.uid = outcomes.save(vault, *evidence, confirm=preview["preview_id"], **fields)[0]
        else:
            d.uid = _save(vault, d, 2, d.count)
        if total != "unchecked":
            binding = dict(roster_id="a" * 64, submission_id="b" * 64)
            revision = collection_review.begin(vault, d.uid, d.c, vault.revision(), **binding)
            if total is not None:
                collection_review.finish(
                    vault,
                    d.uid,
                    d.c,
                    revision,
                    **binding,
                    transcript_id="c" * 64,
                    reported_total=None if total == "direct" else total,
                )
        d.revision = vault.revision()
    return d


@pytest.fixture
def review(monkeypatch, capsys):
    def call(d, *lines, correct=False, error=None, key=None, withdraw_at=None):
        def replies():
            yield PASSWORD
            for i, text in enumerate(lines):
                if i == withdraw_at:
                    with Vault.open(d.path, PASSWORD) as vault:
                        assert vault.forget(d.uid)
                yield text

        answers = replies()
        monkeypatch.setattr("builtins.input", lambda *_: next(answers))
        args = [
            "review",
            "--key",
            str(key or d.key),
            "--vault",
            str(d.path),
            "--id",
            d.uid,
            "--password-stdin",
        ]
        if correct:
            args.append("--correct")
        result = private_cli.main(args)
        output = capsys.readouterr()
        transcript = output.out + output.err
        for value in (
            PASSWORD,
            d.uid,
            d.seller.public_key,
            d.hub.public_key,
            d.c.public_key,
            "a" * 64,
            "b" * 64,
            "c" * 64,
            d.signed["signature"],
        ):
            assert value not in transcript
        if error:
            assert result == 1 and error in output.err and not output.out
            return None, output.err
        assert result == 0, output.err
        return json.loads(output.out), output.err

    return call


@pytest.mark.parametrize(
    ("total", "status", "decision", "lines"),
    [
        ("unchecked", "unchecked", "unchecked", ()),
        (None, "pending", "held", ("VIEW",)),
        (64, "discrepancy", "held", ("VIEW",)),
        ("direct", "discrepancy", "held", ("VIEW",)),
        (66, "matched", "matched", ()),
    ],
)
def test_status_view_leaves_the_vault_unchanged(booked, review, total, status, decision, lines):
    d = prepare(booked, total)
    result, prompt = review(d, *lines)
    assert "None units" not in prompt
    if total == "direct":
        assert "omits the household total" in prompt
    if total == "unchecked":
        review(d, correct=True, error="needs a saved comparison")
    assert result == dict(
        status=status,
        decision=decision,
        reported_total=total if type(total) is int else None,
        original_received=d.count,
        received=d.count,
        on_hand=d.count + 1,
        net_vs_reference_minor=2 * d.count - 33,
    )
    with Vault.open(d.path, PASSWORD) as vault:
        assert vault.revision() == d.revision


@pytest.mark.parametrize("choice", ["KEEP", "CORRECT"])
def test_explicit_local_review_preserves_original_submission(booked, review, choice):
    d = prepare(booked)
    before = {p: p.read_bytes() for p in d.board.iterdir()}
    correction = choice == "CORRECT"
    lines = (choice, *_REVISED) if correction else (choice,)
    _, prompt = review(d, *lines, "STOP", error="Cancelled before local review")
    assert "comparisons" in prompt and "reminders" in prompt
    assert "Before 22" in prompt and ("After 24" if correction else "After 22") in prompt
    with Vault.open(d.path, PASSWORD) as vault:
        assert vault.revision() == d.revision
    result, _ = review(d, *lines, "CONFIRM")
    assert result == dict(
        status="discrepancy",
        decision="corrected" if correction else "confirmed",
        reported_total=64,
        original_received=22,
        received=24 if correction else 22,
        on_hand=31 if correction else 23,
        net_vs_reference_minor=8 if correction else 11,
    )
    assert review(d)[0] == result
    with Vault.open(d.path, PASSWORD) as vault:
        record = vault.get(d.uid)
        saved = outcomes.read(record)
        assert saved["received"] == result["received"]
        assert saved["handoff"] == d.signed["payload"]
        assert collection_review.status(record, saved)["submission_id"] == "b" * 64
    assert before == {p: p.read_bytes() for p in d.board.iterdir()}


def test_reopen_matched_record_for_local_correction(booked, review):
    d = prepare(booked, 66)
    result, prompt = review(d, *_REVISED, "CONFIRM", correct=True)
    assert "cannot be shared again" in prompt
    assert result["status"] == "matched" and result["decision"] == "corrected"
    assert result["received"] == 24 and result["original_received"] == 25


def test_bad_key_or_invalid_inputs_fail_before_saving(booked, review):
    d = prepare(booked)
    wrong = d.root / "wrong.key"
    d.a.save(wrong)
    _, error = review(d, key=wrong, error="household key")
    assert "Units received" not in error and "supplier" not in error
    review(d, "CORRECT", _STAMP, "-1", error="nonnegative")
    review(d, "CORRECT", _STAMP, "31", *_REVISED[2:], error="received units")
    review(d, "STOP", error="Cancelled before local review")
    with Vault.open(d.path, PASSWORD) as vault:
        assert vault.revision() == d.revision


@pytest.mark.parametrize("index", [3, 7])
def test_withdrawal_during_input_blocks_display_or_commit(booked, review, index):
    d = prepare(booked)
    _, error = review(
        d, "CORRECT", *_REVISED, "CONFIRM", withdraw_at=index, error="vault changed"
    )
    if index == 3:
        assert "After 24" not in error and "CONFIRM" not in error
    with Vault.open(d.path, PASSWORD) as vault:
        assert not vault.records()


def test_station_can_correct_offline_with_only_its_local_files(booked):
    d = prepare(booked)
    d.path.rename(d.root / "inventory.vault")
    (d.root / "station.json").write_text(json.dumps({"role": "C"}), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts" / "station.py"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-W",
            "error",
            str(script),
            "review",
            str(d.root),
            "--id",
            d.uid,
            "--correct",
            "--password-stdin",
        ],
        input="\n".join([PASSWORD, *_REVISED, "CONFIRM", ""]),
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == "corrected"
    assert PASSWORD not in result.stderr and d.c.public_key not in result.stderr
