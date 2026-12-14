"""Measure the per-connection burden of a full roster and a dense network exchange."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from humanai_coordination import count_mask, handoff, ledger, market
from humanai_coordination.agents import Coordinator
from humanai_coordination.messages import Identity, message_id
from humanai_coordination.transport import certificate, exchange, listen


def setup(n, root):
    hub, seller = Identity.generate(), Identity.generate()
    owners = [Identity.generate() for _ in range(n)]
    group = market.Round(
        "scaling",
        "diapers",
        "north",
        "GBP",
        200,
        hub.public_key,
        tuple(o.public_key for o in owners),
        (seller.public_key,),
        market.Pickup("store", 300, 600, 1),
    )
    coordinator = Coordinator(group, hub, {seller.public_key: None}, root / "journal")
    needs = [
        market.need(group, o, quantity=24, reference_unit_minor=29, max_unit_minor=28, now=100)
        for o in owners
    ]
    request = market.request(group, hub, needs, now=100)
    supply = market.Supply("diapers", "north", "GBP", 10000, 19, 4, ((12, 27),))
    quote = market.quote(group, seller, request, supply, now=100)
    offers = market.propose(group, hub, needs, request, [quote], now=100)
    approvals = [
        market.approve(group, o, need, p, confirm=message_id(p), now=100)
        for o, need, p in zip(owners, needs, offers, strict=True)
    ]
    res = market.finalize(group, hub, needs, offers, approvals, now=100)
    receipt = ledger.reserve(group, seller, request, quote, res, supply, root / "store", now=100)
    statement = handoff.issue(group, seller, res, receipt, collected=24 * n, now=301)
    version, state = coordinator._journal.load()
    state.update(
        phase="reserved",
        needs={m["sender"]: m for m in needs},
        approvals={m["sender"]: m for m in approvals},
        offers={m["recipient"]: m for m in offers},
        reservation=dict(request=request, quote=quote, reservation=res),
        receipt=receipt,
        handoff=statement,
    )
    secrets = [count_mask.generate() for o in owners]
    keys = [count_mask.public(s) for s in secrets]
    roster = count_mask.roster_id(message_id(statement), keys)
    enrolls = {}
    counts = {}
    for o, m, s, k in zip(owners, needs, secrets, keys, strict=True):
        payload = dict(
            need_id=message_id(m),
            receipt_id=message_id(receipt),
            handoff_id=message_id(statement),
            mask_key=k,
        )
        enrolls[o.public_key] = o.sign("count-key", group.round_id, payload, hub.public_key)
        counts[o.public_key] = o.sign(
            "masked-count",
            group.round_id,
            dict(
                **payload,
                roster_id=roster,
                value=count_mask.masked(s, message_id(statement), keys, 24),
            ),
            hub.public_key,
        )
    coordinator._journal.save(version, state)
    return coordinator, owners, enrolls, counts


async def verify(n, root):
    agent, owners, enrolls, counts = setup(n, root)
    certificate(root / "tls", "127.0.0.1")
    results = {"households": n}
    async with listen(
        agent.round, agent.identity, agent.round.buyers, agent.handle, root / "tls"
    ) as endpoint:

        async def batch(label, messages, states):
            start = perf_counter()
            replies = await asyncio.gather(
                *(
                    exchange(
                        agent.round,
                        owner,
                        agent.identity.public_key,
                        endpoint,
                        {"count_check": messages[owner.public_key]},
                    )
                    for owner in owners
                ),
                return_exceptions=True,
            )
            elapsed = round(perf_counter() - start, 3)
            errors = [type(r).__name__ for r in replies if isinstance(r, BaseException)]
            if errors:
                raise RuntimeError(
                    f"{label} failed for {len(errors)} of {n} requests. First error {errors[0]}"
                )
            seen = []
            for owner, reply in zip(owners, replies, strict=True):
                row = reply["payload"]["result"]
                expected = None if label == "enroll" else message_id(counts[owner.public_key])
                if (
                    row["submission_id"] != expected
                    or row["mask_key"] != enrolls[owner.public_key]["payload"]["mask_key"]
                ):
                    raise RuntimeError("The reply has another household's evidence.")
                seen.append(row["status"])
            if sorted(seen) != sorted(states):
                raise RuntimeError(f"Unexpected {label} outcomes.")
            results[label] = {"verified": len(seen), "seconds": elapsed}

        await batch("enroll", enrolls, ["waiting_keys"] * (n - 1) + ["ready"])
        await batch("submit", counts, ["waiting_counts"] * (n - 1) + ["matched"])
        await batch("poll", enrolls, ["matched"] * n)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--members", type=int, default=20)
    size = parser.parse_args().members
    if not 2 <= size <= 100:
        parser.error("Choose between 2 and 100 households.")
    with TemporaryDirectory(prefix="humanai-count-load-") as folder:
        report = asyncio.run(verify(size, Path(folder)))
    print(json.dumps({"synthetic": True, **report}, indent=2))


if __name__ == "__main__":
    main()
