# SPDX-License-Identifier: MIT
"""Exercise the lifetime of a signed collection review in an encrypted Twin vault."""

from copy import deepcopy

import pytest

from humanai_coordination import collection_review as review
from humanai_coordination import outcomes
from humanai_coordination.messages import Identity, message_id

pytest.importorskip("aitwin")
from aitwin.vault import Vault
from test_outcomes import booking, facts
from test_private_reconcile import PASSWORD, _save
from test_private_reconcile import booked as booked

_SUBMISSION = dict(roster_id="a" * 64, submission_id="b" * 64)
_FINAL = dict(**_SUBMISSION, transcript_id="c" * 64, reported_total=65)


@pytest.fixture
def note(booked):
    with Vault.create(booked.root / "review.vault", PASSWORD) as vault:
        yield vault, _save(vault, booked, 0, 24), booked.a


def _state(vault, uid):
    record = vault.get(uid)
    return review.status(record, outcomes.read(record))


def _start(vault, uid, key):
    return review.begin(vault, uid, key, vault.revision(), **_SUBMISSION)


def _compare(vault, uid):
    return vault.add({"kind": "comparison", "references": [{"id": uid}]})


@pytest.mark.parametrize("total,expected", [(66, "matched"), (65, "discrepancy")])
def test_begin_holds_then_finish_attests_once(note, booked, total, expected):
    vault, uid, key = note
    original = vault.get(uid)
    report = outcomes.read(original)
    assert review.status(original, report) is None
    dependent = _compare(vault, uid)
    pending = _start(*note)
    with pytest.raises(KeyError):
        vault.get(dependent)
    assert _state(vault, uid) == dict(
        status="pending",
        decision="held",
        reported_total=None,
        original_received=24,
        current_preview_id=report["preview_id"],
        original_preview_id=report["preview_id"],
        handoff_id=message_id(booked.signed),
        transcript_id=None,
        **_SUBMISSION,
    )
    with pytest.raises(ValueError, match="held"):
        outcomes.for_forecast(vault.get(uid))
    assert _start(*note) == pending
    args = dict(_FINAL, reported_total=total)
    final = review.finish(*note, pending, **args)
    assert final != pending
    assert _state(vault, uid)["status"] == expected
    assert _state(vault, uid)["decision"] == ("matched" if total == 66 else "held")
    assert _state(vault, uid)["reported_total"] == total
    data = vault.get(uid)["features"][outcomes._FEATURE]
    envelope = vault.get(uid)["features"][review._FEATURE]
    assert data == dict(original["features"][outcomes._FEATURE], review_id=message_id(envelope))
    assert envelope["sender"] == envelope["recipient"] == key.public_key
    assert "secret" not in envelope["payload"] and "mask_key" not in envelope["payload"]
    # Reimport matches the original UID and retains the local review.
    assert _save(vault, booked, 0, 24) == uid
    assert _start(*note) == final == review.finish(*note, final, **args)
    assert vault.revision() == final


def test_reject_foreign_owner_changed_roster_or_conflicting_result(note):
    vault, uid, key = note
    revision = vault.revision()
    with pytest.raises(ValueError):
        review.begin(vault, uid, Identity.generate(), revision, **_SUBMISSION)
    with pytest.raises(ValueError):
        review.finish(*note, revision, **_FINAL)
    with pytest.raises(ValueError):
        review.resolve(*note, revision, confirm="e" * 64)
    assert vault.revision() == revision
    pending = _start(*note)
    for field in ("roster_id", "submission_id"):
        with pytest.raises(ValueError, match="original roster"):
            review.begin(*note, pending, **{**_SUBMISSION, field: "e" * 64})
        with pytest.raises(ValueError, match="original roster"):
            review.finish(*note, pending, **{**_FINAL, field: "e" * 64})
    for bad in (73, None, True, -1, "66"):
        with pytest.raises(ValueError):
            review.finish(*note, pending, **dict(_FINAL, reported_total=bad))
    final = review.finish(*note, pending, **_FINAL)
    for delta in [{"transcript_id": "3" * 64}, {"reported_total": 66}]:
        with pytest.raises(ValueError):
            review.finish(*note, final, **{**_FINAL, **delta})
    assert final == vault.revision()


