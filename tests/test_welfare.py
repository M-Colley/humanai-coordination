import json
from dataclasses import replace
from importlib import import_module
from pathlib import Path

import pytest

from humanai_coordination.demo import run_demo
from humanai_coordination.market import Round, Supply

with pytest.MonkeyPatch.context() as repo_path:
    repo_path.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    welfare = import_module("scripts.evaluate_welfare")

evaluate, evaluate_demo, main = welfare.evaluate, welfare.evaluate_demo, welfare.main


def test_matched_direct_and_pooled_prices_match_the_exchange():
    report = evaluate_demo()
    exchange = run_demo()
    assert report["units"] == exchange["reserved_units"] == 72
    assert [row["pooled_unit_minor"] for row in report["households"]] == [
        exchange["all_in_unit_minor"]
    ] * 3
    assert [row["direct_unit_minor"] for row in report["households"]] == [29, 29, 29]
    assert [row["break_even_extra_pickup_minor"] for row in report["households"]] == [96, 72, 120]
    assert report["household_net_benefit_minor"] == 288
    assert report["minimum_household_net_benefit_minor"] == 72
    winner, other = report["suppliers"]
    assert winner["pooled_gross_margin_minor"] == exchange["supplier_modeled_margin_minor"]
    assert winner["gross_margin_change_minor"] == winner["surplus_change_minor"] == -288
    assert other["direct_orders"] == other["pooled_orders"] == other["surplus_change_minor"] == 0
    assert report["total_surplus_change_minor"] == 0
    assert not report["no_participant_loses"]
    assert not report["mutual_improvement"]


@pytest.mark.parametrize(
    ("handling", "seller_change", "no_loss", "mutual"),
    [(143, -2, False, False), (144, 0, True, False), (145, 2, True, True), (180, 72, True, True)],
)
def test_supplier_break_even_is_exact(handling, seller_change, no_loss, mutual):
    report = evaluate_demo(handling_minor=handling)
    winner = report["suppliers"][0]
    assert winner["orders_avoided"] == 2
    assert winner["break_even_handling_minor"] == {"numerator": 144, "denominator": 1}
    assert winner["surplus_change_minor"] == seller_change
    assert report["no_participant_loses"] is no_loss
    assert report["pareto_improvement"] is no_loss
    assert report["mutual_improvement"] is mutual


def test_positive_total_can_hide_one_households_net_loss():
    report = evaluate_demo(
        direct_pickup_minor=(15, 0, 5), pooled_pickup_minor=(20, 73, 5), handling_minor=180
    )
    assert [row["net_benefit_minor"] for row in report["households"]] == [91, -1, 120]
    assert report["household_net_benefit_minor"] == 210
    assert report["minimum_household_net_benefit_minor"] == -1
    assert report["total_surplus_change_minor"] == 282
    assert not report["no_participant_loses"]
    assert not report["mutual_improvement"]


def test_neutral_households_and_supplier_have_no_improvement():
    report = evaluate_demo(pooled_pickup_minor=(96, 72, 120), handling_minor=144)
    assert report["minimum_household_net_benefit_minor"] == 0
    assert report["total_surplus_change_minor"] == 0
    assert report["no_participant_loses"]
    assert not report["pareto_improvement"]
    assert not report["mutual_improvement"]


@pytest.fixture
def stock_market():
    round_ = Round("welfare", "item", "pickup", "GBP", 100, "00" * 32, (), ("01" * 32, "02" * 32))
    supplies = (
        Supply("item", "pickup", "GBP", 25, 18, 4, ((10, 25),)),
        Supply("item", "pickup", "GBP", 40, 20, 4, ((10, 28), (40, 26))),
    )
    return round_, supplies


def test_direct_allocation_respects_stock_across_orders(stock_market):
    round_, supplies = stock_market
    report = evaluate(
        round_,
        (20, 20),
        supplies,
        direct_pickup_minor=(0, 0),
        pooled_pickup_minor=(0, 0),
        handling_minor=0,
    )
    assert [row["direct_unit_minor"] for row in report["households"]] == [25, 28]
    assert [row["direct_units"] for row in report["suppliers"]] == [20, 20]
    assert report["pooled_seller"] == 1


@pytest.mark.parametrize("quantities", [(8, 12), (24, 24, 24)])
def test_rejects_unavailable_comparable_baseline(stock_market, quantities):
    round_, supplies = stock_market
    pickup = (0,) * len(quantities)
    with pytest.raises(ValueError, match="comparable direct orders"):
        evaluate(
            round_,
            quantities,
            supplies,
            direct_pickup_minor=pickup,
            pooled_pickup_minor=pickup,
            handling_minor=0,
        )


def test_rejects_unmatched_direct_terms_when_only_pooled_order_is_possible(stock_market):
    round_, supplies = stock_market
    other_pickup = replace(supplies[0], region="other", stock=40)
    large_order_only = replace(supplies[1], tiers=((40, 26),))
    with pytest.raises(ValueError, match="comparable direct orders"):
        evaluate(
            round_,
            (20, 20),
            (other_pickup, large_order_only),
            direct_pickup_minor=(0, 0),
            pooled_pickup_minor=(0, 0),
            handling_minor=0,
        )


def test_rejects_when_no_pooled_supplier_has_enough_stock(stock_market):
    round_, supplies = stock_market
    with pytest.raises(ValueError, match="combined order"):
        evaluate(
            round_,
            (25, 30),
            supplies,
            direct_pickup_minor=(0, 0),
            pooled_pickup_minor=(0, 0),
            handling_minor=0,
        )


@pytest.mark.parametrize("pickup", [(0, 0), (0, -1, 0), (0, 0.5, 0)])
def test_explicit_pickup_costs_require_valid_values(pickup):
    with pytest.raises(ValueError, match="pickup cost"):
        evaluate_demo(pooled_pickup_minor=pickup)


def test_check_cli_emits_only_synthetic_scenarios(capsys):
    main(["--check"])
    report = json.loads(capsys.readouterr().out)
    snapshot = Path(__file__).resolve().parents[1] / "research" / "welfare.json"
    assert report == json.loads(snapshot.read_text(encoding="utf-8"))
    assert report["synthetic"]
    assert [scenario["handling_per_order_minor"] for scenario in report["scenarios"]] == [
        0,
        144,
        180,
    ]
