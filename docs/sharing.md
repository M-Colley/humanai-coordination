# Can every household save money when the group collects fewer units?

Three households reserve 24, 18 and 30 diapers. They can buy them separately for 29p each. A store offers 27p per unit for a shared pickup. The group expects 90p of common travel expenses. If the second household receives only 12 units and everyone pays 30p for the trip, that household loses 6p. The group still saves 42p overall.

The agents can offer each household a different share of the same 90p expense. Each person reviews the offer before the group reserves stock. The split protects a minimum saving under an explicit limit on missing units. The owner can enter additional personal costs and veto the proposal.

## Try the owner's decision

Use Python 3.11 or newer with Tk and [uv](https://docs.astral.sh/uv/) in a checkout of this repository.

```sh
uv run --locked --group twin python -m humanai_coordination.practice --pickup --twin --pool
```

1. Choose **Join using reviewed need**. Three separate handoffs cost too much. Select **Review other pickup** to consider a single pickup.
2. Check the 90p shared cost and the allowance for up to six missing units across the group. Enter `0` for the personal cost beyond your share. Keep the 1p minimum gain. Choose **Refresh forecast** and **Join using reviewed need**. The first estimate excludes the share because the supplier has yet to quote a price.
3. Review your 24 units at 27p and your share of 30p. You save 18p if you receive 24 units. You save 6p if you receive 18.
4. Enter `6` in the personal cost field. The smaller delivery now leaves you with zero savings. Approval becomes unavailable. Enter `0` again, then choose **Approve this exact offer** or **Withdraw my need**.
5. After approval, choose **Record outcome**. Enter your actual share plus personal costs once in the extra expense field. For example, 51p of expenses and £6.48 for 24 units would leave a loss of 3p. Review before saving the note. The temporary Twin disappears when you close practice.

![A household reviews an offer of 24 units at 27p, a 30p charge and the remaining saving after six missing units.](pool-review.png)

The practice uses scripted peers, temporary keys and an encrypted synthetic inventory. It exchanges signed messages over local TLS. [Recording a real outcome and selecting it for later forecasts](outcomes.md)

## Reproduce the adverse pickup

```sh
uv run --locked --all-groups python scripts/verify_oscar.py --pool --check
uv run --locked python -m pytest -q tests/test_sharing.py tests/test_oscar_pool.py
```

The [store rehearsal](../scripts/verify_oscar.py) signs the group request after the first offer fails. Three scripted owners approve the same allocation. Django Oscar holds 72 units only after all approvals. The shop then records 66 collected, releases six and retains a different customer's allocation of ten. Each Twin saves a private outcome. After the shop closes, agents check the total with [masked contributions](counts.md). [Synthetic results](../research/oscar-pool.json)

| Household | Reserved | Received | Gross saving | Net with 30p each | Proposed share | Net with split |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 24 | 24 | 48p | 18p | 30p | 18p |
| B | 18 | 12 | 24p | −6p | 18p | 6p |
| C | 30 | 30 | 60p | 30p | 42p | 18p |
| Total | 72 | 66 | 132p | 42p | 90p | 42p |

C pays 12p more than under equal sharing and can decline. With at most six missing units, a different household could face the shortage. The split protects each household's lowest saving before anyone knows who will receive fewer units. Equal sharing protects a minimum of −6p. The proposed split protects 6p for each household. The model assumes a divisible common expense, payment for units actually received, no participant receiving more than requested and no personal expenses in this table. Replacement trips, unmet needs and unexpected charges can change the result.

The supplier uses its own [pickup price floor](oscar.md#test-whether-each-party-gains). It allows for six unsold units. At 66 units the modeled gain is 66 × (27p − 19p) − 110p handling − 390p alternative surplus = 28p. The two policies can differ. The household policy alone gives no assurance about supplier profit. These experiments simulate every payment.

## How the split works

For each buyer, subtract the group shortfall allowance from their requested quantity and clamp the result at zero. Multiply by the difference between their reference price and the quoted price. This gives the lowest gross saving for that buyer. Different households can reach their minima in different distributions.

Here the gross minima are 36p, 24p and 48p. They sum to 108p. Dividing the 18p left after expenses evenly gives a minimum saving of 6p per buyer. Subtract these savings from the gross minima to obtain shares of 30p, 18p and 42p.

The [allocator](../src/humanai_coordination/sharing.py) maximizes the smallest remaining saving, then the next smallest, in whole minor units. This objective is called leximin. A buyer who cannot reach the average even with a zero charge keeps the entire gross saving. The algorithm repeats with the remaining budget. An indivisible extra penny of saving goes to the earlier public key in lexical order among the remaining buyers. Pin keys in advance. A buyer who can choose a key after seeing others could influence this tie. The coordinator rejects a price above any owner's limit and closes without a deal if a buyer cannot keep at least one penny. A more expensive supplier cannot restore feasibility under these assumptions.

The [independent test](../tests/test_oscar_pool.py) checks all 4,186 ways to divide 90p against 84 distributions with zero to six missing units. Only one split maximizes the lowest saving across all 351,624 combinations. [Small-case tests](../tests/test_sharing.py) compare the complete objective against exhaustive search for 12,960 synthetic inputs.

## Configure independent agents

Follow the [pickup setup](pickup.md#configure-the-participants). Add this top-level field alongside `pickup` to the coordinator's alternative JSON file. For a single round, add it to the coordinator's and each buyer's round files. Use one pickup handoff.

```json
{
  "pool": {
    "expense_minor": 90,
    "shortfall_units": 6
  }
}
```

Leave the field out of the supplier files. The supplier can independently set `pickup_floor.shortfall_units` in its private pricing policy. A revised alternative conveys the shared terms to each invited buyer. Each new need binds the agreement. Adding a pool changes the signed terms and requires new needs. Existing rounds retain their original meaning.

The coordinator offers each buyer a signed share, delivery assumption, minimum saving and allocation identifier. Each buyer checks the quote and its own arithmetic. The coordinator recomputes the entire division at finalization, before retrying an interrupted reservation and when checking household counts. A withdrawal cancels outstanding approvals. The remaining group needs a new quote and split. A late retry can recover the original receipt.

Both `humanai-live approve` and `humanai-coordinate approve` accept `--extra-pickup-minor` and `--minimum-gain-minor` along with the exact proposal ID. Give the personal cost beyond the proposed share and the required net saving again at approval. The command defaults are zero and one. Forecast settings stay on the device. Command arguments may appear in shell history. The [owner window](console.md) rechecks the current fields at signing. With selected earlier trips it also checks the lower saving under those observed deliveries, using the higher of current combined expenses and each earlier trip's expenses.

## What the coordinator can learn

The supplier sees the quantity and pickup agreement for the group. Each buyer sees its own charge. The coordinator sees the individual signed needs, reference prices, limits and the complete split. In the default mode, buyers rely on the coordinator for the other households' evidence and the completeness of the roster. Each signed offer commits to an allocation identifier. Add [independently verified household keys](consent.md) to check every approval and the two totals. The invited group then stays fixed. A withdrawal ends that round. A matching pickup total also leaves the actual distribution uncertain.

```sh
uv run --locked --group twin python scripts/verify_disclosure.py --check
```

The [disclosure experiment](../scripts/verify_disclosure.py) changes one owner's memory from a forest stream with birches to one with pines. The local image brief changes. The old shopping preview expires. Fresh approvals produce identical signed requests in all 12 pairs. Forgetting a selected tally prevents republication. Raising personal costs from 30p to 60p reduces the signed price limits.

The experiment also considers one hypothetical household requesting 24, 18 and 30 units on three occasions. The observer knows the 29p reference price, the owner's price ceiling, a 1p gain target and the forecasting rule. It assumes constant personal costs, whole pennies and no prior pickup history. Under a 28p ceiling, the three unpooled requests narrow possible costs to 30p through 35p. Under the pooled policy with six missing units the possible range is 24p through 35p. A 27p ceiling instead gives 0p through 35p without pooling and 24p through 35p with pooling. The observer sees only signed needs here. Later approval or withdrawal may convey more information. [Reference results](../research/disclosure.json)
