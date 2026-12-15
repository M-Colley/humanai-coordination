# Check a pickup and learn from it

A booking predicts what the group expects to collect. The supplier signs the final group count. Each household records what it received and spent. A separate check can reveal a discrepancy before anyone uses that experience to set a future price limit.

## Repeat the complete exchange

```sh
uv run --python 3.12 --locked --group twin python scripts/verify_private_collection.py --check
```

Seven processes run on one computer. They use synthetic inventory, two shop policies, private keys, independent invitations and scripted decisions. The script waits for the actual pickup start. On a slow machine, set `--window 120` to allow two minutes for booking. It removes two relay copies of the receipt and both copies of the supplier's signed count. It restarts the relay and verifies that recovery produces identical evidence.

| Measurement | A | B | C |
| --- | ---: | ---: | ---: |
| Units requested | 24 | 18 | 30 |
| Units reported received | 24 | 18 | 24 |
| Share of the group's 90p expense | 30p | 24p | 36p |
| Saving against 30p per item after expenses | 42p | 30p | 5p |
| Next requested quantity | 24 | 18 | 36 |
| Next maximum unit price without history | 29p | 29p | 28p |
| Next maximum unit price with history | 28p | 28p | 27p |

The selected shop quotes 27p and reserves 72 of 100 units. After the pickup it has 34 available. C receives six fewer units than planned. Its saving equals 24 × 3p less 36p for shared expenses and 31p for personal expenses. The next forecast uses a target 15 days after the initial count. The [reference output](../research/private-collection.json) combines private synthetic measurements for replication. Keep participant records separate in a study.

## Close the reservation at the shop

