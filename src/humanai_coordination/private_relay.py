"""Relay signed private pickup messages from the coordinator's local directories.

The household board and each supplier exchange have distinct audiences. Only
the coordinator operates the filesystem. The relay can restart for pickup evidence.
"""

import argparse
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from . import consent, handoff, ledger, market, transport
from .cli import _configuration, _message
from .messages import Identity, message_id, verify_message
from .private_channels import (
    BATCH,
    COLLECTION,
    HOUSEHOLD,
    LATE_PUBLICATIONS,
    SHOP,
    household_fields,
    shop_fields,
)
from .private_cli import Exchange

_DECISION = ["reservation", "not-selected"]
_LATE = {*_DECISION, *LATE_PUBLICATIONS}


class _Channel:
    """One append-only directory with a fixed audience and allowed message types."""

    def __init__(self, box, supplier=None):
        self.box = box
        self.role = box.round
        self.supplier = supplier

    def _packet(self, kind, key):
        path = self.box._file(kind, key)
        signed = verify_message(_message(path), expected_sender=key)
        if signed["round_id"] != self.role.round_id or signed["kind"] != kind:
            raise ValueError("Wrong signed message for this slot.")
        return signed

    def _handoff_id(self, row=None):
        order = self._packet("reservation", self.role.coordinator)
        seller = order["recipient"]
        if seller not in self.role.suppliers or (self.supplier and seller != self.supplier):
            raise ValueError("Wrong shop for this pickup.")
        receipt = self._packet("receipt", seller)
        if row is None:
            row = self._packet("handoff", seller)
        handoff.verify(self.role, order, receipt, row)
        return message_id(row)

    def _validate(self, row):
        role = self.role
        kind = row["kind"]
        if row["round_id"] != role.round_id:
            raise ValueError("Wrong round.")
        if kind == "handoff":
            self._handoff_id(row)
            return
        if kind in SHOP:
            shop_fields(row, role)
        if kind in HOUSEHOLD:
            expected = role.coordinator if kind == "approval" else None
            if row["recipient"] != expected:
                raise ValueError("Unexpected household recipient.")
            household_fields(row)
            if kind in COLLECTION and row["payload"]["handoff_id"] != self._handoff_id():
                raise ValueError("The collection belongs to a different handoff.")
        elif kind == "request":
            market._request(role, row)
        elif kind == "quote":
            market._quote(role, self._packet("request", role.coordinator), row)
        elif kind == "reservation":
            if self.supplier and row["recipient"] != self.supplier:
                raise ValueError("Wrong shop for this order.")
            claims = consent.checked_claims(role, row)
            market._shape(claims, *role.terms, "quantity", "unit_minor", "request_id", "quote_id")
        elif kind == "not-selected":
            if row["recipient"] != self.supplier:
                raise ValueError("Wrong shop for this decision.")
            fields = market._shape(row["payload"], "quote_id")
            market._key(fields["quote_id"])
        elif kind == "receipt":
            ledger.verify_receipt(role, self._packet("reservation", role.coordinator), row)
        else:
            raise ValueError("Unknown exchange message.")

    def _publish(self, sender, raw):
        row = verify_message(raw, expected_sender=sender)
        if row["kind"] not in (SHOP if self.supplier else HOUSEHOLD):
            raise ValueError("Unexpected publication for this role.")
        self._validate(row)
        if row["kind"] not in LATE_PUBLICATIONS:
            self.role.require_open()
        self.box.send(row)
        return {"stored": message_id(row)}

    def _selection(self, action):
        market._shape(action, "kinds", "keys")
        keys, kinds = action["keys"], action["kinds"]
        if not (
            isinstance(kinds, list)
            and 1 <= len(kinds) <= 2
            and all(isinstance(k, str) for k in kinds)
            and isinstance(keys, list)
            and 1 <= len(keys) <= BATCH
            and all(isinstance(k, str) for k in keys)
            and len(keys) == len(set(keys))
        ):
            raise ValueError("Choose distinct signed message slots.")
        kind = kinds[0]
        if self.supplier:
            if keys != [self.role.coordinator] or (
                kinds != _DECISION and not (len(kinds) == 1 and kind in {"request", *_DECISION})
            ):
                raise ValueError("Read the coordinator's message for this shop.")
        else:
            if len(kinds) != 1 or kind not in self.box.allowed:
                raise ValueError("Choose one board message type.")
            if kind in HOUSEHOLD:
                if not set(keys).issubset(self.role.approval_keys):
                    raise ValueError("Expected invited household keys.")
            else:
                senders = self.role.suppliers if kind in SHOP else (self.role.coordinator,)
                if len(keys) != 1 or keys[0] not in senders:
                    raise ValueError("Choose a signed public message from a matching role.")
        return kinds, keys

    def _available(self, kinds, keys):
        messages = []
        for key in keys:
            for kind in kinds:
                try:
                    row = self._packet(kind, key)
                except FileNotFoundError:
                    continue
                self._validate(row)
                messages.append(row)
                break
        return messages

    async def __call__(self, sender, action):
        audience = (self.supplier,) if self.supplier else self.role.approval_keys
        if sender not in audience:
            raise ValueError("Wrong audience.")
        try:
            if "put" in action:
                market._shape(action, "put")
                return await asyncio.to_thread(self._publish, sender, action["put"])
            kinds, keys = self._selection(action)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 0.5
            while True:
                if kinds[0] not in _LATE:
                    self.role.require_open()
                rows = await asyncio.to_thread(self._available, kinds, keys)
                if rows or loop.time() >= deadline:
                    if kinds[0] not in _LATE:
                        self.role.require_open()
                    return {"messages": rows}
                await asyncio.sleep(0.05)
        except OSError as exc:
            raise ValueError("Check the exchange directory.") from exc