def test_impossible_matched_count_stays_held(booked):
    with Vault.create(booked.root / "too-few.vault", PASSWORD) as vault:
        uid = _save(vault, booked, 0, 17)
        pending = _start(vault, uid, booked.a)
        with pytest.raises(ValueError, match="incompatible"):
            review.finish(vault, uid, booked.a, pending, **dict(_FINAL, reported_total=66))
        assert _state(vault, uid)["decision"] == "held"


@pytest.mark.parametrize("when", ["pending", "discrepancy", "matched"])
def test_owner_can_correct_after_confirmation_without_changing_group_evidence(note, booked, when):
    vault, uid, key = note
    original = vault.get(uid)["features"][outcomes._FEATURE]
    revision = _start(*note)
    final = dict(_FINAL, reported_total=66 if when == "matched" else 65)
    if when != "pending":
        revision = review.finish(*note, revision, **final)
    confirmed = review.resolve(*note, revision, confirm=original["preview_id"])
    assert confirmed["decision"] == ("matched" if when == "matched" else "confirmed")
    confirmed_revision = vault.revision()
    assert review.resolve(*note, confirmed_revision, confirm=original["preview_id"]) == confirmed
    assert _start(*note) == confirmed_revision
    if when != "pending":
        assert review.finish(*note, confirmed_revision, **final) == confirmed_revision
    assert _state(vault, uid) == confirmed
    fields = dict(
        original["actual"],
        received=23,
        paid_minor=621,
        on_hand=29,
        extra_minor=42,
        observed_at="1970-01-01T01:10:00+01:00",
        other_restocked=2,
    )
    changed = review.preview(vault.get(uid), fields)
    with pytest.raises(ValueError, match="Confirm"):
        review.resolve(*note, confirmed_revision, confirm=original["preview_id"], fields=fields)
    with pytest.raises(ValueError):
        review.preview(vault.get(uid), dict(fields, handoff=booked.signed))
    with pytest.raises(ValueError):
        review.preview(vault.get(uid), {"received": 25})
    with pytest.raises(ValueError):
        review.preview(vault.get(uid), dict(fields, received=25))
    assert vault.revision() == confirmed_revision
    comparison = _compare(vault, uid)
    args = dict(confirm=changed["preview_id"], fields=fields)
    corrected = review.resolve(*note, vault.revision(), **args)
    with pytest.raises(KeyError):
        vault.get(comparison)
    assert corrected == dict(
        confirmed, decision="corrected", current_preview_id=changed["preview_id"]
    )
    assert corrected == _state(vault, uid)
    assert corrected["original_received"] == 24 and corrected["status"] == when
    note_after = vault.get(uid)
    assert outcomes.for_forecast(note_after) == changed
    assert note_after["description"] == "On hand 29 restocked 25"
    assert note_after["occurred_at"] == "1970-01-01T00:10:00+00:00"
    for field in ("round", "need", "proof", "handoff"):
        assert note_after["features"][outcomes._FEATURE][field] == original[field]
    latest = vault.revision()
    with pytest.raises(ValueError, match="corrected outcome"):
        _start(*note)
    assert review.resolve(*note, latest, **args) == corrected
    assert review.resolve(*note, latest, confirm=changed["preview_id"]) == corrected
    assert latest == vault.revision()
    with pytest.raises(ValueError, match="different outcome"):
        _save(vault, booked, 0, 24)
    # Withdrawing the edited source also blocks replay of the original receipt.
    vault.withdraw([uid], revision=latest, block_replay=True)
    with pytest.raises(ValueError):
        _save(vault, booked, 0, 24)
    assert not vault.records()


def test_reopened_held_note_and_later_result_preserve_owner_confirmation(note, tmp_path):
    vault, uid, key = note
    revision = _start(*note)
    with Vault.open(tmp_path / "review.vault", PASSWORD) as reopened:
        state = _state(reopened, uid)
        review.resolve(reopened, uid, key, revision, confirm=state["original_preview_id"])
    with pytest.raises(ValueError, match="vault changed"):
        review.finish(*note, revision, **_FINAL)
    review.finish(*note, vault.revision(), **_FINAL)
    assert _state(vault, uid)["decision"] == "confirmed"
    assert _state(vault, uid)["status"] == "discrepancy"