Start with a [signed private booking](private-network.md#run-the-agents). Keep the relay, ledger, board, station keys and encrypted decisions. Use the same working directories, invitations and independently verified coordinator key. The chosen shop takes `RECEIPT_ID` from its reservation output. If necessary, [recover the receipt](private-network.md#recover-a-decision-and-record-an-outcome) first. Confirm the item, count and receipt with the person who handled the pickup.

```sh
python -m humanai_coordination.private_cli supplier --invite invite.json --coordinator "$HUB" --key identity.key --ledger stock.db --collected 66 --confirm-receipt "$RECEIPT_ID"
```

**This closes the whole reservation permanently.** Enter the actual total from zero to the booked quantity. A positive count requires the agreed start time to have passed. Zero releases every unit and can close a cancellation before pickup. The ledger commits before the shop sends its messages. Repeating the same count returns the original signed statement. A conflicting count stops. The [supplier plan](planning.md#account-for-collection) now includes the released stock.

On the coordinator, relay the selected shop's signed statement to the households.

```sh
python -m humanai_coordination.private_cli coordinator --round round.json --key identity.key --board board --store store --relay-handoff
```

After a lost connection, restart the relay with its original files and ports. Ask the shop to run the following command. Then repeat the coordinator command. Recovery requires the original reservation in both exchanges and the shop ledger. It can restore a missing receipt and signed count after the booking deadline. Conflicting files require investigation.

```sh
python -m humanai_coordination.private_cli supplier --invite invite.json --coordinator "$HUB" --key identity.key --ledger stock.db --recover-handoff
```

## Save one household's observations locally

```sh
python -m humanai_coordination.private_cli record --invite invite.json --coordinator "$HUB" --key identity.key --vault owner.vault --evidence local
```

Unlock the original encrypted decision. The agent checks the supplier signature, receipt and reservation. Enter a count time with UTC offset at or after the displayed supplier time, units received, item payment, additional expenses, total units on hand and other restocks. Enter all costs in minor currency units. Include your actual share of common expenses once in additional expenses. Review the result. Type `SAVE` and unlock the inventory vault to make this experience available for local recall. Keep the returned outcome ID private. An identical retry returns the existing record.

## Compare the household reports

This check is optional. Agree about disclosure first. Every household in the original group needs its signed outcome and must participate at the same time. Run on each household device with its own `OUTCOME_ID`.

```sh
python -m humanai_coordination.private_cli reconcile --invite invite.json --coordinator "$HUB" --key identity.key --vault owner.vault --id "$OUTCOME_ID" --session local/check.json --timeout 300
```

1. `ENROLL` publishes participation, the signed statement ID and a fresh public key. Each agent checks all pinned households.
2. `SHARE` first saves a signed local hold on the selected note and then publishes one masked count bound to the roster. A change to the note removes linked reminders and learned comparisons. Exact retries preserve the note and its links. The client uses pairwise X25519 masks that cancel in the sum. Everyone with board access can learn that sum even if it differs from the supplier's statement. Keep the private session file and its `.sent` companion on this device for exact retries. A count already sent cannot be withdrawn.
3. Compare the returned `transcript_id` values over an independently authenticated channel. A match means the devices checked identical signed messages. The `collected` field always gives the supplier's count. The `reported_total` field gives the sum of signed household contributions. The `status` field says whether the sum agrees. A discrepancy can flag an error without locating it. Stop and check the distribution together if digests differ, an agent times out or the totals disagree.

The relay can withhold messages. Skipping an owner prevents completion. A matched total assumes honest reports. Offsetting errors can cancel. Collusion, public votes, small groups and known purchases can expose individual quantities. The supplier statement authenticates a claim about the group. Payment, delivery and each household's count require independent evidence.

## Resolve a hold offline

An incomplete comparison leaves the outcome pending even if the relay loses the reply. Retry with the original invitation and session for the same contribution. A verified match normally clears the hold. A discrepancy keeps it. A held outcome remains readable to the owner. Both the inventory calculation and the cost comparison reject it. The desktop stock picker omits it. Other eligible observations remain available.

Disconnect the relay. Check the actual distribution, receipt and remaining stock with the people involved. On each affected device run the following command. Use the original household key and the outcome ID printed by `record`. This command reads local files only.

```sh
python -m humanai_coordination.private_cli review --key identity.key --vault owner.vault --id "$OUTCOME_ID"
```

| Decision | Effect on the selected note |
| --- | --- |
| `VIEW` | Inspect the current report and leave the hold active. |
| `KEEP` | Independently confirm the original values after checking the delivery. |
| `CORRECT` | Enter the observation time, units received, item payment, additional expenses, remaining stock and other restocks again. Inspect both versions. |
| `CONFIRM` | Sign the reviewed local values and let the agent use this note again when selected. Any other answer to the final prompt cancels. |

Use `--correct` to reopen a previously compared note after another physical check. Saving a change replaces the household observation at the same ID. Twin invalidates linked reminders and comparisons. The signed local review keeps the original reported quantity, the earlier observation digest, the supplier statement ID and the group verdict. The owner can verify the current household report. The note does not archive all superseded costs. The new values stay local. A corrected record cannot contribute another masked count. The original supplier ledger and household board remain unchanged.

The [disputed exercise](../research/stations.json) has reports of 24, 18 and 22. The signed group total is 66. A and B check and confirm. An independent fixture gives C 24 items, payment of 648p and expenses of 69p. C increases stock on hand by two. C's result changes from a 3p loss to a 3p saving against a 30p individual price. The original sum of 64 and the discrepancy remain in the local review. A later order requires a new invitation and fresh human decisions. The software cannot determine whose original report was wrong.

## Choose what to remember

Review the saved evidence offline with `python -m humanai_coordination.outcome_cli show --vault owner.vault --id "$OUTCOME_ID"`. For a later order, [choose the stock notes and outcome IDs](private.md#prepare-separate-roles) in a new private policy. Use the same household key to reuse that history. This links participation across rounds. Use a new invitation, round and decision directory. Distinct stock observations need different count dates. Select only verified experiences. Reconciliation is voluntary. An outcome without a submitted comparison remains available under its prior permissions. To exclude it from an agent's decision, omit it from both `ids` and `outcome_ids` or withdraw recall permission. A hold affects Coordination forecasts. A person can still view the note through Twin recall while recall is permitted. Other participants retain signed messages they received.

### Existing installations

Coordination 0.13 adds a signed review alongside the original evidence and references it from that evidence. Version 0.12 rejects reviewed notes. Upgrade every participant who needs to read them. Existing untouched notes still work. For a private count sent with an older client, repeat `reconcile` with the same note and session files to record the result locally. For the [direct coordinator protocol](counts.md), use the original session and `--action link` to authorize linking an already submitted count without submitting again. Its signed discrepancy can omit the sum. A fresh vault restored from an earlier backup may lack later holds. Recheck outcomes before using a restored copy.