def _separate(board, store, *local):
    roots = [board.resolve(), store.resolve()]
    for directory in roots:
        if not directory.is_dir():
            raise ValueError("Create the two exchange directories before starting.")
        for path in local:
            if directory.is_relative_to(path.resolve()) or path.resolve().is_relative_to(
                directory
            ):
                raise ValueError("Keep credentials and configuration outside both exchanges.")
    if roots[0].is_relative_to(roots[1]) or roots[1].is_relative_to(roots[0]):
        raise ValueError("Choose separate household and supplier exchanges.")


@asynccontextmanager
async def serve(
    role, identity, board, store, tls, *, host="127.0.0.1", board_port=0, store_port=0
):
    """Expose two TLS listeners, both authenticated as the pinned coordinator."""
    if (
        identity.public_key != role.coordinator
        or len(role.approval_keys) < 3
        or set(role.buyers) != set(role.approval_keys)
        or not role.pool
    ):
        raise ValueError("Use the coordinator identity and full private pickup roster.")
    _separate(board, store, tls)
    for port in (board_port, store_port):
        market._integer(port, 0, 65535, "listener port")
    if board_port and board_port == store_port:
        raise ValueError("Use separate listener ports.")
    transport._host(host)
    board_channel = _Channel(Exchange(board, role, 1))
    seller = replace(role, buyers=(), pool=None)
    suppliers = {}
    for key in role.suppliers:
        directory = store / key
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.resolve() != store.resolve() / key:
            raise ValueError("Each supplier needs a separate directory.")
        suppliers[key] = _Channel(Exchange(directory, seller, 1, store=True), key)

    async def handle_shop(sender, action):
        return await suppliers[sender](sender, action)

    async with (
        transport.listen(
            role,
            identity,
            role.approval_keys,
            board_channel,
            tls,
            host=host,
            port=board_port,
            protocol="private-board",
        ) as homes,
        transport.listen(
            seller,
            identity,
            role.suppliers,
            handle_shop,
            tls,
            host=host,
            port=store_port,
            protocol="private-store",
        ) as shops,
    ):
        yield homes, shops


async def _run(args):
    _separate(args.board, args.store, args.key, args.round)
    role = market.Round.from_dict(_configuration(args.round))
    async with serve(
        role,
        Identity.load(args.key),
        args.board,
        args.store,
        args.tls,
        host=args.host,
        board_port=args.board_port,
        store_port=args.store_port,
    ) as (homes, shops):
        print(
            json.dumps({"host": args.host, "board_port": homes.port, "store_port": shops.port}),
            flush=True,
        )
        await asyncio.Future()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("round", "key", "board", "store", "tls"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--board-port", type=int, default=0)
    parser.add_argument("--store-port", type=int, default=0)
    try:
        asyncio.run(_run(parser.parse_args(argv)))
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError) as exc:
        print(f"Private relay stopped. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
