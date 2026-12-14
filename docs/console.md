# Review a group purchase in the owner console

The owner console displays the local forecast, the information each party receives, the buyer's verified offer, and any signed reservation receipt. A buyer can join the round, refresh progress, approve the exact displayed offer, or withdraw a need while the round permits it. The console uses the same signed buyer protocol as the command line. [Local forecasts](household.md)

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
