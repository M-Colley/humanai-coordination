"""Verify a household's approval against the current offer and the group receipt."""

import asyncio
from dataclasses import replace
from time import time

import pytest
from test_outcome_dialog import click, settle

from humanai_coordination import buyer, ledger, market
from humanai_coordination.console import OwnerConsole
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.pickup_practice import practice_owner


class _Deal:
    """A signed three-household round with a different price if one owner withdraws."""

    def __init__(self, *, certified=False):
        self.hub, self.shop, *self.owners = [Identity.generate() for _ in range(5)]
        keys = tuple(owner.public_key for owner in self.owners)
        self.group = market.Round(
            "current-offer",
            "diapers",
            "north",
            "GBP",
            int(time()) + 300,
            self.hub.public_key,
            keys,
            (self.shop.public_key,),
            approval_keys=tuple(sorted(keys)) if certified else (),
        )
        self.owner = self.owners[0]
        self.local = replace(self.group, buyers=(self.owner.public_key,))
        self.seller = replace(self.group, buyers=())
        self.needs = [
            market.need(
                self.group, owner, quantity=24, reference_unit_minor=29, max_unit_minor=28
            )
            for owner in self.owners
        ]
        self.need = self.needs[0]
        self.supply = market.Supply("diapers", "north", "GBP", 100, 19, 4, ((12, 27), (60, 25)))
        self.offers = self.propose(self.needs)
        self.approvals = [
            market.approve(self.group, owner, need, offer, confirm=message_id(offer))
            for owner, need, offer in zip(self.owners, self.needs, self.offers, strict=True)
        ]

    def propose(self, needs):
        request = market.request(self.group, self.hub, needs)
        quote = market.quote(self.seller, self.shop, request, self.supply)
        return market.propose(self.group, self.hub, needs, request, [quote])

    def update(self, phase, proposal=None, approval=None, **evidence):
        result = {"phase": phase, "proposal": proposal, "approval": approval, **evidence}
        return self.hub.sign(
            "update",
            self.group.round_id,
            {"delivery": "a" * 64, "result": result},
            self.owner.public_key,
        )


def test_approval_reply_cannot_acknowledge_a_previous_price_after_withdrawal(monkeypatch):
    deal = _Deal()
    revised = deal.propose(deal.needs[:2])[0]
    assert deal.offers[0]["payload"]["unit_minor"] == 25
    assert revised["payload"]["unit_minor"] == 27

    async def exchange(role, owner, peer, endpoint, body, **kwargs):
        if body["message"] is None:
            return deal.update("review", revised)
        assert body["message"]["payload"]["proposal_id"] == message_id(revised)
        return deal.update("review", deal.offers[0], deal.approvals[0])

    monkeypatch.setattr(buyer, "exchange", exchange)
    with pytest.raises(ValueError, match="did not acknowledge this approval"):
        asyncio.run(
            buyer.contact(
                deal.local, deal.owner, None, deal.need, "approve", confirm=message_id(revised)
            )
        )


@pytest.mark.parametrize("phase", ["collecting", "awaiting_quotes", "no_deal"])
def test_inactive_phase_cannot_reuse_an_earlier_offer(phase):
    deal = _Deal()
    for approval in (None, deal.approvals[0]):
        with pytest.raises(ValueError, match="proposal"):
            buyer.inspect_update(
                deal.local, deal.need, deal.update(phase, deal.offers[0], approval)
            )
    assert buyer.inspect_update(deal.local, deal.need, deal.update(phase)) == {
        "phase": phase,
        "approved": False,
    }


def test_review_requires_a_proposal():
    deal = _Deal()
    with pytest.raises(ValueError, match="proposal"):
        buyer.inspect_update(deal.local, deal.need, deal.update("review"))


