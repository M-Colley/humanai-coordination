# Who gains from pooling an order?

Three households can pay £2.88 less for the same 72 diapers in the [practice round](live.md). The winning supplier gives up £2.88 in gross margin. Both sides can gain if consolidation lowers handling costs enough and pickup remains convenient. All prices, stock levels and costs in this experiment are synthetic.

## Reproduce the comparison

```sh
uv run --locked python scripts/evaluate_welfare.py --check
uv run --locked pytest -q tests/test_welfare.py
```

The [results](../research/welfare.json) report amounts in pence. The [evaluator](../scripts/evaluate_welfare.py) uses the [same fixture](../scripts/verify_agent_exchange.py) as the signed exchange. The tests compare the pooled price, units and gross margin with a completed reservation. The evaluator reads synthetic policies locally. A live coordinator lacks access to suppliers' private costs.

## Compare the same purchases

Each household makes one direct order or takes its full quantity from the group order. The direct comparison minimizes total item cost across assignments that suppliers can fill simultaneously. Each order uses the supplier's published quantity tier for that order. The first minimum-cost assignment in supplier input order resolves ties. The pooled offer uses one supplier and must meet every owner's group price cap in the demo. Both routes use the same item, region, currency and time window. The calculation assumes that each household would buy those units individually even when the direct price exceeds its group cap.

| Household | Units | Best feasible direct total at 29p | Group total at 25p | Additional pickup cost that erases the gain |
| --- | ---: | ---: | ---: | ---: |
| A | 24 | £6.96 | £6.00 | £0.96 |
| B | 18 | £5.22 | £4.50 | £0.72 |
| C | 30 | £8.70 | £7.50 | £1.20 |
| Total | 72 | £20.88 | £18.00 | £2.88 |

The practice window uses owners' reference prices of 31p, 34p and 32p. Those estimates imply a larger saving of £5.16. The competing supplier schedules yield 29p for every direct purchase. Both suppliers have enough stock. The second supplier sells zero units in both routes.

## Check the supplier's outcome

The first supplier pays 19p per unit. Gross margin falls from £7.20 to £4.32. Assume the supplier handles three separate orders or one consolidated order at a fixed cost per order. Its change in surplus equals twice that handling cost less £2.88. If fulfillment still requires three separate handoffs with the same costs, the supplier loses the full £2.88.

| Handling per order | Supplier change | Household change with equal pickup costs | Outcome |
| --- | ---: | ---: | --- |
| £0.00 | −£2.88 | +£2.88 | Supplier loses |
| £1.44 | £0.00 | +£2.88 | Supplier breaks even |
| £1.80 | +£0.72 | +£2.88 | Each household and the selected supplier gain |

The evaluator checks each household and supplier separately. A Pareto improvement requires at least one gain and zero losses. The stricter `mutual_improvement` flag requires every household and the winning supplier to gain, with other suppliers at least breaking even. If B spends an extra 73p collecting its share, B loses 1p despite a positive group saving. Try this case from the checkout.

```sh
uv run --locked python -c "from scripts.evaluate_welfare import evaluate_demo; r = evaluate_demo(pooled_pickup_minor=(0,73,0), handling_minor=180); print(r['minimum_household_net_benefit_minor'], r['mutual_improvement'])"
```

## Measure a real round

Collect dated alternatives for identical pack sizes and availability. Ask owners to estimate travel, delay and time before they approve. Record actual costs, uncollected units, substitutions and any unpaid work to redistribute packs. Ask suppliers to estimate picking, packing, handoff and failed collection costs locally. Keep individual costs private. Report the smallest household gain and each supplier's change alongside aggregate savings. Compare demand forecasts with fulfilled orders, counting withdrawn requests separately. The stock ledger tracks inquiries and reservations. Forecast accuracy and real savings require observed outcomes.
