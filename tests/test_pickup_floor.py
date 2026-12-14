from dataclasses import replace

import pytest

from humanai_coordination import ledger, market, planning
from humanai_coordination.messages import Identity
from humanai_coordination.pickup import PickupFloor, PickupPriceUnavailable

NOW = 1_900_000_000
ITEM = {"sku": "diapers", "region": "north", "currency": "GBP"}


@pytest.fixture
def roles():
    coordinator, first, second, seller = (Identity.generate() for _ in range(4))
    round_ = market.Round(
        "shared",
        **ITEM,
        expires_at=NOW + 300,
        coordinator=coordinator.public_key,
        buyers=(first.public_key, second.public_key),
        suppliers=(seller.public_key,),
        pickup=market.Pickup("north-shop", NOW + 600, NOW + 900, 1),
    )
    return round_, coordinator, (first, second), seller


@pytest.fixture
def supply():
    return market.Supply(
        **ITEM,
        stock=100,
        unit_cost_minor=19,
        minimum_margin_minor=4,
        tiers=((24, 29), (60, 25)),
        pickup_floor=PickupFloor(390, 110),
    )


def _needs(round_, buyers, quantities=(32, 40)):
    return [
        market.need(
            round_, buyer, quantity=quantity, reference_unit_minor=29, max_unit_minor=28, now=NOW
        )
        for buyer, quantity in zip(buyers, quantities, strict=True)
    ]


def test_supply_loads_fixed_and_pickup_policies(supply):
    config = dict(
        **ITEM,
        stock=100,
        unit_cost_minor=19,
        minimum_margin_minor=4,
        tiers=[
            {"minimum_quantity": 24, "unit_minor": 29},
            {"minimum_quantity": 60, "unit_minor": 25},
        ],
    )
    fixed = replace(supply, pickup_floor=None)
    assert (
        market.Supply.from_dict(config)
        == market.Supply.from_dict({**config, "pickup_floor": None})
        == fixed
    )
    assert (
        market.Supply.from_dict(
            {**config, "pickup_floor": {"outside_surplus_minor": 390, "handling_minor": 110}}
        )
        == supply
    )
    with pytest.raises(ValueError, match="pickup floor"):
        market.Supply.from_dict({**config, "pickup_floor": 0})


@pytest.mark.parametrize(
    "override",
    [{"outside_surplus_minor": -1}, {"handling_minor": True}, {"minimum_gain_minor": 0}],
)
def test_pickup_floor_requires_whole_minor_units(override):
    with pytest.raises(ValueError, match="integer"):
        PickupFloor.from_dict({"outside_surplus_minor": 0, "handling_minor": 0, **override})


def test_pickup_price_uses_handoffs_and_tier(roles, supply):
    round_, _, _, _ = roles
    assert supply.price(round_, 72) == 26
    assert supply.price(replace(round_, pickup=replace(round_.pickup, handoffs=3)), 72) == 30
    assert replace(supply, tiers=((24, 31),)).price(round_, 72) == 31
    assert replace(supply, pickup_floor=None).price(round_, 72) == 25
    with pytest.raises(PickupPriceUnavailable, match="requires agreed pickup"):
        supply.price(replace(round_, pickup=None), 72)
    expensive = replace(supply, pickup_floor=PickupFloor(1_000_000_000, 110))
    with pytest.raises(PickupPriceUnavailable, match="supported unit price"):
        expensive.price(round_, 72)


def test_quote_plan_and_reservation_share_the_pickup_price(roles, supply, tmp_path):
    round_, coordinator, buyers, seller = roles
    supplier_round = replace(round_, buyers=())
    needs = _needs(round_, buyers)
    request = market.request(round_, coordinator, needs, now=NOW)
    path = tmp_path / "stock.sqlite"
    quote = ledger.quote(supplier_round, seller, request, supply, path, now=NOW)
    report = planning.plan(seller.public_key, supply, path, [(supplier_round, request)], now=NOW)
    assert quote["payload"]["unit_minor"] == report["requests"][0]["unit_minor"] == 26
    assert set(quote["payload"]).isdisjoint(
        {"outside_surplus_minor", "handling_minor", "minimum_gain_minor"}
    )
    proposals = market.propose(round_, coordinator, needs, request, [quote], now=NOW)
    decisions = [
        market.approve(
            round_, buyer, need, proposal, confirm=market.message_id(proposal), now=NOW
        )
        for buyer, need, proposal in zip(buyers, needs, proposals, strict=True)
    ]
    reservation = market.finalize(round_, coordinator, needs, proposals, decisions, now=NOW)
    higher_gain = replace(supply, pickup_floor=PickupFloor(390, 110, 50))
    with pytest.raises(ledger.Unavailable, match="current volume policy"):
        ledger.reserve(
            supplier_round, seller, request, quote, reservation, higher_gain, path, now=NOW
        )
    receipt = ledger.reserve(
        supplier_round, seller, request, quote, reservation, supply, path, now=NOW
    )
    terms = ledger.verify_receipt(round_, reservation, receipt)
    assert terms["unit_minor"] == 26
    assert terms["pickup"] == round_.terms["pickup"]
    report = planning.plan(seller.public_key, supply, path, [(supplier_round, request)], now=NOW)
    assert report["bookings"][0]["unit_minor"] == 26
    assert report["inventory"]["booked_units"] == 72


def test_planning_keeps_pickup_ineligible_demand_visible(roles, supply, tmp_path):
    round_, coordinator, buyers, seller = roles
    legacy = replace(round_, round_id="legacy", pickup=None)
    request = market.request(round_, coordinator, _needs(round_, buyers), now=NOW)
    legacy_request = market.request(
        legacy, coordinator, _needs(legacy, buyers, (50, 60)), now=NOW
    )
    observations = [
        (replace(r, buyers=()), q) for r, q in ((round_, request), (legacy, legacy_request))
    ]
    report = planning.plan(
        seller.public_key, supply, tmp_path / "stock.sqlite", observations, now=NOW
    )
    rows = {row["round_id"]: row for row in report["requests"]}
    assert rows["legacy"]["status"] == "policy_ineligible"
    assert "requires agreed pickup terms" in rows["legacy"]["reason"]
    assert rows["shared"]["status"] == "available"
    assert report["demand"]["open_policy_ineligible_units"] == 110
    assert report["demand"]["open_unbooked_units"] == 182
    assert report["demand"]["open_tier_eligible_units"] == 72
    assert report["demand"]["open_stock_shortfall_units"] == 0
