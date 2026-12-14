"""A supplier can cover fixed costs if fewer units reach the pickup."""

import json
from dataclasses import asdict, replace
from itertools import product

import pytest

from humanai_coordination import ledger, market, planning
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.pickup import PickupFloor, PickupPriceUnavailable, supplier_minimum

NOW = 1_900_000_000
ITEM = {"sku": "diapers", "region": "north", "currency": "GBP"}
COSTS = {"outside_surplus_minor": 390, "handling_minor": 110}


def policy(**options):
    return market.Supply.from_dict(
        {
            **ITEM,
            "stock": 100,
            "unit_cost_minor": 19,
            "minimum_margin_minor": 4,
            "tiers": [{"minimum_quantity": 60, "unit_minor": 25}],
            "pickup_floor": {**COSTS, **options},
        }
    )


@pytest.fixture
def group():
    hub, seller, first, second = (Identity.generate() for _ in range(4))
    buyers = (first, second)
    round_ = market.Round(
        "pickup",
        **ITEM,
        expires_at=NOW + 300,
        coordinator=hub.public_key,
        buyers=tuple(b.public_key for b in buyers),
        suppliers=(seller.public_key,),
        pickup=market.Pickup("north-shop", NOW + 600, NOW + 900, 1),
    )
    needs = [
        market.need(round_, b, quantity=36, reference_unit_minor=29, max_unit_minor=27, now=NOW)
        for b in buyers
    ]
    return round_, hub, seller, buyers, needs, market.request(round_, hub, needs, now=NOW)


@pytest.mark.parametrize("bad", [True, False, 1.5, "6", -1, 10_001, None])
def test_shortfall_requires_whole_supported_quantities(bad):
    with pytest.raises(ValueError, match="shortfall"):
        policy(shortfall_units=bad)
    with pytest.raises(ValueError, match="shortfall"):
        supplier_minimum(72, 19, 4, 390, 1, 110, shortfall_units=bad)


def test_config_roundtrip_and_legacy_price(group):
    round_ = group[0]
    assert policy() == policy(shortfall_units=0)
    assert policy().price(round_, 72) == 26
    for options in (
        {"shortfall_units": 6},
        {"minimum_gain_minor": 10, "shortfall_units": 10_000},
    ):
        floor = policy(**options).pickup_floor
        assert PickupFloor.from_dict(json.loads(json.dumps(asdict(floor)))) == floor
    for bad in (
        {"shortfall_units": 1},
        {**COSTS, "shortfall": 6},
        {**COSTS, "shortfall_units": 3, "extra": 1},
    ):
        with pytest.raises(ValueError, match="configuration"):
            PickupFloor.from_dict(bad)


def test_shortfall_protects_unit_margin_and_fixed_costs(group):
    round_ = group[0]
    assert policy(shortfall_units=6).price(round_, 72) == 27
    assert supplier_minimum(72, 19, 4, 0, 1, 0, shortfall_units=6) == 23
    assert policy(shortfall_units=6, minimum_gain_minor=28).price(round_, 72) == 27
    assert policy(shortfall_units=6, minimum_gain_minor=29).price(round_, 72) == 28
    assert (
        policy(shortfall_units=6).price(
            replace(round_, pickup=replace(round_.pickup, handoffs=3)), 72
        )
        == 30
    )
    assert policy(shortfall_units=71).price(round_, 72) == 520
    assert replace(policy(shortfall_units=6), tiers=((60, 30),)).price(round_, 72) == 30


@pytest.mark.parametrize("missing", [72, 73, 10_000])
def test_full_shortfall_declines_quote_and_keeps_demand_visible(group, tmp_path, missing):
    round_, _, seller, _, _, request = group
    role = replace(round_, buyers=())
    supply = policy(shortfall_units=missing)
    path = tmp_path / "stock.sqlite"
    with pytest.raises(PickupPriceUnavailable, match="paid units"):
        supply.price(role, 72)
    with pytest.raises(ledger.Unavailable, match="paid units"):
        ledger.quote(role, seller, request, supply, path, now=NOW)
    report = planning.plan(seller.public_key, supply, path, [(role, request)], now=NOW)
    assert report["requests"][0]["status"] == "policy_ineligible"
    assert report["demand"]["open_policy_ineligible_units"] == 72
    assert not path.exists()


def test_shortfall_changes_the_signed_price_and_preserves_the_reservation_quantity(
    group, tmp_path
):
    round_, hub, seller, buyers, needs, request = group
    role = replace(round_, buyers=())
    supply = policy(shortfall_units=6)
    path = tmp_path / "stock.sqlite"
    quote = ledger.quote(role, seller, request, supply, path, now=NOW)
    report = planning.plan(seller.public_key, supply, path, [(role, request)], now=NOW)
    assert quote["payload"]["unit_minor"] == report["requests"][0]["unit_minor"] == 27
    assert "shortfall_units" not in json.dumps(quote)
    offers = market.propose(round_, hub, needs, request, [quote], now=NOW)
    approvals = [
        market.approve(round_, owner, need, offer, confirm=message_id(offer), now=NOW)
        for owner, need, offer in zip(buyers, needs, offers, strict=True)
    ]
    reservation = market.finalize(round_, hub, needs, offers, approvals, now=NOW)
    args = (role, seller, request, quote, reservation)
    with pytest.raises(ledger.Unavailable, match="current volume policy"):
        ledger.reserve(*args, policy(shortfall_units=12), path, now=NOW)
    receipt = ledger.reserve(*args, supply, path, now=NOW)
    terms = ledger.verify_receipt(round_, reservation, receipt)
    assert terms["unit_minor"] == 27 and terms["quantity"] == 72
    assert "shortfall_units" not in json.dumps(receipt)
    assert (
        planning.plan(seller.public_key, supply, path, [], now=NOW)["inventory"][
            "available_units"
        ]
        == 28
    )


def test_shortfall_grid_returns_lowest_feasible_whole_price_or_declines():
    grid = product(
        (1, 8, 18, 72, 10_000),
        (0, 1, 6, 18, 71, 72, 10_000),
        (0, 19),
        (1, 4, 10),
        (0, 390),
        (1, 3),
        (0, 110),
        (1, 30),
    )
    for quantity, missing, cost, margin, outside, handoffs, fee, gain in grid:
        args = (quantity, cost, margin, outside, handoffs, fee, gain)
        paid = quantity - missing
        if paid <= 0:
            with pytest.raises(PickupPriceUnavailable):
                supplier_minimum(*args, shortfall_units=missing)
            continue
        price = supplier_minimum(*args, shortfall_units=missing)
        fixed = outside + handoffs * fee
        assert price - cost >= margin
        assert paid * (price - cost) - fixed >= gain
        assert price - 1 - cost < margin or paid * (price - 1 - cost) - fixed < gain