def test_owner_signature_context_and_result_are_required(note):
    vault, uid, key = note
    review.finish(*note, _start(*note), **_FINAL)
    original = vault.get(uid)
    report = outcomes.read(original)
    signed = original["features"][review._FEATURE]
    changed = deepcopy(original)
    changed["features"][review._FEATURE]["payload"]["decision"] = "confirmed"
    with pytest.raises(ValueError, match="signature"):
        review.status(changed, report)
    for field, value in [
        ("handoff_id", "d" * 64),
        ("current_preview_id", "d" * 64),
        ("original_received", False),
        ("reported_total", 66),
        ("status", "matched"),
        ("decision", "matched"),
        ("secret", "extra"),
    ]:
        updated = {**signed["payload"], field: value}
        changed["features"][review._FEATURE] = key.sign(
            signed["kind"], signed["round_id"], updated, key.public_key
        )
        changed["features"][outcomes._FEATURE]["review_id"] = message_id(
            changed["features"][review._FEATURE]
        )
        with pytest.raises(ValueError):
            review.status(changed, report)


def test_direct_coordinator_can_report_discrepancy_without_total(tmp_path):
    from humanai_coordination import handoff

    owner, supplier = Identity.generate(), Identity.generate()
    local, need, proof = booking(tmp_path, owner=owner, supplier=supplier)
    details = proof["payload"]["result"]
    signed = handoff.issue(
        local,
        supplier,
        details["reservation"],
        details["receipt"],
        collected=66,
        now=local.pickup.starts_at,
    )
    with Vault.create(tmp_path / "direct.vault", PASSWORD) as vault:
        fields = facts(handoff=signed)
        report = outcomes.preview(local, need, proof, **fields)
        uid, _ = outcomes.save(vault, local, need, proof, confirm=report["preview_id"], **fields)
        pending = _start(vault, uid, owner)
        kwargs = dict(_FINAL, reported_total=None)
        final = review.finish(vault, uid, owner, pending, **kwargs)
        state = _state(vault, uid)
        assert state["status"] == "discrepancy" and state["decision"] == "held"
        assert (
            state["reported_total"] is None and state["transcript_id"] == _FINAL["transcript_id"]
        )
        assert review.finish(vault, uid, owner, final, **kwargs) == final


def test_mid_edit_vault_change_cannot_replace_source(note, monkeypatch):
    vault, uid, _ = note
    original = vault.get(uid)
    replace = Vault.replace

    def changed(self, key, record, *, expected, expected_revision):
        assert expected == original and expected_revision == self.revision()
        self.add({"event": "independent edit"})
        return replace(self, key, record, expected=expected, expected_revision=expected_revision)

    monkeypatch.setattr(Vault, "replace", changed)
    with pytest.raises(ValueError, match="vault changed"):
        _start(*note)
    assert vault.get(uid) == original


def test_no_rewrite_on_retry_and_confirmation_keeps_later_links(note):
    vault, uid, _ = note
    pending = _start(*note)
    state = _state(vault, uid)
    review.resolve(*note, pending, confirm=state["original_preview_id"])
    link = _compare(vault, uid)
    rev = vault.revision()
    assert _start(*note) == rev
    review.resolve(*note, rev, confirm=state["original_preview_id"])
    assert vault.revision() == rev
    assert vault.get(link)["references"] == [{"id": uid}]


def test_revoked_note_cannot_be_resolved(note):
    vault, uid, _ = note
    pending = _start(*note)
    state = _state(vault, uid)
    vault.withdraw([uid], revision=pending, use="recall")
    revision = vault.revision()
    with pytest.raises(ValueError, match="recall"):
        review.resolve(*note, revision, confirm=state["original_preview_id"])
    assert vault.revision() == revision


@pytest.mark.parametrize("damage", ["null", "missing", "stale", "unmarked"])
def test_marker_and_attestation_are_required_together(note, damage):
    vault, uid, _ = note
    _start(*note)
    record = vault.get(uid)
    source = record["features"][outcomes._FEATURE]
    report = outcomes.read(record)
    if damage == "null":
        record["features"][review._FEATURE] = None
    elif damage == "missing":
        del record["features"][review._FEATURE]
    elif damage == "stale":
        source["review_id"] = "f" * 64
    else:
        del source["review_id"]
    with pytest.raises(ValueError):
        review.status(record, report)
    with pytest.raises(ValueError):
        outcomes.read(record)
