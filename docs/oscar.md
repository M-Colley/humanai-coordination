# A shared pickup against shop inventory

Three households need 72 diapers. The supplier can reduce handling costs if the households agree to a single pickup. What happens if the group collects only 66 units? This experiment connects encrypted inventory notes, an offer, separate household approvals, a store allocation, a signed count from staff and a private record for each household.

## Reproduce the experiment

Use Python 3.11 or later and [uv](https://docs.astral.sh/uv/) in a checkout of HumanAI Coordination.

```sh
uv run --locked --all-groups python scripts/verify_oscar.py --check
```

For the [shared expense experiment](sharing.md), add `--pool` to the command above. That variant tests the case where the second household receives only 12 units. The table below covers either distribution. The later price comparison uses the original distribution.

The [experiment](../scripts/verify_oscar.py) uses synthetic data. It creates three temporary Twin vaults and a Django Oscar store. The buyer agents, coordinator and supplier run as separate processes and exchange signed messages over local TLS connections. Scripted owners review two offers. Three separate handoffs cost too much. The second offer uses one shared pickup. The group needs fresh approvals from all three owners.

| Step | On hand | Ordinary allocation | Group allocation | Free |
| --- | ---: | ---: | ---: | ---: |
| Supplier receives interest in 72 units | 100 | 10 | 0 | 90 |
| All owners approve and the shop commits | 100 | 10 | 72 | 18 |
| Staff report 66 collected and release six | 34 | 10 | 0 | 24 |
| Staff repeat the same confirmation | 34 | 10 | 0 | 24 |

The experiment stops both services, advances the simulated handoff clock and runs the shop's confirmation command. A repeated confirmation returns the same signed statement. After restart, all three buyer agents retrieve and verify the statement over TLS. Each owner saves a separate count in their encrypted vault. The experiment reopens each vault and compares the result to the [reference data](../research/oscar.json). It deletes the temporary store, keys and vaults on exit.

## Test whether each party gains

The supplier assumes a unit cost of 19p, a fixed handling cost of £1.10 for one shared pickup and £3.90 of surplus from alternative sales. Households can buy directly at 29p per unit. Each expects 30p of extra travel costs. The synthetic group collects 24, 18 and 24 units respectively. The last household had requested 30.

| Supplier assumption | Price per unit | Supplier gain at 66 units | Household gains at the same quantities |
| --- | ---: | ---: | --- |
| All 72 units sell | 26p | −38p | 42p, 24p, 42p |
| Six units may remain | 27p | 28p | 18p, 6p, 18p |

The live rehearsal uses the second row. The first row reprices the same quantities under the [original policy](pickup.md#configure-the-participants). The group pays only for collected units in this example. The supplier can resell the six released units without loss. The calculation excludes the cost of unmet needs, additional trips, payment fees and taxes. The second household loses its 6p gain if the trip costs 6p more than expected. These outcomes depend on the stated assumptions.

To try the second policy, add `"shortfall_units": 6` inside `pickup_floor` in the supplier's private `policy.json`. The default is zero. The supplier divides its required contribution by the number of units it expects to sell after that shortfall. It rounds up to a whole penny. The volume tier still uses the requested quantity. The supplier checks the margin, tier and pickup floor before quoting and again before allocating. A higher floor can end the negotiation. Each household still decides whether to accept. The allowance does not change the agreed quantity or reprice a signed booking.

## Run a disposable shop

Prepare the [role keys, pickup terms, option and policy](pickup.md#configure-the-participants) and [TLS routes](live.md#run-separate-agents). Use an empty `buyers` array in the supplier round. Keep the coordinator's journals and supplier database across restarts. Use the same supplier certificate and public key that the coordinator has pinned. Open the supplier's private directory and [set `COORD` to the absolute path of your Coordination checkout](twin.md#prepare-a-private-working-directory). Relative paths below refer to the supplier's directory. For a group sharing expenses, keep `pool` out of the supplier's files. The supplier can independently set `pickup_floor.shortfall_units` to price a possible shortfall.

```sh
uv run --project "$COORD" --locked --all-groups python "$COORD/scripts/oscar_lab.py" create --database shop.db --stock 100
uv run --project "$COORD" --locked --all-groups python "$COORD/scripts/oscar_lab.py" show --database shop.db
uv run --project "$COORD" --locked --all-groups python "$COORD/scripts/oscar_lab.py" shop --database shop.db serve --stockrecord 1 --round round.json --key supplier.key --supply policy.json --tls tls --port 8711 --alternative option.json
```

Use the stock record ID printed by `create`. The lab refuses to overwrite a file or open a database without its lab marker. It creates one tracked product with SKU `diapers-size-4` and currency `GBP`. Run the coordinator and households as in the [pickup guide](pickup.md). Replace the file-based supplier with this shop. Open a second terminal in the same private directory and set `COORD` again. Run the first command to inspect the held row. Use the second after the pickup with the exact receipt ID and actual collected quantity. These commands assume the revised pickup and 66 units collected.

```sh
uv run --project "$COORD" --locked --all-groups python "$COORD/scripts/oscar_lab.py" shop --database shop.db plan --stockrecord 1 --round round.json --key supplier.key --supply policy.json
uv run --project "$COORD" --locked --all-groups python "$COORD/scripts/oscar_lab.py" shop --database shop.db finish --stockrecord 1 --round round.json --key supplier.key --supply policy.json --alternative option.json --confirm RECEIPT_ID --collected 66 --output handoff.json
```

[Review what the plan and confirmation mean](#review-demand-and-close-a-pickup).

## Configure an existing Django Oscar shop

Test in a staging copy first. Install the [optional Oscar dependencies](https://pypi.org/project/django-oscar/) in the shop's Python environment. Add `"humanai_coordination.oscar_store"` to `INSTALLED_APPS` after the Oscar partner app. Check your migration plan before applying it.

```sh
pip install 'humanai-coordination[oscar] @ https://github.com/M-Colley/humanai-coordination/releases/download/v0.9.0/humanai_coordination-0.9.0-py3-none-any.whl'
python manage.py migrate oscar_store --plan
python manage.py migrate oscar_store
```

Keep both models on the default database. Use a database with row locks or SQLite with `"transaction_mode": "IMMEDIATE"` in the default database's `OPTIONS`. Select a tracked [Oscar stock record](https://github.com/django-oscar/django-oscar/blob/4.2.1/src/oscar/apps/partner/abstract_models.py) with a known count and matching `partner_sku` and `price_currency`. Use a stable product mapping. A stored booking protects its stock record against deletion. Reconcile stock before changing a product or currency. A metadata change prevents new inventory movements under the old terms. Keep the original agreement and keys for signed evidence.

Oscar's [standard order creator](https://github.com/django-oscar/django-oscar/blob/4.2.1/src/oscar/apps/order/utils.py) permits allocation without a fresh availability check. A shop that prohibits backorders can expose the following class in its registered Oscar order app's `order/utils.py`. Integrate existing custom order logic before switching classes. Check that Oscar resolves `get_class("order.utils", "OrderCreator")` to this class.

```python
from humanai_coordination.oscar_store.checkout import GuardedOrderCreator as OrderCreator
```

The guard rechecks stock under a lock inside the ordinary order transaction. Handle `UnableToPlaceOrder` in checkout. Capture payment after successful order creation or arrange recovery for failed orders. Apply the same inventory rules to other writers such as imports and point-of-sale systems. Oscar maintains a shared allocation count. A manual change that leaves that count above all group holds can still hide an error in an ordinary allocation. Give staff a reconciliation procedure.

To reproduce concurrent checkout on a development machine with PostgreSQL tools, run as an ordinary user. The test creates a temporary local cluster. It checks that a checkout which saw 100 units waits for the group to reserve 72. It then rejects 29 units and accepts 28.

```sh
export HUMANAI_TEST_POSTGRES_BIN="$(pg_config --bindir)"
uv run --locked --all-groups --with 'psycopg[binary]==3.3.10' pytest -q -rs tests/test_oscar_checkout.py
```

## Review demand and close a pickup

For an existing shop, activate its Python environment and set `SHOP` to the absolute path of the directory containing `manage.py`. Run all three commands from the supplier's private directory. Keep the shop running until the coordinator has retrieved the first final signed statement. The coordinator can then serve the same verified statement from its journal while the shop is offline.

```sh
python "$SHOP/manage.py" humanai_shop serve --stockrecord 1 --round round.json --key supplier.key --supply policy.json --tls tls --port 8711 --alternative option.json
python "$SHOP/manage.py" humanai_shop plan --stockrecord 1 --round round.json --key supplier.key --supply policy.json
python "$SHOP/manage.py" humanai_shop finish --stockrecord 1 --round round.json --key supplier.key --supply policy.json --alternative option.json --confirm RECEIPT_ID --collected 66 --output handoff.json
```

The plan separates open interest, confirmed holds, collections and released units. It shows each pickup's site, window and round. Open interest may never convert. `open_shortfall` compares current interest with available group inventory. The supplier's `stock` policy limits concurrent group holds on the mapped stock record. Oscar's free inventory also limits each reservation. Quote expiry ends the opportunity to book. A committed allocation persists until staff close the pickup.

Copy the exact receipt ID from the held row. Confirm the final total once. Use `--alternative option.json` for a booking in the revised round. Omit it from `finish` for an original booking. Positive counts require the pickup to have started. Zero cancels the entire booking and can be recorded early. A partial count immediately releases the remainder. Use a new output file. If writing the file fails after the transaction, repeat the same receipt ID and count with another path. Conflicting retries fail. Keep the database backed up and arrange staff review for data entry errors.

This operation changes Oscar inventory and stores a signed aggregate record. The shop retains its own catalogue price. The merchant still needs a process for payment, tax, fulfilment and returns. Avoid allocating the same group units again in a separate Oscar order. A staff signature establishes who reported the count. Physical collection and distribution require separate checks.

## Verify the group count as a household

From the household's private directory, [set `COORD`](twin.md#prepare-a-private-working-directory) and request the signed handoff through the coordinator. Use the buyer's own files for the approved round. The commands use the filenames that the owner window generates after starting with `need.json` and accepting a revised pickup. Substitute the original `round.json` and `need.json` for a first-round booking. Choose fresh paths for the two outputs.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.live status --round need.json.pickup-round.json --key buyer.key --route route.json --need need.json.pickup --proof reserved-proof.json --save-handoff handoff.json
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.console --round need.json.pickup-round.json --key buyer.key --route route.json --need need.json.pickup --vault owner.vault --handoff handoff.json
```

The coordinator checks membership, approval, need and receipt. The supplier sees the coordinator's request for a group receipt. The coordinator and buyer verify the supplier signature. Pending pickup leaves the requested files unwritten. A reservation receipt remains historical evidence even after cancellation. A file-based supplier ledger lacks the shop's handoff service.

Select **Refresh status**, then **Record outcome**. An owner with the saved proof and a copy of the signed statement can also use the terminal offline.

```sh
uv run --project "$COORD" --locked --all-groups python -m humanai_coordination.outcome_cli record --vault owner.vault --round need.json.pickup-round.json --need need.json.pickup --proof reserved-proof.json --handoff handoff.json
```

The household count must follow both the pickup start and the signed timestamp. The quantity received cannot exceed the household reservation or the signed group count. The owner reports actual payment, travel and remaining stock. Owners can [select this outcome](outcomes.md) when reviewing another purchase. A household can save its own account without attaching a supplier statement. The signed statement remains optional.

Keep the keys, proof files, journals and shop data private. Files outside the encrypted Twin can reveal transaction details. The coordinator sees household limits and quantities. By default the supplier trusts the coordinator's attestation of approvals. With [independently verified household keys](consent.md) the shop retains the keys and signed reservation. It checks every approval before holding stock and again when validating that booking. Separate household reports can sum to more than the signed group total because each vault stays private. Owners can [check whether their reports agree with the supplier's count](counts.md). Enrollment and masked submission are separate choices. A small group or a known delivery can reveal an individual's count.
