# Use encrypted stock notes with a household agent

An owner selects dated counts in [HumanAI Twin](https://github.com/M-Colley/humanai-twin). The household agent checks the item, dates, recall permission and vault revision before signing a need. The coordinator receives the quantity and price bounds when the owner sends that need. Stock notes remain in the owner's vault.

## Choose counts in the owner window

Use Python with Tk and a graphical display. Run this command from a Coordination checkout with [uv](https://docs.astral.sh/uv/).

```sh
uv run --locked --group twin humanai-practice --pickup --twin --pool --choose-counts --unanimous
```

The practice shares fresh public keys among the simulated participants. [Review what each household can verify and learn](consent.md) before using independent agents.

1. Choose **Scan counts**. The agent reads encrypted pages on this computer. The window displays stock notes that match the requested item and have recall permission. The list starts with no selection.
2. Review the four synthetic counts. Choose **Select all** and **Use selected counts**. Each row also toggles with a click or the Space key. The daily rate is four diapers. The household has 12 left. Nine days of coverage require 24 more units.
3. Check the item, quantity and recipient. Choose **Join using reviewed need**, then **Review other pickup**. Set your additional cost to zero, refresh the forecast and join the revised round.
4. Try a personal expense of 6p. Approval becomes unavailable. Try zero and decide whether to approve. If you approve, review the shared expense and save an outcome. [Pickup decisions and interpretation](sharing.md)

![The owner selects four dated tallies from an encrypted synthetic vault before reviewing the forecast.](stock-picker.png)

Practice removes the temporary vault when you close the session. In an existing vault, **Save for recall** creates a lasting owner note. Enter the UTC day, current count, and units added since the preceding count. The date field represents a day. The saved time is midnight UTC. Closing the picker retains entries you saved. Edit or forget them in Twin.

Choose one entry per visible day in a continuous range. Check for missing restocks yourself. Private, withdrawn, malformed, unrelated or future entries stay out of the list. A missing restock can bias a forecast even when the visible dates pass validation. A pickup entry can start the series with its previous additions excluded. Select a past outcome separately for the [cost calculation](outcomes.md).

## Reproduce the workflow

Run these commands in a HumanAI Coordination checkout with [uv](https://docs.astral.sh/uv/). Its lockfile pins the released Twin wheel and its SHA-256 digest. The rehearsal creates temporary data and uses scripted decisions.

```sh
uv run --locked --group twin python scripts/verify_stock_notes.py --check
uv run --locked --group twin python scripts/verify_live.py --check --twin
uv run --locked --all-groups python scripts/verify_oscar.py --pool --check
```

The [stock-note rehearsal](../scripts/verify_stock_notes.py) uses the installed Twin command to save six synthetic notes. It verifies that only four qualify. It changes permission in a separate process. The previous selection and confirmation expire. The household reviews a new forecast and signs a request for 24 units. [Reference output](../research/stock-notes.json)

The live experiment creates four counts for each of three households. It withdraws recall permission after preview and checks that publication leaves no signed file. A renewed grant requires a fresh preview. The agents then coordinate with two suppliers over local TLS connections, restart the coordinator and verify the same reservation receipt. The store experiment adds a [shared expense](sharing.md), a [Django Oscar shop](oscar.md), partial collection and a [comparison of household counts](counts.md).

## Prepare a private working directory

Keep the two project checkouts separate. Use Twin's locked environment to create notes and Coordination's locked environment to negotiate. For each role, open a terminal in its own private directory outside both checkouts. Keep the household's vault, keys and signed files there. Set the following variables to the absolute paths of your checkouts. The shop and coordinator need only `COORD`.

In a POSIX shell, for example, use

```sh
TWIN="$HOME/src/humanai-twin"
COORD="$HOME/src/humanai-coordination"
```

In PowerShell, use

```powershell
$TWIN = "$HOME\src\humanai-twin"
$COORD = "$HOME\src\humanai-coordination"
```

Each `--project` selects an environment while relative file paths stay anchored in the current private directory. Keep the same directory for all steps for that role. If you already have a vault elsewhere, substitute its absolute path for every `owner.vault` below. Use the same Coordination dependency groups across concurrent services that share one checkout.

## Use your own observations

Run `init` once for a new vault. Skip it for an existing vault. Omitting `--vault` uses Twin's default application data directory.

```sh
uv run --project "$TWIN" --locked python -m aitwin.cli --vault owner.vault init
```

Record each tally separately. Replace `TALLY_TIME` with its actual ISO 8601 time including a UTC offset, such as `2026-01-06T10:00:00Z`. Omit `--at TALLY_TIME` for a count taken now. Use the same item identifier as the round. The command prompts for the note text so it stays out of shell history.

```sh
uv run --project "$TWIN" --locked python -m aitwin.cli --vault owner.vault note --at TALLY_TIME --tag stock-count --tag diapers-size-4 --use recall
```

Enter the current stock and the number added since the previous tally. Enter zero additions for the first count. Save each returned ID. The [forecast](household.md) requires at least three usable intervals across seven days. Use distinct UTC dates and a latest count at most two days old. These synthetic entries illustrate a household using four units per day.

| Days before today | Note text |
| ---: | --- |
| 9 | `On hand 48 restocked 0` |
| 6 | `On hand 36 restocked 0` |
| 3 | `On hand 24 restocked 0` |
| 0 | `On hand 12 restocked 0` |

For both paths below, prepare the [role keys and round](../README.md#set-up-a-round) and [TLS route](live.md#run-separate-agents). The buyer's `round.json` lists only their public key under `buyers`. Replace `ID1 ID2 ID3 ID4` with the selected IDs in chronological order. IDs and command arguments can appear in local process listings and shell history.

## Open the owner window with a vault

For a new round, use a fresh `need.json` and select the counts in the window. You can also enter the counts in this window after initializing a vault. The picker decrypts pages of the entire vault locally to find eligible notes. Select explicit IDs instead if you want to read only particular records.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.console --vault owner.vault --choose-counts --round round.json --key buyer.key --need need.json --route route.json --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28
```

The following command uses explicit IDs. It also supports reopening a saved file in that round.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.console --vault owner.vault --ids ID1 ID2 ID3 ID4 --round round.json --key buyer.key --need need.json --route route.json --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28
```

The window prompts for the vault passphrase. The vault stays unlocked on one local worker until the window closes. For a [scheduled pickup](pickup.md), enter your personal additional cost, including zero. A [shared expense](sharing.md) is a separate charge. Review the recipient, forecast and price limit before joining. Review the supplier offer and any shared charge before approving. An owner can [record a pickup outcome and use it in the next forecast](outcomes.md).

## Preview and sign in a terminal

This example uses a scheduled pickup and zero personal costs. Replace zero with the actual estimate in minor currency units. For an ordinary round without a `pickup` field, remove `--extra-pickup-minor 0` from both commands. Use the same settings for preview and publication.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.twin preview --vault owner.vault --round round.json --ids ID1 ID2 ID3 ID4 --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28 --extra-pickup-minor 0
```

Review the quantity range, item, buyer, prices and deadline. Only a ready forecast provides a preview ID. A change in the vault revision invalidates that ID. Substitute the reviewed ID for `REVIEWED_PREVIEW_ID` and choose a fresh output path.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.twin publish --vault owner.vault --round round.json --ids ID1 ID2 ID3 ID4 --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28 --extra-pickup-minor 0 --confirm REVIEWED_PREVIEW_ID --key buyer.key --output need.json
```

Publication writes a local signed file. It contains the round ID, sender, recipient, quantity, reference price and price cap. Pickup needs also carry a digest of shared terms and supplier keys. A price cap can reveal information about personal costs. Counts, observation IDs, preview ID, vault revision and passphrase remain local.

Reopen the [owner window](#open-the-owner-window-with-a-vault) using the same vault, IDs and forecast settings to consider a second pickup. Enter your personal costs again. Choose **Send saved need** to join. Recheck the final terms separately. For terminal approvals, repeat any personal expense and gain target at [approval](sharing.md#configure-independent-agents).

For a need created inside the open window, the agent checks the vault revision at the point of sending both the need and any new approval. A concurrent change can stop the send even if the agent has already signed a local file. A change to an unrelated entry can also require a new review. Status and withdrawal remain available. If the need was never sent, close the window, set the old file aside privately and repeat the review with a new filename.

An issued need has an independent lifetime. Reopening a previously signed file in another session does not reconstruct its original stock selection. Withdrawing a note later prevents a new export. Previously issued files and delivered messages remain usable. Delete an unsent file if you change your mind. For a sent need, request a [signed withdrawal](live.md#recovery-and-consent) before finalization. The coordinator and other participants can retain information already disclosed.
