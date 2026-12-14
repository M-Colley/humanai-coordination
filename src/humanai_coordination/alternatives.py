"""Offer one revised pickup after the coordinator has closed an unsuccessful round."""

from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from time import time

from . import market
from .agents import Coordinator, Supplier, _database
from .messages import message_id


def describe(round_):
    return {
        "round_id": round_.round_id,
        "expires_at": round_.expires_at,
        "pickup": asdict(round_.pickup),
        **({"pool": asdict(round_.pool)} if round_.pool else {}),
    }


def revised(original, option):
    """Adopt new pickup terms while retaining this role's local roster and item."""
    extra = ("pool",) if isinstance(option, dict) and "pool" in option else ()
    market._shape(option, "round_id", "expires_at", "pickup", *extra)
    pool = market.CostPool.from_dict(option["pool"]) if extra else None
    pickup = market.Pickup.from_dict(option["pickup"])
    if (
        original.pickup is None
        or original.pickup.previous_round_id is not None
        or pickup.previous_round_id != original.round_id
    ):
        raise ValueError("The alternative must refer to the first pickup round.")
    return replace(
        original,
        round_id=option["round_id"],
        expires_at=option["expires_at"],
        pickup=pickup,
        pool=pool,
    )


def _ready(coordinator):
    _, state = coordinator._journal.load()
    return (
        state["phase"] == "no_deal"
        and not state["withdrawals"]
        and set(state.get("notified", [])) == set(coordinator.round.suppliers)
        and set(state["needs"]) == set(coordinator.round.buyers)
    )


def _decline(coordinator, sender, action):
    """Before joining, sign a refusal that ends this fixed cohort's revised round."""
    round_ = coordinator.round
    if sender not in round_.buyers:
        raise ValueError("Unexpected buyer.")
    notice = action["decline"]
    payload = market._read(round_, notice, "decline-pickup", (sender,), round_.coordinator)
    if payload != {"agreement": market._agreement(round_)}:
        raise ValueError("Refusal refers to a different pickup.")
    version, state = coordinator._journal.load()
    if state.get("refusal") != notice:
        round_.require_open()
        if state["phase"] != "collecting" or sender in state["needs"]:
            raise ValueError("Decline before joining. Withdraw an existing need separately.")
        state.update(phase="no_deal", refusal=notice)
        coordinator._journal.save(version, state)
    return {"declined": message_id(notice)}


def paired(agent, option):
    """Serve two agreements with the same identity, participants and supplier ledger."""
    child = revised(agent.round, option)
    if isinstance(agent, Coordinator):
        journal = Path(agent._journal.path)
        alternate = Coordinator(
            child, agent.identity, agent.routes, journal.with_name(journal.name + ".pickup")
        )

        async def primary(sender, action):
            result = await agent.handle(sender, action)
            if result.get("phase") == "no_deal" and _ready(agent) and time() < child.expires_at:
                _, state = alternate._journal.load()
                if state["phase"] in ("collecting", "review"):
                    result["alternative"] = describe(child)
            return result

        def permitted():
            return _ready(agent)

    elif isinstance(agent, Supplier):
        alternate = Supplier(child, agent.identity, agent.supply, agent.path)
        primary = agent.handle

        def permitted():
            # Reject a second inquiry before this seller has closed the first one.
            with closing(_database(agent.path)) as db:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inquiries'"
                ).fetchone()
                if not exists:
                    return False
                row = db.execute(
                    "SELECT closed FROM inquiries WHERE supplier=? AND coordinator=? AND round_id=?",
                    (agent.identity.public_key, agent.round.coordinator, agent.round.round_id),
                ).fetchone()
                return row == (1,)
    else:
        raise ValueError("Expected a coordinator or supplier agent.")

    async def secondary(sender, action):
        if not permitted():
            raise ValueError("The original pickup has not closed without a deal.")
        if isinstance(alternate, Coordinator) and set(action) == {"decline"}:
            return _decline(alternate, sender, action)
        return await alternate.handle(sender, action)

    return primary, (child, secondary)
