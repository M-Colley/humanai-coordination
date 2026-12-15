"""Access only signed board slots through the coordinator's authenticated relay."""

import asyncio
import ssl
from contextlib import nullcontext
from time import monotonic, sleep

from websockets.exceptions import ConnectionClosed, WebSocketException

from . import market, transport
from .messages import message_id, verify_message
from .private_channels import (
    BATCH,
    HOUSEHOLD,
    LATE_PUBLICATIONS,
    SHOP,
    household_fields,
    shop_fields,
)


class RelayExchange:
    """Synchronous adapter for the owner and supplier command-line processes.

    Construction performs no network access. Each request authenticates the
    coordinator before a signed action can be disclosed.
    """

    def __init__(self, role, identity, endpoint, timeout, *, store=False):
        key = identity.public_key
        if store:
            if key not in role.suppliers or role.buyers or role.pool:
                raise ValueError("Use a supplier key and store invitation.")
        elif role.buyers != (key,) or key not in role.approval_keys or not role.pool:
            raise ValueError("Use one invited household and its own key.")
        self.round = role
        self.owner = identity
        self.endpoint = endpoint
        self.timeout = timeout
        self.store = store
        self.protocol = "private-store" if store else "private-board"

    def _call(self, action, end, guard=nullcontext):
        async def contact():
            async with asyncio.timeout(max(0, end - monotonic())):
                response = await transport.exchange(
                    self.round,
                    self.owner,
                    self.round.coordinator,
                    self.endpoint,
                    action,
                    protocol=self.protocol,
                    send_guard=guard,
                )
                return response["payload"]["result"]

        try:
            return asyncio.run(contact())
        except ssl.SSLError:
            raise ValueError(
                "Check the relay certificate, host name and validity dates."
            ) from None
        except TimeoutError:
            raise TimeoutError("Timed out waiting for the signed relay response.") from None
        except (OSError, WebSocketException) as exc:
            if isinstance(exc, ConnectionClosed) and exc.rcvd and exc.rcvd.code == 1008:
                raise ValueError("The relay declined this role or message.") from None
            raise ConnectionError("The private relay is unavailable.") from None

    def send(self, message, *, send_guard=nullcontext):
        """Retry an interrupted response with the same inner signature and a fresh guard."""
        saved = None

        def prepare():
            nonlocal saved
            if saved is None:
                # Prepare and retain the private approval only after authenticating
                # the peer. A separate revision check guards each network send.
                if callable(message):
                    with send_guard():
                        raw = message()
                else:
                    raw = message
                row = verify_message(raw, expected_sender=self.owner.public_key)
                if row["kind"] not in (SHOP if self.store else HOUSEHOLD):
                    raise ValueError("That message must stay private.")
                recipient = (
                    self.round.coordinator if self.store or row["kind"] == "approval" else None
                )
                if row["round_id"] != self.round.round_id or row["recipient"] != recipient:
                    raise ValueError("Wrong round or recipient for this exchange.")
                if self.store:
                    shop_fields(row, self.round)
                else:
                    household_fields(row)
                saved = row
            if saved["kind"] not in LATE_PUBLICATIONS:
                self.round.require_open()
            return {"put": saved}

        end = monotonic() + self.timeout
        try:
            result = self._call(prepare, end, send_guard)
        except ConnectionError:
            if saved is None or monotonic() >= end:
                raise
            result = self._call(prepare, end, send_guard)
        market._shape(result, "stored")
        if saved is None or result["stored"] != message_id(saved):
            raise ValueError("The relay acknowledged a different message.")

    def _verify_slot(self, message, kinds, keys):
        row = verify_message(message)
        kind, key = row["kind"], row["sender"]
        if kind not in kinds or key not in keys or row["round_id"] != self.round.round_id:
            raise ValueError("The relay returned a different round, signer or message.")
        if self.store and (
            key != self.round.coordinator
            or kind not in {"request", "reservation", "not-selected"}
        ):
            raise ValueError("Expected a coordinator message for this store.")
        if kind in ("reservation", "not-selected"):
            if self.store and row["recipient"] != self.owner.public_key:
                raise ValueError("The coordinator addressed a different supplier.")
            if row["recipient"] not in self.round.suppliers:
                raise ValueError("Expected an invited supplier.")
        elif kind in SHOP or kind == "approval":
            if row["recipient"] != self.round.coordinator:
                raise ValueError("Expected a message to this coordinator.")
            if kind in SHOP:
                shop_fields(row, self.round)
        elif row["recipient"] is not None:
            raise ValueError("Expected a shared message.")
        if kind in HOUSEHOLD:
            household_fields(row)
        return row

    def _wait(self, kinds, keys, *, closed_ok=False):
        end = monotonic() + self.timeout
        rows = {}
        while len(rows) < len(keys):
            if not closed_ok:
                self.round.require_open()
            if monotonic() >= end:
                raise TimeoutError(
                    "A participant did not respond. Check the round before retrying."
                )
            pending = [k for k in keys if k not in rows][:BATCH]
            result = self._call({"kinds": list(kinds), "keys": pending}, end)
            messages = market._shape(result, "messages")["messages"]
            if not isinstance(messages, list) or len(messages) > len(pending):
                raise ValueError("Expected a bounded list of messages.")
            for item in messages:
                row = self._verify_slot(item, kinds, pending)
                key = row["sender"]
                if key in rows:
                    raise ValueError("A sender appeared twice in a reply.")
                rows[key] = row
            if not messages:
                sleep(min(0.1, max(0, end - monotonic())))
        if not closed_ok:
            self.round.require_open()
        return [rows[key] for key in keys]

    def wait(self, kinds, key, *, closed_ok=False):
        return self._wait(kinds, [key], closed_ok=closed_ok)[0]

    def read(self, kind, key, *, closed_ok=False):
        return self.wait([kind], key, closed_ok=closed_ok)

    def households(self, kind, *, closed_ok=False):
        return self._wait([kind], self.round.approval_keys, closed_ok=closed_ok)
