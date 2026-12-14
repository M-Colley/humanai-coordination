"""Run a supplier, coordinator, or household agent over authenticated WebSockets."""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path

from websockets.exceptions import WebSocketException

from .agents import Coordinator, Supplier
from .alternatives import paired
from .buyer import collection, contact
from .cli import _approval_options, _configuration, _message, _require_new, _write_message
from .market import Round, Supply, _shape
from .messages import Identity
from .transport import Endpoint, certificate, listen


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cert = commands.add_parser("cert", help="issue a 90-day server certificate for one hostname")
    cert.add_argument("directory", type=Path)
    cert.add_argument("--host", default="127.0.0.1")
    for name in (
        "supplier",
        "coordinator",
        "plan",
        "join",
        "status",
        "approve",
        "withdraw",
        "decline-pickup",
    ):
        cmd = commands.add_parser(name)
        files = ["round", "key"]
        if name in ("supplier", "coordinator"):
            files.append("tls")
            cmd.add_argument(
                "--alternative", type=Path, help="optional shared pickup terms after no deal"
            )
            cmd.add_argument("--bind", default="127.0.0.1")
            cmd.add_argument("--port", type=int, default=0)
        if name in ("supplier", "plan"):
            files.extend(["supply", "ledger"])
        elif name == "coordinator":
            files.extend(["routes", "journal"])
        else:
            files.append("route")
            if name == "decline-pickup":
                cmd.add_argument(
                    "--confirm", required=True, help="the exact alternative round ID"
                )
            else:
                files.append("need")
            cmd.add_argument("--proof", type=Path, help="save the signed reply to a new file")
            if name == "status":
                cmd.add_argument(
                    "--save-handoff",
                    type=Path,
                    help="fetch a supplier-signed pickup count and save it to a new file",
                )
                cmd.add_argument(
                    "--save-alternative",
                    type=Path,
                    help="save verified alternative as a new local buyer round",
                )
            if name == "approve":
                _approval_options(cmd)
                cmd.add_argument(
                    "--confirm", required=True, help="the exact proposal ID from status"
                )
        for file in files:
            cmd.add_argument(f"--{file}", type=Path, required=True)
    return parser


async def _run(args):
    if args.command == "cert":
        return {"certificate_sha256": certificate(args.directory, args.host)}
    round_ = Round.from_dict(_configuration(args.round))
    key = Identity.load(args.key)
    if args.command in ("supplier", "plan"):
        agent = Supplier(round_, key, Supply.from_dict(_configuration(args.supply)), args.ledger)
        if args.command == "plan":
            return agent.report()
        peers = (round_.coordinator,)
    elif args.command == "coordinator":
        routes = _shape(_configuration(args.routes), *round_.suppliers)
        agent = Coordinator(
            round_,
            key,
            {k: Endpoint.from_dict(v, args.routes.parent) for k, v in routes.items()},
            args.journal,
        )
        peers = round_.buyers
    else:
        if args.proof:
            _require_new(args.proof)
        if getattr(args, "save_handoff", None):
            _require_new(args.save_handoff)
            if args.save_alternative or (
                args.proof and args.proof.resolve() == args.save_handoff.resolve()
            ):
                raise ValueError("Choose a separate handoff file for an existing reservation.")
        route = Endpoint.from_dict(_configuration(args.route), args.route.parent)
        need = None if args.command == "decline-pickup" else _message(args.need)
        summary, update = await contact(
            round_,
            key,
            route,
            need,
            args.command,
            confirm=getattr(args, "confirm", None),
            extra_pickup_minor=getattr(args, "extra_pickup_minor", 0),
            minimum_gain_minor=getattr(args, "minimum_gain_minor", 1),
        )
        if getattr(args, "save_handoff", None):
            statement = await collection(round_, key, route, need, update)
            if statement is None:
                raise ValueError("The shop has not yet recorded a handoff.")
            _write_message(args.save_handoff, statement)
            summary["handoff"] = statement["payload"]
        if args.proof:
            _write_message(args.proof, update)
        if getattr(args, "save_alternative", None):
            if "alternative" not in summary:
                raise ValueError("No alternative is available for this round.")
            _require_new(args.save_alternative)
            _write_message(args.save_alternative, summary["alternative"])
        return summary
    if not 0 <= args.port <= 65535:
        raise ValueError("Choose a valid server port.")
    handler, alternative = agent.handle, None
    if args.alternative:
        handler, alternative = paired(agent, _configuration(args.alternative))
    async with listen(
        round_,
        key,
        peers,
        handler,
        args.tls,
        host=args.bind,
        port=args.port,
        alternative=alternative,
    ) as endpoint:
        print(json.dumps({"port": endpoint.port, "public_key": key.public_key}), flush=True)
        await asyncio.Future()


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        print(json.dumps(asyncio.run(_run(args)), indent=2, allow_nan=False))
    except KeyboardInterrupt:
        return 0
    except (OSError, WebSocketException, sqlite3.Error) as exc:
        print(
            f"Agent exchange failed ({type(exc).__name__}). Check status before retrying.",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        print(f"Agent exchange failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
