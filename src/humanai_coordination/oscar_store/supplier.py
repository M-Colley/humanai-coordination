"""Use one shop transaction for group stock, receipts and terminal pickup reports."""

from time import time

from asgiref.sync import sync_to_async
from django.db import close_old_connections, connection, router, transaction
from oscar.core.loading import get_model

from .. import handoff, ledger, market
from ..alternatives import revised
from ..messages import message_id
from .models import GroupPickup


def _booking(row):
    if row.receipt is None or row.reservation is None or row.inquiry is None:
        raise ValueError("The shop booking lacks signed evidence.")
    round_ = market.Round.from_dict(row.agreement)
    terms = ledger.verify_receipt(round_, row.reservation, row.receipt)
    request = market._request(round_, row.inquiry)
    if (
        round_.round_id != row.round_id
        or row.receipt["sender"] != row.supplier
        or terms["request_id"] != message_id(row.inquiry)
        or terms["quantity"] != request["quantity"]
    ):
        raise ValueError("The stored pickup and its receipt disagree.")
    return terms


def _pending(stock):
    active = GroupPickup.objects.filter(
        stockrecord=stock, receipt__isnull=False, handoff__isnull=True
    )
    return sum(_booking(row)["quantity"] for row in active.iterator())


def _require_locking():
    model = get_model("partner", "StockRecord")
    if any(
        router.db_for_write(cls) != "default" or router.db_for_read(cls) != "default"
        for cls in (GroupPickup, model)
    ):
        raise ValueError("Use one default shop database for pickups and stock.")
    if not connection.features.has_select_for_update and not (
        connection.vendor == "sqlite"
        and connection.settings_dict["OPTIONS"].get("transaction_mode") == "IMMEDIATE"
    ):
        raise ValueError("Use row locking or SQLite with transaction_mode IMMEDIATE.")
    return model


def _locked_stock(stockrecord_id):
    model = _require_locking()
    try:
        return model.objects.select_for_update().get(pk=stockrecord_id)
    except model.DoesNotExist as exc:
        raise ValueError("Unknown Oscar stock record.") from exc


def _check_stock(stock, round_):
    if stock.partner_sku != round_.sku or stock.price_currency != round_.currency:
        raise ValueError("The stock record does not match the agreed item and currency.")
    if (
        not stock.can_track_allocations
        or stock.num_in_stock is None
        or (stock.num_allocated or 0) < 0
    ):
        raise ValueError("Use a tracked product with a known count and valid allocations.")


def _assert_stock(stock, physical, held):
    stock.refresh_from_db(fields=["num_in_stock", "num_allocated"])
    if (stock.num_in_stock, stock.num_allocated or 0) != (physical, held):
        raise ValueError("Unexpected inventory movement. Reconcile shop allocations.")


