# Can a supplier agent preserve a signed group reservation?

The group needs 72 units. The supplier has 100 available. Its plan shows 72 units of possible demand at quotation time. The store holds zero until the coordinator attests to the three approvals. The supplier then reserves 72. Reopening its ledger and submitting the same reservation leaves 28 available and returns the original signed receipt.

## Reproduce the exchange

Run the [experiment](../scripts/verify_a2a_pickup.py) in a checkout with [uv](https://docs.astral.sh/uv/). It uses fresh keys, temporary inventory, local TLS and the [A2A Python SDK](https://github.com/a2aproject/a2a-python). The SDK is an optional experiment dependency. [Expected measurements](../research/a2a-pickup.json)

```sh
uv run --locked --group a2a python scripts/verify_a2a_pickup.py --check
```

The peers agree on a round, keys and packet layout in advance. They use the generated gRPC client and service for unary [SendMessage](https://a2a-protocol.org/latest/specification/). The buyer agents make scripted decisions locally. The coordinator and supplier exchange messages over loopback. The regular [live service](live.md) uses WebSockets. The experiment exercises a supplier interface with a known peer. Interoperation with a retailer requires agreement on item units, identity, price, cancellation, fulfillment and payment.

## Packet layout

Each part carries one signed UTF-8 JSON envelope in `Part.raw` with media type `application/json`. The outer message ID is the verified digest of the last signed envelope. The response supplies a context ID. The reservation continues that context. The receiver verifies the order and signatures before processing a packet. Supplier and buyer checks bind the accepted terms to the configured keys and round. The context ID itself grants no authority.

| Sender | Parts in order | Recipient action |
| --- | --- | --- |
| Coordinator | request | Record aggregate demand and price the order |
| Supplier | quote | Check supplier terms and prepare a proposal for each household |
| Coordinator | request, quote, reservation | Verify the evidence and reserve stock once |
| Supplier | receipt | Compare the signed result with the reservation |

Structured protobuf [Value](https://protobuf.dev/reference/protobuf/google.protobuf/#value) represents numbers as doubles. In the Python SDK test, a round trip through `Part.data` yields `72.0`. Signed Coordination messages require integers. The receiver rejects that conversion. Sending the signed bytes preserves the exact encoding. The test also changes the quantity with the original signature and exchanges the order of two signed parts. The supplier rejects both changes.

## The owner decision

For a shared 90p expense, the three agents review charges of 30p, 18p and 42p. At six missing units each buyer has a worst-case gain of 6p before personal costs. An extra 6p leaves one buyer with zero in the worst case. Its agent withholds approval. The coordinator cannot finalize with two approvals. A separate scripted decision with zero personal cost permits completion. [Assumptions and interactive veto](sharing.md)

The supplier sees the group item, region, currency, deadline, pickup terms, quantity, price and transaction keys. The test checks the reservation for household keys, private price fields and charge fields. In this default run the supplier trusts the coordinator's attestation. Only the coordinator sees all household approvals. A malicious coordinator or repeated changes to the group can disclose private information. The transport test provides no anonymity guarantee. It models a local stock hold and moves no money.

## Verify signatures at the supplier

Run `uv run --locked --group a2a python scripts/verify_a2a_pickup.py --unanimous --check`. With a [fixed invitation](consent.md) the supplier checks each signature before reserving the stock. A coordinator signs a reservation with one approval removed. The supplier rejects it. The supplier already knows the public keys through the invitation. [Expected results](../research/a2a-consent.json)
