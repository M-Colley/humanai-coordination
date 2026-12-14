"""Run a wholly synthetic buying group and two independent supplier agents."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from . import market
from .ledger import reserve, verify_receipt
from .messages import Identity


def run_demo(folder=None):
    if folder is None:
        with TemporaryDirectory(prefix="humanai-coordination-") as tmp:
            return run_demo(tmp)
    coordinator = Identity.generate()
    buyers = [Identity.generate() for _ in range(3)]
    suppliers = [Identity.generate(), Identity.generate()]
    round_ = market.Round(
        "diaper-demo",
        "diapers-size-4",
        "demo-pickup",
        "GBP",
        int(time()) + 60,
        coordinator.public_key,
        tuple(agent.public_key for agent in buyers),
        tuple(agent.public_key for agent in suppliers),
    )
    supplier_round = replace(round_, buyers=())
    buyer_rounds = [replace(round_, buyers=(agent.public_key,)) for agent in buyers]
    needs = [
        market.need(
            buyer_round,
            agent,
            quantity=quantity,
            reference_unit_minor=reference,
            max_unit_minor=cap,
        )
        for buyer_round, agent, quantity, reference, cap in zip(
            buyer_rounds,
            buyers,
            (24, 18, 30),
            (31, 34, 32),
            (28, 29, 27),
            strict=True,
        )
    ]
    request = market.request(round_, coordinator, needs)
    stocks = [
        market.Supply("diapers-size-4", "demo-pickup", "GBP", 100, 19, 4, ((12, 29), (60, 25))),
        market.Supply("diapers-size-4", "demo-pickup", "GBP", 80, 22, 4, ((12, 30), (60, 27))),
    ]
    quotes = [
        market.quote(supplier_round, agent, request, stock)
        for agent, stock in zip(suppliers, stocks, strict=True)
    ]
    proposals = market.propose(round_, coordinator, needs, request, quotes)
    reviews = [
        market.review(buyer_round, need, offer)
        for buyer_round, need, offer in zip(buyer_rounds, needs, proposals, strict=True)
    ]
    approvals = [
        market.approve(buyer_round, agent, need, offer, confirm=review["proposal_id"])
        for buyer_round, agent, need, offer, review in zip(
            buyer_rounds,
            buyers,
            needs,
            proposals,
            reviews,
            strict=True,
        )
    ]
    reservation = market.finalize(round_, coordinator, needs, proposals, approvals)
    winning_supplier = suppliers[0]
    receipt = reserve(
        supplier_round,
        winning_supplier,
        request,
        quotes[0],
        reservation,
        stocks[0],
        Path(folder) / "demo-inventory.db",
    )
    terms = verify_receipt(round_, reservation, receipt)
    return {
        "synthetic": True,
        "item": round_.sku,
        "currency": round_.currency,
        "participating_households": len(approvals),
        "reserved_units": terms["quantity"],
        "all_in_unit_minor": terms["unit_minor"],
        "household_savings_minor": [review["savings_minor"] for review in reviews],
        "total_household_savings_minor": sum(review["savings_minor"] for review in reviews),
        "supplier_modeled_margin_minor": terms["quantity"]
        * (terms["unit_minor"] - stocks[0].unit_cost_minor),
    }
