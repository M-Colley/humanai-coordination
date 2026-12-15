# Coordinate a private pickup across devices

Each household uses a local Twin. The agent can recognize a reminder, forecast a shortage, compare private costs and ask its owner for three decisions. A supplier agent quotes on the pooled quantity and keeps its ledger locally. Only the coordinator needs both exchange directories. Remote participants need one signed invitation, an independently checked coordinator key and their own local inputs.

## Try a household decision

From the checkout, run the rehearsal with [uv](https://docs.astral.sh/uv/). The first command lets you control household C. The second verifies the entire exchange with scripted decisions.

```sh
uv run --python 3.12 --locked --group twin python scripts/verify_private_network.py --interactive
uv run --python 3.12 --locked --group twin python scripts/verify_private_network.py --check
```

Seven processes run on one computer. The first shop offers 28p. The second offers 27p. Complete all decisions within 90 seconds. A different answer stops the exercise.

| Your input | What other agents can learn |
| --- | --- |
| Before `JOIN` | The invitation already names the pinned keys. A failed cue or a refusal before joining sends no household message. |
| `JOIN` | The coordinator receives a signed enrollment and a masked quantity. After everyone contributes, buyers and suppliers learn that the group wants 72 diapers. |
| `VOTE` | The households and coordinator can see which fee rules pass. The agent commits to an amount and a charge when everyone agrees. |
| `APPROVE` | The group receives a signature on the exact plan. Once all three approve, the selected shop can hold stock. A published approval can survive a disconnected owner. |

Household C expects 31p in personal costs. The benchmark charge of 42p would leave C with a 1p loss if it received 24 of 30 items. The weighted charge of 36p leaves 5p. The group selects the weighted rule. The script verifies a single booking, the other supplier's decline and three private receipts. It then removes two shared receipt copies, restarts the relay and reconstructs the evidence. [Reference report](../research/private-network.json)

For a second test, use a non-root Linux x86-64 account with a local Docker Engine. The trusted host prepares synthetic roles and inspects their evidence. The harness uses a separate container for each household, the coordinator and one shop. It checks the mount, process and network namespaces, private role files, separate vault credentials, internal network and absence of published ports. The containers share a host kernel and a read-only application installation. Building the test environment can download dependencies and the Python image.

```sh
uv run --python 3.12 --locked --group twin python scripts/verify_private_isolation.py --check
```

[Container setup and assertions](../scripts/verify_private_isolation.py) · [Expected measurements](../research/private-isolation.json)

## Prepare an invitation

Install Coordination on each computer. The household agents also need [HumanAI Twin](https://github.com/M-Colley/humanai-twin/releases/tag/v0.27.0). With a local clone, `uv sync --locked --python 3.12 --group twin` installs both. Use the resulting environment's Python from a separate private directory on each device. The following commands use Bash variables. Keep all real inputs outside version control, shared folders and synchronized directories.

1. Each participant runs `python -m humanai_coordination.cli keygen identity.key` locally. Give only the printed public key to the coordinator. Independently authenticate the people and the keys. Agree on who can learn the roster, item and pickup window.
2. The coordinator prepares [round.json](../README.md#set-up-a-round). Put three to 100 household public keys in both `buyers` and `approval_keys`. Pin one to 20 suppliers. Include a single shared [pickup](pickup.md) and a [cost pool](sharing.md). Choose a fresh round ID, pickup time and deadline. Pick a public comparison price with the households.
3. On the coordinator, choose a reachable host name on an authorized private network. Replace the example name and bind address with the coordinator's actual name and interface. Use new directories for each negotiation. Keep the private key and certificate directory outside the exchanges.

```sh
HOST=pickup.example
BIND=192.0.2.10
mkdir board store
python -m humanai_coordination.live cert tls --host "$HOST"
python -m humanai_coordination.private_invite issue --round round.json --key identity.key --certificate tls/public.pem --host "$HOST" --board-port 8765 --store-port 8766 --comparison-minor 29 --output invitations
```

4. Give each participant only `invitations/THEIR_PUBLIC_KEY.json` through an authenticated private channel. Store it on their device as `invite.json`. It contains the public TLS certificate. The supplier copy omits the pool, the household comparison price and the individual buyer role list. All participants receive the pinned approval keys. The signature authenticates the content. The file remains readable.
5. Each recipient sets `HUB` to the coordinator public key obtained independently. Verify the file offline. Compare the round ID, roster, item, site, currency, supplier list, deadlines, certificate fingerprint and public agreement with the other participants. Households and the coordinator also check the household agreement and comparison price. Stop if they disagree.

```sh
HUB=COORDINATOR_PUBLIC_KEY
python -m humanai_coordination.private_invite inspect --key identity.key --invite invite.json --coordinator "$HUB"
```

## Run the agents

Keep the relay running on the coordinator until every participant has a receipt or the group has checked the outcome. Start the coordinator agent in a second terminal in the same directory. It uses the same round and public comparison as the invitations.

```sh
python -m humanai_coordination.private_relay --round round.json --key identity.key --board board --store store --tls tls --host "$BIND" --board-port 8765 --store-port 8766
```

```sh
python -m humanai_coordination.private_cli coordinator --round round.json --key identity.key --board board --store store --comparison-minor 29
```

Each shop prepares its [supply policy](../README.md#set-up-a-round) and starts its agent. Each shop sees its own request, response and selection. An unselected shop receives a signed decline.

```sh
python -m humanai_coordination.private_cli supplier --invite invite.json --coordinator "$HUB" --key identity.key --ledger stock.db --supply supply.json
```

Each household chooses [permitted stock counts and expenses](private.md#prepare-separate-roles). The household can optionally check a local cue with `--reminder TASK_ID --image cupboard.png --audio chime.wav`. The new evidence directory contains a separate encrypted decision vault. Its passphrase matches the inventory vault.

```sh
python -m humanai_coordination.private_cli owner --invite invite.json --coordinator "$HUB" --key identity.key --vault owner.vault --policy policy.json --evidence local
```

The agents authenticate the coordinator's TLS certificate and signing key before releasing a signed action. The coordinator checks the sender, channel, message kind, recipient and expected fields. The relay delivers only the authenticated shop's messages on the store channel. The household board allows groups of up to 16 small signed messages per read. Each household checks all enrolled keys. The owner agent checks the current vault revision after the handshake and holds it through publication. A lost acknowledgment can trigger a second delivery of the same signed message. A changed vault stops that retry.

## Recover a decision and record an outcome

A timeout can leave an approval or booking in place. Check the ledger before starting another round. Preserve the coordinator's directories. If necessary, restart the relay with the same credentials and ports. The following commands reissue an existing receipt, relay it to the board and verify it against the encrypted decision. Run them on the selected shop, the coordinator and each affected household respectively.

```sh
python -m humanai_coordination.private_cli supplier --invite invite.json --coordinator "$HUB" --key identity.key --ledger stock.db --recover-receipt
python -m humanai_coordination.private_cli coordinator --round round.json --key identity.key --board board --store store --recover-receipt
python -m humanai_coordination.private_cli recover --invite invite.json --coordinator "$HUB" --key identity.key --evidence local
```

Receipt recovery authenticates the original reservation. The supplier and coordinator return `phase=receipt_recovered` and `original_quantity`. A household recovers the original decision report. Its `reserved` phase describes that earlier decision. Check the shop ledger and signed collection statement for the final disposition.

If an endpoint changes, verify a new signed invitation for the same terms. Existing role files also support `--round round.json --relay peer.json` in place of the signed invitation and coordinator arguments. A local endpoint file contains `{"host":"pickup.example","port":8765,"certificate":"public.pem"}`. Suppliers use the separate store port. Owners supply `--comparison-minor` for the initial decision. Authenticate the endpoint, certificate and terms independently.

Follow the [signed collection workflow](private-collection.md) to return uncollected units to the shop inventory, deliver the group count, save household expenses, compare masked reports and choose what to reuse. The Linux container check also exercises these steps through the comparison of reports.

For a local observation without a signed group count, the owner can run `python -m humanai_coordination.outcome_cli record --vault owner.vault --case local/order.vault`. [Use the recorded costs for a later decision](private.md#carry-a-loss-into-the-next-negotiation). An owner can remove recall permission. Previously signed approvals and third-party copies persist.

## Privacy and study design

The coordinator knows peer addresses, timing, identities, participation, group totals, common votes and public supplier messages. It can delay, drop or selectively relay messages. Household votes and a small total can disclose an exact quantity. [Inspect the inference example](private.md#when-accepted-rules-reveal-an-order). Keys, local policy files, sensor inputs and terminal output require independent protection. A household that leaves midway can cause other agents to wait until their deadline. A new enrollment needs a fresh invitation after all parties check for an existing reservation. No participant should assume a stock reservation proves pickup, payment or a physical inventory count.

The rehearsals use constructed observations and scripted peer decisions. The first test measures process behavior on loopback. The second checks container isolation on one host. For a device study, record consent comprehension, unexpected disclosures, false cues, time to agreement, abandoned rounds, receipt recovery and realized costs for each party. A research operator who can read every role's directory can also read their credentials.
