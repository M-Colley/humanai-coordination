"""Sign and verify the bounded JSON envelopes exchanged by coordination agents."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path
from typing import TypeAlias, TypedDict

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

JsonValue: TypeAlias = bool | int | str | list["JsonValue"] | dict[str, "JsonValue"] | None


class MessageBody(TypedDict):
    version: int
    kind: str
    round_id: str
    sender: str
    recipient: str | None
    payload: dict[str, JsonValue]


class Message(MessageBody):
    signature: str


MAX_MESSAGE_BYTES = 65_536
_MAX_JSON_NODES = 4096
_MAX_DEPTH = 12
_MAX_TEXT_BYTES = 4096
_MAX_INTEGER = 2**53 - 1
_KEY_BYTES = 32
_VERSION = 1
_DOMAIN = b"humanai-coordination/message/v1\x00"
_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}")
_KEY = re.compile(r"[0-9a-f]{64}")
_SIGNATURE = re.compile(r"[0-9a-f]{128}")
_FIELDS = set(Message.__annotations__)


def _text_bytes(text: str, limit: int) -> bytes:
    if len(text) > limit:
        raise ValueError("Text exceeds the message size limit.")
    try:
        encoded = text.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Message text must be valid UTF-8.") from exc
    if len(encoded) > limit:
        raise ValueError("Text exceeds the message size limit.")
    return encoded


def _integer(value: int) -> int:
    if not -_MAX_INTEGER <= value <= _MAX_INTEGER:
        raise ValueError("Message integers must be within the JSON safe integer range.")
    return value


def _copy_json(value: object, depth: int, budget: list[int]) -> JsonValue:
    budget[0] -= 1
    if depth > _MAX_DEPTH or budget[0] < 0:
        raise ValueError("Message payload is too deeply nested or has too many values.")
    if value is None or type(value) is bool:
        return value
    if type(value) is int:
        return _integer(value)
    if type(value) is str:
        budget[1] -= len(_text_bytes(value, _MAX_TEXT_BYTES))
        if budget[1] < 0:
            raise ValueError("Message payload exceeds the size limit.")
        return value
    if type(value) is list:
        return [_copy_json(item, depth + 1, budget) for item in value]
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Message object keys must be strings.")
            _copy_json(key, depth + 1, budget)
            result[key] = _copy_json(item, depth + 1, budget)
        return result
    raise ValueError("Message payload must contain JSON values without floating-point numbers.")


def _public_key(value: object) -> str:
    if type(value) is not str or _KEY.fullmatch(value) is None:
        raise ValueError("Public keys must be 64 lowercase hexadecimal characters.")
    return value


def _identifier(value: object) -> str:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(
            "Kind and round ID must be valid ASCII identifiers of up to 128 characters."
        )
    return value


def _body(kind, round_id, sender, recipient, payload) -> MessageBody:
    if type(payload) is not dict:
        raise ValueError("Message payload must be a JSON object.")
    return {
        "version": _VERSION,
        "kind": _identifier(kind),
        "round_id": _identifier(round_id),
        "sender": _public_key(sender),
        "recipient": _public_key(recipient) if recipient is not None else None,
        "payload": _copy_json(payload, 0, [_MAX_JSON_NODES, MAX_MESSAGE_BYTES]),
    }


def _canonical(message: MessageBody | Message) -> bytes:
    return _text_bytes(
        json.dumps(
            message, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ),
        MAX_MESSAGE_BYTES,
    )


def _envelope(envelope: object) -> Message:
    if type(envelope) is not dict or envelope.keys() != _FIELDS:
        raise ValueError("Message must contain exactly the signed envelope fields.")
    if type(envelope["version"]) is not int or envelope["version"] != _VERSION:
        raise ValueError("Unsupported message version.")
    signature = envelope["signature"]
    if type(signature) is not str or _SIGNATURE.fullmatch(signature) is None:
        raise ValueError("Signature must be 128 lowercase hexadecimal characters.")
    return {
        **_body(
            envelope["kind"],
            envelope["round_id"],
            envelope["sender"],
            envelope["recipient"],
            envelope["payload"],
        ),
        "signature": signature,
    }


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Message JSON contains a duplicate object key.")
        result[key] = value
    return result


def _parse_integer(text):
    if len(text) > 17:
        raise ValueError("Message integers must be within the JSON safe integer range.")
    return _integer(int(text))


def _reject_number(_text):
    raise ValueError("Message JSON does not support floating-point numbers.")


def decode_message(data: bytes | str) -> Message:
    """Read one strict UTF-8 JSON envelope. Verify it before applying its contents."""
    if type(data) is str:
        data = _text_bytes(data, MAX_MESSAGE_BYTES)
    if type(data) is not bytes or len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("Expected a UTF-8 JSON message within the size limit.")
    try:
        loaded = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_int=_parse_integer,
            parse_float=_reject_number,
            parse_constant=_reject_number,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Expected a bounded UTF-8 JSON message.") from exc
    result = _envelope(loaded)
    _canonical(result)
    return result


def verify_message(
    envelope: object, expected_sender: str | None = None, expected_recipient: str | None = None
) -> Message:
    """Verify a signature and optional pinned keys, returning a detached copy.

    A valid signature only identifies its signer. Pass the configured peer's key
    as expected_sender to authenticate a trusted peer. Check the signed kind and
    round in the calling protocol. A recipient value of None is a broadcast.
    """
    result = _envelope(envelope)
    if expected_sender is not None and result["sender"] != _public_key(expected_sender):
        raise ValueError("Message sender does not match the trusted peer.")
    if expected_recipient is not None and result["recipient"] != _public_key(expected_recipient):
        raise ValueError("Message recipient does not match this identity.")
    _canonical(result)
    body = {name: value for name, value in result.items() if name != "signature"}
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(result["sender"]))
    try:
        key.verify(bytes.fromhex(result["signature"]), _DOMAIN + _canonical(body))
    except InvalidSignature as exc:
        raise ValueError("Message signature is invalid.") from exc
    return result


def message_id(envelope: object) -> str:
    """Return the SHA-256 hex digest of the canonical verified envelope."""
    return hashlib.sha256(_canonical(verify_message(envelope))).hexdigest()


def _open_private_windows_file(path: Path) -> int:
    # Restrict access at creation, before the seed can reach an inherited ACL.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.DWORD),
            ("descriptor", ctypes.c_void_p),
            ("inherit_handle", wintypes.BOOL),
        ]

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    )
    convert.restype = wintypes.BOOL
    create_file = kernel.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(SecurityAttributes),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL

    descriptor = ctypes.c_void_p()
    # Protected DACL, full access for the Windows owner only.
    if not convert("D:P(A;;FA;;;OW)", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        generic_write, create_new, normal_file = 0x40000000, 1, 0x80
        handle = create_file(
            str(path), generic_write, 0, attributes, create_new, normal_file, None
        )
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(handle)
        raise


def _open_private_file(path: Path) -> int:
    if os.name == "nt":
        return _open_private_windows_file(path)
    return os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)


class Identity:
    """An Ed25519 signing identity. Its private seed stays in a local owner-only file."""

    def __init__(self, key: Ed25519PrivateKey):
        self._key = key

    @classmethod
    def generate(cls) -> Identity:
        """Create a fresh local signing identity."""
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> Identity:
        """Open a private seed file created by save()."""
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Identity path must be a regular file.")
            if os.name == "posix" and (info.st_mode & 0o077 or info.st_uid != os.getuid()):
                raise ValueError(
                    "Identity file must be owned by this user with owner-only access."
                )
            seed = stream.read(_KEY_BYTES + 1)
        if len(seed) != _KEY_BYTES:
            raise ValueError("Identity file must contain one Ed25519 private seed.")
        return cls(Ed25519PrivateKey.from_private_bytes(seed))

    def save(self, path: str | os.PathLike[str]) -> None:
        """Publish the seed to a new owner-only path, with no overwrite or partial file."""
        destination = Path(path).absolute()
        temporary = destination.with_name(f".identity-{secrets.token_hex(16)}.tmp")
        descriptor = _open_private_file(temporary)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(self._key.private_bytes_raw())
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, destination)
        finally:
            temporary.unlink()

    @property
    def public_key(self) -> str:
        """Return the lowercase hexadecimal Ed25519 public key."""
        return self._key.public_key().public_bytes_raw().hex()

    def sign(
        self,
        kind: str,
        round_id: str,
        payload: dict[str, JsonValue],
        recipient: str | None = None,
    ) -> Message:
        """Make one signed message. Pass None as the recipient for a broadcast."""
        body = _body(kind, round_id, self.public_key, recipient, payload)
        signature = self._key.sign(_DOMAIN + _canonical(body)).hex()
        envelope: Message = {**body, "signature": signature}
        _canonical(envelope)
        return envelope
