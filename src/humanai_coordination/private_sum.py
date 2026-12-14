"""Signed one-use demand totals for an independently authenticated fixed roster.

Every household broadcasts one masked count, then checks the complete signed set.
Protect tickets in the originating process and abort on dropout. The total, small
groups and side information can reveal a quantity. This experiment assumes honest
inputs and no collusion. It offers no range proof or shared equivocation log.
"""

import os
import secrets
from copy import deepcopy
from math import isfinite
from re import fullmatch
from threading import Lock

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from nacl import bindings as sodium

from . import consent, count_mask, market
from .messages import Identity, message_id, verify_message

RULES = ("benchmark", "weighted", "equal")
_VOTE = "masked-vote"
_BALLOT = b"humanai-coordination/demand-ballot/v1\0"
_RING = 1 << 128
_COUNT = b"humanai-coordination/demand-count/v1\0"
_OPENING = b"humanai-coordination/demand-opening/v1\0"
_ENROLL = "demand-enrollment"
_CONTRIBUTE = "masked-demand"


def _open(round_, now):
    if now is not None and (
        type(now) not in (int, float) or not 0 <= now <= 2**53 - 1 or not isfinite(now)
    ):
        raise ValueError("Supply a valid round clock.")
    round_.require_open(now)


def _context(round_, comparison_minor):
    if (
        not isinstance(round_, market.Round)
        or not round_.buyers
        or not 3 <= len(round_.approval_keys) <= 100
    ):
        raise ValueError(
            "Use a household or coordinator round with three to 100 pinned households."
        )
    market._integer(comparison_minor, 2, market._MAX_UNIT_MINOR, "comparison price")
    return consent._digest(
        b"demand-agreement",
        {
            "agreement": market._agreement(round_),
            "round_id": round_.round_id,
            "approval_keys": list(round_.approval_keys),
            "comparison_minor": comparison_minor,
        },
    )


def _broadcasts(round_, messages, kind):
    """Verify detached envelopes before consulting any sender or payload."""
    try:
        items = iter(messages)
    except TypeError:
        raise ValueError(f"Supply the signed {kind} messages.") from None
    rows = {}
    for item in items:
        signed = verify_message(item)
        key = signed["sender"]
        if (
            key not in round_.approval_keys
            or key in rows
            or signed["recipient"] is not None
            or signed["round_id"] != round_.round_id
            or signed["kind"] != kind
        ):
            raise ValueError(f"Expected one {kind} broadcast per pinned household.")
        rows[key] = signed
    if len(rows) != len(round_.approval_keys):
        raise ValueError(f"Missing a signed {kind} from the pinned roster.")
    return tuple(rows[key] for key in round_.approval_keys)


def _enrollments(round_, context, messages):
    enrolled = _broadcasts(round_, messages, _ENROLL)
    keys = []
    for row in enrolled:
        payload = market._shape(row["payload"], "context", "public_key")
        if payload["context"] != context:
            raise ValueError("The enrollment uses different terms or comparison price.")
        keys.append(payload["public_key"])
    # Validate distinct canonical X25519 keys, including low-order point checks.
    roster = count_mask.roster_id(context, keys)
    transcript = consent._digest(
        b"demand-transcript",
        {"context": context, "roster": roster, "enrollments": [message_id(m) for m in enrolled]},
    )
    return enrolled, transcript


def _checked_total(round_, comparison_minor, enrollments, contributions, now):
    context = _context(round_, comparison_minor)
    _open(round_, now)
    _, transcript = _enrollments(round_, context, enrollments)
    counts = _broadcasts(round_, contributions, _CONTRIBUTE)
    result = 0
    for row in counts:
        payload = market._shape(row["payload"], "transcript", "masked")
        if payload["transcript"] != transcript:
            raise ValueError("The masked demand uses a different enrollment transcript.")
        result += market._integer(
            payload["masked"], 0, count_mask._MODULUS - 1, "masked quantity"
        )
    quantity = market._integer(
        result % count_mask._MODULUS, len(counts), market._MAX_UNITS, "group quantity"
    )
    _open(round_, now)
    return quantity, counts


def total(round_, comparison_minor, enrollments, contributions, *, now=None):
    """Verify one complete transcript, then return its bounded aggregate."""
    return _checked_total(round_, comparison_minor, enrollments, contributions, now)[0]


