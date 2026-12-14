"""Opt-in allocation policy for shops sharing inventory with group pickups."""

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from oscar.apps.order.utils import OrderCreator
from oscar.core.loading import get_class

from .supplier import _assert_stock, _pending, _require_locking

UnableToPlaceOrder = get_class("order.exceptions", "UnableToPlaceOrder")


class GuardedOrderCreator(OrderCreator):
    """Recheck each allocation in Oscar's order transaction, including ordinary orders.

    Expose this class as OrderCreator in the shop's registered order.utils module.
    Capture payment after the order commits or handle failed orders in the payment flow.
    """

    @transaction.atomic
    def update_stock_records(self, line):
        try:
            model = _require_locking()
            stock = model.objects.select_for_update().get(pk=line.stockrecord_id)
            pending = _pending(stock)
            if (
                stock.product_id != line.product_id
                or stock.can_track_allocations != line.product.get_product_class().track_stock
                or (pending and not stock.can_track_allocations)
            ):
                raise UnableToPlaceOrder(_("An item changed. Please check your basket."))
            if not stock.can_track_allocations:
                return

            physical, held = stock.num_in_stock, stock.num_allocated or 0
            if (
                physical is None
                or not 0 < line.quantity <= stock.net_stock_level
                or held < pending
            ):
                raise UnableToPlaceOrder(_("Insufficient stock. Please check your basket."))

            # Oscar's default hook allocates through the stock record cached on the line.
            line.stockrecord = stock
            super().update_stock_records(line)
            _assert_stock(stock, physical, held + line.quantity)
        except ObjectDoesNotExist as exc:
            raise UnableToPlaceOrder(_("An item is no longer available.")) from exc
        except ValueError as exc:
            raise UnableToPlaceOrder(_("The shop could not verify stock.")) from exc
