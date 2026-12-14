# Negotiate a shared pickup

A supplier can change its price when the group changes how it collects an order. In this synthetic study, three separate handoffs lead to an offer of 30p per unit. No household accepts it. One shared pickup reduces the supplier's minimum price to 26p. Each household checks its additional pickup cost before joining the revised round.

```sh
uv run --locked python scripts/verify_counteroffer.py --check
uv run --locked pytest -q tests/test_pickup_terms.py
```

[Recorded results](../research/counteroffer.json) · [Local price calculations](../src/humanai_coordination/pickup.py) · [Signed exchange](../scripts/verify_counteroffer.py)

## How the agents reach a decision

1. Each synthetic owner requests 24, 18 or 30 units. The [direct comparison](welfare.md) gives each household a 29p alternative. This study invites the supplier that could fill all three direct orders. It varies the pickup arrangement while holding the supplier fixed.
2. The supplier calculates the minimum price for the group. Its alternative is to sell the same 72 units at 29p. It pays 19p per unit and £1.10 per handoff. Three direct sales leave £3.90 after handling. A separate gross margin rule requires at least 4p per unit.
3. The first request uses three handoffs. The supplier seeks a positive gain over £3.90. Whole-penny unit pricing requires at least 30p. The coordinator closes the unsuccessful inquiry.
4. A second round requires permission from all three scripted owners. The supplier and coordinator agree on the site, pickup window and handoff count. The signed request includes all three. The new pickup agreement references the first round. Each owner signs a new need. The coordinator sends the aggregate to the supplier. The supplier applies the lower handling cost and signs a new price.
5. Every household reviews the new proposal, checks its own net gain and signs the exact proposal ID. Three independent buyer checks verify the same receipt. Both attempts use the same inventory ledger. A failed attempt leaves zero bookings.

## Who accepts the new terms?

The buyer subtracts extra pickup costs and its required gain from the cost of buying directly. It divides the remaining budget by quantity, rounds down to whole pence and applies the owner's own limit. The supplier adds its required gain and handling cost to the surplus from selling directly. It divides by group quantity, rounds up, applies the margin floor and adds its unit cost. Each side requires at least 1p in total gain unless specified.

| Scenario | Shared offer | Household gains after pickup | Supplier gain | Reserved |
| --- | ---: | --- | ---: | ---: |
| 30p extra pickup cost per household | 26p | 42p, 24p, 60p | 4p | 72 |
| Middle household spends 54p extra | 26p | Middle household would break even | No sale | 0 |
| One owner declines the alternative | No request | No sale | No sale | 0 |
| Supplier requires 50p gain | 27p | 18p, 6p, 30p | 76p | 72 |
| Supplier requires 77p gain | 28p | Offer exceeds a household limit | No sale | 0 |

The first agreement creates £1.30 in modeled gains. The supplier avoids £2.20 in handling costs. Households spend £0.90 on extra pickup. A higher supplier minimum changes how the participants divide that £1.30. A 4p supplier gain or a 6p household gain leaves little room for estimation error. A field study should measure travel time, unpaid redistribution work, handling costs and missed pickups before setting minimum gains.

## What the rehearsal tests

The script runs the real coordinator, supplier, signed messages, buyer verification and TLS services in one Python process on loopback. The study controls the five scenarios and uses simulated owner decisions. Its pre-agreed options cover one specific change to fulfillment. The [live pickup workflow](pickup.md) connects independent processes and requires explicit owner actions. Its coordinator offers the revised agreement after all suppliers acknowledge the initial closure.

The supplier receives group terms and volume. Each buyer sends the coordinator a price limit and reference price. Pickup expenses and supplier costs stay outside the signed requests. A price limit can still reveal information about costs. The experiment shares a process and emits all invented gains for replication. A real negotiation requires separate private accounts, a precise pickup agreement and independent review of any redistribution work.
