# Verify every invited household's approval

Three households request 72 diapers. The shop offers 27p per item. The households agree to share 90p in travel costs. One owner needs to know whether the proposed 30p charge belongs to the same plan as the other two charges. The shop needs evidence that all three approved the price before it allocates stock.

## Try the owner workflow

Run the [count selection and pickup exercise](twin.md#choose-counts-in-the-owner-window) from a checkout with Python 3.12, Tk and [uv](https://docs.astral.sh/uv/).

```sh
uv run --python 3.12 --locked --group twin humanai-practice --pickup --twin --pool --choose-counts --unanimous
```

Select the four sample counts. Join the first inquiry and review the alternative pickup. Set the extra expense to zero, refresh the forecast and join. The agent proposes 24 units. A personal expense of 6p would consume the entire saving if this household receives only 18. Try entering it. Set it back to zero to approve the exact offer. A withdrawal ends the round. After a reservation, check the number of verified approvals. Record what you actually received and spent. The practice uses scripted peers, temporary Twin vaults and local services. A reservation holds simulated stock. It makes no payment.

![The owner sees the savings, disclosed information and three verified household approvals](consent-receipt.png)

## Prepare a real invitation

1. Ask each participant for permission to share their fresh signing public key with every member and supplier. Use an independent authenticated channel to check which person controls each key. Reuse those keys only for the agreed alternatives in this invitation. A coordinator that invents the membership can supply its own signatures.
2. Prepare [role files](../README.md#set-up-a-round) and [live routes](live.md#run-separate-agents). Set `buyers` to the full invited list at the coordinator, a list with just the local key at each household and an empty list at the supplier. Put the shared [expense policy](sharing.md) only in the coordinator and buyer files. Ordinary rounds also support signature verification.
3. Add the following property to **each** round file. Replace the placeholders with the same two to 100 distinct lowercase hexadecimal public keys. The parser sorts them. Omission selects the original coordinator attestation protocol. An explicitly empty list fails validation.

```json
{
  "approval_keys": ["HOUSEHOLD_A_PUBLIC_KEY", "HOUSEHOLD_B_PUBLIC_KEY", "HOUSEHOLD_C_PUBLIC_KEY"]
}
```

4. Each participant runs the following command locally before sending a need.

```sh
uv run --locked humanai-coordinate check-roster --round round.json
```

Compare the round ID, household count, roster ID and public agreement digest through the authenticated channel. Households and the coordinator also compare the household agreement digest privately. A mismatch means the participants should stop and check their keys and terms. Repeat this check for each pickup option. Keep private keys, needs, journals, proposals and receipts outside shared directories.

5. Follow the [live steps](live.md) or [file exchange](../README.md#set-up-a-round). Each buyer checks its amounts and the group totals on review. Approval binds the exact proposal. Reissuing a proposal generates fresh commitments and requires fresh approvals. A withdrawal that reaches the coordinator before finalization ends this invitation. Start with a fresh round and keys if the membership changes.
6. Check the supplier receipt against the signed reservation. The owner agent checks all signatures and matches its own exact proposal and approval. Save the signed reply with `--proof` in the live workflow for later inspection with `buyer.inspect_update`. For a file exchange, `humanai-coordinate verify-receipt` checks the reservation and receipt. Retain the original proposal and compare its ID and your approval signature with your entry in the sorted list.

## What the checks establish

| Participant | Evidence | Remaining trust |
| --- | --- | --- |
| Household | Signed offer, own quantity and charge, sums over the plan, signatures on the same plan and exact own approval in the receipt's reservation | Participants verify their own amounts, protect their keys and authenticate the roster |
| Supplier | Pinned keys, one signature per household, exact group terms and price, original quote and reservation ID | Household agents check the hidden allocation and represent their owners faithfully |
| Coordinator | Signed needs, approval of each exact proposal and the computed [expense division](sharing.md) | Owners report quantities and reference prices accurately |
| Researcher | [Reproducible experiments](#reproduce-the-checks) and optional [pickup reconciliation](counts.md) | Field evidence is needed to evaluate consent comprehension, effects on users and actual benefits |

The coordinator learns needs, price bounds and all charges. Each buyer sees its own opening, a list of masked amounts, shared expense and group quantity. The shop receives aggregate terms, a plan digest and signature pairs. Each pair contains a proposal ID and an approval signature. The shop and households already have the public key list. They can link participation to those keys. Small groups, repeated quotes, timing and known quantities can expose private information. The SQLite supplier keeps a receipt and needs the signed reservation again for independent verification. The Oscar integration retains the public reservation and the pinned keys.

Signatures establish key use. A dishonest coordinator can withhold a quote, conceal a later withdrawal or choose a different feasible split. A compromised buyer can sign without human review. The protocol provides neither an independent revocation log nor a proof of the best price or fairest division. Complete delivery, replacement costs and true preferences require separate evidence.

## How the experimental commitments work

The [implementation](../src/humanai_coordination/consent.py) combines [Pedersen commitments](https://www.zkdocs.com/docs/zkdocs/commitments/pedersen/) with Ed25519 signatures. It uses [PyNaCl](https://pynacl.readthedocs.io/en/latest/) for [libsodium point and scalar operations](https://doc.libsodium.org/advanced/point-arithmetic). This construction requires independent cryptographic review before use with sensitive transactions.

For quantity `q` and shared charge `f` in minor currency units, the coordinator encodes `m = q + 1000001 * f`. The maximum of 100 bounded quantities of 10,000 sums to less than the radix. The maximum packed sum is below the subgroup order. Each buyer must enforce the local bounds. Malicious signers can skip those checks. There are no range proofs.

For each household the coordinator constructs `C = m G + r H`. The standard base point is `G`. The code maps a fixed domain digest to `H` with libsodium's uniform point map. Binding assumes nobody knows the discrete logarithm of `H` relative to `G`. Fresh nonzero masks sum to zero modulo the subgroup order. A buyer verifies its own opening, validates the points and checks that their sum equals the packed public group quantity and household expense times `G`. This exposes the totals to buyers. The shop receives no openings or commitment vector.

Each buyer signs the common plan digest, the offer digest and the ID of its own signed proposal. The plan digest binds the agreement, quote and ordered commitment vector. The offer digest lets the shop independently check the supplier, price and group terms. The signature also binds the round and coordinator. The reservation carries all signatures in roster order. Its ID in the signed receipt covers that evidence. A lost reply can be recovered with the identical reservation.

## Reproduce the checks

```sh
uv run --locked python scripts/verify_consent.py --check
uv run --locked --all-groups python scripts/verify_oscar.py --unanimous --check
uv run --locked --group a2a python scripts/verify_a2a_pickup.py --unanimous --check
uv run --locked --all-groups pytest -q tests/test_consensus.py tests/test_buyer_consent.py tests/test_ledger_consent.py tests/test_oscar_supplier.py
```

* [Loopback TLS](../research/consent.json) exercises two groups of 100 scripted agents. Each verifies all 100 approvals after a lost reply and restart. The largest signed update uses 33,197 of 65,536 bytes for these inputs. A separate withdrawal after two approvals leaves zero units reserved.
* [Django Oscar](../research/oscar-consent.json) allocates 72 units, confirms 66 and releases six. Synthetic household gains are 18p, 6p and 18p. The modeled shop gain is 28p. The income and cost assumptions determine those figures.
* [Agent2Agent](../research/a2a-consent.json) rejects a reservation with a valid coordinator signature and one missing household signature. A valid retry returns the original receipt.

For comparison, omit `--unanimous` from the practice or Agent2Agent command. Replace it with `--pool` for the equivalent Oscar exercise. Use the same price, quantity and shortfall when comparing what an owner can verify.
