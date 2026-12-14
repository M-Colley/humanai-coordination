"""Select only owner-approved counts from a real authenticated vault."""

import json
from datetime import UTC, datetime, timedelta
from time import time

import pytest

from humanai_coordination import twin
from humanai_coordination.market import Round
from humanai_coordination.messages import Identity, decode_message, verify_message

pytest.importorskip("aitwin")
from aitwin.capture import observation
from aitwin.vault import Vault

POLICY = dict(target_days=7, pack_size=6, max_unit_minor=28, reference_unit_minor=31)


@pytest.fixture
def counts(tmp_path):
    owner = Identity.generate()
    round_ = Round(
        "diapers-01",
        "diapers-size-4",
        "gb",
        "GBP",
        int(time()) + 300,
        Identity.generate().public_key,
        (owner.public_key,),
        (Identity.generate().public_key,),
    )
    records = [
        observation(
            f"On hand {4 + 12 * i} restocked 0",
            tags=["stock-count", round_.sku],
            uses=["recall"],
            occurred_at=(datetime.now(UTC) - timedelta(days=i * 3)).isoformat(),
        )
        for i in (3, 2, 1, 0)
    ]
    with Vault.create(tmp_path / "counts.vault", "private synthetic counts") as vault:
        ids = vault.add_many(records)
        vault.add(observation("private unrelated event", uses=["recall"]))
        yield round_, owner, vault, ids


def test_vault_review_exports_only_the_signed_need(counts, tmp_path):
    r, owner, vault, ids = counts
    revision = vault.revision()
    report = twin.preview(vault, r, owner.public_key, ids, **POLICY)
    assert report["quantity"] == 24
    path = tmp_path / "need.json"
    twin.publish(vault, r, owner, ids, path, confirm=report["preview_id"], **POLICY)
    message = verify_message(decode_message(path.read_bytes()), owner.public_key, r.coordinator)
    assert message["payload"] == {
        "quantity": 24,
        "reference_unit_minor": 31,
        "max_unit_minor": 28,
    }
    assert vault.revision() == revision
    assert all(
        k not in json.dumps(message)
        for k in (*ids, revision, report["preview_id"], "stock-count")
    )
    with pytest.raises(FileExistsError):
        twin.publish(vault, r, owner, ids, path, confirm=report["preview_id"], **POLICY)


@pytest.mark.parametrize("now", [0, 1_600_000_000])
def test_future_count_on_same_utc_day_cannot_authorize_a_need(counts, tmp_path, now):
    r, owner, vault, _ = counts
    latest = datetime.fromtimestamp(now, UTC) + timedelta(hours=1)
    ids = vault.add_many(
        observation(
            f"On hand {4 + 12 * i} restocked 0",
            tags=["stock-count", r.sku],
            uses=["recall"],
            occurred_at=(latest - timedelta(days=3 * i)).isoformat(),
        )
        for i in (3, 2, 1, 0)
    )
    review = twin.preview(vault, r, owner.public_key, ids, now=now + 3600, **POLICY)
    assert review["quantity"] == 24
    with pytest.raises(ValueError, match="future"):
        twin.preview(vault, r, owner.public_key, ids, now=now, **POLICY)
    path = tmp_path / "future.json"
    with pytest.raises(ValueError, match="future"):
        twin.publish(vault, r, owner, ids, path, confirm=review["preview_id"], now=now, **POLICY)
    assert not path.exists()


def test_sku_matching_stock_tag_works_with_deduplicated_twin_tags(counts):
    from dataclasses import replace

    r, owner, vault, ids = counts
    r = replace(r, sku="stock-count")
    for uid in ids:
        original = vault.get(uid)
        note = observation(
            original["description"],
            tags=["stock-count", r.sku],
            uses=["recall"],
            occurred_at=original["occurred_at"],
        )
        assert note["tags"] == ["stock-count"]
        vault.replace(uid, note)
    assert twin.preview(vault, r, owner.public_key, ids, **POLICY)["quantity"] == 24


@pytest.mark.parametrize(
    "change", ["revoked", "deleted", "edited", "other-item", "wrong-format", "concurrent"]
)
def test_recheck_before_export_blocks_changed_or_unavailable_evidence(
    counts, tmp_path, change, monkeypatch
):
    r, owner, vault, ids = counts
    path = tmp_path / "need.json"
    report = twin.preview(vault, r, owner.public_key, ids, **POLICY)
    first = vault.get(ids[0])
    first.pop("id")
    if change == "deleted":
        vault.forget(ids[0])
    elif change == "concurrent":
        guard = vault.guard_revision

        def withdraw_then_guard(revision):
            vault.forget(ids[0])
            return guard(revision)

        monkeypatch.setattr(vault, "guard_revision", withdraw_then_guard)
    else:
        patch = {
            "revoked": {"uses": ["create"]},
            "edited": {"reaction": "positive"},
            "wrong-format": {"description": "On hand 40 restocked 0 plus a private note"},
            "other-item": {"tags": ["stock-count", "other"]},
        }[change]
        vault.replace(ids[0], {**first, **patch})
    with pytest.raises(ValueError):
        twin.publish(vault, r, owner, ids, path, confirm=report["preview_id"], **POLICY)
    assert not path.exists()


def test_stock_cli_reopens_same_vault_and_uses_the_exact_preview(
    counts, tmp_path, monkeypatch, capsys
):
    from dataclasses import asdict

    r, owner, vault, ids = counts
    owner.save(tmp_path / "buyer.key")
    config = tmp_path / "round.json"
    config.write_text(json.dumps(asdict(r)), encoding="utf-8")
    args = ["--round", str(config), "--vault", str(tmp_path / "counts.vault"), "--ids", *ids]
    for k, v in POLICY.items():
        args.extend(["--" + k.replace("_", "-"), str(v)])
    monkeypatch.setattr(twin.getpass, "getpass", lambda _: "private synthetic counts")
    assert twin.main(["preview", *args]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ready"
    path = tmp_path / "need.json"
    assert (
        twin.main(
            [
                "publish",
                *args,
                "--confirm",
                report["preview_id"],
                "--key",
                str(tmp_path / "buyer.key"),
                "--output",
                str(path),
            ]
        )
        == 0
    )
    assert decode_message(path.read_bytes())["payload"]["quantity"] == 24
