"""Fetch an aggregate collection statement through an authenticated coordinator."""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from unittest.mock import patch

import pytest
from test_outcomes import booking

from humanai_coordination import alternatives, buyer, handoff
from humanai_coordination.agents import Coordinator
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import certificate, listen


def _booked(group, hub, endpoint, need, result, path):
    owner = need["sender"]
    agent = Coordinator(group, hub, {result["receipt"]["sender"]: endpoint}, path)
    version, state = agent._journal.load()
    state.update(
        phase="reserved",
        needs={owner: need},
        receipt=result["receipt"],
        reservation={"reservation": result["reservation"]},
        approvals={owner: result["approval"]},
        offers={owner: result["proposal"]},
    )
    agent._journal.save(version, state)
    return agent


def test_household_fetches_signed_count_without_contacting_the_seller_directly(tmp_path):
    owner, hub, seller, other = (Identity.generate() for _ in range(4))
    role, need, update = booking(tmp_path, owner=owner, supplier=seller, coordinator=hub)
    group = replace(role, buyers=(owner.public_key, other.public_key))
    result = update["payload"]["result"]
    receipt = result["receipt"]
    evidence = handoff.issue(role, seller, result["reservation"], receipt, collected=66)
    query = {"pickup_receipt": message_id(receipt), "need_id": message_id(need)}
    calls = []

    async def merchant(sender, action):
        assert sender == hub.public_key
        assert action == {"pickup_receipt": message_id(receipt)}
        calls.append(action)
        if len(calls) == 1:
            return {"handoff": None}
        if len(calls) == 2:
            return {"handoff": {**evidence, "signature": "0" * 128}}
        return {"handoff": evidence}

    def invoke(port):
        for name, data in (
            ("round", role.to_dict()),
            ("need", need),
            ("route", dict(host="127.0.0.1", port=port, certificate="hub/public.pem")),
        ):
            (tmp_path / name).write_text(json.dumps(data), encoding="utf8")
        owner.save(tmp_path / "owner")
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "humanai_coordination.live",
                "status",
                "--route",
                "route",
                "--key",
                "owner",
                "--round",
                "round",
                "--need",
                "need",
                "--save-handoff",
                "collected",
                "--proof",
                "booking",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )

    async def run():
        for folder in ("hub", "seller"):
            certificate(tmp_path / folder, "127.0.0.1")
        async with listen(
            replace(group, buyers=()), seller, (hub.public_key,), merchant, tmp_path / "seller"
        ) as endpoint:
            agent = _booked(group, hub, endpoint, need, result, tmp_path / "journal")
            with pytest.raises(ValueError):
                await agent.handle(other.public_key, query)
            with pytest.raises(ValueError):
                await agent.handle(owner.public_key, {**query, "pickup_receipt": "f" * 64})
            assert not calls
            assert await agent.handle(owner.public_key, query) == {"handoff": None}
            with pytest.raises(ValueError, match="signature"):
                await agent.handle(owner.public_key, query)
            assert "handoff" not in agent._journal.load()[1]
            option = replace(
                group,
                round_id="later",
                pickup=replace(group.pickup, previous_round_id=group.round_id, site="other"),
            )
            primary, _ = alternatives.paired(agent, alternatives.describe(option))
            async with listen(group, hub, group.buyers, primary, tmp_path / "hub") as route:
                proc = await asyncio.to_thread(invoke, route.port)
                assert proc.returncode == 0, proc.stderr
                assert json.loads(proc.stdout)["handoff"] == evidence["payload"]
                assert json.loads((tmp_path / "collected").read_text()) == evidence
                saved = json.loads((tmp_path / "booking").read_text())
                assert buyer.inspect_update(role, need, saved)["receipt_id"] == message_id(
                    receipt
                )
                assert len(calls) == 3

        # A restarted coordinator must recheck the evidence and each caller with the shop offline.
        restarted = Coordinator(group, hub, agent.routes, tmp_path / "journal")
        assert await restarted.handle(owner.public_key, query) == {"handoff": evidence}
        with pytest.raises(ValueError):
            await restarted.handle(other.public_key, query)
        with pytest.raises(ValueError):
            await restarted.handle(owner.public_key, {**query, "need_id": "0" * 64})
        version, state = restarted._journal.load()
        state["handoff"]["payload"]["released"] = 999
        restarted._journal.save(version, state)
        with pytest.raises(ValueError, match="signature"):
            await restarted.handle(owner.public_key, query)

    asyncio.run(run())


@pytest.mark.parametrize("late", ["same", "pending", "conflict"])
def test_earliest_verified_handoff_survives_overlapping_requests(tmp_path, late):
    owner, hub, seller, other = (Identity.generate() for _ in range(4))
    role, need, update = booking(tmp_path, owner=owner, supplier=seller, coordinator=hub)
    group = replace(role, buyers=(owner.public_key, other.public_key))
    result = update["payload"]["result"]
    receipt = result["receipt"]
    agent = _booked(group, hub, None, need, result, tmp_path / "journal")
    query = {"pickup_receipt": message_id(receipt), "need_id": message_id(need)}
    first = handoff.issue(role, seller, result["reservation"], receipt, collected=66)
    delayed = {
        "same": first,
        "pending": None,
        "conflict": handoff.issue(role, seller, result["reservation"], receipt, collected=64),
    }[late]

    async def run():
        started = asyncio.Event()
        resume = asyncio.Event()

        async def reply(*args):
            if not started.is_set():
                started.set()
                await resume.wait()
                return {"payload": {"result": {"handoff": delayed}}}
            return {"payload": {"result": {"handoff": first}}}

        with patch("humanai_coordination.agents.exchange", reply):
            slow = asyncio.create_task(agent.handle(owner.public_key, query))
            await asyncio.wait_for(started.wait(), 5)
            assert await agent.handle(owner.public_key, query) == {"handoff": first}
            resume.set()
            if late == "conflict":
                with pytest.raises(ValueError, match="conflicting"):
                    await slow
            else:
                assert await slow == {"handoff": first}
        assert agent._journal.load()[1]["handoff"] == first

    asyncio.run(run())
