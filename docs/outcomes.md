# Learn from a pickup after the reservation

A supplier signs a reservation. The household later reports how many units arrived, what they paid, what the trip cost and how much stock remains. A new offer can draw on both observations. The supplier signs the reservation and can also sign a [final group count](oscar.md#verify-the-group-count-as-a-household). The household supplies its own account of collection and payment.

After saving an outcome with a supplier statement, an owner can [check the count locally or join an optional group comparison](counts.md). Saving a note grants no permission to send a contribution.

## Try one decision

Run the [shared pickup](pickup.md#try-the-owner-decision) with `uv run --locked --group twin humanai-practice --pickup --twin`. Allow 30p for travel in the second round and approve the 26p offer. Select **Record outcome**. Practice advances the clock by a day and proposes synthetic values. Review 24 received units, £6.24 paid, 90p of travel and 32 units on hand. The estimate changes from a 42p saving to an 18p loss.

![Local review of a synthetic pickup. The household spent 90p on travel and lost 18p. The repeat price limit is 25p.](pickup-outcome.png)

Choose **Edit** to explore a different result. Try zero units, zero item spend, 30p for a wasted trip and eight units on hand. **Save for recall** commits the reviewed facts and signed evidence together. Closing practice removes the disposable vault. A real owner window leaves the quantity, amount paid, extra expenses and count blank.

## Record a real observation

Use the [owner window with encrypted notes](twin.md#open-the-owner-window-with-a-vault). Reopen the saved pickup need and refresh status if necessary. **Record outcome** becomes available after the supplier confirms a reservation. Enter a count time with a UTC offset at or after the scheduled pickup start. Report a missed pickup after the outcome is known. Use the number actually received from this order, including zero. The maximum is this household's reservation. Report any other additions separately. Include all units added since the previous tally, even if some have already been consumed. The on-hand field is an independent physical count.

For a terminal session, use the buyer's round file, signed need and signed reserved update for the same round. Save the proof in advance if the coordinator might go offline. Keep all role files private. The proof file outside Twin contains readable signed messages.

```sh
uv run --locked --group twin humanai-live status --round pickup.json --need pickup-need.json --key buyer.key --route route.json --proof reserved-proof.json
uv run --locked --group twin humanai-outcome record --vault owner.vault --round pickup.json --need pickup-need.json --proof reserved-proof.json
uv run --locked --group twin humanai-outcome show --vault owner.vault --id OUTCOME_ID
```

Record accepts private fields through terminal prompts. Review the comparison and type `SAVE` to grant recall. The command checks the signed need, approval, proposal, quote, group reservation and receipt. It writes one encrypted note and returns its ID. Repeating identical facts for the same buyer and receipt returns the existing ID. Conflicting values require correction. The private comparison uses the signed individual reference price times units received, less actual item spend and extra expenses. It excludes the value of unmet demand. A loss can occur even with zero received units.

## Use the result for a later offer

Choose the inputs separately. Put the new ID in `--ids` to measure depletion from its tally. Put it in `--outcomes` to replay the costs and fraction received. Use both to apply both effects. Keep one tally per UTC date in chronological order. When replacing a same-day count, combine all additions since the preceding selected tally. As a starting count an outcome supplies only its on-hand balance. The forecast excludes earlier additions.

```sh
uv run --locked --group twin humanai-stock preview --vault owner.vault --round next.json --ids COUNT1 COUNT2 COUNT3 COUNT4 OUTCOME_ID LATER_COUNT --outcomes OUTCOME_ID --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28 --extra-pickup-minor 30
uv run --locked --group twin humanai-owner --vault owner.vault --round next.json --ids COUNT1 COUNT2 COUNT3 COUNT4 OUTCOME_ID LATER_COUNT --outcomes OUTCOME_ID --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28 --extra-pickup-minor 30 --key buyer.key --need next-need.json --route route.json
```

The owner can compare a preview without `--outcomes`. To sign a reviewed forecast through the terminal, use `humanai-stock publish` with the same inputs and add `--key buyer.key --output next-need.json --confirm PREVIEW_ID`. Supply the selected history again when reopening a saved need in the owner window. The signed need carries the resulting price limit. It omits history IDs, costs and counts. Changing the active history cannot alter an issued need. The owner can still withdraw a pending need.

Each selected receipt must concern the same buyer key, item, region, currency, site and handoff count in an earlier round. The comparison can span suppliers at a site. The owner decides whether trip conditions and fulfillment risks are comparable. Key rotation starts a separate history. If an alternative changes the site or handoffs, the window asks before dropping the previous cost scenarios. The price limit and quantity remain visible to the coordinator and can reveal private information.

## How the limit changes

The forecast first checks the requested quantity and current expense estimate. For each selected pickup, it multiplies the new quantity by the previous fraction received and rounds down. The cost allowance uses the larger of estimated and recorded travel costs plus any positive excess of past item spend over the quoted cost of received units. This treats the excess as a fixed expense per order. It gives no discount for an earlier refund.

When a proposed share becomes available, the agent checks the travel cost again. It compares the new all-in estimate with the earlier trip total plus any increase in the agreed share. It uses the larger amount. This assumes that the earlier trip total included the signed share and that the remaining personal costs could recur. A smaller new share does not reduce the historical floor. An earlier solo trip has a share of zero. The owner can omit a receipt when these assumptions do not fit.

For each scenario, subtract the cost allowance and required minimum gain from the direct purchase cost of the projected units. Divide by the projected units and round down to a whole minor currency unit. Use the lowest cap across the scenarios, the owner's ceiling and the initial forecast. A zero projected quantity or a cap below one produces `history_conflict` and prevents signing. The offer view recalculates the lowest saving when the owner edits expenses or the minimum gain. The review binds the vault revision, selected observations and price policy. The owner still approves each offer.

## Correct or withdraw

After a masked submission use the [offline review](private-collection.md#resolve-a-hold-offline) to inspect a pending or disputed observation. A local hold blocks both stock and price forecasts. Run `humanai-private review --key buyer.key --vault owner.vault --id OUTCOME_ID`. The owner can confirm or correct the values while preserving the supplier evidence and original group verdict. A corrected count stays private. The same command with `--correct` can reopen a completed review.

`uv run --locked --group twin aitwin --vault owner.vault edit OUTCOME_ID --use none` removes recall permission from the note. Revoke before signing to prevent a new request from using that outcome. For an unchecked outcome that was never submitted, review the original first, forget the incorrect note with `aitwin --vault owner.vault forget OUTCOME_ID` and record the corrected observation from the signed evidence. Forgetting also removes dependent comparisons. Use [interval withdrawal with replay protection](https://github.com/M-Colley/humanai-twin/blob/v0.26.1/docs/privacy.md) to prevent a later import of the same household receipt. Review all matched observations before confirming. The vault retains a protected digest for each blocked receipt. Existing signed files, backups and delivered messages have independent lifetimes. The desktop window rechecks selected outcomes before joining or approving. After peer authentication it also checks that the vault revision still matches. It holds that revision while sending the signed decision. A change anywhere in the vault during the connection cancels this attempt and requires a fresh review. The lock ends before the agent waits for a reply. A concurrent edit cannot recall information already sent.

## Reproduce two orders and test the tradeoff

```sh
uv run --locked --group twin python scripts/verify_followup.py --check
uv run --locked python scripts/evaluate_pickup_history.py --check
```

The [two-order exercise](../scripts/verify_followup.py) runs the first negotiation over local TLS in separate processes. It opens three independent encrypted vaults, saves synthetic observations and advances a simulated clock by six days. The next negotiation uses signed messages in one process. A second supplier has 30p handling cost per group order. The first supplier has £1.10. Both compare against £3.90 surplus from three individual sales. The second supplier quotes 25p. Its modeled gain is 12p. Estimated household gains are 6p, 42p and 90p if expenses repeat. Independent approvals and a new signed receipt are required. Revoking each report then blocks a new export. [Reference results](../research/followup.json)

The [sensitivity analysis](../scripts/evaluate_pickup_history.py) crosses five previous conditions, five current conditions and five available unit prices from 24p through 28p. The cases represent an ordinary trip, a more expensive trip, partial receipt, a missed pickup and an unexpected item charge. Each row receives equal weight. The owner requests 24 units, values a unit at 29p, expects a 30p trip and requires at least 1p of gain. A declined offer contributes zero. A missed gain is a profitable offer the rule would reject. Regret measures the gap from accepting exactly the profitable offers with hindsight. [Inputs and results](../research/pickup-history.json)

| Conditions | Selected history | Offers | Accepted losses | Missed gains | Sum of net gains |
| --- | --- | ---: | ---: | ---: | ---: |
| Repeat | None | 25 | 9 | 0 | £1.44 |
| Repeat | One pickup | 25 | 0 | 0 | £3.66 |
| Change | None | 100 | 36 | 0 | £5.76 |
| Change | One pickup | 100 | 18 | 18 | £4.92 |

When conditions change, the rule trades fewer losses for missed opportunities. A previous failed trip can prevent every future offer if the owner keeps selecting it. These constructed cases give no estimate of how often conditions repeat. A field study would need observed trip expenses, fill rates, alternatives, stockouts, abandoned offers and supplier costs. All examples leave payment, collection, distribution and supplier settlement to the participants.
