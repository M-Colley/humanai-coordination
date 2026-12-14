"""Tie an aggregate pickup to a protected Oscar stock record."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [("partner", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="GroupPickup",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("supplier", models.CharField(max_length=64)),
                ("round_id", models.CharField(max_length=64)),
                ("agreement", models.JSONField()),
                ("inquiry", models.JSONField(null=True)),
                ("closed", models.BooleanField(default=False)),
                ("reservation", models.JSONField(null=True)),
                ("receipt", models.JSONField(null=True)),
                ("handoff", models.JSONField(null=True)),
                (
                    "stockrecord",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="partner.stockrecord"
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("supplier", "round_id"), name="unique_supplier_pickup"
                    )
                ]
            },
        ),
    ]
