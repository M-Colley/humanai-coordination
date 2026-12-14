# Review a household replenishment need

The household tool estimates how many units to request from dated inventory counts. The owner can inspect the observed depletion, the purchase range, and the pack-rounded quantity before approving a signed need. The coordination protocol receives the approved quantity, the owner's reference unit price, and their maximum unit price. Keep the inventory file and preview on the owner's computer. [Coordination exchange](../README.md)

## Record inventory

Use one inventory file per item. Enter counts on distinct dates in ascending order. Enter the units added since the previous count as `restocked`. Use zero on the initial row. Set the same item identifier in the inventory and buying-round files. Use one unit of measure throughout.

```json
{
  "sku": "diapers-size-4",
  "counts": [
    {"date": "2026-12-05", "on_hand": 20, "restocked": 0},
    {"date": "2026-12-08", "on_hand": 14, "restocked": 0},
    {"date": "2026-12-11", "on_hand": 16, "restocked": 8},
    {"date": "2026-12-14", "on_hand": 10, "restocked": 0}
  ]
}
```

This example has 18 units of observed depletion over nine days. In each interval, the tool adds any restocked units to the previous tally and subtracts the new tally. An unexplained stock increase prompts correction before a forecast. Discarded, loaned, consumed, or unrecorded units can affect the estimate.

## Preview and approve

Use a current buyer round whose `buyers` list includes the owner's public key. Set your preferred coverage after today and pack size in item units. Prices use minor units of the round currency. Update the example dates to match your own counts. The command uses today's UTC date.

```sh
uv run --locked python -m humanai_coordination.household preview --round buyer-round.json --inventory inventory.json --target-days 10 --pack-size 4 --reference-unit-minor 31 --max-unit-minor 27
```

The tool estimates daily use by dividing observed depletion by the sampled days. Its purchase range uses the slowest and fastest measured intervals. It allows for estimated use since the last tally, adds the desired forward coverage, subtracts stock, and rounds the deficit up to a whole pack. In the example, today's estimate is two units per day. Ten days requires 20 units. The household has 10 units and a four-unit pack size, so the proposed need is 12 units. Mid-interval stockouts, changes in routine, and continued use after the tally can shift actual demand.

The starting and ending counts must both show positive stock for an interval to contribute to the estimate. An observed zero can hide demand during a stockout. The report counts the excluded intervals separately.

| Status | What the preview found |
| --- | --- |
| `ready` | All measured-rate scenarios call for buying units. Their quantities differ by at most one pack and fit the supported group quantity range. |
| `enough_stock` | The fastest measured use still fits current stock for the target duration. |
| `insufficient_data` | The estimate needs three usable intervals covering at least seven observed days. |
| `delayed` | At the fastest observed use, the inventory may reach zero by the agreed pickup window's end. |
| `unaffordable` | The cost of pickup and minimum required gain leave no positive unit price. |
| `stale_count` | The latest tally is more than two days old. |
| `uncertain` | The purchase scenarios disagree about whether to buy, differ by more than one pack, or exceed the supported quantity. |

For [scheduled pickup rounds](pickup.md), include `--extra-pickup-minor` in the preview and approval commands. Use zero when pickup adds no cost. The optional `--minimum-gain-minor` sets the required net saving for the whole order. The default is one minor unit.

Only a ready preview provides an approval ID. Inspect the unit quantity and prices with the owner. If they agree, run the approval command with the same inputs and paste that exact ID. This creates one new signed need file. Send it privately to the coordinator. An inventory edit, change of round or price, or new forecast date requires a fresh preview.

```sh
uv run --locked python -m humanai_coordination.household approve --round buyer-round.json --inventory inventory.json --target-days 10 --pack-size 4 --reference-unit-minor 31 --max-unit-minor 27 --key buyer.key --confirm REVIEWED_PREVIEW_ID --output buyer-need.json
```

The owner can enter their own quantity through the ordinary `humanai-coordinate need` command. A signed need expresses an offer constraint. The later proposal review and explicit approval still apply. [Review the supplier's terms](../README.md#exchange-messages-and-review-terms)
