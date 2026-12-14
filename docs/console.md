# Review a group purchase in the owner console

The owner console displays the local forecast, the information each party receives, the buyer's verified offer, and any signed reservation receipt. A buyer can join the round, refresh progress, approve the exact displayed offer, or withdraw a need while the round permits it. The console uses the same signed buyer protocol as the command line. [Local forecasts](household.md)

## Consider another pickup

For a round with [agreed pickup terms](pickup.md), check the site, UTC window and number of handoffs. Enter additional travel and redistribution costs and a minimum net gain for the entire order. The console recalculates the maximum unit price before you join. Edited costs invalidate the prior preview. A new offer that meets the price limit can still fall short if your travel costs change. During offer review the console checks the new net saving before enabling approval. Changing a local estimate leaves previous messages and decisions intact.

Choose **Review other pickup** after an eligible failed round. The window saves the revised agreement locally. It requires a separate cost estimate and forecast. **Decline new round** sends a signed refusal before you join. This ends the revised round for the group. **Join using reviewed need** sends a new request. Withdraw an existing need with **Withdraw my need**.

To recover a revised need originally created with `--need need.json`, use `--round need.json.pickup-round.json --need need.json.pickup`. Enter your costs again to recalculate savings. Use the same route and identity key. You can also [open selected encrypted stock notes](twin.md#open-the-owner-window-with-a-vault).

## Open the console

Use a Python installation with Tk support. Start the coordinator and the selected suppliers before joining. Use the buyer's own round configuration and signing key, the route to the coordinator, and a dated inventory file. Choose a new path for the signed need.

```sh
uv run humanai-owner --round buyer-round.json --route coordinator-route.json --key buyer.key --need my-need.json --inventory inventory.json --target-days 10 --pack-size 4 --reference-unit-minor 31 --max-unit-minor 27
```

The console calculates the range of estimated unit quantities before enabling **Join using reviewed need**. Inspect the forecast, price bounds, and disclosure beside the actions. Inventory counts, the forecast, and the private signing key stay on the buyer's computer. The coordinator receives the signed quantity and price bounds. Suppliers receive the aggregate. In small groups, subtracting a known quantity or comparing totals after withdrawal can reveal an individual's quantity.

**Join using reviewed need** signs and saves the exact forecast that was reviewed. It then sends the signed need to the coordinator. If the inventory or forecast date has changed, refresh the forecast and review it again. Joining allows a group request. The offer needs its own explicit approval.

When **Refresh status** finds an offer, the pinned summary displays the quantity, all-in total, unit price and estimated savings. **Approve this exact offer** approves the displayed proposal ID. If the verified offer has changed before submission, refresh and review the new one. A stock reservation requires a verified supplier receipt after all participating buyers approve. Any purchase, payment or delivery requires a separate action. Verification details are available in the scrollable panel. Tab and Shift+Tab move focus between the panel and available buttons. Enter or Space activates a focused button.

## Reopen or recover an unconfirmed exchange

A saved need can be reopened without the inventory or price flags. The console verifies its signer and round locally. It opens without automatically joining or approving.

```sh
uv run humanai-owner --round buyer-round.json --route coordinator-route.json --key buyer.key --need my-need.json
```

Use **Refresh status** to request the signed round state. If the coordinator has no record of the need, **Send saved need** submits the same signed message. If an exchange has an unconfirmed outcome, refresh before taking another decision. A connection may fail after an action reached the coordinator. **Withdraw my need** sends a withdrawal while the round still permits it. The console displays confirmation after verifying the coordinator's signed acknowledgement. [Coordination workflow](../README.md)
