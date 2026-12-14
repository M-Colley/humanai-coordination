"""Experimental unanimous approval for a fixed roster of independently pinned keys.

Each household checks the opening of its own commitment and the sum of the full
vector. All households sign one plan digest. This assumes each signer checks its
own bounded amounts and protects its key. There is no proof of optimality, range
proof against colluding signers or independent post-signature revocation log.
"""

import secrets
from functools import lru_cache
from hashlib import sha256

from nacl import bindings as sodium

from . import market
from .messages import _body, _canonical, message_id, verify_message

# Each quantity is positive and at most 10,000. The maximum total over 100 slots
# is smaller than the radix. The packed sum is far below the subgroup order.
_RADIX = 100 * market._MAX_UNITS + 1
_ZERO = bytes(32)
_H = sodium.crypto_core_ed25519_from_uniform(
    sha256(b"humanai-coordination/commitment-generator/v1").digest()
)


def _digest(label, value):
    return sha256(b"humanai-coordination/" + label + b"/v1\0" + _canonical(value)).hexdigest()


def _bytes(value):
    return bytes.fromhex(market._key(value))


def _point(value):
    raw = _bytes(value)
    if not sodium.crypto_core_ed25519_is_valid_point(raw):
        raise ValueError("Expected a valid prime-order point.")
    return raw


def validate_roster(round_):
    keys = round_.approval_keys
    if type(keys) is not tuple:
        raise ValueError("Use a tuple of approval keys.")
    if not keys:
        return
    if not 2 <= len(keys) <= 100:
        raise ValueError("Pin two to 100 household keys.")
    for key in (*keys, round_.coordinator, *round_.suppliers):
        _point(key)
    if len(set(keys)) != len(keys) or set(keys).intersection(
        (round_.coordinator, *round_.suppliers)
    ):
        raise ValueError("Pin a distinct approval key per household.")
    if set(round_.buyers) - set(keys) or (
        len(round_.buyers) > 1 and set(round_.buyers) != set(keys)
    ):
        raise ValueError("The buyer roster differs from the independent approval keys.")


def roster_id(keys):
    return _digest(b"approval-roster", list(keys))


def _amount(quantity, share):
    return sodium.crypto_scalarmult_ed25519_base_noclamp(
        (quantity + _RADIX * share).to_bytes(32, "little")
    )


def _commit(quantity, share, opening):
    if opening == _ZERO or sodium.crypto_core_ed25519_scalar_reduce(opening + _ZERO) != opening:
        raise ValueError("Expected a canonical nonzero commitment opening.")
    mask = sodium.crypto_scalarmult_ed25519_noclamp(opening, _H)
    return sodium.crypto_core_ed25519_add(_amount(quantity, share), mask).hex()


def _openings(count):
    # The final mask cancels the others. Never reuse masks in another proposal.
    while True:
        masks = []
        last = _ZERO
        for _ in range(count - 1):
            opening = sodium.crypto_core_ed25519_scalar_reduce(secrets.token_bytes(64))
            masks.append(opening)
            last = sodium.crypto_core_ed25519_scalar_sub(last, opening)
        masks.append(last)
        if _ZERO not in masks:
            return masks


def plans(round_, cohort, split, quote):
    keys = round_.approval_keys
    masks = _openings(len(keys))
    commitments = [
        _commit(cohort[key]["quantity"], split[key]["share_minor"] if split else 0, opening)
        for key, opening in zip(keys, masks, strict=True)
    ]
    common = _plan_id(round_, commitments, quote)
    return {
        key: {"commitments": commitments, "opening": opening.hex(), "plan_id": common}
        for key, opening in zip(keys, masks, strict=True)
    }


def _plan_id(round_, commitments, quote, *, private_policy=None):
    return _digest(
        b"approval-plan",
        {
            "agreement": market._agreement(round_),
            "quote_id": message_id(quote),
            "commitments": commitments,
            **({"private_policy": private_policy} if private_policy is not None else {}),
        },
    )


@lru_cache(maxsize=8)
def _sum(commitments):
    # Cache only public points. Every owner checks its opening independently.
    total = _point(commitments[0])
    for value in commitments[1:]:
        total = sodium.crypto_core_ed25519_add(total, _point(value))
    return total


