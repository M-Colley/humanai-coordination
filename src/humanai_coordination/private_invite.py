"""Issue a signed file for each private pickup participant or inspect one offline."""

import argparse
import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from . import market, transport
from .cli import _configuration, _message, _read_bounded, _write_proposals
from .messages import Identity, verify_message


def _cert(data, host):
    """Accept one certificate for this endpoint. Never copy private PEM content."""
    cert = x509.load_pem_x509_certificate(data)
    if (
        data.replace(b"\r\n", b"\n").strip()
        != cert.public_bytes(serialization.Encoding.PEM).strip()
    ):
        raise ValueError("Provide a single public certificate.")
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        raise ValueError("The relay certificate needs a host name.") from None
    if not isinstance(host, str) or transport._host(host) not in names:
        raise ValueError("The relay certificate uses another host name.")
    return cert


def issue(role, hub, comparison, certificate, host, board_port, store_port):
    """Bind the role, pinned certificate and public terms to the intended signer."""
    if (
        role.coordinator != hub.public_key
        or not role.pool
        or len(role.approval_keys) < 3
        or set(role.approval_keys) != set(role.buyers)
    ):
        raise ValueError("Use the pinned coordinator and full private pickup group.")
    market._integer(comparison, 2, market._MAX_UNIT_MINOR, "comparison price")
    if board_port == store_port:
        raise ValueError("Use separate ports for households and suppliers.")
    cert = _cert(certificate, host)
    public = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    rows = []
    for recipient in (*role.approval_keys, *role.suppliers):
        supplier = recipient in role.suppliers
        port = market._integer(store_port if supplier else board_port, 1, 65535, "relay port")
        invitation = (
            replace(role, buyers=(), pool=None)
            if supplier
            else replace(role, buyers=(recipient,))
        )
        fields = dict(role=invitation.to_dict(), host=host, certificate=public, port=port)
        if not supplier:
            fields["comparison_minor"] = comparison
        rows.append(hub.sign("private-invite", role.round_id, fields, recipient))
    return rows


@dataclass(frozen=True)
class Invitation:
    role: market.Round
    endpoint: transport.Endpoint
    comparison: int | None

    def review(self):
        role = self.role
        report = dict(
            channel="household" if role.buyers else "supplier",
            round=role.to_dict(),
            host=self.endpoint.host,
            port=self.endpoint.port,
            certificate_sha256=x509.load_der_x509_certificate(self.endpoint.certificate)
            .fingerprint(hashes.SHA256())
            .hex(),
            public_agreement=market._agreement(role, supplier=True),
        )
        if role.buyers:
            report.update(
                comparison_minor=self.comparison, household_agreement=market._agreement(role)
            )
        return report


def inspect(raw, coordinator, recipient):
    """Require the coordinator key from an independent source. Perform no network I/O."""
    row = verify_message(
        raw, expected_sender=market._key(coordinator), expected_recipient=market._key(recipient)
    )
    if row["kind"] != "private-invite":
        raise ValueError("Expected a signed pickup invitation.")
    data = row["payload"]
    role = market.Round.from_dict(data.get("role"))
    if (
        role.coordinator != coordinator
        or role.round_id != row["round_id"]
        or len(role.approval_keys) < 3
        or not role.pickup
        or role.pickup.handoffs != 1
    ):
        raise ValueError("The signed invitation has inconsistent terms.")
    fields = ("role", "host", "certificate", "port")
    if recipient in role.suppliers:
        market._shape(data, *fields)
        if role.buyers or role.pool:
            raise ValueError("A supplier invitation contains household terms.")
        comparison = None
    elif role.buyers == (recipient,) and role.pool and recipient in role.approval_keys:
        market._shape(data, *fields, "comparison_minor")
        comparison = market._integer(
            data["comparison_minor"], 2, market._MAX_UNIT_MINOR, "comparison price"
        )
    else:
        raise ValueError("The invitation is for another participant.")
    if not isinstance(data["certificate"], str) or not data["certificate"].isascii():
        raise ValueError("Expected a public certificate.")
    cert = _cert(data["certificate"].encode("ascii"), data["host"])
    endpoint = transport.Endpoint(
        data["host"], data["port"], cert.public_bytes(serialization.Encoding.DER)
    )
    return Invitation(role, endpoint, comparison)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    send = cmd.add_parser("issue", help="Create one signed invitation file per recipient")
    for field in ("key", "round", "certificate", "output"):
        send.add_argument("--" + field, type=Path, required=True)
    for field in ("board-port", "store-port", "comparison-minor"):
        send.add_argument("--" + field, type=int, required=True)
    send.add_argument("--host", required=True)
    read = cmd.add_parser("inspect", help="Review a signed invitation locally")
    read.add_argument("--key", type=Path, required=True)
    read.add_argument("--invite", type=Path, required=True)
    read.add_argument("--coordinator", required=True, help="Independently verified public key")
    args = parser.parse_args(argv)
    try:
        identity = Identity.load(args.key)
        if args.command == "issue":
            role = market.Round.from_dict(_configuration(args.round))
            invitations = issue(
                role,
                identity,
                args.comparison_minor,
                _read_bounded(args.certificate),
                args.host,
                args.board_port,
                args.store_port,
            )
            _write_proposals(args.output, invitations)
            result = dict(
                files=len(invitations),
                coordinator=identity.public_key,
                round_id=role.round_id,
                comparison_minor=args.comparison_minor,
                public_agreement=market._agreement(role, supplier=True),
                household_agreement=market._agreement(role),
            )
        else:
            result = inspect(
                _message(args.invite), args.coordinator, identity.public_key
            ).review()
        print(json.dumps(result, indent=2))
    except (OSError, ValueError) as error:
        print(f"Invitation stopped. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
