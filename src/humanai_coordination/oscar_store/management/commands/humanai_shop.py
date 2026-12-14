"""Run a pickup agent and confirm handoffs in the existing shop database."""

import asyncio
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from humanai_coordination.alternatives import revised
from humanai_coordination.cli import _configuration, _require_new, _write_message
from humanai_coordination.market import Round, Supply
from humanai_coordination.messages import Identity
from humanai_coordination.oscar_store.supplier import OscarSupplier
from humanai_coordination.transport import listen


class Command(BaseCommand):
    help = __doc__
    requires_system_checks = []

    def add_arguments(self, parser):
        commands = parser.add_subparsers(dest="operation", required=True)
        for operation in ("serve", "plan", "finish"):
            cmd = commands.add_parser(operation)
            for name in ("round", "key", "supply"):
                cmd.add_argument("--" + name, type=Path, required=True)
            cmd.add_argument("--stockrecord", type=int, required=True)
            if operation == "serve":
                cmd.add_argument("--tls", type=Path, required=True)
                cmd.add_argument("--alternative", type=Path)
                cmd.add_argument("--bind", default="127.0.0.1")
                cmd.add_argument("--port", type=int, default=0)
            elif operation == "finish":
                cmd.add_argument(
                    "--alternative",
                    type=Path,
                    help="finish the revised pickup with its original round and agreed option",
                )
                cmd.add_argument(
                    "--confirm", required=True, help="exact signed receipt ID from plan"
                )
                cmd.add_argument(
                    "--collected",
                    type=int,
                    required=True,
                    help="final group total, zero cancels the entire pickup",
                )
                cmd.add_argument(
                    "--output", type=Path, required=True, help="new local path for signed handoff"
                )

    async def _serve(self, agent, opts, option):
        alternative = agent.alternative(option) if option is not None else None
        if not 0 <= opts["port"] <= 65535:
            raise ValueError("Choose a valid server port.")
        async with listen(
            agent.round,
            agent.identity,
            (agent.round.coordinator,),
            agent.handle,
            opts["tls"],
            host=opts["bind"],
            port=opts["port"],
            alternative=alternative,
        ) as endpoint:
            self.stdout.write(
                json.dumps({"port": endpoint.port, "public_key": agent.identity.public_key})
            )
            self.stdout.flush()
            await asyncio.Future()

    def handle(self, *args, **opts):
        try:
            round_ = Round.from_dict(_configuration(opts["round"]))
            if opts["operation"] == "finish" and opts["alternative"]:
                round_ = revised(round_, _configuration(opts["alternative"]))
            agent = OscarSupplier(
                round_,
                Identity.load(opts["key"]),
                Supply.from_dict(_configuration(opts["supply"])),
                opts["stockrecord"],
            )
            if opts["operation"] == "plan":
                return json.dumps(agent.report(), indent=2)
            if opts["operation"] == "serve":
                option = _configuration(opts["alternative"]) if opts["alternative"] else None
                if opts["alternative"] and option is None:
                    raise ValueError("Choose a valid alternative pickup.")
                agent.validate_startup(option)
                asyncio.run(self._serve(agent, opts, option))
                return
            _require_new(opts["output"])
            signed = agent.finish(confirm=opts["confirm"], collected=opts["collected"])
            try:
                _write_message(opts["output"], signed)
            except OSError as exc:
                raise CommandError(
                    "Inventory committed. Repeat the same count and receipt ID with a new output path."
                ) from exc
            return json.dumps(signed["payload"], indent=2)
        except KeyboardInterrupt:
            return
        except (OSError, ValueError, DatabaseError) as exc:
            raise CommandError(f"Shop operation failed. {exc}") from exc
