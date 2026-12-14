import hashlib
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from humanai_coordination.messages import (
    MAX_MESSAGE_BYTES,
    Identity,
    decode_message,
    message_id,
    verify_message,
)


@pytest.fixture
def agents():
    return Identity.generate(), Identity.generate()


def test_verifies_every_bound_field_and_detaches_return_value(agents):
    supplier, household = agents
    payload = {"items": [{"name": "pañales", "units": 12}], "cents": 900}
    offer = supplier.sign("offer", "diapers-december", payload, recipient=household.public_key)
    payload["items"][0]["units"] = 34
    verified = verify_message(
        decode_message(json.dumps(offer, ensure_ascii=False)),
        expected_sender=supplier.public_key,
        expected_recipient=household.public_key,
    )
    assert verified["payload"]["items"][0]["units"] == 12
    verified["payload"]["items"][0]["units"] = 1
    assert offer["payload"]["items"][0]["units"] == 12
    for change in (
        {"kind": "acceptance"},
        {"round_id": "diapers-january"},
        {"sender": household.public_key},
        {"recipient": supplier.public_key},
        {"recipient": None},
        {"payload": {"cents": 800}},
    ):
        with pytest.raises(ValueError, match="signature"):
            verify_message({**offer, **change})
    with pytest.raises(ValueError, match="trusted peer"):
        verify_message(offer, expected_sender=household.public_key)
    with pytest.raises(ValueError, match="recipient"):
        verify_message(offer, expected_recipient=supplier.public_key)


def test_canonical_message_id_is_stable_across_json_order_and_whitespace(agents):
    household, _ = agents
    first = household.sign(
        "terms", "round.1", {"second": True, "first": {"é": ["你好", -17, None]}}
    )
    second = household.sign(
        "terms", "round.1", {"first": {"é": ["你好", -17, None]}, "second": True}
    )
    assert first == second and first["recipient"] is None
    canonical = json.dumps(
        first, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    spaced = json.dumps(second, indent=4)
    assert message_id(decode_message(spaced)) == hashlib.sha256(canonical).hexdigest()
    assert message_id(first) != message_id(household.sign("terms", "round.2", first["payload"]))


def test_signature_matches_canonical_utf8_and_a_versioned_domain():
    key = Ed25519PrivateKey.from_private_bytes(b"\x19" * 32)
    message = Identity(key).sign("terms", "check", {"letter": "é"})
    unsigned = {key: value for key, value in message.items() if key != "signature"}
    body = json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert (
        message["signature"]
        == key.sign(b"humanai-coordination/message/v1\x00" + body.encode("utf-8")).hex()
    )


def nested_object(depth):
    result = {}
    for _ in range(depth):
        result = {"child": result}
    return result


@pytest.mark.parametrize(
    "payload",
    [
        {"n": 2**53},
        {"n": -(2**53)},
        {"n": 0.25},
        {"n": float("nan")},
        {"n": "é" * 2049},
        {"n": "\ud800"},
        {"n": [None] * 4096},
        {"n": ["x" * 4096] * 17},
        nested_object(14),
        {2: "not a JSON string key"},
        ["payload must be an object"],
    ],
)
def test_signing_rejects_invalid_or_oversized_payload(agents, payload):
    with pytest.raises(ValueError):
        agents[0].sign("demand", "round-1", payload)


@pytest.mark.parametrize("value", [b"\xff", b'{"x":1,"x":2}', b'{"n":1e4}', b'{"n":Infinity}'])
def test_decoder_rejects_invalid_utf8_duplicate_keys_and_noninteger_numbers(value):
    with pytest.raises(ValueError):
        decode_message(value)


def test_decoder_checks_envelope_shape_and_nested_duplicates(agents):
    message = agents[0].sign("offer", "round-1", {"item": {"units": 13}})
    encoded = json.dumps(message)
    mutated = encoded.replace('"units": 13', '"units": 1, "units": 13')
    with pytest.raises(ValueError, match="duplicate"):
        decode_message(mutated)
    with pytest.raises(ValueError, match="size limit"):
        decode_message(encoded + " " * MAX_MESSAGE_BYTES)
    for change in (
        {"version": True},
        {"version": 2},
        {"kind": "needs spaces"},
        {"round_id": "a" * 129},
        {"signature": "e" * 127},
        {"sender": "F" * 64},
        {"recipient": "key-id"},
        {"unbound_extension": "requires an explicit new version"},
    ):
        with pytest.raises(ValueError):
            decode_message(json.dumps({**message, **change}))
    fields = {key: value for key, value in message.items() if key != "recipient"}
    with pytest.raises(ValueError, match="envelope fields"):
        verify_message(fields)


def test_identity_save_load_and_retry_preserve_the_original(tmp_path, agents):
    original, other = agents
    path = tmp_path / "owner.key"
    original.save(path)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(path.read_bytes()) == 32
    assert Identity.load(path).public_key == original.public_key
    with pytest.raises(FileExistsError):
        other.save(path)
    reloaded = Identity.load(path)
    message = reloaded.sign("terms", "round-1", {"cents": 900})
    assert verify_message(message, expected_sender=original.public_key) == message
    assert list(tmp_path.iterdir()) == [path]


def test_failed_write_keeps_identity_destination_absent(tmp_path, agents, monkeypatch):
    def fail(_fd):
        raise OSError("Disk write failed")

    monkeypatch.setattr(os, "fsync", fail)
    path = tmp_path / "owner.key"
    with pytest.raises(OSError, match="Disk write failed"):
        agents[0].save(path)
    assert list(tmp_path.iterdir()) == []


def test_concurrent_identity_creation_has_exactly_one_winner(tmp_path, agents):
    path = tmp_path / "owner.key"
    ready = Barrier(2)

    def save(identity):
        ready.wait(timeout=10)
        try:
            identity.save(path)
        except FileExistsError:
            return None
        return identity.public_key

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(save, agents))
    assert set(outcomes) == {None, Identity.load(path).public_key}
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode flags")
def test_posix_load_rejects_shared_identity_permissions(tmp_path, agents):
    path = tmp_path / "owner.key"
    agents[0].save(path)
    path.chmod(0o640)
    with pytest.raises(ValueError, match="owner-only"):
        Identity.load(path)
