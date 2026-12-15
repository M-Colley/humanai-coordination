# HumanAI Coordination

HumanAI Coordination pools buyer needs and checks whether the proposed group price fits each owner's limit. Each buyer verifies the supplier's signed offer and explicitly approves their own terms. The supplier can then record a local stock reservation and issue a signed receipt. The workflow supports experiments on owner consent, information disclosure, and coordination between personal agents.

This project can run alongside [HumanAI Twin](https://github.com/M-Colley/humanai-twin). An agent supplies an explicit quantity and price limit. The coordination workflow exchanges signed requests, quotes and approvals without requiring a memory vault or access to captured media.

## Try a pickup as a household member

[Open the offline fare experiment](https://github.com/M-Colley/humanai-coordination/releases/download/v0.13.0/fare-lab.html) after downloading it. Raise the private fare from 31p to 39p. When six items are missing from household C, changing the fee rule before voting turns C's 3p loss into a 3p saving. Household B gives up 6p of its earlier saving. Ten missing items leave the supplier worse off. These examples use synthetic inputs.

[Try the offline privacy exercise](https://github.com/M-Colley/humanai-coordination/releases/download/v0.13.0/pickup-privacy.html) to see how much an observer could infer from the reports.

[Download the agent lab](https://github.com/M-Colley/humanai-coordination/releases/download/v0.13.0/agent-lab.zip) for the desktop negotiation, separate stations, a Django Oscar collection exercise and a combined creative and stock study in one Twin. Extract the archive and run this command inside its `agent-lab` directory. The desktop exercise requires Tk.

```sh
uv run --no-project --python 3.12 --with-requirements runtime.txt python -B scripts/desktop.py
```

[Setup, controls and experimental checks](https://github.com/M-Colley/humanai-coordination/releases/tag/v0.13.0)

## Negotiate across devices with one signed invitation per agent

Each household and shop can use a separate computer. The coordinator hosts two TLS listeners. A participant checks one signed invitation against an independently verified coordinator key. The household keeps its inventory, reminder, expenses, local proposal and encrypted receipt on its own device.

```sh
uv run --python 3.12 --locked --group twin python scripts/verify_private_network.py --interactive
```

The local exercise starts three households, two shops, a coordinator and its relay. You can approve or stop the third household’s order. The scripted rehearsal also tests receipt recovery after a relay restart. [Prepare independent agents and run the container test](docs/private-network.md) · [Inspect the signed exchange results](research/private-network.json)

## Resolve a disputed pickup before agents use it again

A household that submits a masked count now signs a local review in its encrypted Twin. Incomplete or disputed checks block the use of that note for stock forecasts and price limits. Each owner can inspect the original evidence and confirm or correct their observation offline. [Review a household record](docs/private-collection.md#resolve-a-hold-offline)

In the [disputed station run](research/stations.json), three households reported 64 units against the shop's 66. All three forecasts stopped. A scripted recount changed C's record from 22 units to 24. Its calculated saving changed from −3p to +3p. Its agent could then use the corrected record in a fresh booking. The original signed messages remained unchanged. A real disagreement needs independent evidence.

## Check what arrived and use the outcome for the next order

The shop signs how many items the group collected and returns the remainder to available stock. Each household can save its own count and costs in its encrypted Twin. With separate consent, every agent can check whether the household counts add up to the supplier's total. All board readers can learn the sum. A small group can reveal individual amounts.

```sh
uv run --python 3.12 --locked --group twin python scripts/verify_private_collection.py --check
```

The synthetic group reserved 72 diapers and collected 66. The shop could offer six more units again. The third household saved 5p after expenses. Remembering this trip lowered its next unit price limit from 28p to 27p. [Run the steps on separate devices](docs/private-collection.md) · [Inspect the measurements](research/private-collection.json)

The [station experiment](research/stations.json) follows the same three households through a second booking with a new shop. It also tests a distribution where the reports add up to 64 and the shop signed 66. Run both scenarios with `uv run --python 3.12 --locked --group twin python scripts/check_stations.py --check`. [Station commands](docs/stations.md)

## Negotiate without sending the coordinator an itemized request

A household recognizes a cupboard and an appliance chime. Its Twin checks four owner-selected counts. Three households then negotiate a shared pickup. Each household keeps its quantity, price limit and proposed fee local. The coordinator sees the total and which fee rules pass. Those facts can still reveal individual quantities. A local preview shows the possible disclosure before the owner votes.

Run the synthetic rehearsal from a checkout with [uv](https://docs.astral.sh/uv/). The household, coordinator and supplier agents run in five processes on the same computer.

```sh
uv run --python 3.12 --locked --group twin python scripts/verify_private_processes.py --interactive
```

Type `JOIN` to contribute masked demand. Type `VOTE` to compare three ways to share the cost. Review your exact offer before typing `APPROVE`. Another answer stops the exercise. All participants use simulated data. The supplier holds stock only after checking all three signatures. The rehearsal discards the temporary files on exit.

[Download the offline experiment](https://github.com/M-Colley/humanai-coordination/releases/download/v0.10.0/private-lab.html) · [Set up the agents and examine what they disclose](docs/private.md) · [Compare 7,776 synthetic deals](research/private-share.json) · [Trace a loss into the next negotiation](docs/private.md#carry-a-loss-into-the-next-negotiation)

## Start from a private stock count

Try the workflow from this checkout with [uv](https://docs.astral.sh/uv/), Python 3.12, Tk and a graphical display. The example uses a disposable encrypted vault. All agents run on this computer.

```sh
uv run --python 3.12 --locked --group twin humanai-practice --pickup --twin --pool --choose-counts --unanimous
```

Choose **Scan counts**, **Select all** and **Use selected counts**. The household used four diapers per day and has 12 left. The forecast suggests 24 more. You can inspect the request, decline to join, compare pickup offers, veto an expense, approve the selected proposal and record what you received. [Step-by-step decisions and setup for your own vault](docs/twin.md)

![Four owner-approved stock notes selected in the local count picker](docs/stock-picker.png)

The optional scan reads encrypted pages locally. The picker shows only matching stock notes approved for recall. You can still choose specific IDs without scanning the whole vault. When a vault changes between selection and transmission, the window blocks a new decision from that selection. A saved signed file has its own lifetime. Reopening it separately cannot recover the original stock permissions.

## Verify the decision of every household

The owner window can check every invited household's signature against the same plan. The supplier checks those signatures before holding stock. Each household can verify its own charge and the group totals without receiving another household's itemized bill. This experiment shares the invited public keys with all participants. [Set up an invitation, verify a receipt and reproduce the tests](docs/consent.md)

![The owner window confirms three approvals after checking the signed reservation](docs/consent-receipt.png)

## Share a pickup expense before approving the order

Three households need 72 diapers. The shop may hand over six fewer. If everyone pays 30p toward the trip, one household can lose 6p. The agents propose shares of 30p, 18p and 42p. Under the example's assumptions each household keeps at least 6p. Enter your own additional expenses and decide whether to approve the offer.

```sh
uv run --locked --group twin python -m humanai_coordination.practice --pickup --twin --pool
uv run --locked --all-groups python scripts/verify_oscar.py --pool --check
```

[Try the decision and inspect all 351,624 combinations](docs/sharing.md) · [Store results](research/oscar-pool.json) · [What a price limit reveals](docs/sharing.md#what-the-coordinator-can-learn)

## Check a pickup with two other household agents

```sh
uv run --locked --group twin python -m humanai_coordination.outcome_cli practice-group
```

Choose **Review enrollment** and **Enroll**. Then choose **Review count** and decide whether to submit a masked contribution. The coordinator compares three household reports with the store's signed count of 66. Add `--discrepancy` to simulate a missing unit. The practice uses local temporary data. [Try both outcomes and inspect what the group could infer](docs/counts.md).

![The owner reviews a private household count before choosing whether to share a masked value.](docs/group-review.png)

## Exchange signed messages through Agent2Agent

```sh
uv run --locked --group a2a python scripts/verify_a2a_pickup.py --check
```

The supplier receives a signed aggregate and returns a quote. A missing approval blocks the group reservation. The experiment then completes all three decisions, verifies the supplier receipt and retries the same reservation after reopening the inventory. [Wire format, assumptions and measurements](docs/a2a.md)

## Connect a supplier to store inventory

```sh
uv run --locked --all-groups python scripts/verify_oscar.py --check
```

[Run a Django Oscar store with three household agents](docs/oscar.md). The group reserves 72 diapers and collects 66. The shop releases six, keeps a separate customer's ten units allocated and signs the group count. Each household checks its receipt and records what it received in an encrypted Twin. The [synthetic results](research/oscar.json) compare the supplier's return with and without an allowance for missed collections. The experiment uses local test data and simulated payments.

## Try a shared pickup from encrypted stock notes

```sh
uv run --locked --group twin humanai-practice --pickup --twin
```

Review an order for 24 diapers. If the first round closes without a deal, choose **Review other pickup**, enter 30p as `30` in the extra cost field and refresh the forecast. Compare the revised offer with buying individually. You can decline before joining, withdraw after joining or sign the exact price and pickup terms. The other households and supplier are simulated. [Try the complete example or set up independent agents](docs/pickup.md).

After approval, choose **Record outcome** and review the simulated cost of 90p. The expected saving of 42p becomes a loss of 18p. The owner can keep the result in an encrypted Twin and select it when evaluating a later order. Replaying this outcome would lower the limit from 27p to 25p per unit. [Record a pickup and test the next negotiation](docs/outcomes.md)

Run `uv run --locked --group twin python scripts/verify_followup.py --check` for the complete synthetic two-order exercise. Run `uv run --locked python scripts/evaluate_pickup_history.py --check` to compare the benefits and costs of using pickup history under 125 combinations of prices and conditions.

Run `uv run --locked --group twin python scripts/verify_pickup.py --check` to reproduce the two rounds with three encrypted household vaults, independent client and server processes and a shared supplier stock ledger.

## Try a decision in the owner window

Run `uv run --locked humanai-practice` from this checkout with Python 3.11 or newer and Tk. The example starts with four diapers left. Review the suggested 24 units, join two simulated households, and decide whether to approve the supplier's £6.00 offer or withdraw. The practice round runs on your computer, uses temporary keys and removes its files on exit.

## Run live agents

A household can estimate when supplies will run low from dated counts. The owner reviews the quantity and price limit before their agent joins. The coordinator contacts the suppliers, returns an offer to each household, and waits for every owner to approve it. A withdrawal during review triggers a new quote for the remaining buyers. The live service waits for all invited suppliers to answer. An infeasible outcome ends the round. Each buyer can verify the supplier's receipt. The supplier sees demand and booked stock in separate totals.

[Encrypted Twin workflow](docs/twin.md) · [Live setup and trust model](docs/live.md) · [Owner console](docs/console.md) · [Household forecast](docs/household.md) · [Supplier planning](docs/planning.md)

Run the entire network rehearsal on one computer with temporary credentials and invented counts. Each agent runs in a separate process. The script checks competing offers, restarts the coordinator and verifies the supplier's stock and each buyer's receipt.

```sh
uv sync --locked
uv run --locked python scripts/verify_live.py
uv run --locked --group twin python scripts/verify_live.py --twin
```

## Run a synthetic round

Use Python 3.11 or newer with [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run --locked humanai-coordinate demo
```

The synthetic round uses a temporary directory and removes its files after reporting results. Its prices, stock, and agents are invented. To keep the inventory ledger, pass a new directory such as `demo synthetic-round`.

The separate-process rehearsal launches independent buyer, coordinator and supplier commands and transfers only the files each recipient needs. It checks owner approval, supplier disclosure, and reservation retries.

```sh
uv run --locked python scripts/verify_agent_exchange.py --check
```

## Check who benefits

The owners' estimates imply a £5.16 saving. The same suppliers can fill the three separate orders at 29p per unit. That reduces the saving to £2.88 for all 72 units before pickup costs. The selected supplier breaks even on the discount if consolidating three orders into one saves £1.44 per avoided order. [Inspect the assumptions, outcomes and counterexamples](docs/welfare.md).

```sh
uv run --locked python scripts/evaluate_welfare.py --check
```

## Negotiate a different pickup arrangement

When three separate handoffs cost too much, the agents can try one shared pickup if each simulated household opts in. Each agent calculates its own acceptable price from a direct purchase alternative. A new signed round tests the revised offer. [Reproduce the counteroffer and see when it fails](docs/counteroffer.md).

```sh
uv run --locked python scripts/verify_counteroffer.py --check
```

## Set up a round

Generate a separate identity for each role you control. Exchange each public key through an authenticated channel. Keep the private key file in the owner's local private storage. A command can sign only for a key assigned to its role.

```sh
uv run humanai-coordinate keygen buyer-a.key
```

The command prints the lowercase hexadecimal public key. Agree on the round terms and keys with the participants. This example shows the coordinator's view for two buyers and two suppliers. Replace every key placeholder with the corresponding key and set an agreed expiry as a Unix timestamp in seconds.

```json
{
  "round_id": "drawing-paper-01",
  "sku": "drawing-paper-a4",
  "region": "gb",
  "currency": "GBP",
  "expires_at": 1893456000,
  "coordinator": "COORDINATOR_PUBLIC_KEY",
  "buyers": ["BUYER_A_PUBLIC_KEY", "BUYER_B_PUBLIC_KEY"],
  "suppliers": ["SUPPLIER_A_PUBLIC_KEY", "SUPPLIER_B_PUBLIC_KEY"]
}
```

Create a separate round file for each role. Keep the same round terms, coordinator key, and supplier keys in each file. The coordinator lists the participating buyer keys. Each buyer's file lists only their own key in `buyers`. Each supplier's file uses `"buyers": []`. For independent verification, [add the same `approval_keys` to every file](docs/consent.md#prepare-a-real-invitation) before anyone joins.

Each supplier prepares their own private supply policy. Prices are integers in minor currency units. For GBP, 420 represents £4.20. Use the agreed all-in unit price at each quantity tier.

```json
{
  "sku": "drawing-paper-a4",
  "region": "gb",
  "currency": "GBP",
  "stock": 24,
  "unit_cost_minor": 330,
  "minimum_margin_minor": 40,
  "tiers": [
    {"minimum_quantity": 2, "unit_minor": 460},
    {"minimum_quantity": 6, "unit_minor": 420}
  ]
}
```

## Exchange messages and review terms

Starting in 0.2, the file-based `quote` command requires `--ledger`. Supply the same inventory path to `quote` and `reserve` so existing bookings count against stock in both steps.

The examples use role-specific round files and names for messages that each role creates or receives. Run each command with that role's key and the files it received. Use a fresh output path for each message.

1. Each buyer sends one signed need to the coordinator over a private channel. The reference price is the buyer's own estimate of what they would pay individually. The price cap must be below that reference.

   ```sh
   uv run humanai-coordinate need --round buyer-a-round.json --key buyer-a.key --quantity 3 --reference-unit-minor 520 --max-unit-minor 440 --output buyer-a-need.json
   ```

2. The coordinator signs an aggregate request using the opted-in needs and sends it to the pinned suppliers. Each supplier quotes from their own supply policy and returns the signed quote to the coordinator.

   ```sh
   uv run humanai-coordinate request --round coordinator-round.json --key coordinator.key --needs buyer-a-need.json buyer-b-need.json --output request.json
   uv run humanai-coordinate quote --round supplier-a-round.json --key supplier-a.key --request request.json --supply supplier-a-supply.json --ledger supplier-a-inventory.sqlite --output supplier-a-quote.json
   ```

3. The coordinator compares the submitted quotes and selects the lowest complete quote that fits every participating buyer's cap. The output directory contains one proposal per buyer, named by the recipient's public key. Send each buyer their own file privately. Rename the received proposal to `buyer-a-proposal.json` for the next example.

   ```sh
   uv run humanai-coordinate propose --round coordinator-round.json --key coordinator.key --needs buyer-a-need.json buyer-b-need.json --request request.json --quotes supplier-a-quote.json supplier-b-quote.json --output proposals
   ```

4. Each buyer reviews their quantity, unit price, total, and estimated savings. To approve, supply the exact proposal ID printed by `review` and send the signed approval to the coordinator. A buyer can also send a signed withdrawal. A withdrawal received before finalization requires the coordinator to obtain a new quote for the remaining group.

   ```sh
   uv run humanai-coordinate review --round buyer-a-round.json --need buyer-a-need.json --proposal buyer-a-proposal.json
   uv run humanai-coordinate approve --round buyer-a-round.json --key buyer-a.key --need buyer-a-need.json --proposal buyer-a-proposal.json --confirm REVIEWED_PROPOSAL_ID --output buyer-a-approval.json
   ```

5. After all participating buyers approve the same quote, the coordinator sends a signed reservation request to the selected supplier. The supplier checks its original request and quote, records the reservation in its own local inventory ledger, and returns the signed receipt. The coordinator verifies the receipt against the reservation. Any purchase or payment requires a separate owner action.

   ```sh
   uv run humanai-coordinate finalize --round coordinator-round.json --key coordinator.key --needs buyer-a-need.json buyer-b-need.json --proposals buyer-a-proposal.json buyer-b-proposal.json --decisions buyer-a-approval.json buyer-b-approval.json --output reservation.json
   uv run humanai-coordinate reserve --round supplier-a-round.json --key supplier-a.key --request request.json --quote supplier-a-quote.json --reservation reservation.json --supply supplier-a-supply.json --ledger supplier-a-inventory.sqlite --output receipt.json
   uv run humanai-coordinate verify-receipt --round coordinator-round.json --reservation reservation.json --receipt receipt.json
   ```

## Information and trust

| Message or file | Intended access |
| --- | --- |
| Round configuration | Each role receives shared terms and the public keys it needs. |
| Individual needs | The buyer and coordinator hold the quantity, reference price, and cap. |
| Aggregate request | Suppliers receive the item, region, currency, deadline, total quantity and any agreed pickup terms. |
| Supply policies | Each supplier keeps private costs, margin, stock, and its tier schedule locally. |
| Quote | The coordinator receives the supplier's all-in unit price and request reference. |
| Proposal | Each buyer receives their own terms and the signed request and selected quote needed to verify them. |
| Approval or withdrawal | The coordinator receives a signed reference to the relevant proposal or need. |
| Reservation and receipt | The selected supplier receives the coordinator's signed attestation. The resulting receipt identifies the aggregate reservation. |

Signatures authenticate the sender and bind the message contents. Use private delivery and protected local storage for files addressed to a specific role. File contents remain readable to anyone with access. Small groups and outside information can reveal individual quantities from an aggregate, including to other participants.

Buyers trust the coordinator to include received withdrawals and disclose the quotes fairly. With the default configuration, the supplier trusts the coordinator's attestation that every participating buyer approved. With `approval_keys`, the supplier and buyers also verify each household signature on the reservation. A withdrawal before finalization ends that fixed group round. The supplier verifies the signed reservation against its own quote. The coordinator holds the underlying approvals. A signed withdrawal affects matching decisions when the coordinator receives it.

```sh
uv run humanai-coordinate withdraw --round buyer-a-round.json --key buyer-a.key --need buyer-a-need.json --output buyer-a-withdrawal.json
```
