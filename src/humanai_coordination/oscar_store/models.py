"""Persist the public side of one supplier's pickup alongside the Oscar stock record."""

from django.db import models


class GroupPickup(models.Model):
    id = models.BigAutoField(primary_key=True)
    stockrecord = models.ForeignKey("partner.StockRecord", on_delete=models.PROTECT)
    supplier = models.CharField(max_length=64)
    round_id = models.CharField(max_length=64)
    agreement = models.JSONField()
    inquiry = models.JSONField(null=True)
    closed = models.BooleanField(default=False)
    reservation = models.JSONField(null=True)
    receipt = models.JSONField(null=True)
    handoff = models.JSONField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("supplier", "round_id"), name="unique_supplier_pickup"
            )
        ]
