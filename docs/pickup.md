# Negotiate a pickup with household and supplier agents

Each participant decides whether a cheaper pickup is worth the effort. This workflow connects dated inventory, private travel costs, a supplier's handling costs, a second signed offer and a stock reservation. The coordinator can suggest one alternative that the suppliers and coordinator configured in advance. A revised pickup needs a new signed request from every household.

## Try the owner decision

```sh
uv run --locked --group twin python -m humanai_coordination.practice --pickup --twin
```

Use Python 3.11 or newer with Tk. The exercise uses invented counts in a temporary encrypted Twin vault. The computer runs all participants locally. Two other households make scripted decisions. The same window can run from synthetic inventory without the Twin dependency with `uv run --locked python -m humanai_coordination.practice --pickup`.

1. Review the proposed 24 units. The exercise starts with twelve diapers and uses four each day. A nine-day target requires 36 units in total. Leave the additional cost at zero and choose **Join using reviewed need**. Three separate handoffs cost 30p per unit. The first round closes without a booking.
2. Choose **Review other pickup**. The proposed agreement has one supplier handoff. You can choose **Decline new round** here. That sends a refusal and ends the revised group without disclosing a second need.
3. To try the shared pickup, enter `30` pence for the extra cost of collecting and redistributing the order. Leave the minimum gain at `1` penny. Choose **Refresh forecast**. Check the pickup site, UTC time window, estimated remaining stock and adjusted price limit. The window starts this new decision without carrying over your prior cost estimate.
4. Choose **Join using reviewed need**. The synthetic supplier offers 26p per unit. Compare the £6.24 item total plus £0.30 in extra costs with £6.96 for 24 units bought individually. The owner saves £0.42. Try increasing your pickup cost to 72p. The net saving falls to zero and the window disables approval.
5. Restore the 30p estimate and approve the displayed proposal or withdraw. The supplier can reserve the group order of 72 only after all three households approve the same offer. The exercise removes temporary records when the window closes.
6. After a reservation, select **Record outcome** to compare the estimated costs with a later count and the expenses you report. [Outcome review and follow-up exercise](outcomes.md)

![Practice offer for 24 units showing an order total of £6.24, 30p in additional pickup costs and a 42p net saving](pickup-review.png)

## Reproduce the independent processes

```sh
uv run --locked --group twin python scripts/verify_pickup.py --check
uv run --locked python scripts/verify_counteroffer.py --check
```

The [first command](../scripts/verify_pickup.py) reproduces the [recorded pickup outcome](../research/pickup.json). It uses separate command-line processes for signed exchanges. Each household reuses its selected notes in its own vault across both forecasts. The script checks the first closure, the signed revised agreement, the need for fresh approvals, the signed receipts and the supplier's schedule. The [second command](counteroffer.md) varies costs and participation using scripted choices. Both exercises use local TLS connections. The [price comparison](welfare.md) explains the alternative of three direct purchases.

## Configure the participants

