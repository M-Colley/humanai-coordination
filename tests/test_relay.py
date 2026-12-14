"""Fetch an aggregate collection statement through an authenticated coordinator."""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace

import pytest
from test_outcomes import booking

from humanai_coordination import alternatives, buyer, handoff
from humanai_coordination.agents import Coordinator
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import certificate, listen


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
            agent = Coordinator(group, hub, {seller.public_key: endpoint}, tmp_path / "journal")
            version, state = agent._journal.load()
            state.update(
                phase="reserved",
                needs={owner.public_key: need},
                receipt=receipt,
                reservation={"reservation": result["reservation"]},
                approvals={owner.public_key: result["approval"]},
                offers={owner.public_key: result["proposal"]},
            )
            agent._journal.save(version, state)
            with pytest.raises(ValueError):
                await agent.handle(other.public_key, query)
            with pytest.raises(ValueError):
                await agent.handle(owner.public_key, {**query, "pickup_receipt": "f" * 64})
            assert not calls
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
                assert len(calls) == 1
                evidence["payload"]["released"] = 999
                with pytest.raises(ValueError):
                    await agent.handle(owner.public_key, query)

    asyncio.run(run())
