"""Durable buyer coordination and supplier agents for one agreed round."""

import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from time import time

from websockets.exceptions import WebSocketException

from . import ledger, market
from .market import _need, _quote, _read, _request, _shape
from .messages import _canonical, _open_private_file, message_id
from .transport import exchange


def _database(path):
    if not Path(path).is_file():
        try:
            os.close(_open_private_file(Path(path)))
        except FileExistsError:
            pass
    return sqlite3.connect(path, timeout=10)


class Supplier:
    """Remember aggregate signals separately from confirmed reservations."""

    def __init__(self, round_, identity, supply, path):
        if identity.public_key not in round_.suppliers or round_.buyers:
            raise ValueError("Use a supplier key and a round without buyer identities.")
        self.round = round_
        self.identity = identity
        self.supply = supply
        self.path = path

    def _record_inquiry(self, request):
        """Commit a newer aggregate or a terminal closure alongside the stock ledger."""
        if request is not None:
            _request(self.round, request)
            self.round.require_open()
        key = (self.identity.public_key, self.round.coordinator, self.round.round_id)
        with closing(_database(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            booked = ledger._round_booking(db, self.identity.public_key, self.round)
            if booked is not None:
                # A receipt takes precedence over any late close or quote attempt.
                ledger._booking(self.identity.public_key, booked)
                return
            db.execute(
                "CREATE TABLE IF NOT EXISTS inquiries ("
                "supplier TEXT, coordinator TEXT, round_id TEXT, terms TEXT, inquiry TEXT, closed INTEGER,"
                "PRIMARY KEY(supplier, coordinator, round_id))"
            )
            terms = json.dumps(self.round.to_dict())
            if request is None:
                # A close can arrive before the first request. Keep its quantity unknown.
                db.execute(
                    "INSERT INTO inquiries VALUES (?, ?, ?, ?, NULL, 1) "
                    "ON CONFLICT(supplier, coordinator, round_id) DO UPDATE SET closed=1",
                    (*key, terms),
                )
                return
            current = ledger._current_inquiry(db, self.identity.public_key, self.round)
            if current is not None:
                if message_id(current) == message_id(request):
                    return
                # The roster is fixed. Only withdrawals can revise the requested quantity.
                if request["payload"]["quantity"] >= current["payload"]["quantity"]:
                    raise ledger.Unavailable("The group has already reduced its quantity.")
            db.execute(
                "INSERT INTO inquiries VALUES (?, ?, ?, ?, ?, 0) "
                "ON CONFLICT(supplier, coordinator, round_id) DO UPDATE SET inquiry=excluded.inquiry",
                (*key, terms, json.dumps(request)),
            )

    def report(self):
        from .planning import plan

        with closing(_database(self.path)) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inquiries'"
            ).fetchone():
                rows = db.execute(
                    "SELECT terms, inquiry, closed FROM inquiries "
                    "WHERE supplier=? AND inquiry IS NOT NULL",
                    (self.identity.public_key,),
                ).fetchall()
            else:
                rows = []
        observations = [
            (market.Round.from_dict(json.loads(terms)), json.loads(inquiry), closed)
            for terms, inquiry, closed in rows
        ]
        matching = [
            (r, q, closed)
            for r, q, closed in observations
            if (r.sku, r.region, r.currency)
            == (self.supply.sku, self.supply.region, self.supply.currency)
        ]
        live = [(r, q) for r, q, closed in matching if not closed]
        report = plan(self.identity.public_key, self.supply, self.path, live)
        report["closed_unbooked_units"] = sum(
            _request(r, q)["quantity"] for r, q, closed in matching if closed
        )
        return report

    async def handle(self, sender, action):
        if sender != self.round.coordinator:
            raise ValueError("Unknown coordinator.")
        if action == {"close": self.round.round_id}:
            self._record_inquiry(None)
            return {"closed": self.round.round_id}
        if set(action) == {"request"}:
            request = action["request"]
            try:
                if request is None:
                    raise ValueError("Expected a signed aggregate request.")
                self._record_inquiry(request)
                quote = ledger.quote(self.round, self.identity, request, self.supply, self.path)
            except ledger.Unavailable:
                return {"declined": message_id(request)}
            return {"quote": quote}
        _shape(action, "request", "quote", "reservation")
        if not all(isinstance(x, dict) for x in action.values()):
            raise ValueError("Expected signed messages.")
        try:
            receipt = ledger.reserve(
                self.round,
                self.identity,
                action["request"],
                action["quote"],
                action["reservation"],
                self.supply,
                self.path,
            )
        except ledger.Unavailable:
            return {"declined": message_id(action["reservation"])}
        return {"receipt": receipt}


class _Journal:
    """Commit owner decisions and the exact outbound reservation before network I/O."""

    def __init__(self, path, round_):
        self.path = path
        agreement = json.dumps(round_.to_dict(), sort_keys=True)
        with closing(_database(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS coordination ("
                "id INTEGER PRIMARY KEY, agreement TEXT, version INTEGER, state TEXT)"
            )
            empty = dict(needs={}, approvals={}, withdrawals={}, offers={}, phase="collecting")
            db.execute(
                "INSERT OR IGNORE INTO coordination VALUES (1, ?, 0, ?)",
                (agreement, json.dumps(empty)),
            )
            if (
                db.execute("SELECT agreement FROM coordination WHERE id=1").fetchone()[0]
                != agreement
            ):
                raise ValueError("Use a separate coordinator journal for each round and roster.")

    def load(self):
        with closing(_database(self.path)) as db:
            version, raw = db.execute(
                "SELECT version, state FROM coordination WHERE id=1"
            ).fetchone()
        return version, json.loads(raw)

    def save(self, version, state):
        with closing(_database(self.path)) as db, db:
            updated = db.execute(
                "UPDATE coordination SET version=version+1, state=? WHERE id=1 AND version=?",
                (json.dumps(state), version),
            )
            if updated.rowcount != 1:
                raise ValueError("Concurrent update. Retry this action.")
        return version + 1


def _booking(round_, state):
    """Authenticate a stored packet. Approved retries can outlive a round's deadline."""
    packet = _shape(state["reservation"], "request", "quote", "reservation")
    needs = state["needs"]
    if set(needs) != set(round_.buyers) or any(k != m["sender"] for k, m in needs.items()):
        raise ValueError("The booking must account for every invited household.")
    for owner, message in state["withdrawals"].items():
        withdrawal = _read(round_, message, "withdrawal", (owner,), round_.coordinator)
        need = needs[owner]
        _need(_read(round_, need, "need", (owner,), round_.coordinator))
        if withdrawal != {"need_id": message_id(need)}:
            raise ValueError("The withdrawal does not identify the household's need.")
    members = needs.keys() - state["withdrawals"].keys()
    offers, approvals = state["offers"], state["approvals"]
    if (
        members != offers.keys()
        or members != approvals.keys()
        or any(offers[k]["recipient"] != k or approvals[k]["sender"] != k for k in members)
    ):
        raise ValueError("Expected each participating household's proposal and approval.")
    supplier, expected = market._accepted(
        round_, (needs[key] for key in members), offers.values(), approvals.values()
    )
    claims = _read(round_, packet["reservation"], "reservation", (round_.coordinator,), supplier)
    if _canonical(claims) != _canonical(expected) or any(
        message_id(packet[k]) != expected[f"{k}_id"] for k in ("request", "quote")
    ):
        raise ValueError("The supplier packet differs from the approved reservation.")
    return len(members)


def _eligible(round_, state, sender, need_id, receipt_id):
    """Limit post-pickup actions to approved households in this exact booking."""
    if (
        round_.pickup is None
        or state["phase"] != "reserved"
        or sender not in round_.buyers
        or sender not in state["approvals"]
        or sender in state["withdrawals"]
        or sender not in state["needs"]
        or message_id(state["needs"][sender]) != need_id
        or message_id(state["receipt"]) != receipt_id
    ):
        raise ValueError("This household has no matching pickup reservation.")


class Coordinator:
    """Collect a fixed invited cohort, renegotiate after withdrawals and relay receipts."""

    def __init__(self, round_, identity, routes, path):
        if identity.public_key != round_.coordinator or len(round_.buyers) < 2:
            raise ValueError("Use the agreed coordinator and at least two invited buyers.")
        if set(routes) != set(round_.suppliers):
            raise ValueError("Provide one route per pinned supplier.")
        self.round = round_
        self.identity = identity
        self.routes = routes
        self._lock = asyncio.Lock()
        self._count_booking = None
        self._count_tally = None
        self._journal = _Journal(path, round_)

    def _accept(self, state, sender, action):
        if sender not in self.round.buyers:
            raise ValueError("Unexpected buyer.")
        _shape(action, "need_id", "message")
        msg = action["message"]
        need = state["needs"].get(sender)
        if need is not None and message_id(need) != action["need_id"]:
            raise ValueError("The buyer already submitted another need.")
        if msg is None:
            if need is None:
                raise ValueError("Join this round before checking progress.")
            return
        if not isinstance(msg, dict):
            raise ValueError("Invalid action.")
        kind = msg.get("kind")
        if kind not in ("need", "approval", "withdrawal"):
            raise ValueError("Unexpected buyer action.")
        payload = _read(self.round, msg, kind, (sender,), self.round.coordinator)
        if msg in (need, state["withdrawals"].get(sender), state["approvals"].get(sender)):
            return
        self.round.require_open()
        if (
            sender in state["withdrawals"]
            or "reservation" in state
            or state["phase"] == "no_deal"
        ):
            raise ValueError("This decision is final.")
        if kind == "need":
            _need(payload)
            if need or action["need_id"] != message_id(msg):
                raise ValueError("Use exactly one need per buyer.")
            state["needs"][sender] = msg
        elif kind == "withdrawal":
            if not need or payload != {"need_id": message_id(need)}:
                raise ValueError("Expected withdrawal of this buyer's need.")
            state["withdrawals"][sender] = msg
            phase = "no_deal" if self.round.approval_keys else "collecting"
            state.update(approvals={}, offers={}, phase=phase, notified=[])
        else:
            offer = state["offers"].get(sender)
            if not offer or payload != market._approval(self.round, offer):
                raise ValueError("Approval must identify the current proposal.")
            state["approvals"][sender] = msg
        return True

    async def _ask(self, supplier, action):
        reply = await exchange(self.round, self.identity, supplier, self.routes[supplier], action)
        result = reply["payload"]["result"]
        target = action.get("reservation", action["request"])
        if result == {"declined": message_id(target)}:
            return None
        if "reservation" in action:
            _shape(result, "receipt")
            ledger.verify_receipt(self.round, target, result["receipt"])
            return result["receipt"]
        _shape(result, "quote")
        _quote(self.round, target, result["quote"])
        if result["quote"]["sender"] != supplier:
            raise ValueError("The agent returned another supplier's quote.")
        return result["quote"]

    async def _advance(self, state, version):
        phase = state["phase"]
        if phase in ("reserved", "declined", "no_deal", "expired"):
            return
        active = [n for k, n in state["needs"].items() if k not in state["withdrawals"]]
        if phase == "reserving":
            try:
                await asyncio.to_thread(_booking, self.round, state)
            except (KeyError, TypeError, AttributeError) as exc:
                raise ValueError("Expected complete signed booking evidence.") from exc
            packet = state["reservation"]
            receipt = await self._ask(packet["reservation"]["recipient"], packet)
            state.update(receipt=receipt, phase="reserved" if receipt else "declined")
        elif time() >= self.round.expires_at:
            state.update(phase="expired")
        elif len(state["needs"]) < len(self.round.buyers):
            return
        elif len(active) < 2 or sum(n["payload"]["quantity"] for n in active) > market._MAX_UNITS:
            state.update(phase="no_deal")
        elif not state["offers"]:
            request = market.request(self.round, self.identity, active)
            results = await asyncio.gather(
                *(self._ask(key, {"request": request}) for key in self.round.suppliers),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            if self._journal.load()[0] != version:
                # An owner withdrew while the suppliers were deciding. Discard stale quotes.
                return
            if time() >= self.round.expires_at:
                state.update(phase="expired")
                self._journal.save(version, state)
                return
            quotes = [result for result in results if result is not None]
            try:
                proposals = market.propose(self.round, self.identity, active, request, quotes)
            except market.NoAffordablePlan:
                state.update(phase="no_deal")
            else:
                state.update(offers={p["recipient"]: p for p in proposals}, phase="review")
        elif len(state["approvals"]) == len(active):
            reservation = market.finalize(
                self.round,
                self.identity,
                active,
                state["offers"].values(),
                state["approvals"].values(),
            )
            terms = next(iter(state["offers"].values()))["payload"]
            packet = dict(request=terms["request"], quote=terms["quote"], reservation=reservation)
            state.update(phase="reserving", reservation=packet)
            version = self._journal.save(version, state)
            await self._advance(state, version)
            return
        else:
            return
        self._journal.save(version, state)

    async def _close_inquiries(self):
        version, state = self._journal.load()
        if state["phase"] not in ("no_deal", "declined", "reserved"):
            return
        completed = set(state.get("notified", []))
        pending = set(self.routes) - completed
        if state["phase"] == "reserved":
            pending.discard(state["receipt"]["sender"])
        if not pending:
            return

        async def notify(supplier):
            try:
                reply = await exchange(
                    self.round,
                    self.identity,
                    supplier,
                    self.routes[supplier],
                    {"close": self.round.round_id},
                )
                if reply["payload"]["result"] == {"closed": self.round.round_id}:
                    completed.add(supplier)
            except (OSError, WebSocketException, ValueError):
                pass  # Retry undelivered closures on the next status check.

        await asyncio.gather(*(notify(peer) for peer in pending))
        if completed == set(state.get("notified", [])):
            return
        # Retrieval and opt-in count checks can commit while a shop is being notified.
        current, latest = self._journal.load()
        if current != version:
            if latest["phase"] != state["phase"]:
                return
            completed.update(latest.get("notified", []))
        latest["notified"] = sorted(completed)
        self._journal.save(current, latest)

    async def _collection(self, sender, action):
        """Relay a supplier's aggregate handoff only to a member of this booking."""
        from . import handoff

        _shape(action, "pickup_receipt", "need_id")
        receipt_id = action["pickup_receipt"]

        def load():
            version, state = self._journal.load()
            _eligible(self.round, state, sender, action["need_id"], receipt_id)
            saved = state.get("handoff")
            if saved is not None:
                handoff.verify(
                    self.round, state["reservation"]["reservation"], state["receipt"], saved
                )
            return version, state, saved

        _, state, saved = load()
        if saved is not None:
            return {"handoff": saved}
        supplier = state["receipt"]["sender"]
        reply = await exchange(
            self.round,
            self.identity,
            supplier,
            self.routes[supplier],
            {"pickup_receipt": receipt_id},
        )
        signed = _shape(reply["payload"]["result"], "handoff")["handoff"]
        # Another household may have received a final statement while this call was in flight.
        version, state, saved = load()
        if signed is None:
            return {"handoff": saved}
        handoff.verify(self.round, state["reservation"]["reservation"], state["receipt"], signed)
        if saved is None:
            state["handoff"] = signed
            self._journal.save(version, state)
        elif message_id(saved) != message_id(signed):
            raise ValueError("The supplier issued conflicting handoffs for one receipt.")
        return {"handoff": signed}

    async def handle(self, sender, action):
        if "pickup_receipt" in action:
            return await self._collection(sender, action)
        if "count_check" in action:
            from .count_server import respond

            # Keep TLS handshakes responsive while checking all household signatures.
            # A single writer also prevents simultaneous enrollments racing the journal.
            async with self._lock:
                return await asyncio.to_thread(respond, self, sender, action)
        # Accept and durably record the decision before yielding to any network task.
        version, state = self._journal.load()
        if self._accept(state, sender, action):
            version = self._journal.save(version, state)
        if not self._lock.locked():
            async with self._lock:
                try:
                    async with asyncio.timeout(8):
                        await self._advance(state, version)
                except (OSError, WebSocketException):
                    pass  # Retain the exact outbound reservation for the next poll.
                try:
                    async with asyncio.timeout(2):
                        await self._close_inquiries()
                except TimeoutError:
                    pass  # Closure can be retried without blocking a receipt.
        _, state = self._journal.load()
        if state["phase"] == "collecting" and len(state["needs"]) == len(self.round.buyers):
            state["phase"] = "awaiting_quotes"
        return self._response(state, sender)

    @staticmethod
    def _response(state, sender):
        if sender in state["withdrawals"]:
            return {"phase": "withdrawn", "withdrawal": state["withdrawals"][sender]}
        result = {
            "phase": state["phase"],
            "proposal": state["offers"].get(sender),
            "approval": state["approvals"].get(sender),
        }
        if state["phase"] == "reserved":
            result.update(
                reservation=state["reservation"]["reservation"], receipt=state["receipt"]
            )
        return result
