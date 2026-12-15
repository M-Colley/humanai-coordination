"""Exercise the buyer's private price and pickup stock checks."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from humanai_coordination import household, market, twin
from humanai_coordination.messages import Identity, decode_message, verify_message

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)
SKU = "diapers-size-4"
COUNTS = ((20, 0), (14, 0), (16, 8), (10, 0))
POLICY = {
    "target_days": 10,
    "pack_size": 4,
    "reference_unit_minor": 31,
    "max_unit_minor": 27,
    "extra_pickup_minor": 90,
    "minimum_gain_minor": 63,
}


def _round(owner, now):
    stamp = int(now.timestamp())
    return market.Round(
        "pickup-forecast",
        SKU,
        "gb",
        "GBP",
        stamp + 600,
        Identity.generate().public_key,
        (owner.public_key,),
        (Identity.generate().public_key,),
        market.Pickup("community-hub", stamp + 3600, stamp + 7200, 1),
    )


def _tallies(day):
    return [
        {
            "date": (day - timedelta(days=9 - 3 * i)).isoformat(),
            "on_hand": count,
            "restocked": restocked,
        }
        for i, (count, restocked) in enumerate(COUNTS)
    ]


def _inventory(day):
    return household.Inventory.from_dict({"sku": SKU, "counts": _tallies(day)})


def _payload(message, round_, owner):
    return verify_message(message, owner.public_key, round_.coordinator)["payload"]


def _assert_pickup_payload(message, round_, owner):
    payload = _payload(message, round_, owner)
    agreement = payload.pop("agreement")
    assert len(agreement) == 64
    assert payload == {"quantity": 12, "reference_unit_minor": 31, "max_unit_minor": 18}


def test_approval_binds_private_price_and_public_pickup_terms():
    owner = Identity.generate()
    round_ = _round(owner, NOW)
    inventory = _inventory(NOW.date())
    now = NOW.timestamp()
    report = household.preview_need(round_, owner.public_key, inventory, now=now, **POLICY)
    assert report["status"] == "ready"
    assert report["pickup"] == round_.terms["pickup"]
    assert report["owner_limit_minor"] == 27
    assert report["quantity"] == 12
    assert report["max_unit_minor"] == 18
    assert report["extra_pickup_minor"] == 90
    assert report["minimum_gain_minor"] == 63
    assert report["minimum_net_saving_minor"] == 66

    new_pickup = replace(round_.pickup, ends_at=round_.pickup.ends_at + 60)
    for active, policy in (
        (round_, POLICY | {"extra_pickup_minor": 91}),
        (round_, POLICY | {"minimum_gain_minor": 64}),
        (replace(round_, pickup=new_pickup), POLICY),
    ):
        revised = household.preview_need(active, owner.public_key, inventory, now=now, **policy)
        assert revised["max_unit_minor"] == report["max_unit_minor"]
        assert revised["preview_id"] != report["preview_id"]
        with pytest.raises(ValueError, match="exact current preview"):
            household.approve_need(
                active, owner, inventory, confirm=report["preview_id"], now=now, **policy
            )
    message = household.approve_need(
        round_, owner, inventory, confirm=report["preview_id"], now=now, **POLICY
    )
    _assert_pickup_payload(message, round_, owner)


def test_pickup_delay_uses_latest_window_end_and_rounds_partial_days_up():
    owner = Identity.generate()
    round_ = _round(owner, NOW)
    day = NOW.date() - timedelta(days=2)
    inventory = _inventory(day)
    now = NOW.timestamp()
    end_at = (
        int(datetime.fromisoformat(day.isoformat()).replace(tzinfo=UTC).timestamp()) + 4 * 86400
    )
    pickup = market.Pickup("community-hub", end_at - 3600, end_at, 1)
    timely_round = replace(round_, pickup=pickup)
    delayed_round = replace(round_, pickup=replace(pickup, ends_at=end_at + 1))

    timely = household.preview_need(timely_round, owner.public_key, inventory, now=now, **POLICY)
    assert timely["status"] == "ready"
    assert timely["days_from_tally_to_pickup_end"] == 4
    assert timely["estimated_stock_at_pickup_end"] == 2
    delayed = household.preview_need(
        delayed_round, owner.public_key, inventory, now=now, **POLICY
    )
    assert delayed["status"] == "delayed"
    assert delayed["preview_id"] is None
    assert delayed["days_from_tally_to_pickup_end"] == 5
    assert delayed["estimated_stock_at_pickup_end"] == 0
    with pytest.raises(ValueError, match="fastest observed use"):
        household.approve_need(
            delayed_round, owner, inventory, confirm=timely["preview_id"], now=now, **POLICY
        )


def test_unaffordable_pickup_has_no_signable_preview():
    owner = Identity.generate()
    round_ = _round(owner, NOW)
    inventory = _inventory(NOW.date())
    policy = POLICY | {"extra_pickup_minor": 400}
    report = household.preview_need(
        round_, owner.public_key, inventory, now=NOW.timestamp(), **policy
    )
    assert report["status"] == "unaffordable"
    assert report["preview_id"] is None
    assert report["max_unit_minor"] is None
    with pytest.raises(ValueError, match="No positive price"):
        household.approve_need(
            round_, owner, inventory, confirm=None, now=NOW.timestamp(), **policy
        )


@pytest.mark.parametrize(
    ("has_pickup", "policy", "error"),
    [
        (True, {"extra_pickup_minor": None}, "additional pickup cost"),
        (True, {"extra_pickup_minor": -1}, "additional pickup cost"),
        (True, {"extra_pickup_minor": False}, "additional pickup cost"),
        (True, {"minimum_gain_minor": 0}, "positive minimum net gain"),
        (False, {"extra_pickup_minor": 0}, "agreed pickup terms"),
        (False, {"extra_pickup_minor": None, "minimum_gain_minor": 2}, "agreed pickup terms"),
    ],
)
def test_pickup_policy_requires_valid_private_terms(has_pickup, policy, error):
    owner = Identity.generate()
    round_ = _round(owner, NOW)
    if not has_pickup:
        round_ = replace(round_, pickup=None)
    options = POLICY | {"minimum_gain_minor": 1} | policy
    with pytest.raises(ValueError, match=error):
        household.preview_need(
            round_, owner.public_key, _inventory(NOW.date()), now=NOW.timestamp(), **options
        )


@pytest.mark.parametrize("encrypted", [False, True])
def test_pickup_cli_reviews_private_terms_and_exports_minimal_need(
    encrypted, tmp_path, capsys, monkeypatch
):
    owner = Identity.generate()

    # Exercise the first second of the UTC day. Today's noon would be a future count.
    class Morning(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 15, tzinfo=UTC).astimezone(tz)

    now = Morning.now(UTC)
    monkeypatch.setattr(twin, "datetime", Morning)
    monkeypatch.setattr(household, "datetime", Morning)
    monkeypatch.setattr(market, "time", now.timestamp)
    round_ = _round(owner, now)
    config = tmp_path / "round.json"
    config.write_text(json.dumps(round_.to_dict()), encoding="utf-8")
    key = tmp_path / "owner.key"
    owner.save(key)
    common = ["--round", str(config)]
    for field, value in POLICY.items():
        common.extend(["--" + field.replace("_", "-"), str(value)])
    counts = _tallies(now.date())
    if encrypted:
        capture = pytest.importorskip("aitwin.capture")
        vault_library = pytest.importorskip("aitwin.vault")
        vault_path = tmp_path / "counts.vault"
        passphrase = "synthetic pickup study counts"
        observations = [
            capture.observation(
                f"On hand {row['on_hand']} restocked {row['restocked']}",
                tags=["stock-count", SKU],
                uses=["recall"],
                occurred_at=f"{row['date']}T00:00:00+00:00",
            )
            for row in counts
        ]
        with vault_library.Vault.create(vault_path, passphrase) as vault:
            ids = vault.add_many(observations)
        monkeypatch.setattr(twin.getpass, "getpass", lambda _: passphrase)
        main, action = twin.main, "publish"
        common.extend(["--vault", str(vault_path), "--ids", *ids])
    else:
        facts = tmp_path / "inventory.json"
        facts.write_text(json.dumps({"sku": SKU, "counts": counts}), encoding="utf-8")
        main, action = household.main, "approve"
        common.extend(["--inventory", str(facts)])
    assert main(["preview", *common]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["minimum_net_saving_minor"] == 66
    need = tmp_path / "need.json"
    export = [
        action,
        *common,
        "--key",
        str(key),
        "--output",
        str(need),
        "--confirm",
        report["preview_id"],
    ]
    assert main(export) == 0
    _assert_pickup_payload(decode_message(need.read_bytes()), round_, owner)
