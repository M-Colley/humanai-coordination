# Supplier stock and demand planning

A supplier can use signed group requests to estimate demand for one item, region, and currency. The plan uses the supplier's configured total stock and the signed reservation receipts recorded in its ledger. The output contains group quantities, prices, and round identifiers. It omits individual needs, buyer identities, buyer price caps, and approval messages.

The optional [Django Oscar workflow](oscar.md#review-demand-and-close-a-pickup) reads the store's existing allocations, reports group holds and tracks collected and released quantities. The [supplier pricing example](oscar.md#test-whether-each-party-gains) tests a shortfall of six units.

## Plan staffed pickup windows

Run `humanai-live plan --round round.json --key supplier.key --supply policy.json --ledger stock.db` in the supplier directory. The [pickup workflow](pickup.md) adds `pickup_windows` when the ledger or eligible inquiries contain scheduled pickups. The plan groups records by exact start time, end time and site. Overlapping windows remain distinct. Each row separates booked units and handoffs from open units and handoffs. A closed request, expired request or conflicting unbooked revision contributes zero open handoffs.

A signed booking counts once even after its inquiry disappears. The schedule includes past bookings that still await a final count. A booking records the planned handoff. It does not prove collection. With a private pickup floor, each booked row estimates handling cost and remaining surplus using the supplier's current costs. Subtract the surplus from comparable direct orders separately to estimate the supplier's gain. Keep these private reports on the supplier's computer.

## Account for collection

The [private pickup workflow](private-collection.md) closes the selected booking with one signed supplier count. Retain the configured starting stock. The planner subtracts active booked units and collected units from that baseline. A closed booking leaves the pickup schedule. Its original quantity stays in the booking history. The report adds `collected_units` and `released_units` to inventory after the first closure. Released units accumulate across bookings. Rebooking them can make this cumulative count exceed the current stock.

Collected revenue assumes payment at the signed unit price for each collected item. The cost estimate uses the current unit cost and assumes zero handling for a full release. A shop that incurs preparation costs for a missed pickup needs to include them in its assessment. These figures estimate margin. Check payment and actual costs independently.

## Quote from current availability

Use the same local ledger for both quoting and reserving. `ledger.quote(round_, supplier, request, supply, path)` checks the signed request and volume tier, then checks how many units the ledger has already reserved. It declines a new quote if the whole group cannot fit in unreserved inventory. An exact repeat of a quote for an existing booking returns the same signed quote while the round is open and the quote still matches the current policy.

A quote records the supplier's assessment at that moment. Concurrent requests can change availability. `ledger.reserve` checks availability in the write transaction and records at most one booking per supplier and round. A retry of the same successful reservation returns the original receipt, including after the round expires.

## Read the plan

Call `planning.plan(supplier_public_key, supply, ledger_path, observations)`. Supply an iterable of `(round_config, signed_request)` pairs. Use the supplier's round configuration with the coordinator's key pinned. The report verifies request signatures, checks the expected round terms, and authenticates the booking receipts. It reads a consistent ledger snapshot and works before the first booking.

| Field | Meaning |
| --- | --- |
| `inventory` | Configured total stock, booked units, unreserved units, and any overcommitment after a change to stock. |
| `pricing` | Current unit cost and minimum unit margin. Booked revenue comes from the signed price. The estimated costs and margins use the current unit cost. |
| `demand` | Counts and quantities for the observed rounds. Open stock shortfall is the combined quantity of eligible open requests above unreserved stock. |
| `requests` | One row per distinct signed request. Each row reports the status and quantity. Open requests that fit a configured tier include an estimated price, cost, and margin. |
| `bookings` | Confirmed aggregate bookings for this stock scope. Each row includes quantity, signed price, and estimated margin. |

The report counts repeated copies of the same request once. A request that already produced a booking appears in the observed subtotal and in committed inventory. The combined booked and open demand counts that quantity once. When a round has a booking, a different request for that round adds no open demand. Conflicting unbooked versions appear in the details and add no units to the demand totals. Keep the verified current version when a coordinator changes the group after a withdrawal.

| Request status | Meaning |
| --- | --- |
| `available` | This one request fits the current unreserved stock and a pricing tier. |
| `insufficient_stock` | The request would exceed unreserved stock. The row reports how many extra units that request would need on its own. |
| `below_minimum_quantity` | The request is smaller than the lowest volume tier. It contributes to observed open demand and contributes zero units to the stock shortfall. |
| `expired` | The round ended before a booking was recorded. The quantity remains in the observed subtotal. |
| `booked` | The ledger contains a booking for this exact request. That booking still counts after the round ends. |
| `collected` | The shop signed a positive final count. The row also gives the number released. |
| `released` | The shop released the whole booking. |
| `different_request_booked` | Another request already received the booking for this round. |
| `different_stock_bucket_booked` | The supplier already used this round identifier for a booking in another stock bucket. |
| `conflicting_request` | The supplier has multiple verified versions of this unbooked round. Resolve the conflicting versions before counting their units. |

Observed requests measure the expressed interest visible to this supplier. The supplier decides whether to restock after reviewing that interest, the current inventory, and signed bookings. Prices and margins describe the proposed or recorded stock transaction. Any purchase, payment, and delivery still require a separate workflow.