class Ticket:
    """One household's volatile enrollment, count and quote-specific commitment masks."""

    __slots__ = (
        "_round",
        "_owner",
        "_comparison",
        "_pid",
        "_key",
        "_context",
        "_enrollment",
        "_lock",
        "_binding",
        "_sent",
        "_verified",
        "_vote",
        "_ballot",
        "_ballots",
    )

    def __init__(self, round_, owner, comparison_minor, *, now=None):
        self._context = _context(round_, comparison_minor)
        _open(round_, now)
        if not isinstance(owner, Identity) or owner.public_key not in round_.buyers:
            raise ValueError("Use the local household's pinned identity.")
        self._round = round_
        self._owner = owner
        self._comparison = comparison_minor
        self._pid = os.getpid()
        self._lock = Lock()
        self._key = X25519PrivateKey.generate()
        self._binding = self._sent = self._verified = None
        self._vote = self._ballot = self._ballots = None
        self._enrollment = owner.sign(
            _ENROLL,
            round_.round_id,
            {
                "context": self._context,
                "public_key": self._key.public_key().public_bytes_raw().hex(),
            },
        )

    def __getstate__(self):
        raise TypeError("Demand tickets cannot be copied or serialized.")

    def _local(self):
        # Check before acquiring any lock inherited from a different process.
        if os.getpid() != self._pid:
            raise ValueError("Use the original process for this demand ticket.")
        if self._owner.public_key != self._enrollment["sender"]:
            raise ValueError("Use this ticket's original signer.")

    @property
    def round(self):
        self._local()
        return self._round

    @property
    def owner(self):
        self._local()
        return self._owner

    @property
    def comparison_minor(self):
        self._local()
        return self._comparison

    @property
    def enrollment(self):
        self._local()
        return deepcopy(self._enrollment)

    @property
    def quantity(self):
        self._local()
        return self._binding[1] if self._sent else None

    @property
    def total(self):
        self._local()
        return self._verified[0] if self._verified else None

    def _pads(self, enrolled, transcript, label, length):
        """Give each signing-key pair the same pad and opposite signs."""
        own = self._enrollment["sender"]
        for row in enrolled:
            other = row["sender"]
            if own == other:
                continue
            low, high = sorted((own, other))
            shared = count_mask._exchange(
                self._key, count_mask._key(row["payload"]["public_key"])
            )
            pad = HKDF(
                algorithm=hashes.SHA256(),
                length=length,
                salt=bytes.fromhex(transcript),
                info=label + bytes.fromhex(low) + bytes.fromhex(high),
            ).derive(shared)
            yield own == low, pad

    def contribute(self, enrollments, quantity, *, now=None):
        """Sign once. Identical retries return detached copies of the first message."""
        self._local()
        _open(self._round, now)
        market._integer(quantity, 1, market._MAX_UNITS, "requested quantity")
        enrolled, transcript = _enrollments(self._round, self._context, enrollments)
        self._local()
        if self._enrollment not in enrolled:
            raise ValueError("Include this ticket's original signed enrollment.")
        with self._lock:
            _open(self._round, now)
            if self._binding is not None and self._binding != (transcript, quantity):
                raise ValueError("Retry the original quantity and enrollment transcript.")
            if self._sent is None:
                self._binding = (transcript, quantity)
                masked = quantity
                for add, pad in self._pads(enrolled, transcript, _COUNT, 6):
                    amount = int.from_bytes(pad, "big")
                    masked += amount if add else -amount
                _open(self._round, now)
                message = self._owner.sign(
                    _CONTRIBUTE,
                    self._round.round_id,
                    {"transcript": transcript, "masked": masked % count_mask._MODULUS},
                )
                self._sent = (enrolled, message)
            return deepcopy(self._sent[1])

    def verify_total(self, contributions, *, now=None):
        """Pin the complete signed set, including this ticket's own exact response."""
        self._local()
        if not self._sent:
            raise ValueError("Contribute before checking the total.")
        enrolled, message = self._sent
        verified = _checked_total(self._round, self._comparison, enrolled, contributions, now)
        if verified[0] < self.quantity + len(enrolled) - 1:
            raise ValueError("The total leaves too few units for the other households.")
        if message not in verified[1]:
            raise ValueError("The original local contribution is missing.")
        with self._lock:
            _open(self._round, now)
            if self._verified is not None and self._verified != verified:
                raise ValueError("The signed contribution set changed.")
            self._verified = verified
            return verified[0]

    def vote(self, quote_id, accepts, *, now=None):
        """Mask one accept/reject bit per rule in RULES order. Retry exactly."""
        self._local()
        _open(self._round, now)
        count_mask._decode(quote_id, "quote ID")
        if not self._verified:
            raise ValueError("Verify the signed total before voting.")
        if (
            type(accepts) is not tuple
            or len(accepts) != len(RULES)
            or any(type(v) is not bool for v in accepts)
        ):
            raise ValueError("Supply one boolean for each rule in order.")
        with self._lock:
            _open(self._round, now)
            if self._vote is not None and self._vote[:2] != (quote_id, accepts):
                raise ValueError("Retry the original vote for the same quote.")
            if self._vote is None:
                context = consent._digest(
                    b"demand-options",
                    {
                        "transcript": self._binding[0],
                        "contributions": [message_id(row) for row in self._verified[1]],
                        "quote_id": quote_id,
                        "rules": list(RULES),
                    },
                )
                slots = []
                for index, accept in enumerate(accepts):
                    # A random veto masks the number of rejecting participants.
                    # A zero sum can happen by chance. Every owner rechecks locally.
                    value = 0 if accept else secrets.randbits(128)
                    for add, pad in self._pads(
                        self._sent[0], context, _BALLOT + bytes([index]), 16
                    ):
                        amount = int.from_bytes(pad, "big")
                        value += amount if add else -amount
                    slots.append(f"{value % _RING:032x}")
                # Fix even the random veto values before calling the signer. A
                # lost reply or interrupted sign can retry only this payload.
                self._vote = (quote_id, accepts, {"context": context, "slots": slots})
            if self._ballot is None:
                _open(self._round, now)
                self._ballot = self._owner.sign(_VOTE, self._round.round_id, self._vote[2])
            return deepcopy(self._ballot)

    def options(self, quote_id, ballots, *, now=None):
        """Check all signed ballots. A candidate still requires final owner approval."""
        self._local()
        _open(self._round, now)
        count_mask._decode(quote_id, "quote ID")
        if self._ballot is None or self._vote[0] != quote_id:
            raise ValueError("Vote for this exact quote first.")
        _, accepts, payload_sent = self._vote
        rows = _broadcasts(self._round, ballots, _VOTE)
        if self._ballot not in rows:
            raise ValueError("The local ballot was replaced.")
        sums = [0] * len(RULES)
        for row in rows:
            payload = market._shape(row["payload"], "context", "slots")
            slots = payload["slots"]
            if (
                payload["context"] != payload_sent["context"]
                or type(slots) is not list
                or len(slots) != len(RULES)
            ):
                raise ValueError("Use one ballot slot per agreed rule for the same signed plan.")
            for index, slot in enumerate(slots):
                if type(slot) is not str or not fullmatch(r"[0-9a-f]{32}", slot):
                    raise ValueError("Expected a masked 128-bit vote in lowercase hexadecimal.")
                sums[index] += int(slot, 16)
        with self._lock:
            _open(self._round, now)
            if self._ballots is not None and self._ballots != rows:
                raise ValueError("The signed ballot set changed.")
            self._ballots = rows
        return tuple(
            accept and masked % _RING == 0 for accept, masked in zip(accepts, sums, strict=True)
        )

    def check_rule(self, quote_id, rule, *, now=None):
        """After a ballot, only the first common rule for its verified quote may proceed."""
        self._local()
        if self._vote is None:
            if rule != "benchmark":
                raise ValueError("Vote before selecting an alternative expense rule.")
            return
        if self._ballots is None:
            raise ValueError("Verify all ballots before committing to the group plan.")
        agreed = self.options(quote_id, self._ballots, now=now)
        if rule != next((key for key, ok in zip(RULES, agreed, strict=True) if ok), None):
            raise ValueError("Use the first unanimously accepted fee rule for this quote.")

    def opening(self, quote_id):
        """Return the same private nonzero opening for retries of a given quote."""
        self._local()
        if not self._sent:
            raise ValueError("Contribute before deriving a commitment opening.")
        label = _OPENING + count_mask._decode(quote_id, "quote ID")
        result = bytes(32)
        for add, pad in self._pads(self._sent[0], self._binding[0], label, 64):
            mask = sodium.crypto_core_ed25519_scalar_reduce(pad)
            combine = (
                sodium.crypto_core_ed25519_scalar_add
                if add
                else sodium.crypto_core_ed25519_scalar_sub
            )
            result = combine(result, mask)
        if result == bytes(32):
            raise ValueError("Zero opening. Abort and restart with fresh tickets.")
        return result
