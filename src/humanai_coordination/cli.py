"""Create and review signed coordination messages on the owner's computer."""

import argparse
import errno
import json
import os
import secrets
import sqlite3
import stat
import sys
from pathlib import Path

from . import market
from .messages import (
    MAX_MESSAGE_BYTES,
    Identity,
    _open_private_file,
    _unique_object,
    decode_message,
)


def _read_bounded(path):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Choose a regular input file.")
        data = stream.read(MAX_MESSAGE_BYTES + 1)
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("An input file exceeds the JSON size limit.")
    return data


def _configuration(path):
    try:
        return json.loads(
            _read_bounded(path).decode("utf-8-sig"), object_pairs_hook=_unique_object
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Choose a bounded UTF-8 JSON configuration file.") from exc


def _message(path):
    return decode_message(_read_bounded(path))


def _messages(paths, count):
    if len(paths) > count:
        raise ValueError("Too many message files for the participating roles.")
    return [_message(path) for path in paths]


def _require_new(path):
    if os.path.lexists(path):
        raise FileExistsError(errno.EEXIST, "Choose a new output path.")
    if not path.parent.is_dir():
        raise ValueError("The output's parent directory must exist.")


def _write_message(destination, envelope):
    data = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("The signed message exceeds the JSON size limit.")
    temporary = destination.with_name(f".message-{secrets.token_hex(16)}.tmp")
    descriptor = _open_private_file(temporary)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, destination)
    finally:
        temporary.unlink()


def _write_proposals(destination, proposals):
    destination.mkdir(mode=0o700)
    published = []
    try:
        for proposal in proposals:
            path = destination / f"{proposal['recipient']}.json"
            _write_message(path, proposal)
            published.append(path)
    except BaseException:
        for path in published:
            path.unlink()
        destination.rmdir()
        raise


def _round_action(args):
    round_ = market.Round.from_dict(_configuration(args.round))
    if args.command == "check-roster":
        if not round_.approval_keys:
            raise ValueError("Supply independently verified approval_keys in the round file.")
        result = {
            "round_id": round_.round_id,
            "households": len(round_.approval_keys),
            "roster_id": round_.terms["roster_id"],
            "public_agreement": market._agreement(round_, supplier=True),
        }
        if round_.buyers:
            result["household_agreement"] = market._agreement(round_)
        return result
    if args.command == "review":
        return market.review(round_, _message(args.need), _message(args.proposal))
    if args.command == "verify-receipt":
        from .ledger import verify_receipt

        return verify_receipt(round_, _message(args.reservation), _message(args.receipt))
    _require_new(args.output)
    key = Identity.load(args.key)
    command = args.command
    if command == "need":
        envelope = market.need(
            round_,
            key,
            quantity=args.quantity,
            reference_unit_minor=args.reference_unit_minor,
            max_unit_minor=args.max_unit_minor,
        )
    elif command == "request":
        envelope = market.request(round_, key, _messages(args.needs, len(round_.buyers)))
    elif command == "quote":
        supply = market.Supply.from_dict(_configuration(args.supply))
        from .ledger import quote

        if args.ledger.resolve() == args.output.resolve():
            raise ValueError("Choose separate paths for the inventory ledger and quote.")
        envelope = quote(round_, key, _message(args.request), supply, args.ledger)
    elif command == "propose":
        proposals = market.propose(
            round_,
            key,
            _messages(args.needs, len(round_.buyers)),
            _message(args.request),
            _messages(args.quotes, len(round_.suppliers)),
        )
        _write_proposals(args.output, proposals)
        return None
    elif command == "approve":
        envelope = market.approve(
            round_,
            key,
            _message(args.need),
            _message(args.proposal),
            confirm=args.confirm,
            extra_pickup_minor=args.extra_pickup_minor,
            minimum_gain_minor=args.minimum_gain_minor,
        )
    elif command == "withdraw":
        envelope = market.withdraw(round_, key, _message(args.need))
    elif command == "finalize":
        envelope = market.finalize(
            round_,
            key,
            _messages(args.needs, len(round_.buyers)),
            _messages(args.proposals, len(round_.buyers)),
            _messages(args.decisions, 2 * len(round_.buyers)),
        )
    else:
        from . import ledger

        if args.ledger.resolve() == args.output.resolve():
            raise ValueError("Choose separate paths for the inventory ledger and receipt.")
        supply = market.Supply.from_dict(_configuration(args.supply))
        envelope = ledger.reserve(
            round_,
            key,
            _message(args.request),
            _message(args.quote),
            _message(args.reservation),
            supply,
            args.ledger,
        )
    _write_message(args.output, envelope)
    return None


