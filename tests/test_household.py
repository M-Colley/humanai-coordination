"""Exercise the local inventory forecast and owner approval path."""

import json
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from time import time

import pytest

from humanai_coordination import household, market
from humanai_coordination.messages import Identity, decode_message, verify_message

DAY = date(2026, 12, 14)
NOW = datetime(2026, 12, 14, 12, tzinfo=UTC).timestamp()
POLICY = {
    "target_days": 10,
    "pack_size": 4,
    "reference_unit_minor": 31,
    "max_unit_minor": 27,
}


@pytest.fixture
def buyer_round():
    owner = Identity.generate()
    return (
        market.Round(
            "household-test",
            "diapers-size-4",
            "gb",
            "GBP",
            int(NOW) + 3600,
            Identity.generate().public_key,
            (owner.public_key,),
            (Identity.generate().public_key,),
        ),
        owner,
    )


def records(day=DAY, quantities=(20, 14, 16, 10), restocked=(0, 0, 8, 0)):
    return {
        "sku": "diapers-size-4",
        "counts": [
            {
                "date": (day - timedelta(days=9 - 3 * i)).isoformat(),
                "on_hand": quantity,
                "restocked": added,
            }
            for i, (quantity, added) in enumerate(zip(quantities, restocked, strict=True))
        ],
    }


def preview(round_, owner, data=None, **policy):
    inventory = household.Inventory.from_dict(records() if data is None else data)
    return household.preview_need(
        round_, owner.public_key, inventory, now=NOW, **(POLICY | policy)
    )


def test_confirmed_forecast_sends_only_the_ordinary_need_payload(buyer_round):
    round_, owner = buyer_round
    inventory = household.Inventory.from_dict(records())
    result = preview(round_, owner)
    assert result == household.preview_need(
        round_, owner.public_key, inventory, now=NOW, **POLICY
    )
    assert result["status"] == "ready"
    assert (result["observed_days"], result["observed_depletion"]) == (9, 18)
    assert result["daily_usage"] == 2
    assert result["quantity"] == 12 and result["quantity_range"] == [12, 12]
    approval = household.approve_need(
        round_, owner, inventory, confirm=result["preview_id"], now=NOW, **POLICY
    )
    assert verify_message(approval, owner.public_key, round_.coordinator)["payload"] == {
        "quantity": 12,
        "reference_unit_minor": 31,
        "max_unit_minor": 27,
    }
    assert result["preview_id"] not in json.dumps(approval)


def test_confirmation_binds_inventory_prices_and_trusted_peers(buyer_round):
    round_, owner = buyer_round
    data = records()
    current = household.Inventory.from_dict(data)
    original = preview(round_, owner)
    data["counts"][0]["on_hand"] -= 1
    data["counts"][1]["restocked"] += 1
    corrected = household.Inventory.from_dict(data)
    revised = preview(round_, owner, data)
    assert original["quantity"] == revised["quantity"]
    assert original["preview_id"] != revised["preview_id"]
    for active, inventory, policy in (
        (round_, corrected, POLICY),
        (round_, current, POLICY | {"max_unit_minor": 26}),
        (replace(round_, suppliers=(Identity.generate().public_key,)), current, POLICY),
    ):
        with pytest.raises(ValueError, match="exact current preview"):
            household.approve_need(
                active, owner, inventory, confirm=original["preview_id"], now=NOW, **policy
            )


@pytest.mark.parametrize(
    ("data", "policy", "status"),
    [
        (records(), {"target_days": 4}, "enough_stock"),
        (records(DAY - timedelta(days=3)), {}, "stale_count"),
        (records(quantities=(14, 0, 7, 6)), {}, "insufficient_data"),
        (
            records(quantities=(40, 39, 18, 17), restocked=(0, 0, 0, 0)),
            {},
            "uncertain",
        ),
    ],
)
def test_stale_uncertain_and_no_op_results_cannot_be_signed(buyer_round, data, policy, status):
    round_, owner = buyer_round
    observed = preview(round_, owner, data, **policy)
    assert observed["status"] == status and observed["preview_id"] is None
    if status == "insufficient_data":
        assert observed["excluded_zero_stock_intervals"] == 2
    with pytest.raises(ValueError, match=observed["reason"].rstrip(".")):
        household.approve_need(
            round_,
            owner,
            household.Inventory.from_dict(data),
            confirm=None,
            now=NOW,
            **(POLICY | policy),
        )


def test_impossible_counts_and_historical_approval_are_rejected(buyer_round):
    round_, owner = buyer_round
    data = records()
    data["counts"][1]["on_hand"] = 21
    with pytest.raises(ValueError, match="rose beyond"):
        household.Inventory.from_dict(data)
    data = records()
    data["counts"][1]["date"] = data["counts"][0]["date"]
    with pytest.raises(ValueError, match="distinct days"):
        household.Inventory.from_dict(data)
    day = DAY - timedelta(days=1)
    inventory = household.Inventory.from_dict(records(day))
    past = household.preview_need(
        round_, owner.public_key, inventory, as_of=day, now=NOW, **POLICY
    )
    assert past["status"] == "ready"
    with pytest.raises(ValueError, match="preview for today"):
        household.approve_need(
            round_, owner, inventory, confirm=past["preview_id"], as_of=day, now=NOW, **POLICY
        )


def test_due_day_projection_counts_elapsed_use(buyer_round):
    round_, owner = buyer_round
    fresh = preview(round_, owner, target_days=9, pack_size=1)
    aging = preview(round_, owner, records(DAY - timedelta(days=2)), target_days=9, pack_size=1)
    assert fresh["quantity"] == 8 and aging["quantity"] == 12


def test_cli_preview_and_sign_exact_new_file(buyer_round, tmp_path, capsys, monkeypatch):
    model, owner = buyer_round
    current = datetime.now(UTC).date()
    monkeypatch.setattr(household, "_today", lambda _now: current)
    model = replace(model, expires_at=int(time()) + 600)
    key = tmp_path / "owner.key"
    owner.save(key)
    round_path = tmp_path / "round.json"
    round_path.write_text(json.dumps(asdict(model)), encoding="utf-8")
    facts = tmp_path / "inventory.json"
    facts.write_text(json.dumps(records(current)), encoding="utf-8")
    output = tmp_path / "need.json"
    common = [
        "--round",
        str(round_path),
        "--inventory",
        str(facts),
        "--target-days",
        "10",
        "--pack-size",
        "4",
        "--reference-unit-minor",
        "31",
        "--max-unit-minor",
        "27",
    ]
    assert household.main(["preview", *common]) == 0
    local = json.loads(capsys.readouterr().out)
    assert local["buyer"] == owner.public_key and local["status"] == "ready"
    sign = ["approve", *common, "--key", str(key), "--output", str(output), "--confirm"]
    assert household.main([*sign, "incorrect"]) == 1
    assert not output.exists()
    assert household.main([*sign, local["preview_id"]]) == 0
    envelope = decode_message(output.read_bytes())
    assert envelope["payload"]["quantity"] == 12
    assert household.main([*sign, local["preview_id"]]) == 1
    assert decode_message(output.read_bytes()) == envelope
