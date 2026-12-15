# Pool demand and negotiate pickup fees with local household agents

A buyer wants to know whether an offer will save money after personal travel expenses. A supplier wants an estimate of group demand before it commits stock. This experiment lets the supplier quote against a signed total. Each household agent checks that total, calculates three possible fees locally and votes on feasible choices. The coordinator receives masked messages. The owner reviews a separate final approval.

## Rehearse the decision

Download the [offline exercise](https://github.com/M-Colley/humanai-coordination/releases/download/v0.10.0/private-lab.html) and open it in a browser. Choose **Worked case** to inspect a 24, 18 and 30 unit order. The offline example uses a 29p alternative and zero personal expenses for all three households. Its grid includes personal expenses of 0p or 7p. The process exercise below uses a different set of private prices and expenses. Change a cost, compare the proposed fees, switch between households and review the range of quantities an observer could infer. This page replays precomputed economic decisions. The separate processes perform the signed exchange.

Run these commands from the project directory with [uv](https://docs.astral.sh/uv/).

```sh
uv run --locked --python 3.12 --group twin python scripts/verify_private_processes.py --interactive
uv run --locked --python 3.12 --group twin python scripts/verify_private_processes.py --check
uv run --locked --python 3.12 --group twin python scripts/verify_private.py --check
uv run --locked --python 3.12 python scripts/evaluate_private_share.py --check
uv run --locked --python 3.12 python scripts/private_lab.py --output private-lab.html
```

The [five-process exercise](../scripts/verify_private_processes.py) starts from three separately encrypted Twin vaults. One owner teaches a reminder using an image of a cupboard and a sound. A different chime produces no enrollment. A matching cue asks the owner to decide. In the interactive run you control the third buyer. The other roles follow a script. The program uses temporary directories on one machine and removes them at exit.

| Decision | What leaves the household | Consequence |
| --- | --- | --- |
| Decline before `JOIN` | Nothing | No participation |
| `JOIN` | Signed enrollment and masked quantity | The coordinator can request supplier prices on the group total |
| `VOTE` | Three masked preferences and an amount commitment if a rule passes | Every reader of the household exchange can determine which rules pass |
| `APPROVE` | Signed approval of the exact offer and common plan | All signatures together authorize a supplier stock reservation |
| Record after pickup | Nothing through the outcome command | The owner can retain the observed costs, stock and receipt in the Twin for a later decision |

The three orders total 72 diapers. The supplier quotes 27p per unit. Households plan for at most six missing units and a 90p trip. Each values the individual alternative at 30p per unit. The third owner also expects 31p in personal expenses. The common benchmark of 29p gives that owner a 42p fee. If they receive 24 of 30 units, their gain would be 24 × 3p minus 42p minus 31p, a loss of 1p. Their agent vetoes that rule. The weighted rule charges 36p instead. The same delivery would then save 5p.

| Household | Quantity | Minimum receipt | Weighted fee | Personal expense | Minimum net saving |
| --- | ---: | ---: | ---: | ---: | ---: |
| A | 24 | 18 | 30p | 0p | 24p |
| B | 18 | 12 | 24p | 0p | 12p |
| C | 30 | 24 | 36p | 31p | 5p |

Each row considers a different delivery in which that household bears all six missing units. The estimates assume payment per received unit and fixed expenses. An urgent replacement purchase, missed pickup or an unexpected fee can change the result. The [process report](../research/private-processes.json) combines synthetic measurements for replication. Real participants should keep their amounts private.

## Review the information exchange

The protocol uses three to 100 independently pinned household signing keys. Each household signs an ephemeral X25519 public key for the fixed roster, pickup terms, round, supplier set and comparison price. Each pair of participants derives opposite pads with HKDF. The pads cancel in the sum of the signed masked quantities. Each participant checks all signatures, its own message, the group total and the corresponding supplier quote. The agent requires one valid price per invited supplier. A tie favors the earlier public key in sorted order.

The order of fee rules is fixed. **Benchmark** equalizes minimum savings at the public comparison price when all implied charges are nonnegative and affordable at that price. **Weighted** assigns one minor currency unit per requested item and divides the residual cost or credit evenly. **Equal** divides the total expense evenly. Sorting the public keys resolves indivisible remainders. Each agent separately checks its own price ceiling, alternative price, minimum saving, personal expenses and selected previous outcomes. It vetoes unaffordable charges.

Each vote has three independently masked slots. A participant contributes zero for an acceptable option and a fresh random 128-bit value for a veto. Addition takes place modulo 2¹²⁸. With honest independent randomness, a vetoed slot can sum to zero by chance with probability 2⁻¹²⁸. Every owner also checks its own veto locally. The first option with unanimous acceptance proceeds. Every household binds its amount and fee to that quote and rule with a [commitment](consent.md#how-the-experimental-commitments-work). The opening stays local. Each owner checks its own entry and the two aggregate totals. The supplier checks all signatures before reserving stock.

The design draws on [secure aggregation](https://research.google/pubs/practical-secure-aggregation-for-federated-learning-on-user-held-data/) and [anonymous veto protocols](https://www.dcs.warwick.ac.uk/~fenghao/files/avnet_talk.pdf). The specific protocol here is experimental. It assumes honest participants, trusted local storage and no collusion. A compromised participant can lie about a count, sign without human consent or send inconsistent messages. The protocol lacks range proofs, an independent consistency log and dropout recovery. An incomplete group must start a new invitation. The software cannot attest to a physical delivery or an actual payment.

### When accepted rules reveal an order

The household board exposes signed keys, participation, timing, aggregate quantity, supplier offers, which fee rules passed, amount commitments and the approval certificate. The shop receives group terms, roster digest and signed reservation. It already has the pinned keys. The board never needs a household's stock notes, observations, price limits, personal fee, commitment opening or individual signed proposal. A benchmark or weighted fee can encode the exact quantity. Keep the proposal and outcome evidence private.

Even a unanimous result can identify a quantity. Suppose three households request 30 units in total. The public alternative is 100p, the price is 90p, the shared expense is 3p and the allowed shortfall is zero. The benchmark assigns 99p of savings to each household. The fee must be between 0p and 3p. Only ten units satisfy 0 ≤ 10 × quantity − 99 ≤ 3. The total alone allows each owner between one and 28 units.

The owner sees [conditional bounds](../src/humanai_coordination/private_inference.py) before voting and the resulting range before approval. The bounds combine fee validity, integer quantities, shortfall assumptions and the public total. They omit evidence from rejected options, private constraints and prior observations. Side information, repeated groups or cooperating participants can narrow the ranges. The total becomes visible once all owners have joined and contributed their masked quantities, before the vote. Stopping later cannot recall earlier messages.

## Prepare separate roles

1. Follow the [invitation steps](consent.md#prepare-a-real-invitation). Give each role a distinct identity. Set the same `approval_keys` for all participants. Use a single shared [pickup](pickup.md) with one handoff and a [cost pool](sharing.md) at each household and the coordinator. The supplier file has empty `buyers` and omits the pool. Use a fresh round ID and fresh directories for each attempt. Use fresh keys for independent invitations. Check all keys, terms and the common comparison price independently.
2. Create a household exchange directory and a separate store exchange directory. Keep both outside repository and synchronized directories. The household board carries messages for the coordinator and households. Each shop uses only its own public-key subdirectory of the store exchange. Use a private directory outside both for every role's credentials, policies, media, vaults and inventory. The commands below use Bash variables `BOARD` and `STORE` for absolute paths to the corresponding exchange roots.
3. The file exercise runs separate processes under one operating system account. All files use owner-only permissions where supported. Processes under the same account can read each other's files. For separate computers, follow the [TLS relay and signed invitation guide](private-network.md). If you transfer files manually, preserve the filenames. Restrict each shop to its own directory. Never forward an evidence vault or a signing key. A reader of a shared folder can copy its contents.
4. Install the released packages in a local environment or use the locked checkout. Run each command from that role's private directory with the environment active. Use the same public benchmark at the coordinator and households. The supplier must set its own [supply policy](../README.md#set-up-a-round). The [pickup floor](pickup.md) can account for handling costs and a planned shortfall.

```sh
python -m humanai_coordination.private_cli supplier --round round.json --key supplier.key --store "$STORE" --supply supply.json --ledger stock.db
python -m humanai_coordination.private_cli coordinator --round round.json --key coordinator.key --store "$STORE" --board "$BOARD" --comparison-minor 29
```

5. Prepare the [owner's stock observations](twin.md) in a Twin vault. Put a private policy in `policy.json`. Use real observation IDs in chronological order. Optionally include `outcome_ids` for matching [past pickups](outcomes.md). A later invitation can reuse a household identity to link outcomes. Reuse makes participation linkable to the same key.

```json
{
  "ids": ["COUNT_A", "COUNT_B", "COUNT_C", "COUNT_D"],
  "target_days": 9,
  "pack_size": 6,
  "reference_unit_minor": 30,
  "max_unit_minor": 29,
  "extra_pickup_minor": 31,
  "minimum_gain_minor": 1
}
```

6. Start each household agent. The example checks an [owner-defined reminder](https://github.com/M-Colley/humanai-twin/blob/v0.27.0/docs/reminders.md) locally. Omit all three cue arguments to begin directly with the forecast. The evidence directory must be new.

```sh
python -m humanai_coordination.private_cli owner --round round.json --key buyer.key --board "$BOARD" --comparison-minor 29 --vault owner.vault --policy policy.json --evidence local --reminder TASK_ID --image cupboard.png --audio chime.wav
```

Add `--details` for a full local review of the decision inputs. The owner enters the Twin passphrase locally. The command keeps its decision and receipt in a separate encrypted `local/order.vault` under that passphrase. Both records exclude recall. The key file, policy, source media, shell history, terminal output and shared exchanges have independent lifetimes. Keep them private. The owner checks the vault revision during publication. A change cancels the next message. A decline ends the local process. Peers wait for their missing messages until the configured timeout or deadline. An approved reservation can proceed after the approving household disconnects.

## Recover a receipt and learn from collection

If stock was reserved but the receipt did not arrive, the supplier can republish the existing receipt. Then the coordinator can relay it again. Each household can join it to its encrypted decision. These recovery commands read the original evidence and reject conflicting files. They can run after the round deadline. A missing booking requires investigation before another attempt.

```sh
python -m humanai_coordination.private_cli supplier --round round.json --key supplier.key --store "$STORE" --ledger stock.db --recover-receipt
python -m humanai_coordination.private_cli coordinator --round round.json --key coordinator.key --store "$STORE" --board "$BOARD" --recover-receipt
python -m humanai_coordination.private_cli recover --round round.json --key buyer.key --board "$BOARD" --evidence local
```

Use the [signed collection commands](private-collection.md) to close the shop ledger and check whether the household counts agree. For a file exchange, replace the invitation and coordinator arguments with the corresponding local round and store or board paths.

After pickup the household can record an observation in its Twin. Add `--handoff handoff.json` if the supplier provides a signed collection count. Include the actual fee once in the reported expenses. Recheck the amounts before allowing recall. The order vault and recalled outcome have independent lifetimes. Deleting one leaves the other in place.

```sh
python -m humanai_coordination.outcome_cli record --vault owner.vault --case local/order.vault
```

The [two-supplier experiment](../research/private.json) uses the benchmark rule directly. It measures 72 units of open demand, zero allocated units before approval, a 72-unit reservation and a signed handoff of 66. With the specified supplier costs the modeled gain is 28p. The scripted owners selected those outcomes four days after collection, five days after the initial request. Their caps fell from 28p to 27p. One more day of waiting led one agent to flag a delayed pickup. Withdrawing each source blocked its later reuse.

## Carry a loss into the next negotiation

Run the [two-pickup exercise](../scripts/verify_two_pickups.py) with its [expected results](../research/two-pickups.json).

```sh
uv run --locked --python 3.12 --group twin python scripts/verify_two_pickups.py --check
```

The first order runs in five processes. The supplier signs a count of 66 units. The households report receiving 24, 18 and 24. The third household pays 59p in personal costs, 28p more than expected. Its 36p fee brings the total trip expense to 95p. It loses 23p against the 30p alternative. Each agent saves its own outcome and verifies the evidence after reopening the encrypted vault. The third household finishes the cupboard reminder.

Four days after the owners record the outcome, three agents request 24, 18 and 36 units. The remaining steps use a simulated clock and a single process. Each agent compares two forecasts with the same stock data. Using the earlier expenses lowers the third owner's ceiling from 28p to 26p. At 27p, the agents could agree on every fee rule without the cost history. With that history the first supplier receives no new reservation.

A fresh invitation adds another supplier at the same market. It offers 26p. The third household received 24 of 30 units previously. Repeating that fraction gives 28 of 36 units after rounding down. Its gross saving would be 112p. A benchmark fee of 60p plus the earlier 59p personal cost would cause a 7p loss. The agent rejects that fee. The weighted fee of 40p leaves 13p. The agents approve weighted fees with projected minimum gains of 44p, 26p and 13p. The new supplier sees 78 units of demand before approval and one booking afterward. At 72 collected units the model gives the supplier a 4p gain over its outside option. The second collection remains a projection. Withdrawing recall permission blocks reuse of the selected outcomes.

The model carries a previous personal expense forward when the new share rises. Read the [cost assumptions](outcomes.md#how-the-limit-changes) before comparing trips. Repeating a past fill fraction can imply a larger shortfall than the current group allowance. This stress test checks each household separately. The outputs combine private synthetic values for replication.

## Measure the tradeoff

The [fee analysis](../scripts/evaluate_private_share.py) crosses four quantity vectors, three shortfall limits, three trip expenses, three independent private prices per household and two personal costs per household. It evaluates 7,776 synthetic scenarios with equal weight. The model allows any nonnegative whole-penny expense allocation when calculating whether a mutually beneficial split exists. The 5,195 feasible cases use the complete information for that calculation.

| Policy | Accepted cases | Feasible cases declined |
| --- | ---: | ---: |
| Public benchmark | 1,506 | 3,689 |
| Weighted fees | 1,970 | 3,225 |
| Equal fees | 2,253 | 2,942 |
| Masked agreement on the three rules | 2,755 | 2,440 |
| Central allocation with disclosed reference prices | 4,854 | 341 |

All households retained a positive gain across 77,684 enumerated deliveries within the agreed shortfalls after negotiation. When the group received four fewer units than the shortfall allowed, at least one household lost money in 5,488 of 95,544 enumerated deliveries. These counts describe constructed conditions. The [analysis](../research/private-share.json) measures household costs under the stated assumptions. Supplier profitability, missed purchases, privacy comprehension and physical completion require separate measurements.