def _approval_options(command):
    command.add_argument(
        "--extra-pickup-minor",
        type=int,
        default=0,
        help="private pickup expense beyond the stated share, in minor units (default 0)",
    )
    command.add_argument(
        "--minimum-gain-minor",
        type=int,
        default=1,
        help="minimum remaining saving after expenses (default 1)",
    )


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser(
        "keygen", help="create a local private key and print its public key"
    )
    keygen.add_argument("path", type=Path, help="new owner-only key file")
    demo = commands.add_parser("demo", help="run the synthetic coordination workflow locally")
    demo.add_argument(
        "directory", nargs="?", type=Path, help="new directory to keep the synthetic files"
    )

    def round_command(name, help_text, *, sign=True):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--round", type=Path, required=True, help="this role's round JSON")
        if sign:
            command.add_argument("--key", type=Path, required=True, help="local private key file")
            command.add_argument("--output", type=Path, required=True, help="new output path")
        return command

    round_command("check-roster", "print fingerprints for comparison before joining", sign=False)

    def input_files(command, *names, many=False):
        for name in names:
            command.add_argument(
                f"--{name}", type=Path, required=True, nargs="+" if many else None
            )

    need = round_command("need", "buyer signs a private need for the coordinator")
    for name in ("quantity", "reference-unit-minor", "max-unit-minor"):
        need.add_argument(f"--{name}", type=int, required=True)
    request = round_command("request", "coordinator signs a request with the group quantity")
    input_files(request, "needs", many=True)
    quote = round_command("quote", "supplier signs a volume quote for the coordinator")
    input_files(quote, "request", "supply", "ledger")
    propose = round_command("propose", "coordinator writes one private proposal per buyer")
    input_files(propose, "request")
    input_files(propose, "needs", "quotes", many=True)
    review = round_command("review", "buyer verifies their exact supplier terms", sign=False)
    input_files(review, "need", "proposal")
    approve = round_command("approve", "buyer approves the exact reviewed proposal")
    input_files(approve, "need", "proposal")
    _approval_options(approve)
    approve.add_argument("--confirm", required=True, help="proposal ID printed by review")
    withdraw = round_command("withdraw", "buyer signs a withdrawal for the coordinator")
    input_files(withdraw, "need")
    finalize = round_command("finalize", "coordinator attests to the approvals for the supplier")
    input_files(finalize, "needs", "proposals", "decisions", many=True)
    reserve = round_command("reserve", "supplier records a local stock reservation")
    input_files(reserve, "request", "quote", "reservation", "supply", "ledger")
    verify = round_command("verify-receipt", "verify a supplier's signed receipt", sign=False)
    input_files(verify, "reservation", "receipt")
    return parser


def main(argv=None):
    """Run one explicit role action and return its exit status."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "keygen":
            key = Identity.generate()
            key.save(args.path)
            print(key.public_key)
        elif args.command == "demo":
            from .demo import run_demo

            if args.directory is not None:
                _require_new(args.directory)
                args.directory.mkdir(mode=0o700)
            print(json.dumps(run_demo(args.directory), indent=2, allow_nan=False))
        else:
            result = _round_action(args)
            if result is not None:
                print(json.dumps(result, indent=2, allow_nan=False))
    except OSError as exc:
        print(f"Coordination failed. {exc.strerror or type(exc).__name__}.", file=sys.stderr)
        return 1
    except (ValueError, sqlite3.Error) as exc:
        print(f"Coordination failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
