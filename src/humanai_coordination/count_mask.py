"""Experimental pairwise masks for one fixed group of honest-but-curious participants.

The coordinator learns the sum even on a mismatch. Known counts and small groups can
reveal individual counts. Callers must authenticate the complete roster and all responses,
use fresh secrets per handoff and retransmit only the original response. Reusing a mask
for a revised count exposes the difference. Abort on dropout. This experiment provides
no protection against malicious inputs or collusion and no production security guarantees.
"""

from hashlib import sha256
from hmac import compare_digest
from re import fullmatch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .market import _MAX_UNITS, _integer

_ROSTER = b"humanai-coordination/count-roster/v1\x00"
_PAIR = b"humanai-coordination/count-pad/v1\x00"
_MODULUS = 1 << 48


def generate() -> bytes:
    """Create an ephemeral private key for a single handoff."""
    return X25519PrivateKey.generate().private_bytes_raw()


def _private(secret: bytes) -> X25519PrivateKey:
    if type(secret) is not bytes or len(secret) != 32:
        raise ValueError("Expected a 32-byte X25519 private key.")
    return X25519PrivateKey.from_private_bytes(secret)


def public(secret: bytes) -> str:
    """Encode the public key to include in the authenticated roster."""
    return _private(secret).public_key().public_bytes_raw().hex()


def _decode(value: str, label: str) -> bytes:
    if type(value) is not str or not fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"Expected 64 lowercase hexadecimal characters for the {label}.")
    return bytes.fromhex(value)


def _key(key: str) -> bytes:
    raw = _decode(key, "X25519 public key")
    # X25519 accepts alternate encodings (RFC 7748 section 5). Require one here.
    if int.from_bytes(raw, "little") >= 2**255 - 19:
        raise ValueError("Expected a canonical X25519 public key.")
    return raw


def _exchange(private: X25519PrivateKey, peer: bytes) -> bytes:
    # Parsing a public key alone does not detect small-order inputs.
    try:
        shared = private.exchange(X25519PublicKey.from_public_bytes(peer))
    except ValueError as exc:
        raise ValueError("Invalid X25519 public key.") from exc
    if compare_digest(shared, bytes(32)):
        raise ValueError("Invalid X25519 public key.")
    return shared


def validate_public(key: str) -> str:
    """Check a peer's canonical key and reject degenerate exchanges before enrollment."""
    _exchange(X25519PrivateKey.generate(), _key(key))
    return key


def _roster(handoff_id: str, keys: list[str]) -> tuple[bytes, list[bytes]]:
    handoff = _decode(handoff_id, "handoff ID")
    if type(keys) is not list or not 2 <= len(keys) <= 100:
        raise ValueError("Provide a list of 2 to 100 X25519 public keys.")
    members = sorted(map(_key, keys))
    if len(set(members)) != len(members):
        raise ValueError("Each participant needs a distinct X25519 public key.")
    # The handoff digest and every sorted key have fixed length (32 bytes).
    return sha256(_ROSTER + handoff + b"".join(members)).digest(), members


def roster_id(handoff_id: str, keys: list[str]) -> str:
    """Validate the roster and commit to the handoff and sorted public keys."""
    context, members = _roster(handoff_id, keys)
    probe = X25519PrivateKey.generate()
    for peer in members:
        _exchange(probe, peer)
    return context.hex()


def masked(secret: bytes, handoff_id: str, keys: list[str], received: int) -> int:
    """Add a shared pad at the smaller key and subtract it at the larger key."""
    total = _integer(received, 0, _MAX_UNITS, "received count")
    private = _private(secret)
    own = private.public_key().public_bytes_raw()
    context, members = _roster(handoff_id, keys)
    if own not in members:
        raise ValueError("The local X25519 public key is missing from the roster.")
    for peer in members:
        if peer == own:
            continue
        low, high = sorted((own, peer))
        pad = HKDF(
            algorithm=hashes.SHA256(), length=6, salt=context, info=_PAIR + low + high
        ).derive(_exchange(private, peer))
        amount = int.from_bytes(pad, "big")
        total += amount if own == low else -amount
    return total % _MODULUS


def reported_total(values: list[int]) -> int:
    """Recover the group total after checking one response per enrolled household."""
    if type(values) is not list or not 2 <= len(values) <= 100:
        raise ValueError("Provide a list of 2 to 100 masked counts.")
    total = sum(_integer(value, 0, _MODULUS - 1, "masked count") for value in values)
    return total % _MODULUS


def matches(values: list[int], collected: int) -> bool:
    """Compare the sum after the caller checks exactly one response per roster member."""
    _integer(collected, 0, _MAX_UNITS, "collected count")
    return reported_total(values) == collected