def review(round_, owner, need, split, quote, plan, *, private_policy=None):
    market._shape(plan, "commitments", "opening", "plan_id")
    vector = plan["commitments"]
    if (
        type(vector) is not list
        or len(vector) != len(round_.approval_keys)
        or not all(type(item) is str for item in vector)
    ):
        raise ValueError("Expected one amount commitment per invited household.")
    if _plan_id(round_, vector, quote, private_policy=private_policy) != plan["plan_id"]:
        raise ValueError("The common plan differs from the signed offer.")
    fee = split["share_minor"] if split else 0
    if split and split["allocation_id"] != plan["plan_id"]:
        raise ValueError("The allocation does not identify the common plan.")
    expected = _commit(need["quantity"], fee, _bytes(plan["opening"]))
    if expected != vector[round_.approval_keys.index(owner)]:
        raise ValueError("The committed amount differs from this household's terms.")
    expense = round_.pool.expense_minor if round_.pool else 0
    if _sum(tuple(vector)) != _amount(quote["payload"]["quantity"], expense):
        raise ValueError(
            "The group commitments do not add up to the requested quantity and expense."
        )
    return plan["plan_id"]


def _offer(supplier, claims):
    return _digest(b"approved-offer", {"supplier": supplier, "claims": claims})


def approval_fields(proposal):
    payload = proposal["payload"]
    quote = payload["quote"]
    return {
        "plan_id": payload["plan"]["plan_id"],
        "offer_id": _offer(quote["sender"], {**quote["payload"], "quote_id": message_id(quote)}),
    }


def certificate(round_, decisions):
    if len({approval["payload"]["plan_id"] for approval in decisions.values()}) != 1:
        raise ValueError("Every household must approve the same commitment vector.")
    return {
        "plan_id": next(iter(decisions.values()))["payload"]["plan_id"],
        "approvals": [
            [decisions[k]["payload"]["proposal_id"], decisions[k]["signature"]]
            for k in round_.approval_keys
        ],
    }


def checked_claims(round_, reservation):
    """Authenticate the booking and return only the public claims for the receipt."""
    if type(reservation) is not dict or reservation.get("recipient") not in round_.suppliers:
        raise ValueError("The reservation names an unknown supplier.")
    supplier = reservation["recipient"]
    claims = market._read(round_, reservation, "reservation", (round_.coordinator,), supplier)
    if not round_.approval_keys:
        if "consent" in claims or "roster_id" in claims:
            raise ValueError("Use the original pinned approval roster for this reservation.")
        return claims
    proof = market._shape(claims.pop("consent", None), "plan_id", "approvals")
    plan_id = market._key(proof["plan_id"])
    approvals = proof["approvals"]
    if (
        claims.get("roster_id") != roster_id(round_.approval_keys)
        or type(approvals) is not list
        or len(approvals) != len(round_.approval_keys)
    ):
        raise ValueError("Expected approval from every pinned household.")
    offer_id = _offer(supplier, claims)
    for key, entry in zip(round_.approval_keys, approvals, strict=True):
        if type(entry) is not list or len(entry) != 2:
            raise ValueError("Expected a proposal ID and signature for each household.")
        proposal_id, signature = entry
        fields = {
            "proposal_id": market._key(proposal_id),
            "plan_id": plan_id,
            "offer_id": offer_id,
        }
        signed = _body("approval", round_.round_id, key, round_.coordinator, fields)
        verify_message(
            {**signed, "signature": signature},
            expected_sender=key,
            expected_recipient=round_.coordinator,
        )
    return claims


def check_owner(round_, reservation, proposal, approval):
    """After receipt verification, match this exact reviewed decision to the proof."""
    proof = reservation["payload"]["consent"]
    index = round_.approval_keys.index(proposal["recipient"])
    if proof["plan_id"] != proposal["payload"]["plan"]["plan_id"] or proof["approvals"][
        index
    ] != [message_id(proposal), approval["signature"]]:
        raise ValueError("The certificate omits this household's exact approved proposal.")
