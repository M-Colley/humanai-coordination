"""Calibrate the next offer using only the outcomes the owner selects."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_outcomes import PASSWORD, START, booking, facts

from humanai_coordination import outcomes, twin
from humanai_coordination.messages import Identity, decode_message

pytest.importorskip("aitwin")
from aitwin.capture import observation
from aitwin.vault import Vault

DAY = 86_400
NOW = START + 12 * DAY
POLICY = dict(
    target_days=9,
    pack_size=6,
    max_unit_minor=28,
    reference_unit_minor=29,
    extra_pickup_minor=30,
    now=NOW,
)


def remember(vault, booked, **changes):
    fields = facts(**changes)
    confirm = outcomes.preview(*booked, **fields)["preview_id"]
    return outcomes.save(vault, *booked, confirm=confirm, **fields)[0]


@pytest.fixture
def followup(tmp_path):
    owner = Identity.generate()
    booked = booking(tmp_path, owner=owner)
    first = booked[0]
    later = replace(
        first,
        round_id="later",
        expires_at=NOW + 60,
        pickup=replace(first.pickup, starts_at=NOW + 120, ends_at=NOW + 1800),
    )
    with Vault.create(tmp_path / "stock.vault", PASSWORD) as vault:
        ids = [
            vault.add(
                observation(
                    f"On hand {12 + 4 * d} restocked 0",
                    uses=["recall"],
                    tags=["stock-count", later.sku],
                    occurred_at=(
                        datetime.fromtimestamp(NOW, UTC) - timedelta(days=d)
                    ).isoformat(),
                )
            )
            for d in (9, 6, 3, 0)
        ]
        yield vault, owner, later, ids, booked


@pytest.mark.parametrize(
    ("received", "paid", "extra", "limit", "worst"),
    [
        (24, 624, 30, 27, 18),
        (24, 624, 90, 25, 6),
        (18, 468, 54, 25, 18),
        (18, 500, 30, 25, 10),
        (24, 600, 0, 27, 18),
        (0, 0, 0, None, None),
        (24, 624, 695, None, None),
    ],
)
def test_replay_on_the_actual_quantity_and_cost(
    followup, received, paid, extra, limit, worst, tmp_path
):
    vault, owner, later, ids, booked = followup
    key = remember(vault, booked, received=received, paid_minor=paid, extra_minor=extra)
    base = twin.preview(vault, later, owner.public_key, ids, **POLICY)
    assert base["max_unit_minor"] == 27
    policy = {**POLICY, "outcome_ids": [key]}
    review = twin.preview(vault, later, owner.public_key, ids, **policy)
    assert review["pickup_history"]["lowest_net_at_cap_minor"] == worst
    assert review["minimum_net_saving_minor"] == worst
    assert review["max_unit_minor"] == limit
    assert review["preview_id"] != base["preview_id"]
    path = tmp_path / "need"
    with pytest.raises(ValueError):
        twin.publish(vault, later, owner, ids, path, confirm=base["preview_id"], **policy)
    assert not path.exists()
    if limit is None:
        assert review["status"] == "history_conflict" and review["preview_id"] is None
        return
    twin.publish(vault, later, owner, ids, path, confirm=review["preview_id"], **policy)
    payload = decode_message(path.read_bytes())["payload"]
    assert set(payload) == {"quantity", "max_unit_minor", "reference_unit_minor", "agreement"}
    assert payload["max_unit_minor"] == limit and payload["quantity"] == 24
    assert key not in path.read_text(encoding="utf-8")


def test_replayed_cost_cannot_replace_a_higher_current_estimate(followup):
    vault, owner, later, ids, booked = followup
    key = remember(vault, booked, extra_minor=1)
    policy = {**POLICY, "extra_pickup_minor": 90}
    report = twin.preview(vault, later, owner.public_key, ids, outcome_ids=[key], **policy)
    assert report["max_unit_minor"] == 25


def test_tally_can_start_a_new_series(followup):
    vault, owner, later, ids, booked = followup
    first = remember(vault, booked, on_hand=60)
    report = twin.preview(vault, later, owner.public_key, [first, *ids], **POLICY)
    assert report["observed_depletion"] == 48


@pytest.mark.parametrize(
    "change",
    [
        "owner",
        "site",
        "currency",
        "region",
        "handoffs",
        "revised",
        "revoked",
        "forgotten",
        "future",
        "same_round",
        "duplicate",
        "plain_tally",
        "no_pickup",
    ],
)
def test_unusable_history_cannot_publish(followup, tmp_path, change):
    vault, owner, later, ids, booked = followup
    key = remember(vault, booked, extra_minor=90)
    selected = [key]
    base = twin.preview(vault, later, owner.public_key, ids, outcome_ids=selected, **POLICY)
    if change == "owner":
        owner = Identity.generate()
        later = replace(later, buyers=(owner.public_key,))
    elif change in {"site", "handoffs"}:
        later = replace(
            later, pickup=replace(later.pickup, **{change: "new" if change == "site" else 3})
        )
    elif change in {"currency", "region"}:
        later = replace(later, **{change: "EUR" if change == "currency" else "elsewhere"})
    elif change == "same_round":
        later = replace(later, round_id=booked[0].round_id)
    elif change == "revoked":
        vault.withdraw([key], revision=vault.revision(), use="recall")
    elif change == "forgotten":
        vault.forget(key)
    elif change in {"revised", "future"}:
        note = vault.get(key)
        del note["id"]
        if change == "revised":
            note["features"]["pickup_outcome_v1"]["actual"]["extra_minor"] = 0
        else:
            note["occurred_at"] = datetime.fromtimestamp(NOW + 1, UTC).isoformat()
        vault.replace(key, note)
    elif change == "duplicate":
        selected.append(key.replace("-", ""))
    elif change == "plain_tally":
        selected = [ids[0]]
    else:
        later = replace(later, pickup=None)
    policy = {**POLICY, "outcome_ids": selected}
    if later.pickup is None:
        del policy["extra_pickup_minor"]
    with pytest.raises(ValueError):
        twin.preview(vault, later, owner.public_key, ids, **policy)
    with pytest.raises(ValueError):
        twin.publish(
            vault, later, owner, ids, tmp_path / "need", confirm=base["preview_id"], **policy
        )
    assert not (tmp_path / "need").exists()


def test_replay_all_selected_receipts_and_remove_one(followup, tmp_path):
    vault, owner, later, ids, booked = followup
    key = remember(vault, booked, extra_minor=90)
    folder = tmp_path / "another"
    folder.mkdir()
    second = booking(folder, owner=owner, starts_at=START + DAY, round_id="diapers-02")
    other = remember(vault, second, starts_at=START + DAY, extra_minor=30)
    both = twin.preview(vault, later, owner.public_key, ids, outcome_ids=[key, other], **POLICY)
    assert both["max_unit_minor"] == 25
    reduced = twin.preview(vault, later, owner.public_key, ids, outcome_ids=[other], **POLICY)
    assert reduced["max_unit_minor"] == 27
    with pytest.raises(ValueError):
        twin.publish(
            vault,
            later,
            owner,
            ids,
            tmp_path / "need",
            confirm=both["preview_id"],
            outcome_ids=[key],
            **POLICY,
        )


def test_history_cli_preview_and_publish(followup, tmp_path, monkeypatch, capsys):
    vault, owner, later, ids, booked = followup
    key = remember(vault, booked, extra_minor=90)
    monkeypatch.setattr(twin.getpass, "getpass", lambda prompt: PASSWORD)
    config = tmp_path / "round.json"
    config.write_text(json.dumps(later.to_dict()), encoding="utf-8")
    path = tmp_path / "buyer"
    owner.save(path)
    # Reuse the synthetic clock for both steps without changing the CLI.
    original = twin._review

    def review(*args):
        args[4]["now"] = NOW
        return original(*args)

    monkeypatch.setattr(twin, "_review", review)
    args = [
        "--vault",
        str(tmp_path / "stock.vault"),
        "--round",
        str(config),
        "--ids",
        *ids,
        "--outcomes",
        key,
    ]
    for k, v in POLICY.items():
        if k != "now":
            args.extend(["--" + k.replace("_", "-"), str(v)])
    assert twin.main(["preview", *args]) == 0
    report = json.loads(capsys.readouterr().out)
    dest = tmp_path / "signed"
    assert (
        twin.main(
            [
                "publish",
                *args,
                "--confirm",
                report["preview_id"],
                "--key",
                str(path),
                "--output",
                str(dest),
            ]
        )
        == 0
    )
    assert decode_message(dest.read_bytes())["payload"]["max_unit_minor"] == 25


@pytest.mark.parametrize(("previous", "minimum"), [(0, 18), (10, 14)])
def test_pool_preview_uses_both_shortfall_and_selected_experience(followup, previous, minimum):
    from humanai_coordination.market import CostPool

    vault, owner, later, ids, booked = followup
    key = remember(vault, booked, received=24, paid_minor=624, extra_minor=previous)
    shared = replace(later, pool=CostPool(90, 6))
    policy = {**POLICY, "extra_pickup_minor": 0}
    report = twin.preview(vault, shared, owner.public_key, ids, outcome_ids=[key], **policy)
    assert report["max_unit_minor"] == 28 and report["minimum_units"] == 18
    assert report["full_order_net_at_cap_minor"] == 24
    assert report["minimum_net_saving_minor"] == minimum
    assert "excludes your share" in report["reason"]
