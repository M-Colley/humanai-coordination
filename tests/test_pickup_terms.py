import asyncio
import json
from importlib import import_module
from pathlib import Path

import pytest

with pytest.MonkeyPatch.context() as repo_path:
    repo_path.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    pickup_terms = import_module("scripts.pickup_terms")
    study = import_module("scripts.verify_counteroffer")

buyer_limit = pickup_terms.buyer_limit
supplier_minimum = pickup_terms.supplier_minimum


def test_signed_rounds_match_the_public_rehearsal():
    path = Path(__file__).resolve().parents[1] / "research" / "counteroffer.json"
    results = asyncio.run(study.experiment())
    assert results == json.loads(path.read_text(encoding="utf-8"))
    initial, shared = results["shared_pickup"]
    assert initial["round"] != shared["round"]
    assert initial["reserved_units"] == 0
    assert shared["receipts_verified"] == 3
    assert shared["household_net_gains_minor"] == [42, 24, 60]
    assert shared["supplier_net_gain_minor"] == 4
    assert results["no_permission_to_retry"] == [initial]


def test_unaffordable_collection_stops_before_a_second_quote():
    _, final = asyncio.run(study.negotiate((0, 522, 0)))
    assert final["phase"] == "declined_locally"
    assert "quoted_unit_minor" not in final
    assert final["reserved_units"] == 0


@pytest.mark.parametrize("choices", [(True,), (True, 1, True), (True, "no", True)])
def test_need_an_explicit_choice_for_every_household(choices):
    with pytest.raises(ValueError, match="must decide"):
        asyncio.run(study.negotiate(opt_in=choices))


@pytest.mark.parametrize(("pickup", "expected"), [(53, 26), (54, 25)])
def test_household_pickup_boundary(pickup, expected):
    price = buyer_limit(18, 29, 29, pickup)
    assert price == expected
    assert 18 * (29 - price) - pickup >= 1
    assert 18 * (29 - price - 1) - pickup < 1


def test_household_price_limit_applies_and_gain_is_strictly_positive():
    assert buyer_limit(10_000, 29, 29, 0) == 28
    assert buyer_limit(18, 29, 25, 0) == 25
    assert buyer_limit(18, 29, 29, 0, minimum_gain=19) == 27
    assert buyer_limit(1, 2, 2, 0) == 1
    assert buyer_limit(1, 2, 2, 1) is None
    assert buyer_limit(1, 1, 1, 0) is None


@pytest.mark.parametrize(("handoffs", "expected"), [(3, 30), (1, 26)])
def test_supplier_handoff_boundary(handoffs, expected):
    price = supplier_minimum(72, 19, 4, 390, handoffs, 110)
    assert price == expected
    assert 72 * (price - 19) - handoffs * 110 - 390 >= 1
    assert 72 * (price - 20) - handoffs * 110 - 390 < 1


def test_supplier_uses_the_margin_floor_and_accepts_an_exact_positive_gain():
    assert supplier_minimum(72, 19, 4, 0, 1, 0) == 23
    assert supplier_minimum(72, 19, 4, 390, 3, 110, minimum_gain=72) == 30
    assert supplier_minimum(72, 19, 4, 390, 3, 110, minimum_gain=73) == 31
    assert supplier_minimum(10_000, 0, 1, 0, 1, 0) == 1


@pytest.mark.parametrize("quantity", [True, 1.0, 0, 10_001])
def test_both_functions_require_supported_whole_unit_quantities(quantity):
    with pytest.raises(ValueError, match="quantity"):
        buyer_limit(quantity, 29, 29, 0)
    with pytest.raises(ValueError, match="quantity"):
        supplier_minimum(quantity, 19, 4, 390, 1, 110)


@pytest.mark.parametrize(
    ("field", "value"),
    [("direct_unit", 0), ("owner_limit", False), ("extra_pickup", -1), ("minimum_gain", 0)],
)
def test_household_inputs_require_valid_whole_pence(field, value):
    inputs = dict(quantity=18, direct_unit=29, owner_limit=29, extra_pickup=0, minimum_gain=1)
    inputs[field] = value
    with pytest.raises(ValueError, match="integer"):
        buyer_limit(**inputs)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("unit_cost", False),
        ("minimum_margin", 0),
        ("outside_surplus", -1),
        ("handoffs", 0),
        ("handling", 1.5),
        ("minimum_gain", False),
    ],
)
def test_supplier_inputs_require_valid_whole_pence(field, value):
    inputs = dict(
        quantity=72,
        unit_cost=19,
        minimum_margin=4,
        outside_surplus=390,
        handoffs=1,
        handling=110,
        minimum_gain=1,
    )
    inputs[field] = value
    with pytest.raises(ValueError, match="integer"):
        supplier_minimum(**inputs)
