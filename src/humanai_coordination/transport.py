"""One signed exchange per authenticated WebSocket connection."""

import asyncio
import ipaddress
import os
import secrets
import ssl
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import WebSocketException

from .market import _agreement, _integer, _key, _read, _shape
from .messages import (
    MAX_MESSAGE_BYTES,
    _canonical,
    _open_private_file,
    decode_message,
    message_id,
)

_SOCKET = dict(max_size=MAX_MESSAGE_BYTES, compression=None, open_timeout=5, close_timeout=2)


def _host(host):
    try:
        return x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        if not host or not all(c.isascii() and (c.isalnum() or c in ".-") for c in host):
            raise ValueError("Choose a DNS name or IP address.") from None
        return x509.DNSName(host)


def certificate(directory, host):
    """Create a dedicated TLS key and a public certificate for private distribution."""
    subject = _host(host)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "HumanAI agent")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([subject]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    directory.mkdir(mode=0o700)
    with os.fdopen(_open_private_file(directory / "server.key"), "wb") as stream:
        stream.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    with (directory / "public.pem").open("xb") as stream:
        stream.write(cert.public_bytes(serialization.Encoding.PEM))
    return cert.fingerprint(hashes.SHA256()).hex()


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    certificate: Path | bytes

    def __post_init__(self):
        if not isinstance(self.host, str):
            raise ValueError("Expected a host name.")
        _host(self.host)
        _integer(self.port, 1, 65535, "port")

    @classmethod
    def from_dict(cls, config, root):
        _shape(config, "host", "port", "certificate")
        if not isinstance(config["certificate"], str):
            raise ValueError("Expected a certificate file.")
        return cls(config["host"], config["port"], root / config["certificate"])

    @property
    def uri(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"wss://{host}:{self.port}/v1"


def _path(round_, protocol=None):
    if protocol is not None:
        if protocol not in ("private-board", "private-store"):
            raise ValueError("Unknown private channel.")
        return "/v1/" + protocol
    if round_.pickup is not None and round_.pickup.previous_round_id is not None:
        return "/v1/pickup"
    return "/v1"


async def exchange(round_, owner, peer, endpoint, body, *, send_guard=nullcontext, protocol=None):
    """Authenticate the server and agreed terms before releasing a signed action."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if isinstance(endpoint.certificate, bytes):
        context.load_verify_locations(cadata=endpoint.certificate)
    else:
        context.load_verify_locations(cafile=str(endpoint.certificate))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    async with (
        asyncio.timeout(24),
        connect(
            endpoint.uri.removesuffix("/v1") + _path(round_, protocol),
            ssl=context,
            proxy=None,
            **_SOCKET,
        ) as ws,
    ):
        greeting = decode_message(await ws.recv())
        hello = _read(round_, greeting, "hello", (peer,), None)
        if protocol is None:
            _shape(hello, "nonce", "agreement")
        else:
            _shape(hello, "nonce", "agreement", "protocol")
            if hello["protocol"] != protocol:
                raise ValueError("The peer announced a different private channel.")
        _key(hello["nonce"])
        if hello["agreement"] != _agreement(round_, supplier=peer in round_.suppliers):
            raise ValueError("The peer has different round terms or supplier keys.")
        # A private decision can be prepared lazily, after authentication and
        # a final revision check. Release the guard before waiting for a reply.
        with send_guard():
            signed = owner.sign(
                "deliver",
                round_.round_id,
                {"hello": message_id(greeting), "action": body() if callable(body) else body},
                peer,
            )
            await ws.send(_canonical(signed))
        reply = decode_message(await ws.recv())
        payload = _read(round_, reply, "update", (peer,), owner.public_key)
        _shape(payload, "delivery", "result")
        if payload["delivery"] != message_id(signed) or not isinstance(payload["result"], dict):
            raise ValueError("This reply belongs to a different delivery.")
        return reply


@asynccontextmanager
async def listen(
    round_,
    identity,
    peers,
    handler,
    directory,
    *,
    host="127.0.0.1",
    port=0,
    alternative=None,
    protocol=None,
):
    """Start one role. The peer proves identity on each connection, including status reads."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(directory / "public.pem", directory / "server.key")

    routes = {_path(round_, protocol): (round_, handler)}
    if alternative is not None:
        child, callback = alternative
        if protocol is not None or _path(child) == _path(round_):
            raise ValueError("Expected a separate pickup agreement.")
        routes[_path(child)] = (child, callback)

    async def accept(ws):
        try:
            async with asyncio.timeout(10):
                if ws.request.path not in routes:
                    raise ValueError("Unknown protocol.")
                active, handle = routes[ws.request.path]
                greeting = identity.sign(
                    "hello",
                    active.round_id,
                    {
                        "nonce": secrets.token_hex(32),
                        **({"protocol": protocol} if protocol else {}),
                        "agreement": _agreement(
                            active, supplier=identity.public_key in active.suppliers
                        ),
                    },
                )
                await ws.send(_canonical(greeting))
                incoming = decode_message(await ws.recv())
                delivery = _read(active, incoming, "deliver", peers, identity.public_key)
                _shape(delivery, "hello", "action")
                if delivery["hello"] != message_id(greeting) or not isinstance(
                    delivery["action"], dict
                ):
                    raise ValueError("Expected this connection's challenge.")
            result = await handle(incoming["sender"], delivery["action"])
            response = identity.sign(
                "update",
                active.round_id,
                {"delivery": message_id(incoming), "result": result},
                incoming["sender"],
            )
            await ws.send(_canonical(response))
        except (ValueError, TimeoutError):
            await ws.close(1008, "Invalid agent exchange")
        except WebSocketException:
            pass

    async with serve(
        accept,
        host,
        port,
        ssl=context,
        origins=[None],
        server_header=None,
        ssl_handshake_timeout=5,
        **_SOCKET,
    ) as server:
        yield Endpoint(host, server.sockets[0].getsockname()[1], directory / "public.pem")
