# Coordinate a live buying group

The examples use the default configuration. To check every household signature, [set up a fixed invitation](consent.md#prepare-a-real-invitation) before starting the services. A withdrawal then ends that round.

The household agent estimates depletion from local counts. It sends one signed quantity and two prices after owner review. The coordinator requests offers for the pooled quantity from every configured supplier. Each household receives its own offer and can approve or withdraw. The winning supplier records a stock reservation. A purchase, payment or delivery requires a separate arrangement.

For a second offer with a different collection arrangement, use the [signed pickup workflow](pickup.md). It binds the site, time window, handoffs and supplier roster to each new household request.

## Try the decision first

Use `uv run --locked humanai-practice` with Python and Tk. The window controls one household in an invented group. Two scripted households join over local connections. Two supplier agents quote from different volume schedules. All identities, ports and ledgers are temporary. Close and reopen the practice window to try the other decision.

| Action in the example | Household outcome | Supplier outcome |
| --- | --- | --- |
| Join | The owner requests 24 units. The group requests 72. The owner can review an offer for £6.00. | Two suppliers quote 25p and 27p. Each sees 72 units of open demand. |
| Approve | The three households save £1.44, £1.62 and £2.10 against their own reference prices. | One supplier reserves 72 units, retains 28 and estimates £4.32 margin. The other closes the inquiry. |
| Withdraw before approval | The other two households request 48 units. The current price schedule exceeds one household's limit. | The suppliers close the revised inquiry. Inventory remains available. |

[Compare the same orders at the suppliers' direct prices](welfare.md). The households save £2.88 in total before pickup costs. The supplier gives up £2.88 in gross margin and can recover that loss through lower handling costs.

The reference prices, stock and costs are synthetic. The calculations assume a common product, pickup region and all-in price. A real study needs comparable prices for the same quantities and dates, actual pickup costs, waste, fulfillment rates and supplier outcomes.

## Run separate agents

1. Each role prepares a protected local directory, an Ed25519 signing key and a role-specific round file. Follow [Set up a round](../README.md#set-up-a-round). Use a unique round ID across the suppliers' ledgers. Keep clocks synchronized. Invite households after they have opted to participate. This version waits for a need from every invited buyer before requesting quotes. One coordinator serves one round. Run a separate supplier process per round with the same ledger for the same inventory.
2. Each supplier and coordinator generates its own TLS credentials. Run the commands below from the appropriate role's directory after installation. The defaults bind to the local computer. For a private network use the exact agreed hostname or address in the certificate and route. Set the corresponding local interface with `--bind`. The examples use ports 8711 and 8712 for suppliers and 8710 for the coordinator.
3. Distribute each server's `tls/public.pem` and public signing key to its callers over an authenticated channel. Verify the certificate fingerprint out of band. Keep `server.key` and each identity key private. The generated certificate lasts 90 days. Certificate rotation requires redistributing the new public certificate.

```sh
humanai-live cert tls --host 127.0.0.1
humanai-live supplier --round round.json --key supplier.key --tls tls --supply policy.json --ledger stock.db --port 8711
```

The coordinator stores the supplier routes in `suppliers.json`. Each key is a pinned supplier public key. Replace both placeholders. Certificate paths are relative to the file containing them.

```json
{
  "SUPPLIER_A_PUBLIC_KEY": {"host":"127.0.0.1", "port":8711, "certificate":"supplier-a.pem"},
  "SUPPLIER_B_PUBLIC_KEY": {"host":"127.0.0.1", "port":8712, "certificate":"supplier-b.pem"}
}
```

Run the coordinator from its own directory. Preserve this journal across restarts.

```sh
humanai-live cert tls --host 127.0.0.1
humanai-live coordinator --round round.json --key coordinator.key --tls tls --routes suppliers.json --journal group.db --port 8710
```

Each household stores a single coordinator endpoint in `route.json`.

```json
{"host":"127.0.0.1", "port":8710, "certificate":"coordinator.pem"}
```

Use the [owner window](console.md) or prepare `need.json` from [encrypted Twin notes](twin.md), [inventory counts](household.md) or the manual `humanai-coordinate need` command. A need authorizes disclosure to the coordinator. Sending it and approving an offered price are separate actions.

```sh
humanai-live join --round round.json --key buyer.key --need need.json --route route.json
humanai-live status --round round.json --key buyer.key --need need.json --route route.json
humanai-live approve --round round.json --key buyer.key --need need.json --route route.json --confirm REVIEWED_PROPOSAL_ID
humanai-live status --round round.json --key buyer.key --need need.json --route route.json --proof final.json
```

Read the quantity, all-in price, total, estimated savings, supplier and expiry before approval. A withdrawal received before finalization removes the need and invalidates all previous offers and approvals. It can reveal the withdrawn quantity through the change in group totals. The remaining households must review a new offer. Below two households the round ends.

```sh
humanai-live withdraw --round round.json --key buyer.key --need need.json --route route.json --proof withdrawal.json
```

The supplier can run the following command while its service is running. The [plan](planning.md) distinguishes inquiries, booked quantities, available units, expected costs and the shortfall if all eligible requests converted. The live report adds `closed_unbooked_units` for inquiries that the coordinator has closed. The roster stays fixed. Each withdrawal reduces the group quantity. A delayed larger request cannot replace the smaller quantity. The supplier records a closure even if the first request has yet to arrive. Once the supplier acknowledges a closure it declines subsequent requests for that round. Closed demand counts only quantities actually received before closure. Quoting checks availability. Booking checks it again inside a write transaction.

```sh
humanai-live plan --round round.json --key supplier.key --supply policy.json --ledger stock.db
```

## Recovery and consent

Every owner action or status check advances outstanding work. The coordinator waits for an offer or an explicit decline from each configured supplier. An unreachable supplier leaves the state at `awaiting_quotes`. Restore connectivity and refresh status. A quote above any owner's cap is ineligible. If no offer fits, `no_deal` ends this round immediately. Later withdrawals cannot reopen it. Open a new round with a fresh ID and new owner decisions to change the cohort or supplier list.

A reservation becomes final for the coordinator when it has recorded every signed approval and durably saved the exact outbound request. The `reserving` phase means the supplier outcome remains uncertain. Restart with the same files and refresh status. Repeating the same request recovers the supplier receipt even after expiry if it already booked. If stock changed before booking, a supplier can decline. Only `reserved` confirms a verified supplier receipt. A refresh also retries outstanding inquiry closures. Offline suppliers can retain apparent open demand until closure or expiry. Stop the services with Ctrl+C.

Use `--proof` with a fresh file path to retain the signed reply. The buyer verifies the original request, supplier quote, owner approval and receipt for a reservation. Researchers can verify the saved result again with `buyer.inspect_update(round_, signed_need, signed_reply)`. A saved reply describes the state at that exchange. Request fresh status to establish current state.

## Upgrade for pickup rounds

Use version 0.3.0 or newer on all roles before adding pickup terms. Legacy rounds keep the original journal identity, agreement digest and message layout. Older readers cannot load pickup agreements or their receipts. Keep separate backups of databases and signed records. Stop the services before taking a file copy. If another process uses the same ledger, upgrade it together with the supplier.

## Upgrade supplier agents to 0.2.1

Stop the supplier processes that share a ledger and back up the closed database before upgrading them together. Version 0.2.1 reads existing 0.2.0 inquiries and reservations. Older agents can reopen a closed inquiry and cannot read closures that arrived before the first request. Avoid mixing versions on one ledger. The fix preserves the latest recorded quantity. If an older agent already overwrote a closure or withdrawal, reconcile the round with the coordinator before relying on that historical total. Existing receipts remain retrievable.

## Data and trust

The protocol uses TLS 1.3 WebSockets, a fresh server challenge and signed JSON envelopes. Each party checks pinned Ed25519 identities, round ID, shared terms, coordinator and supplier keys. A response identifies the signed delivery. The service disables compression and limits each message to 65,536 bytes. The implementation uses the [Python TLS client context](https://docs.python.org/3/library/ssl.html#ssl.PROTOCOL_TLS_CLIENT) and the [websockets client](https://websockets.readthedocs.io/en/stable/reference/asyncio/client.html) and [server](https://websockets.readthedocs.io/en/stable/reference/asyncio/server.html).

The coordinator learns individual needs, limits and signed decisions. The suppliers receive aggregate requests and the chosen supplier receives a signed coordinator attestation. Each buyer sees the group quantity through the quote. Subtraction can reveal another household's quantity in a pair or after a withdrawal. Participants rely on the coordinator to relay offers fairly and honor decisions. A dishonest coordinator can omit a withdrawal. In the default mode it can also misrepresent consent to the supplier. The network protocol authenticates messages and cannot establish the truth of supplier stock, buyer demand or personal reference prices.

Use private local storage outside shared folders. Identity files, signed needs, receipts, coordinator journals, supplier ledgers and backups are readable to anyone with sufficient filesystem access. Agree on retention and deletion with all participants. Keep these artifacts separate from public research data. Use the synthetic rehearsal for replication. Live deployment across independently administered networks and retailer systems requires separate evaluation.
