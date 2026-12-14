"""Keep one household's private decision and receipt in a dedicated Twin vault."""

from . import buyer, market
from .messages import verify_message

_DECISION = "private_pickup_decision_v1"
_PROOF = "private_pickup_receipt_v1"


def _snapshot(case_vault):
    from aitwin.vault import Vault

    if not isinstance(case_vault, Vault):
        raise ValueError("Open a dedicated encrypted Twin vault for this pickup.")
    return case_vault.records_with_revision()


def _record(kind, detail):
    from aitwin.capture import observation

    return observation("Private pickup evidence", uses=[], features={kind: detail})


def _detail(record, kind):
    if (
        record.get("uses") != []
        or record.get("modality") != "note"
        or record.get("encoder") != "owner"
    ):
        raise ValueError("Keep the private pickup evidence separate from recall.")
    return market._shape(record.get("features"), kind)[kind]


def _decision(role, need, proposal, approval):
    if not isinstance(role, market.Round) or len(role.buyers) != 1 or role.pickup is None:
        raise ValueError("Use one household's private pickup invitation.")
    owner = role.buyers[0]
    need, proposal, approval = (
        verify_message(m, expected_sender=owner) for m in (need, proposal, approval)
    )
    if proposal["kind"] != "private-proposal":
        raise ValueError("Choose the owner's private proposal.")
    market.review(role, need, proposal)
    fields = market._read(role, approval, "approval", (owner,), role.coordinator)
    if fields != market._approval(role, proposal):
        raise ValueError("The approval differs from this private proposal.")
    return role, need, proposal, approval


def _proof(decision, proof):
    role, need, proposal, approval = decision
    proof = verify_message(proof, expected_sender=role.buyers[0])
    if proof["kind"] != "private-receipt":
        raise ValueError("Choose a verified private receipt.")
    buyer.inspect_update(role, need, proof)
    result = proof["payload"]["result"]
    if result["proposal"] != proposal or result["approval"] != approval:
        raise ValueError("The receipt covers a different private decision.")
    return proof


def _read(rows):
    if len(rows) not in (1, 2):
        raise ValueError("Use a dedicated case vault containing one private decision.")
    data = market._shape(_detail(rows[0], _DECISION), "round", "need", "proposal", "approval")
    role = market.Round.from_dict(data["round"])
    signed = _decision(role, data["need"], data["proposal"], data["approval"])
    proof = _proof(signed, _detail(rows[1], _PROOF)) if len(rows) == 2 else None
    return signed, proof


def prepare(case_vault, role, need, proposal, approval) -> None:
    """Save one verified approval before publishing it to the other households."""
    revision, rows = _snapshot(case_vault)
    if rows:
        raise ValueError("Create an empty dedicated vault for this pickup.")
    role, need, proposal, approval = _decision(role, need, proposal, approval)
    data = {"round": role.to_dict(), "need": need, "proposal": proposal, "approval": approval}
    case_vault.add_checked(_record(_DECISION, data), expected=[], expected_revision=revision)


def decision(case_vault):
    """Recover the validated household round, need, proposal and approval."""
    revision, rows = _snapshot(case_vault)
    signed, _ = _read(rows)
    with case_vault.guard_revision(revision):
        return signed


def finish(case_vault, proof) -> bool:
    """Append a matching signed receipt once. An identical retry leaves it unchanged."""
    from aitwin.vault import VaultError

    revision, rows = _snapshot(case_vault)
    signed, existing = _read(rows)
    verified = _proof(signed, proof)
    if existing is not None:
        if existing != verified:
            raise ValueError("This pickup already has a different signed receipt.")
        with case_vault.guard_revision(revision):
            return False
    try:
        case_vault.add_checked(
            _record(_PROOF, verified), expected=rows, expected_revision=revision
        )
    except VaultError:
        # A concurrent recovery may have stored the identical proof first.
        _, current = _snapshot(case_vault)
        if _read(current) == (signed, verified):
            return False
        raise
    return True


def evidence(case_vault):
    """Return the verified round, need and receipt for the owner's outcome review."""
    revision, rows = _snapshot(case_vault)
    (role, need, _, _), proof = _read(rows)
    if proof is None:
        raise ValueError("Recover the signed reservation receipt before recording pickup.")
    with case_vault.guard_revision(revision):
        return role, need, proof
