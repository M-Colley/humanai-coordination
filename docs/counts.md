# Do the household reports add up?

A store says the group collected 66 units. Each household knows what it received. Owners can ask their agents to compare the sum of their reports with the store's signed count. The comparison requires a separate decision from each booked household. The agent sends a masked number. The coordinator learns the combined count. Private payments, other purchases, stock levels and Twin notes stay on the owner's device.

**Use synthetic records first.** The experiment assumes an honest coordinator and honest households. Small groups, known quantities and the total itself can reveal a household's count. A matching sum can also conceal offsetting errors.

## Try both outcomes

Use Python 3.11 or later with Tk and [uv](https://docs.astral.sh/uv/) from this checkout.

```sh
uv run --locked --group twin python -m humanai_coordination.outcome_cli practice-group
```

Your household reserved 24 units. The other two reserved 18 and 30. The supplier reported 66 collected. The practice starts after a synthetic booking. It creates three temporary encrypted Twin vaults and runs a coordinator over local TLS. Two scripted households join the comparison.

1. Read the local range. A matching total places your household between 18 and 24 units.
2. Choose **Review enrollment**. Cancel once to check that your agent retains the decision locally. Review again and choose **Enroll**. The two scripted households send their masked counts when the group is complete.
3. Choose **Review count**. Check your 24 units, the group size, what others learn and the two identifiers. Select **Cancel** to keep your count local or **Submit masked count** to make a final contribution.
4. Check the result. The three reports of 24, 18 and 24 agree with the signed total. Close the window to remove the temporary records.

![The household reviews its 24 units and the effect of sharing a masked count before choosing whether to submit.](group-review.png)

Run the same exercise with one fewer unit in the second household.

```sh
uv run --locked --group twin python -m humanai_coordination.outcome_cli practice-group --discrepancy
```

Each count still falls within its individual range. The three reports now total 65. The window flags a discrepancy. The response gives no household attribution or direction of error. The supplier's inventory stays unchanged.

![After three contributions, the practice tells the household that the totals differ and asks it to review the pickup.](group-discrepancy.png)

## Check an existing pickup

Use the [Oscar handoff workflow](oscar.md#verify-the-group-count-as-a-household) to retrieve the supplier statement and record an outcome with that statement attached. Save the outcome note ID. Each household uses its own key, vault and route to the same coordinator. The coordinator needs the first verified final handoff in its journal. If the statement arrived separately, have a booked household fetch it through the coordinator while the shop is available. Preserve the original journal, including the `.pickup` journal for a revised agreement.

A local check takes no network route. Replace `NOTE_ID` with the ID of your saved outcome. Run the example from the buyer's protected directory with the project and Twin installed. In a checkout, replace `humanai-outcome` with `uv run --locked --group twin python -m humanai_coordination.outcome_cli`.

```sh
humanai-outcome inspect-group --vault owner.vault --id NOTE_ID --key buyer.key
```

Let the group reserve R units and collect C. A household with reservation r can report at least max(0, C − (R − r)) and at most min(r, C) if every report stays within its reservation and the totals match. A local count outside this range already shows a discrepancy. An interval with one value reveals the exact count to someone who knows the reservation and a matching total.

Open the window to review your options. Specify a fresh private session path for this outcome. Reuse the same path for every retry.

```sh
humanai-outcome group-window --vault owner.vault --id NOTE_ID --key buyer.key --route route.json --session pickup.session
```

**Keep the session files private.** The owner-only session file contains a temporary private key and a signed reference to the outcome. It sits outside the encrypted vault. The adjacent `.sent` file binds the owner to the approved contribution before transmission. Keep both with the signing key in protected local storage. Anyone who obtains the session secret, roster and masked submission can recover the count. Losing the session can make the check impossible to finish.

## Use the terminal

The same operations work without Tk. Enroll each household first. Each owner must confirm enrollment at the prompt. The command creates the private session before sending the public key.

```sh
humanai-outcome check-group --vault owner.vault --id NOTE_ID --key buyer.key --route route.json --session pickup.session --action enroll
humanai-outcome check-group --vault owner.vault --id NOTE_ID --key buyer.key --route route.json --session pickup.session --action status
```

After everyone enrolls, compare the roster ID and supplier statement ID with the other households through a trusted channel. Select **Review count** or use the following command. Type `SHARE` only after reviewing the exact count and disclosure. A status request repeats the signed enrollment. A submission requires its own confirmation.

```sh
humanai-outcome check-group --vault owner.vault --id NOTE_ID --key buyer.key --route route.json --session pickup.session --action submit
humanai-outcome check-group --vault owner.vault --id NOTE_ID --key buyer.key --route route.json --session pickup.session --action status --proof group-status.json
humanai-outcome verify-group --vault owner.vault --id NOTE_ID --key buyer.key --session pickup.session --proof group-status.json
```

Choose a new proof path for each snapshot. The last command works offline. It verifies the coordinator's signed response, the selected outcome and, once submitted, the ID of the owner's exact masked contribution. A saved response describes the state when the coordinator issued it. A later response can supersede a pending one.

| Status | Meaning and next action |
| --- | --- |
| `waiting_keys` | At least one household has yet to enroll. Wait or end the exercise. |
| `ready` | All keys are present. Review the count and the roster before deciding. |
| `waiting_counts` | The coordinator has your contribution. Refresh later. |
| `matched` | The coordinator reports a sum equal to the supplier's final count. Check individual deliveries separately. |
| `discrepancy` | The sums differ. Check the physical items, retained stock, returns and recording errors with the people involved. |

A household can stop before submitting. The check stays incomplete if any participant stops. The application rechecks the vault revision after the network challenge and guards transmission of the signed message. Withdrawal of recall permission blocks a future release. A message already sent may have reached the coordinator even if its reply was lost. Refresh with the original files before retrying. The service accepts one enrollment and one fixed contribution per booked household. Corrections require separate review. Updating a local note cannot revise a submitted count.

## Review pending and disputed reports

Submitting a count in the terminal or window records a signed local hold before transmission. Saving a review replaces the observation and removes linked reminders and comparisons. Refresh the coordinator status after all households submit. A matching answer can clear the hold. An interrupted or disputed check keeps the observation out of inventory and price forecasts. If the count was sent through an older client, choose **Review earlier result** in the window or run `check-group` with the original files and `--action link`. The agent refreshes the signed status and asks before storing it. The link action cannot submit a count. An old signed proof viewed through `verify-group` remains historical and leaves the vault unchanged.

[Review the observation offline](private-collection.md#resolve-a-hold-offline) using `humanai-private review --vault owner.vault --key buyer.key --id NOTE_ID`. The direct coordinator's authenticated answer can report a discrepancy without disclosing the sum to households. An owner can confirm or correct their own values after checking the physical distribution. The original signed result persists. A corrected count cannot be sent again.

## What each participant can infer

The coordinator already knows who approved the booking, their price limits and reserved quantities. It links each participant to their temporary key and masked contribution in its private journal. It can compute the combined household count on both agreement and disagreement. Each household receives a list of temporary public keys after full enrollment. The response includes participation counts, that owner's submission ID and the comparison status. The supplier receives no household submissions.

The [distribution analysis](../scripts/check_pickup_distribution.py) enumerates all allocations of 66 units among reservations of 24, 18 and 30. There are 28 assignments if individual units can move independently. Each household has seven possible counts. If everyone moves whole packs of six, only three assignments remain and each household has two possible counts. Someone who knows the third household received 24 and knows all three reservations can infer that the first two received 24 and 18. At full collection, a match identifies every quantity for someone with the reservation list. The counts describe possibilities under these assumptions. They assign no probabilities.

```sh
uv run --locked python scripts/check_pickup_distribution.py research/oscar.json --check
uv run --locked --all-groups python scripts/verify_oscar.py --check
```

The [allocation fixture](../research/pickup-distribution.json) also compares 4,186 hypothetical divisions of 90p in fixed expenses. The [store experiment](../scripts/verify_oscar.py) uses equal expenses. It closes the shop, reopens the coordinator journal before each household action, checks the messages received by the coordinator and verifies the replies against the three encrypted notes. It records [synthetic results](../research/oscar.json). Both rehearsals use scripted consent.

## Test simultaneous requests

Run `uv run --locked python scripts/verify_count_load.py --members 100` to test a synthetic booking on one computer. The script opens separate TLS connections for each household. Each phase starts all requests together. The script checks the enrollment, submission and polling results against each household's own evidence. Elapsed times depend on the machine. These measurements exclude setup, human decisions and wide area network delays.

## Protocol and trust assumptions

The experiment uses the pairwise masking idea from [Bonawitz and colleagues](https://research.google/pubs/practical-secure-aggregation-for-privacy-preserving-machine-learning/). The [mask implementation](../src/humanai_coordination/count_mask.py) uses [X25519](https://cryptography.io/en/stable/hazmat/primitives/asymmetric/x25519/) and HKDF with SHA-256. Each pair derives a shared six-byte pad bound to the final supplier statement, the complete sorted key list and the pair. The lower key adds the pad. The higher key subtracts it. Addition modulo 2⁴⁸ cancels all pads when every household contributes. The largest valid group order contains 10,000 units. Honest sums fit below the modulus.

The [coordinator](../src/humanai_coordination/count_server.py) rechecks the booking, withdrawal records, approvals, supplier receipt and final handoff. It reuses a verified booking while its content stays identical. It reuses the comparison while both the booking and all signed contributions stay identical. It checks the handoff time on each request. It validates each signed temporary key and contribution against the booking. The [household](../src/humanai_coordination/count_client.py) checks its own signed evidence before releasing a count. It rejects a claimed match outside the local range. A malicious participant could submit an arbitrary masked value. The coordinator controls membership and attests to the comparison. A dishonest coordinator could falsify the roster or result. A matching sum authenticates the coordinator's account of agreement. It cannot establish that a physical delivery occurred. Collusion, malicious participants and overlapping groups require further study. The procedure provides no dropout recovery, range proof, differential privacy or independent cryptographic audit of the sum.
