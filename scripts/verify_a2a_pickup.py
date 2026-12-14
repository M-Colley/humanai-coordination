# SPDX-License-Identifier: MIT
# Copyright 2026 M-Colley
"""Verify one quote and one reservation with the A2A Python SDK on loopback TLS.

Both peers already know the SKU, round, keys and order of the signed JSON parts.
This synthetic trial uses ephemeral state. It moves no money.
"""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4

import grpc
from a2a.types import Message, Part, Role, SendMessageRequest, SendMessageResponse
from a2a.types import a2a_pb2_grpc as wire
from google.protobuf.json_format import MessageToDict, ParseDict

from humanai_coordination import ledger, market
from humanai_coordination.agents import Supplier
from humanai_coordination.messages import Identity, decode_message, message_id
from humanai_coordination.transport import certificate

MEDIA_TYPE = "application/json"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encode(signed):
    return json.dumps(
        signed, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def pack(role, *messages, context_id=""):
    """Use the final signed message as the request or reply ID."""
    return Message(
        message_id=message_id(messages[-1]),
        role=role,
        context_id=context_id,
        parts=[Part(raw=encode(m), media_type=MEDIA_TYPE) for m in messages],
    )


def unpack(message, expected_role, kinds):
    require(
        message.role == expected_role and len(message.parts) == len(kinds),
        "Unexpected message shape",
    )
    signed = []
    for part, kind in zip(message.parts, kinds, strict=True):
        require(part.media_type == MEDIA_TYPE and part.raw, "Expected raw JSON bytes")
        item = decode_message(part.raw)
        message_id(item)  # Verify each signature before passing it to the domain handler.
        require(item["kind"] == kind, "Unexpected order of signed parts")
        signed.append(item)
    require(message.message_id == message_id(signed[-1]), "Mismatched signed envelope ID")
    return signed


class ShopService(wire.A2AServiceServicer):
    def __init__(self, shop):
        self.shop = shop
        self.received = []
        self.sent = []

    async def SendMessage(self, request, context):
        message = request.message
        kinds = ("request",) if len(message.parts) == 1 else ("request", "quote", "reservation")
        try:
            signed = unpack(message, Role.ROLE_USER, kinds)
            result = await self.shop.handle(
                signed[0]["sender"], dict(zip(kinds, signed, strict=True))
            )
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid signed request")
        response_kind = "quote" if len(kinds) == 1 else "receipt"
        if response_kind not in result:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Offer unavailable")
        self.received.append([p.raw for p in message.parts])
        reply = pack(
            Role.ROLE_AGENT, result[response_kind], context_id=message.context_id or str(uuid4())
        )
        self.sent.append(reply.parts[0].raw)
        return SendMessageResponse(message=reply)


@asynccontextmanager
async def connect(directory, service):
    cert_dir = directory / "cert"
    certificate(cert_dir, "127.0.0.1")
    cert = (cert_dir / "public.pem").read_bytes()
    key = (cert_dir / "server.key").read_bytes()
    server = grpc.aio.server()
    wire.add_A2AServiceServicer_to_server(service, server)
    port = server.add_secure_port("127.0.0.1:0", grpc.ssl_server_credentials(((key, cert),)))
    await server.start()
    try:
        async with grpc.aio.secure_channel(
            f"127.0.0.1:{port}", grpc.ssl_channel_credentials(root_certificates=cert)
        ) as channel:
            rpc = wire.A2AServiceStub(channel).SendMessage
            metadata = (("a2a-version", "1.0"),)

            async def send(message):
                response = await rpc(
                    SendMessageRequest(message=message), timeout=10, metadata=metadata
                )
                return response.message

            yield send
    finally:
        await server.stop(0)


async def expect_invalid(send, message):
    try:
        await send(message)
    except grpc.aio.AioRpcError as exc:
        if exc.code() != grpc.StatusCode.INVALID_ARGUMENT:
            raise
    else:
        raise ValueError("Shop accepted an invalid request")


def confirm(group, hub, owners, orders, proposals):
    """Model separate owner decisions and withhold one at zero net gain."""
    approvals = []
    for i, (owner, order, proposal) in enumerate(zip(owners, orders, proposals, strict=True)):
        local = replace(group, buyers=(owner.public_key,))
        terms = market.review(local, order, proposal)
        if i == len(owners) - 1:
            try:
                market.approve(
                    local,
                    owner,
                    order,
                    proposal,
                    confirm=terms["proposal_id"],
                    extra_pickup_minor=6,
                )
            except market.NoAffordablePlan:
                pass
            else:
                raise ValueError("Owner approved zero net gain")
            try:
                market.finalize(group, hub, orders, proposals, approvals)
            except ValueError:
                pass
            else:
                raise ValueError("Coordinator finalized without the third approval")
        approvals.append(
            market.approve(local, owner, order, proposal, confirm=terms["proposal_id"])
        )
    return market.finalize(group, hub, orders, proposals, approvals)


async def run(root, *, unanimous=False):
    now = int(time())
    quantities = (24, 18, 30)
    hub, seller = Identity.generate(), Identity.generate()
    owners = [Identity.generate() for _ in quantities]
    group = market.Round(
        "pool-test",
        "diapers-size-4",
        "north",
        "GBP",
        now + 300,
        hub.public_key,
        tuple(p.public_key for p in owners),
        (seller.public_key,),
        market.Pickup("store", now + 600, now + 1800, 1),
        market.CostPool(90, 6),
        approval_keys=tuple(sorted(p.public_key for p in owners)) if unanimous else (),
    )
    shop = Supplier(
        replace(group, buyers=(), pool=None),
        seller,
        market.Supply(group.sku, group.region, group.currency, 100, 19, 4, ((1, 27),)),
        root / "stock.db",
    )
    orders = [
        market.need(group, person, quantity=n, reference_unit_minor=29, max_unit_minor=28)
        for person, n in zip(owners, quantities, strict=True)
    ]
    signed = market.request(group, hub, orders)
    require(signed["payload"] == {**group.terms, "quantity": 72}, "Unexpected aggregate")
    require(
        all(key.encode() not in encode(signed) for key in group.buyers), "Buyer key disclosed"
    )

    # A protobuf Value stores JSON numbers as doubles. Check the failing
    # alternative instead of coercing the signed fields on receipt.
    data = MessageToDict(ParseDict({"data": signed}, Part()))["data"]
    require(type(data["payload"]["quantity"]) is float, "Recheck SDK representation")
    try:
        decode_message(encode(data))
    except ValueError:
        pass
    else:
        raise ValueError("Recheck coordination number policy")

    service = ShopService(shop)
    async with connect(root, service) as send:
        bad = pack(Role.ROLE_USER, signed)
        changed = json.loads(bad.parts[0].raw)
        changed["payload"]["quantity"] += 1
        bad.parts[0].raw = encode(changed)
        await expect_invalid(send, bad)

        request = pack(Role.ROLE_USER, signed)
        response = await send(request)
        (quote,) = unpack(response, Role.ROLE_AGENT, ("quote",))
        require(response.context_id and service.received == [[encode(signed)]], "Request changed")
        require(service.sent == [response.parts[0].raw], "Quote changed")
        proposals = market.propose(group, hub, orders, signed, [quote])
        reviews = [
            market.review(replace(group, buyers=(person.public_key,)), order, proposal)
            for person, order, proposal in zip(owners, orders, proposals, strict=True)
        ]
        shares = [r["pool"]["share_minor"] for r in reviews]
        require(shares == [30, 18, 42], "Unexpected cost split")
        before = shop.report()
        require(
            before["demand"]["open_unbooked_units"] == 72
            and before["inventory"]["booked_units"] == 0,
            "Quotation reserved inventory",
        )
        reservation = confirm(group, hub, owners, orders, proposals)
        messages = signed, quote, reservation
        packet = pack(Role.ROLE_USER, *messages, context_id=response.context_id)
        wire_data = packet.SerializeToString()
        require(
            all(
                key.encode() not in wire_data
                for key in (
                    *group.buyers,
                    "max_unit_minor",
                    "reference_unit_minor",
                    "share_minor",
                    "pool_id",
                    "opening",
                    "commitments",
                )
            ),
            "Private information in booking",
        )
        await expect_invalid(send, pack(Role.ROLE_USER, signed, reservation, quote))
        require(shop.report()["inventory"]["booked_units"] == 0, "Out-of-order parts held stock")
        if unanimous:
            from copy import deepcopy

            # A valid coordinator signature alone cannot authorize the hold.
            altered = deepcopy(reservation["payload"])
            altered["consent"]["approvals"].pop()
            incomplete = hub.sign("reservation", group.round_id, altered, seller.public_key)
            await expect_invalid(
                send,
                pack(Role.ROLE_USER, signed, quote, incomplete, context_id=response.context_id),
            )
            require(
                shop.report()["inventory"]["booked_units"] == 0,
                "An incomplete group reserved stock",
            )
            require(len({r["plan_id"] for r in reviews}) == 1, "Buyers reviewed different plans")
        first = await send(packet)
        (receipt,) = unpack(first, Role.ROLE_AGENT, ("receipt",))
        claims = ledger.verify_receipt(group, reservation, receipt)
        # Re-open the same durable inventory and retry the unchanged packet.
        service.shop = Supplier(shop.round, seller, shop.supply, shop.path)
        second = await send(packet)
        (repeated,) = unpack(second, Role.ROLE_AGENT, ("receipt",))
        require(receipt == repeated and claims["quantity"] == 72, "Inconsistent retry")
        require(first.context_id == second.context_id == response.context_id, "Context changed")
        require(
            service.received[1:] == [[encode(m) for m in messages]] * 2, "Reservation changed"
        )
        require(service.sent[1:] == [first.parts[0].raw, second.parts[0].raw], "Receipt changed")
        after = service.shop.report()
        require(
            after["inventory"]["booked_units"] == 72
            and after["demand"]["open_unbooked_units"] == 0,
            "Bad stock after retry",
        )

    return {
        "sdk": version("a2a-sdk"),
        "protocol": "a2a-consent-v1" if unanimous else "a2a-aggregate-pickup-v1",
        **(
            {
                "missing_signature_rejected_by_supplier": True,
                "verified_signatures": len(group.approval_keys),
            }
            if unanimous
            else {}
        ),
        "rpc": "SendMessage",
        "transport": "gRPC over loopback TLS",
        "structured_quantity_type": type(data["payload"]["quantity"]).__name__,
        "structured_rejected": True,
        "altered_quantity_rejected": True,
        "raw_request_and_quote_bytes_preserved": True,
        "request_payload_fields": sorted(signed["payload"]),
        "out_of_order_parts_rejected": True,
        "veto_at_zero_gain": True,
        "missing_approval_blocks_finalization": True,
        "open_demand_before_booking": before["demand"]["open_unbooked_units"],
        "booked_before_approval": before["inventory"]["booked_units"],
        "booked_after_retry": after["inventory"]["booked_units"],
        "available_after_retry": after["inventory"]["available_units"],
        "identical_receipt_after_reopen": True,
        "units_requested": signed["payload"]["quantity"],
        "proposed_shares_minor": shares,
        "minimum_gains_minor": [r["pool"]["minimum_saving_minor"] for r in reviews],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--unanimous", action="store_true", help="require household signatures at the shop"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        result = asyncio.run(run(Path(tmp), unanimous=args.unanimous))
    if args.check:
        filename = "a2a-consent.json" if args.unanimous else "a2a-pickup.json"
        target = Path(__file__).resolve().parents[1] / "research" / filename
        require(result == json.loads(target.read_text(encoding="utf-8")), "Results changed")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
