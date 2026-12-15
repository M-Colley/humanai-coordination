# Run a household or shop station

The [rehearsal](../scripts/check_stations.py) tests a matched pickup, a disputed distribution and a new booking. [Inspect the synthetic results](../research/stations.json). The automated check runs multiple processes under one account. Use a separate device for each station to study independent decisions. See the [collection and privacy guidance](private-collection.md) before collecting data.

```sh
uv run --locked --python 3.12 --group twin python scripts/check_stations.py --check
```

Agree on six roles. Use a trusted private network and independently authenticate the participants and their public keys. Use disposable synthetic inputs. Keep each station in a new local directory outside synchronized storage. Protect the whole directory with account permissions. Windows users should verify local folder access. The signing seed, forecast settings, test cue files and terminal output require local protection. The two vaults use the household's passphrase.

Run the following commands from a checkout with [uv](https://docs.astral.sh/uv/). Use the Python executable from the environment it creates. In PowerShell, replace `python` with `.venv\Scripts\python.exe`. On Linux and macOS, use `.venv/bin/python`.

```sh
uv sync --locked --python 3.12 --group twin
```

## 1. Create local keys

Each person runs one command from the block below on their own computer. Replace `PRIVATE_DIR` with the new station directory. Its parent directory must exist. Each household sets a unique passphrase with at least 12 characters. If setup fails before printing a public key, use a fresh directory for the next attempt. Send the role name and public key to the coordinator. Keep all private files local.

```sh
python scripts/station.py init PRIVATE_DIR coordinator
python scripts/station.py init PRIVATE_DIR A
python scripts/station.py init PRIVATE_DIR B
python scripts/station.py init PRIVATE_DIR C
python scripts/station.py init PRIVATE_DIR shop
python scripts/station.py init PRIVATE_DIR rival
```

## 2. Sign and verify invitations

Only the coordinator runs the next command. Substitute public keys and a host name or private IP address that reaches this coordinator. For a single-machine exercise use `127.0.0.1`. Keep clocks aligned. The default booking deadline is 30 minutes away. Pickup starts five minutes after that deadline. For a shorter rehearsal add `--window 300` to the invitation command. This allows five minutes to book and pickup starts one second later. Set up and run the exercise on the same UTC day. The inventory forecast checks its date.

```sh
python scripts/station.py invite PRIVATE_DIR --buyers A_KEY B_KEY C_KEY --shops RIVAL_KEY SHOP_KEY --host HOST --board-port 8765 --store-port 8766
```

The coordinator privately transfers just the matching `invitations/PUBLIC_KEY.json` file to each participant. Obtain the coordinator key independently of the invitation. Each recipient saves the file on their computer and runs the next command. Substitute its path for `MY_INVITE` and the independently verified coordinator public key for `HUB_KEY`.

```sh
python scripts/station.py inspect PRIVATE_DIR --invite MY_INVITE --coordinator HUB_KEY
```

All six roles compare the public agreement. The five recipients also compare their certificate fingerprints with one another. Households and the coordinator also compare the household agreement. Inspect roster keys, pickup, price comparison, location and times. Stop on any discrepancy. Signatures authenticate readable files. Each supplier sees the approval keys.

## 3. Negotiate

On the coordinator, run the relay and leave it running. Use the local interface address for `BIND`. Use `127.0.0.1` for a single computer. Start the coordinator agent in a second terminal.

```sh
python scripts/station.py relay PRIVATE_DIR --bind BIND
python scripts/station.py run PRIVATE_DIR
```

Both shops and all three households run this command on their own computers. Start the shops first. Allow up to ten minutes per wait within the round deadline.

```sh
python scripts/station.py run PRIVATE_DIR --invite MY_INVITE --coordinator HUB_KEY
```

A household presses Enter to keep the original expense, or types a private amount from 0 to 70 pence for this round. It then unlocks its vault and reviews each decision. For the second scenario, use fresh stations and set C's expense to 39p. Other households keep their defaults. The expense affects the agent's vote and approval. The fee rule and total can reveal private facts. If travel costs change after the expense review, stop before signing and check the status of the current round.

The exercise uses three distinct confirmations. Enrollment sends a masked quantity. Voting may lead to a commitment to a charge. Signing permits a reservation after all households sign. A refusal after enrollment can leave peers waiting. A timeout can occur after a signature has been delivered.

## 4. Recover receipts

Preserve the original station directories. Check the shop ledger before beginning another negotiation. Keep the coordinator relay running or restart it with the original settings. First, the selected shop runs the client command below. Next, the coordinator runs the second command. Finally, each household runs the client command with its own invitation and encrypted decision.

```sh
python scripts/station.py recover PRIVATE_DIR --invite MY_INVITE --coordinator HUB_KEY
python scripts/station.py recover PRIVATE_DIR
```

Compare the receipt identifiers. Recovery describes the original reservation. Keep the relay running through collection. Check the signed statement and store ledger for the final count.

## 5. Confirm the group pickup

After the pickup starts, the chosen shop confirms the actual group count against the receipt ID printed when booking. The coordinator then forwards the signed total. Use each role's original station directory.

```sh
python scripts/station.py collect PRIVATE_DIR --invite MY_INVITE --coordinator HUB_KEY --collected 66 --confirm-receipt RECEIPT_ID
python scripts/station.py relay-handoff PRIVATE_DIR
```

The first command closes the entire reservation permanently. A count of zero releases everything and can cancel before pickup. The ledger changes before the network reply. If a connection breaks, the shop can run `recover-handoff` in place of `collect` with the same invitation and coordinator key. Omit the count and receipt flags. Repeat `relay-handoff` on the coordinator.

## 6. Choose whether to remember and compare

```sh
python scripts/station.py record PRIVATE_DIR --invite MY_INVITE --coordinator HUB_KEY
python scripts/station.py reconcile PRIVATE_DIR --invite MY_INVITE --coordinator HUB_KEY --id OUTCOME_ID
```

Each household unlocks its decision and checks the shop's time. Give a count time with UTC offset, units received, payment for those items, all added expenses, stock on hand and units acquired elsewhere. Use pence. Include the share of common expenses once. Review the evidence before typing `SAVE` and unlocking the inventory vault. Keep the printed outcome ID private.

Comparing the reports is optional. Run the second command together on all three household devices. `ENROLL` shares participation and a fresh public key. `SHARE` publishes one masked count that cannot be withdrawn. Preserve both local session files for retries. All board readers can reconstruct the sum. Known purchases can identify an individual count. A dropout prevents verification. Compare the three transcript IDs through a separate authenticated channel. Check the distribution if the transcripts differ or the status is `discrepancy`. Stop the relay with Ctrl+C when finished.

One test uses a 31p fare for C. The agents agree on charges of 30p, 24p and 36p. The owners report receiving 24, 18 and 24 diapers. That matches the shop's 66. The households report saving 42p, 30p and 5p. A second test uses a 39p fare and equal 30p charges. C reports receiving 22. The reports now add to 64. C loses 3p. The disagreement cannot identify which account is wrong. Matching totals also permit offsetting errors.

## 7. Review a disagreement without the relay

The agent saves a signed hold in the encrypted note before sending its count. Updating the note removes linked reminders and learned comparisons. A pending check or discrepancy prevents that note from influencing stock and price forecasts. An exact retry of a completed comparison leaves the note unchanged.

```sh
python scripts/station.py review PRIVATE_DIR --id OUTCOME_ID
```

Type `VIEW` to inspect the hold. Check physical stock and receipts independently. Use `KEEP` to confirm the observation or `CORRECT` to enter all six values again. Type `CONFIRM` after reviewing the changes. Cancelling leaves the hold intact. With `--correct`, the same command can reopen a previously compared note.

In the second scripted scenario A and B confirm. C's independent recount gives 24 units, an item payment of 648p, 69p of expenses and two additional units on hand. This changes C's calculated result from −3p to +3p. The shared total stays at 64 and the original group verdict remains a discrepancy. A corrected observation cannot publish a second count. The local review leaves the first board, store and encrypted decisions unchanged.

## 8. Decide again with selected history

Keep the household stations. Initialize a fresh coordinator and a new shop as in step 1. Issue a new invitation with the three existing household keys and only the new key after `--shops`. Verify the new keys and invitations again. Existing household identities link the rounds. Omit unresolved outcomes from both stock and expense selections. Saving a report and comparing counts are independent.

```sh
python scripts/station.py preview PRIVATE_DIR --invite NEW_INVITE --coordinator NEW_HUB_KEY --outcome OUTCOME_ID --target-days 15
python scripts/station.py run PRIVATE_DIR --invite NEW_INVITE --coordinator NEW_HUB_KEY --outcome OUTCOME_ID --target-days 15
```

Each household can preview its local forecast before the relay starts. Use the same expenses and the matched or independently reviewed outcomes. In the same-day exercise a five-day target leaves A with enough stock. A 15-day target gives orders of 24, 18 and 36 and maximum prices of 28p, 28p and 27p. The selected count replaces the initial count of the same UTC date in the forecast. Both remain in the vault. Each new forecast starts with the initial observations and one selected outcome.

For a new booking, start the relay, coordinator and shop as in step 3. Each household runs the second command, unlocks again and decides whether to join, vote and approve. A new encrypted decision directory keeps the earlier evidence intact. The simulated shop offers 26p for 78 units. Its margin calculation allows a shortfall of six units. At 72 collected the projected advantage over its alternative is 4p. The second booking ends before collection. No payments occur.
