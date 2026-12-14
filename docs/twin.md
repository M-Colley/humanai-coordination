# Use encrypted stock notes with a household agent

Use this path to keep the counts in [HumanAI Twin](https://github.com/M-Colley/humanai-twin/releases/tag/v0.26.0). The owner selects the observations. The bridge accepts structured, owner-authored notes with recall permission. It checks the item, dates, grants and authenticated vault revision before issuing a signed need. The coordinator receives the quantity and price bounds only when the owner sends that file.

An owner can [record a pickup outcome and use it in the next forecast](outcomes.md). Select the tally with `--ids` to measure stock changes. Select the same note separately with `--outcomes` to apply its costs and received quantity to the next offer.

## Reproduce the workflow

The optional dependency group pins the released Twin wheel and its SHA-256 digest. Run this from a Coordination checkout.

```sh
uv sync --locked --group twin
uv run --locked --group twin python scripts/verify_live.py --check --twin
```

Each of three synthetic households records four counts in a separate encrypted vault. The rehearsal withdraws a source's recall permission after preview. It checks that publication fails and leaves no signed file. A renewed grant requires a fresh preview. The households then coordinate with two supplier agents over local TLS connections, restart the coordinator and verify the same reservation receipt.

## Open the owner window with a vault

```sh
uv run --locked --group twin humanai-owner --vault owner.vault --ids ID1 ID2 ID3 ID4 --round round.json --key buyer.key --need need.json --route route.json --target-days 9 --pack-size 6 --reference-unit-minor 29 --max-unit-minor 28
```

The window prompts for the vault passphrase. The vault stays unlocked on one local worker until the window closes. Each new need requires a current preview and recall permission for all selected notes. The window displays the proposed quantity, public pickup agreement and private cost controls for [pickup rounds](pickup.md). Enter your extra pickup cost, including zero. The command line exposes selected IDs to local process listings and potentially shell history. Keep those identifiers private.

## Use your own observations

Create a vault with `aitwin init` if needed. Record each count as an owner note with the two tags below. Use your actual item identifier in both the tag and the round. Record the current stock first and the units added since the preceding tally second. Enter zero additions for the first tally. Use a time with an explicit UTC offset when entering past counts. The command prompts for the note so it stays out of shell history.

```sh
uv run --locked --group twin aitwin --vault owner.vault note --tag stock-count --tag diapers-size-4 --use recall
```

For example, enter `On hand 16 restocked 8`. Keep the returned ID. Check the selected notes for corrections or missed restocks. The [forecast](household.md) needs at least three usable intervals across seven days. Provide IDs in chronological order on distinct UTC dates. Use a buyer round with just your public key in its buyer list.

```sh
uv run --locked --group twin humanai-stock preview --vault owner.vault --round round.json --ids ID1 ID2 ID3 ID4 --target-days 7 --pack-size 6 --reference-unit-minor 31 --max-unit-minor 28
```

Review the estimate, purchase range, item, buyer, prices and deadline. Only a ready forecast provides a preview ID. A changed observation, grant or vault revision invalidates that ID. The following command prompts for the passphrase again and writes a new owner-only file.

```sh
uv run --locked --group twin humanai-stock publish --vault owner.vault --round round.json --ids ID1 ID2 ID3 ID4 --target-days 7 --pack-size 6 --reference-unit-minor 31 --max-unit-minor 28 --confirm REVIEWED_PREVIEW_ID --key buyer.key --output need.json
uv run --locked humanai-owner --round round.json --key buyer.key --need need.json --route route.json
```

The file includes a signed round ID, sender, recipient, requested units, reference unit price and maximum unit price. Pickup needs also carry a digest of shared terms and supplier keys. The counts, observation IDs, preview ID, vault revision and passphrase remain local. The bridge performs no network action. The [owner window](console.md) opens the saved need. Review the recipient and use **Send saved need** to join. Review and approve the final supplier terms separately.

An issued need has an independent lifetime. Withdrawing a note later prevents a new export. Previously issued files and delivered messages remain usable. Delete an unsent file if you change your mind. For a sent need, request a [signed withdrawal](live.md#recovery-and-consent) before finalization. The coordinator and other participants can retain information already disclosed.
