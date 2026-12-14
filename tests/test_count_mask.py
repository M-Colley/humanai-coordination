"""Regression tests for the fixed-roster pickup count experiment."""

import re

import pytest

from humanai_coordination import count_mask as mask

HANDOFF = "ab" * 32
MODULUS = 1 << 48
# Public reproducibility vectors. Never use these private inputs outside tests.
SECRETS = [bytes(range(i, i + 32)) for i in (0, 32, 64)]
KEYS = [
    "8f40c5adb68f25624ae5b214ea767a6ec94d829d3d7b5e1ad1ba6f3e2138285f",
    "358072d6365880d1aeea329adf9121383851ed21a28e3b75e965d0d2cd166254",
    "79a631eede1bf9c98f12032cdeadd0e7a079398fc786b88cc846ec89af85a51a",
]


def test_v1_transcript_and_order_independence():
    assert list(map(mask.public, SECRETS)) == KEYS
    expected = "ad79612eacc2be49858f4f6ced20ac56f38a8209da72782581fa85a503135041"
    assert mask.roster_id(HANDOFF, KEYS) == mask.roster_id(HANDOFF, sorted(KEYS)) == expected
    values = [
        mask.masked(secret, HANDOFF, KEYS[i:] + KEYS[:i], count)
        for i, (secret, count) in enumerate(zip(SECRETS, (24, 18, 30), strict=True))
    ]
    assert values == [42274880676220, 139839808844126, 99360287190382]
    assert mask.matches(values[::-1], 72)
    assert not mask.matches(values, 71)
    assert not mask.matches(values[:-1], 72)
    values[-1] ^= 1
    assert not mask.matches(values, 72)


@pytest.mark.parametrize("size", [2, 3, 7, 24, 51, 100])
def test_fresh_keys_and_pairwise_cancellation(size):
    secrets = [mask.generate() for _ in range(size)]
    assert all(type(secret) is bytes and len(secret) == 32 for secret in secrets)
    keys = [mask.public(secret) for secret in secrets]
    assert len(set(keys)) == size
    assert all(mask.validate_public(k) == k for k in keys)
    assert re.fullmatch(r"[0-9a-f]{64}", mask.roster_id(HANDOFF, keys))
    counts = [0] * (size - 1) + [10_000]
    values = [
        mask.masked(secret, HANDOFF, keys, count)
        for secret, count in zip(secrets, counts, strict=True)
    ]
    assert all(type(v) is int and 0 <= v < MODULUS for v in values)
    assert mask.matches(values, 10_000)
    assert not mask.matches(values, 0)


def test_fixed_roster_and_handoff_binding():
    first, second, _ = SECRETS
    group = KEYS[:2]
    other = "cd" * 32
    roster = mask.roster_id(HANDOFF, group)
    left = mask.masked(first, HANDOFF, group, 0)
    right = mask.masked(second, HANDOFF, group, 0)
    assert mask.matches([left, right], 0)
    for handoff, changed in [(other, group), (HANDOFF, KEYS), (HANDOFF, KEYS[::2])]:
        assert mask.roster_id(handoff, changed) != roster
        altered = mask.masked(first, handoff, changed, 0)
        assert not mask.matches([altered, right], 0)
    with pytest.raises(ValueError, match="missing"):
        mask.masked(SECRETS[-1], HANDOFF, group, 0)


@pytest.mark.parametrize(
    "secret", [None, True, "f" * 32, b"", bytes(31), bytes(33), bytearray(32)]
)
def test_invalid_secret(secret):
    with pytest.raises(ValueError):
        mask.public(secret)
    with pytest.raises(ValueError):
        mask.masked(secret, HANDOFF, KEYS, 1)


@pytest.mark.parametrize(
    "text", [None, False, 0, b"ab" * 32, "", "A" * 64, "0" * 63, "g" * 64, HANDOFF + "\n", [], {}]
)
def test_strict_handoff_and_key_text(text):
    with pytest.raises(ValueError):
        mask.roster_id(text, KEYS)
    with pytest.raises(ValueError):
        mask.masked(SECRETS[0], text, KEYS, 1)
    with pytest.raises(ValueError):
        mask.validate_public(text)
    with pytest.raises(ValueError):
        mask.roster_id(HANDOFF, [KEYS[0], text])
    with pytest.raises(ValueError):
        mask.masked(SECRETS[0], HANDOFF, [KEYS[0], text], 1)


@pytest.mark.parametrize("x", [0, 1, 2**255 - 20, 2**255 - 19, 2**255 - 10, 2**255 + 9])
def test_small_order_or_noncanonical_public_keys(x):
    raw = x.to_bytes(32, "little").hex()
    with pytest.raises(ValueError):
        mask.validate_public(raw)
    with pytest.raises(ValueError):
        mask.roster_id(HANDOFF, [KEYS[0], raw])
    with pytest.raises(ValueError):
        mask.masked(SECRETS[0], HANDOFF, [KEYS[0], raw], 1)


@pytest.mark.parametrize(
    "keys", [None, KEYS[0], tuple(KEYS), [], KEYS[:1], KEYS + KEYS[:1], KEYS * 34]
)
def test_bad_rosters(keys):
    with pytest.raises(ValueError):
        mask.roster_id(HANDOFF, keys)
    with pytest.raises(ValueError):
        mask.masked(SECRETS[0], HANDOFF, keys, 1)


@pytest.mark.parametrize("count", [False, True, -1, 10_001, MODULUS, 1.0, "1", None])
def test_received_and_collected_bounds(count):
    with pytest.raises(ValueError):
        mask.masked(SECRETS[0], HANDOFF, KEYS, count)
    with pytest.raises(ValueError):
        mask.matches([0, 1], count)


@pytest.mark.parametrize(
    "values",
    [
        None,
        "00",
        (),
        (0, 0),
        [],
        [1],
        [0] * 101,
        [0, -1],
        [0, MODULUS],
        [0, False],
        [0, 0.0],
        [0, "0"],
    ],
)
def test_only_bounded_lists_of_residues(values):
    with pytest.raises(ValueError):
        mask.matches(values, 0)


def test_exact_modular_arithmetic_beyond_json_integer_precision():
    # Every residue fits the envelope. Their sum can exceed 2**53.
    values = [MODULUS - 1] * 99 + [116]
    assert sum(values) > 2**53
    assert mask.matches(values, 17)
    assert not mask.matches(values, 16)
    assert not mask.matches([10_000] * 100, 10_000)
    assert mask.matches([0, 0], 0)
