"""Create or inspect a disposable Oscar shop and run its local supplier command."""

import argparse
import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

_LAB_ID = int.from_bytes(b"HAIL", "big")
_SKU = "diapers-size-4"


def _configure(database):
    import django
    from django.conf import settings
    from oscar import INSTALLED_APPS, defaults

    if settings.configured:
        raise ValueError("Start the lab in a fresh Python process.")
    # This fixture has no web server, dashboard or outgoing email.
    apps = [
        app
        for app in INSTALLED_APPS
        if "dashboard" not in app and app not in {"oscar.config.Shop", "django.contrib.admin"}
    ]
    mail = "django.core.mail.backends.locmem.EmailBackend"
    settings.configure(
        **{k: v for k, v in vars(defaults).items() if k.startswith("OSCAR_")},
        **(
            {"MAILERS": {"default": {"BACKEND": mail}}}
            if django.VERSION >= (6, 1)
            else {"EMAIL_BACKEND": mail}
        ),
        SECRET_KEY=secrets.token_urlsafe(48),
        INSTALLED_APPS=[*apps, "humanai_coordination.oscar_store"],
        HAYSTACK_CONNECTIONS={
            "default": {"ENGINE": "haystack.backends.simple_backend.SimpleEngine"}
        },
        DATABASES={"default": database},
        USE_TZ=True,
        TIME_ZONE="UTC",
        SITE_ID=1,
        DEFAULT_AUTO_FIELD="django.db.models.AutoField",
    )
    django.setup()


def _sqlite(path):
    _configure(
        {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": path,
            "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 15},
        }
    )


def setup(path):
    """Open an existing practice database, refusing unrelated SQLite files."""
    path = Path(path).absolute()
    if not path.is_file():
        raise ValueError("Choose an existing Oscar lab database.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA application_id").fetchone()[0] != _LAB_ID:
            raise ValueError("This database was not created by the Oscar lab.")
    _sqlite(path)


def create(path, *, stock=100):
    """Migrate a fresh local store and return the tracked stock record's primary key."""
    if type(stock) is not int or not 0 <= stock <= 2**31 - 1:
        raise ValueError("Choose a nonnegative 32-bit stock count.")
    path = Path(path).absolute()
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    _sqlite(path)
    from django.db import connection

    pk = _seed(stock)
    with connection.cursor() as cursor:
        cursor.execute(f"PRAGMA application_id = {_LAB_ID}")
    return pk


def _seed(stock):
    from django.core.management import call_command
    from django.db import transaction
    from oscar.core.loading import get_model

    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic():
        category = get_model("catalogue", "ProductClass").objects.create(
            name="Household", track_stock=True
        )
        product = get_model("catalogue", "Product").objects.create(
            product_class=category, title="Diapers size 4"
        )
        partner = get_model("partner", "Partner").objects.create(name="Practice seller")
        record = get_model("partner", "StockRecord").objects.create(
            product=product,
            partner=partner,
            partner_sku=_SKU,
            price_currency="GBP",
            price="0.29",
            num_in_stock=stock,
            num_allocated=0,
        )
    return record.pk


def stock_report():
    """Read the current physical and available quantities from Oscar."""
    from oscar.core.loading import get_model

    record = get_model("partner", "StockRecord").objects.get(partner_sku=_SKU)
    return {
        "stockrecord_id": record.pk,
        "partner_sku": record.partner_sku,
        "price_currency": record.price_currency,
        "num_in_stock": record.num_in_stock,
        "num_allocated": record.num_allocated,
        "net_stock_level": record.net_stock_level,
        "tracked": record.can_track_allocations,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "show", "shop"):
        cmd = commands.add_parser(name, add_help=name != "shop", allow_abbrev=False)
        cmd.add_argument("--database", type=Path, required=True)
        if name == "create":
            cmd.add_argument("--stock", type=int, default=100)
    args, rest = parser.parse_known_args(argv)
    if rest and args.command != "shop":
        parser.error("unexpected arguments")
    try:
        if args.command == "create":
            create(args.database, stock=args.stock)
        else:
            setup(args.database)
        if args.command == "shop":
            from django.core.management import execute_from_command_line

            execute_from_command_line(["manage.py", "humanai_shop", *rest])
        else:
            print(json.dumps(stock_report()))
    except ImportError:
        print("Use uv run --locked --group shop to install the Oscar lab.", file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Could not open the Oscar lab. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