class OscarSupplier:
    """Receive authenticated aggregate requests from the agreed coordinator."""

    def __init__(self, round_, identity, supply, stockrecord_id):
        if round_.pickup is None or round_.buyers or identity.public_key not in round_.suppliers:
            raise ValueError("Use an agreed supplier pickup round with an empty buyer list.")
        if ledger._stock_bucket(identity.public_key, round_) != ledger._stock_bucket(
            identity.public_key, supply
        ):
            raise ValueError("Match the policy to the pickup item, region and currency.")
        self.round = round_
        self.identity = identity
        self.supply = supply
        self.stockrecord_id = market._integer(
            stockrecord_id, 1, 2**63 - 1, "Oscar stock record ID"
        )

    def _alternative(self, option):
        return self.__class__(
            revised(self.round, option), self.identity, self.supply, self.stockrecord_id
        )

    def alternative(self, option):
        child = self._alternative(option)
        return child.round, child.handle

    @transaction.atomic
    def validate_startup(self, option=None):
        """Permit recovery of a signed booking even after the shop reassigns the SKU."""
        stock = _locked_stock(self.stockrecord_id)
        roles = (self,) if option is None else (self, self._alternative(option))
        for agent in roles:
            if GroupPickup.objects.filter(
                supplier=self.identity.public_key,
                round_id=agent.round.round_id,
                receipt__isnull=False,
            ).exists():
                row = agent._row(stock)
                _booking(row)
                if row.handoff is not None:
                    handoff.verify(agent.round, row.reservation, row.receipt, row.handoff)
                return
        _check_stock(stock, self.round)
        self._available(stock)

    def _row(self, stock, create=False):
        rows = GroupPickup.objects.select_for_update()
        key = {"supplier": self.identity.public_key, "round_id": self.round.round_id}
        if previous := self.round.pickup.previous_round_id:
            prior = rows.filter(
                supplier=self.identity.public_key,
                round_id=previous,
                stockrecord=stock,
                closed=True,
                receipt__isnull=True,
            ).first()
            if prior is None:
                raise ValueError("The first pickup must close without a booking.")
            parent = market.Round.from_dict(prior.agreement)
            if (
                parent.coordinator != self.round.coordinator
                or parent.suppliers != self.round.suppliers
                or parent.approval_keys != self.round.approval_keys
                or parent.region != self.round.region
                or parent.sku != self.round.sku
                or parent.currency != self.round.currency
                or parent.pickup is None
                or parent.pickup.previous_round_id is not None
            ):
                raise ValueError("The previous pickup belongs to another agreement.")
        row = rows.filter(**key).first()
        if row is None and create:
            return GroupPickup.objects.create(
                **key, stockrecord=stock, agreement=self.round.to_dict()
            )
        if row is None or row.stockrecord_id != stock.pk or row.agreement != self.round.to_dict():
            raise ValueError("Choose the exact stored pickup and mapped stock record.")
        return row

    def _available(self, stock):
        pending = _pending(stock)
        if pending > (stock.num_allocated or 0):
            raise ValueError("Shop allocations fell below signed holds. Reconcile inventory.")
        return max(0, min(self.supply.stock - pending, stock.net_stock_level))

    def _offer(self, row, stock, request, now):
        terms = market._request(self.round, request)
        self.round.require_open(now)
        decline = {"declined": message_id(request)}
        if row.closed or row.receipt is not None:
            return decline
        if row.inquiry is not None:
            prior = market._request(self.round, row.inquiry)
            if row.inquiry != request and terms["quantity"] >= prior["quantity"]:
                return decline
        row.inquiry = request
        row.save(update_fields=["inquiry"])
        if self._available(stock) < terms["quantity"]:
            return decline
        try:
            quote = market.quote(self.round, self.identity, request, self.supply, now=now)
        except ValueError:
            return decline
        return {"quote": quote}

    def _reserve(self, row, stock, action, now):
        market._shape(action, "request", "quote", "reservation")
        if not all(isinstance(value, dict) for value in action.values()):
            raise ValueError("Expected three signed messages.")
        claims = ledger._validated_reservation(
            self.round, self.identity, action["request"], action["quote"], action["reservation"]
        )
        request_id = message_id(action["reservation"])
        declined = {"declined": request_id}
        if row.receipt is not None:
            _booking(row)
            return (
                {"receipt": row.receipt} if row.reservation == action["reservation"] else declined
            )
        _check_stock(stock, self.round)
        if row.closed or row.inquiry != action["request"]:
            return declined
        quantity = claims["quantity"]
        try:
            self.round.require_open(now)
            price = self.supply.price(self.round, quantity)
        except ValueError:
            return declined
        if price != claims["unit_minor"] or self._available(stock) < quantity:
            return declined
        physical, held = stock.num_in_stock, stock.num_allocated or 0
        stock.allocate(quantity)
        _assert_stock(stock, physical, held + quantity)
        row.reservation = action["reservation"]
        row.receipt = market._sign(
            self.round,
            self.identity,
            self.round.suppliers,
            "receipt",
            {"reservation_id": request_id, **claims},
            self.round.coordinator,
        )
        row.save(update_fields=["reservation", "receipt"])
        return {"receipt": row.receipt}

    @transaction.atomic
    def respond(self, sender, action, *, now=None):
        """Serialize a delivery with other reservations against the same physical inventory."""
        if sender != self.round.coordinator or not isinstance(action, dict):
            raise ValueError("Expected the agreed coordinator.")
        stock = _locked_stock(self.stockrecord_id)
        if set(action) == {"pickup_receipt"}:
            row = self._row(stock)
            _booking(row)
            if action["pickup_receipt"] != message_id(row.receipt):
                raise ValueError("Request the booked supplier receipt.")
            if row.handoff is not None:
                handoff.verify(self.round, row.reservation, row.receipt, row.handoff, now=now)
            return {"handoff": row.handoff}
        if action == {"close": self.round.round_id}:
            _check_stock(stock, self.round)
            row = self._row(stock, create=True)
            if row.receipt is None:
                row.closed = True
                row.save(update_fields=["closed"])
            return {"closed": self.round.round_id}
        if set(action) == {"request"}:
            _check_stock(stock, self.round)
            return self._offer(self._row(stock, create=True), stock, action["request"], now)
        return self._reserve(self._row(stock), stock, action, now)

    @sync_to_async(thread_sensitive=True)
    def handle(self, sender, action):
        """Run synchronous shop transactions on a Django worker outside the server loop."""
        close_old_connections()
        try:
            return self.respond(sender, action)
        finally:
            close_old_connections()

    @transaction.atomic
    def finish(self, *, confirm, collected, now=None):
        """Consume the final collected quantity and release the rest exactly once."""
        stock = _locked_stock(self.stockrecord_id)
        row = self._row(stock)
        terms = _booking(row)
        if confirm != message_id(row.receipt):
            raise ValueError("Confirm the exact reservation receipt ID.")
        market._integer(collected, 0, terms["quantity"], "final collected quantity")
        if row.handoff is not None:
            prior = handoff.verify(self.round, row.reservation, row.receipt, row.handoff, now=now)
            if prior["collected"] != collected:
                raise ValueError("This pickup already closed with a different count.")
            return row.handoff
        _check_stock(stock, self.round)
        self._available(stock)
        physical, held = stock.num_in_stock, stock.num_allocated or 0
        if collected > physical:
            raise ValueError("Reconcile the physical stock before completing this pickup.")
        row.handoff = handoff.issue(
            self.round, self.identity, row.reservation, row.receipt, collected=collected, now=now
        )
        if collected:
            stock.consume_allocation(collected)
        released = terms["quantity"] - collected
        if released:
            stock.cancel_allocation(released)
        _assert_stock(stock, physical - collected, held - terms["quantity"])
        row.save(update_fields=["handoff"])
        return row.handoff

    @transaction.atomic
    def report(self, *, now=None):
        """Read current shop totals and signed group demand, including pickup windows."""
        stock = _locked_stock(self.stockrecord_id)
        _check_stock(stock, self.round)
        now = time() if now is None else now
        bucket = ledger._stock_bucket(self.identity.public_key, self.round)
        rows = GroupPickup.objects.filter(
            stockrecord=stock, supplier=self.identity.public_key
        ).order_by("round_id")
        pickups = []
        totals = dict(open=0, held=0, collected=0, released=0)
        for row in rows:
            config = market.Round.from_dict(row.agreement)
            if row.inquiry is None or ledger._stock_bucket(row.supplier, config) != bucket:
                continue
            units = market._request(config, row.inquiry)["quantity"]
            details = dict(round_id=row.round_id, quantity=units, pickup=config.terms["pickup"])
            if row.receipt is not None:
                terms = _booking(row)
                details.update(receipt_id=message_id(row.receipt), unit_minor=terms["unit_minor"])
                if row.handoff is not None:
                    final = handoff.verify(
                        config, row.reservation, row.receipt, row.handoff, now=now
                    )
                    status = "collected" if final["collected"] else "cancelled"
                    if final["collected"] and final["released"]:
                        status = "partial"
                    details.update(final, status=status)
                    for key in ("collected", "released"):
                        totals[key] += final[key]
                else:
                    details["status"] = "held"
                    totals["held"] += units
            elif row.closed:
                details["status"] = "closed"
            elif now >= config.expires_at:
                details["status"] = "expired"
            else:
                details["status"] = "open"
                totals["open"] += units
            pickups.append(details)
        available = self._available(stock)
        return {
            "stockrecord_id": stock.pk,
            "sku": self.round.sku,
            "region": self.round.region,
            "currency": self.round.currency,
            "on_hand": stock.num_in_stock,
            "allocated": stock.num_allocated or 0,
            "net_stock": stock.net_stock_level,
            "available_for_groups": available,
            "open_shortfall": max(0, totals["open"] - available),
            "group_units": totals,
            "pickups": pickups,
        }