def test_receipt_must_include_the_owners_exact_decision_even_for_the_same_quote(tmp_path):
    deal = _Deal(certified=True)
    reservation = market.finalize(deal.group, deal.hub, deal.needs, deal.offers, deal.approvals)
    terms = deal.offers[0]["payload"]
    receipt = ledger.reserve(
        deal.seller,
        deal.shop,
        terms["request"],
        terms["quote"],
        reservation,
        deal.supply,
        tmp_path / "stock.db",
    )
    evidence = {"reservation": reservation, "receipt": receipt}
    update = deal.update("reserved", deal.offers[0], deal.approvals[0], **evidence)
    assert buyer.inspect_update(deal.local, deal.need, update)["verified_approvals"] == 3

    # Recreating the proposal generates fresh commitments even for identical prices and needs.
    other = deal.propose(deal.needs)[0]
    assert other["payload"]["quote"] == terms["quote"]
    own = market.approve(deal.local, deal.owner, deal.need, other, confirm=message_id(other))
    for phase in ("review", "reserving", "declined", "expired"):
        report = buyer.inspect_update(deal.local, deal.need, deal.update(phase, other, own))
        assert report["approved"] and "verified_approvals" not in report
    with pytest.raises(ValueError, match="exact approved proposal"):
        buyer.inspect_update(
            deal.local, deal.need, deal.update("reserved", other, own, **evidence)
        )


def test_group_approval_before_join_during_review_and_after_reopen(root, tmp_path):
    from tkinter import Toplevel

    with practice_owner(tmp_path, pool=True, unanimous=True) as owner:
        ui = OwnerConsole(root, owner)
        settle(ui)
        expected = "All 3 households must approve the same plan."
        verified = "Verified all 3 household approvals for this plan."
        assert expected in ui.headline.get()
        assert verified not in ui.headline.get()
        assert "pinned supplier and other households see your public key" in ui.disclosure.cget(
            "text"
        )
        assert "Withdrawing ends this round for everyone." in ui.details.get("1.0", "end")
        click(ui, "join")
        assert ui.summary["phase"] == "no_deal"
        assert "verified_approvals" not in ui.summary
        click(ui, "alternative")
        ui.extra.set("0")
        click(ui, "preview")
        assert expected in ui.headline.get()
        click(ui, "join")
        assert ui.summary["phase"] == "review"
        assert expected in ui.headline.get() and verified not in ui.headline.get()
        assert "verified_approvals" not in ui.summary
        assert ui.buttons["withdraw"].cget("text") == "Withdraw and end round"
        plan = ui.summary["terms"]["plan_id"]
        assert f"Group plan ID {plan}" in ui.details.get("1.0", "end")
        click(ui, "approve")
        assert ui.summary["phase"] == "reserved"
        assert ui.summary["verified_approvals"] == 3
        assert verified in ui.headline.get()
        assert expected not in ui.headline.get()

        restored = replace(ui.owner, forecast_options={})
        reopened = OwnerConsole(Toplevel(root), restored, restored.existing_need())
        assert verified not in reopened.headline.get()
        click(reopened, "status")
        assert verified in reopened.headline.get()
        assert reopened.summary["terms"]["plan_id"] == plan
        assert reopened.buttons["approve"].instate(["disabled"])


@pytest.mark.parametrize("join", [False, True])
def test_decline_or_withdrawal_ends_the_group_plan_without_a_verified_count(root, tmp_path, join):
    with practice_owner(tmp_path, unanimous=True) as owner:
        ui = OwnerConsole(root, owner)
        settle(ui)
        click(ui, "join")
        click(ui, "alternative")
        if join:
            ui.extra.set("0")
            click(ui, "preview")
            click(ui, "join")
            assert ui.summary["phase"] == "review"
        click(ui, "withdraw")
        assert ui.summary["phase"] == ("withdrawn" if join else "opted_out")
        assert "verified_approvals" not in ui.summary
        assert "household approvals" not in ui.headline.get()
        assert "Group plan ID" not in ui.details.get("1.0", "end")
        assert ui.buttons["approve"].instate(["disabled"])