Use the [identity and round setup](../README.md#set-up-a-round) and [TLS setup](live.md#run-separate-agents). Run each role in a separate protected directory outside the checkouts. [Set `COORD` to the absolute path of the Coordination checkout](twin.md#prepare-a-private-working-directory) in each terminal. Paths to keys, journals and configuration below are relative to that role's directory. The supplier's round must omit household identities. Use `"buyers": []` for that role. Use the buyer's own key in its local roster. Only the coordinator needs the full list.

All participants add the same `pickup` object to the original round. This example uses Unix seconds. Choose a fresh round ID, a real deadline and a window that starts at or after that deadline. The example assumes the initial round ID is `diapers-separate`. Use `diapers-size-4`, `demo-pickup` and `GBP` for the item, region and currency in every round to match the supplier policy below. Agree on what the site identifier means, who will collect the order and how households will get their packs.

```json
{
  "site": "community-centre",
  "starts_at": 1893463200,
  "ends_at": 1893466800,
  "handoffs": 3
}
```

The coordinator and each supplier keep their own `option.json`. Match the round ID, deadline and pickup terms across these files. For the [shared expense experiment](sharing.md#configure-independent-agents), add `pool` only to the coordinator’s copy of the alternative. The coordinator sends the new terms to the households. The supplier rejects a file containing a household expense pool. Use new timestamps for the experiment. A long delay can make the pickup too late for the current inventory. The alternative keeps the original item, currency, region and participant keys.

```json
{
  "round_id": "diapers-shared",
  "expires_at": 1893459600,
  "pickup": {
    "site": "community-centre",
    "starts_at": 1893463200,
    "ends_at": 1893466800,
    "handoffs": 1,
    "previous_round_id": "diapers-separate"
  }
}
```

A supplier can specify a private `pickup_floor` in its existing supply policy. In this example the supplier can earn £3.90 after handling if it sells directly. It spends £1.10 per handoff. It requires at least one additional penny from the pooled order. The supplier charges the highest of its volume price, unit cost plus required margin, and the price needed to cover the outside alternative, handling and required gain. The fixed outside surplus is a supplier estimate for that group. Review its validity when the quantity changes. Removing the floor keeps fixed volume prices.

```json
{
  "sku": "diapers-size-4",
  "region": "demo-pickup",
  "currency": "GBP",
  "stock": 100,
  "unit_cost_minor": 19,
  "minimum_margin_minor": 4,
  "tiers": [
    {"minimum_quantity": 12, "unit_minor": 29},
    {"minimum_quantity": 60, "unit_minor": 25}
  ],
  "pickup_floor": {
    "outside_surplus_minor": 390,
    "handling_minor": 110,
    "minimum_gain_minor": 1
  }
}
```

Start the services separately with the same TLS identities and supplier ledger for both rounds. Configure each additional supplier on its own port and route. The coordinator stores the revised round in `group.db.pickup` beside the first journal. Preserve both files across restarts.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.live supplier --round round.json --key supplier.key --tls tls --supply policy.json --ledger stock.db --port 8711 --alternative option.json
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.live coordinator --round round.json --key coordinator.key --tls tls --routes suppliers.json --journal group.db --port 8710 --alternative option.json
```

Each participant can use the [owner window with selected encrypted notes](twin.md#open-the-owner-window-with-a-vault) or the same window with local counts.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.console --round round.json --route route.json --key buyer.key --need need.json --inventory inventory.json --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28
```

Enter extra expenses in whole minor currency units per order. Use a positive minimum gain. The forecast derives a maximum unit price from those private values. It checks the fastest observed consumption rate from midnight UTC on the latest tally date through the end of pickup, rounding partial days up. A projected zero or deficit yields `delayed`. An impossible price yields `unaffordable`. Neither status permits signing from the forecast. Record fresh counts or choose a more suitable arrangement.

## Verify decisions and recover

The original coordinator offers the revised round after a failed deal with all invited households present, no withdrawals and a closure acknowledgment from every supplier. Missing acknowledgments can be retried by refreshing status. A successful first reservation prevents the paired coordinator from opening another round. Both services check the terms before receiving a need. A change to the signed site, window, handoff count, supplier list or round invalidates the earlier need.

A command-line buyer can inspect the signed first response and save a role-specific configuration for the second decision. Choose unused output paths. The refusal command below ends the revised group before this buyer joins it.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.live status --round round.json --key buyer.key --route route.json --need need.json --proof first.json --save-alternative revised.json
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.live decline-pickup --round revised.json --key buyer.key --route route.json --confirm diapers-shared --proof refusal.json
```

To participate, skip the refusal and open the owner window with `--round revised.json`, the same source and a fresh need path. For a pickup, give `--extra-pickup-minor` at both forecast and signing, even when the personal cost is zero. The optional `--minimum-gain-minor` defaults to one. Repeat both personal settings at terminal approval. The [live commands](live.md#run-separate-agents) use the new signed need. A buyer who already joined can withdraw while the round permits it. A nonresponse can leave the group waiting until expiry. [Reopen the owner window](console.md#consider-another-pickup) to recover a decision.

The coordinator sees individual price bounds. Bounds and changes in group quantities can reveal private information. All roles learn the pickup site and window. Use a shared site identifier with no home address. Owner expenses and the supplier's opportunity costs stay local. The supplier trusts the coordinator's approval attestation. Keys and signed files need private local storage. The encrypted vault can hold the selected Twin notes and an optional household report with the signed reservation evidence. An issued need persists independently of a later vault withdrawal. [Data and trust](live.md#data-and-trust)

The supplier can inspect open requests and confirmed pickup windows with `uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.live plan --round round.json --key supplier.key --supply policy.json --ledger stock.db`. A booking represents a local inventory commitment. The [Django Oscar workflow](oscar.md) connects bookings to shop stock. It supports a supplier's shortfall allowance, cancellation, partial collection and signed handoff. Payment, redistribution and independent measurement of savings require separate arrangements.
