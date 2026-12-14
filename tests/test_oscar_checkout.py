"""Exercise Oscar's complete place_order flow in fresh Django processes.

For the row-lock race, install psycopg and set HUMANAI_TEST_POSTGRES_BIN to
a PostgreSQL bin directory. The test initializes and removes a private cluster.
"""

import os
import secrets
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory

import pytest

pytestmark = pytest.mark.skipif(find_spec("oscar") is None, reason="Requires the shop group")
PG_BIN = os.environ.get("HUMANAI_TEST_POSTGRES_BIN")


def _run(path, *args, password=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    result = subprocess.run(
        [sys.executable, Path(__file__).resolve(), *args],
        cwd=path,
        env=env,
        input=password,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


def test_checkout_transactions(tmp_path):
    _run(tmp_path, "sqlite")


@pytest.mark.skipif(not PG_BIN, reason="Set HUMANAI_TEST_POSTGRES_BIN for a private cluster")
def test_concurrent_checkout_and_pickup(tmp_path):
    """Use a loopback-only cluster. Never migrate a configured shop or service."""
    suffix = ".exe" if os.name == "nt" else ""

    def run(tool, *args):
        subprocess.run(
            [Path(PG_BIN) / (tool + suffix), *args],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=60,
        )

    with TemporaryDirectory(dir=tmp_path) as home:
        data = Path(home) / "db"
        password = secrets.token_urlsafe(32)
        auth = Path(home) / "pw"
        auth.write_text(password + "\n", encoding="utf8")
        run(
            "initdb",
            "-D",
            data,
            "--username=oscar",
            "--auth=scram-sha-256",
            f"--pwfile={auth}",
            "--encoding=UTF8",
            "--locale=C",
        )
        auth.unlink()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])
        common = ["-D", data, "-w", "-t", "30"]
        with (data / "postgresql.conf").open("a", encoding="utf8") as config:
            config.write(
                f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n"
            )
        log = Path(home) / "pg.log"
        try:
            try:
                run("pg_ctl", *common, "-l", log, "start")
            except subprocess.CalledProcessError:
                if log.is_file():
                    print(log.read_text(encoding="utf8", errors="replace"))
                raise
            _run(home, "postgres", port, password=password)
        finally:
            if (data / "postmaster.pid").exists():
                run("pg_ctl", *common, "-m", "fast", "stop")


def _basket(*items):
    from oscar.apps.partner.strategy import Selector
    from oscar.core.loading import get_model

    basket = get_model("basket", "Basket").objects.create()
    basket.strategy = Selector().strategy()
    for record, count in items:
        basket.add_product(record.product, quantity=count)
    list(basket.all_lines())  # Cache the real basket lines before stock changes.
    return basket


def _place(basket):
    from oscar.apps.checkout.calculators import OrderTotalCalculator
    from oscar.apps.shipping.methods import Free

    from humanai_coordination.oscar_store.checkout import GuardedOrderCreator

    shipping = Free()
    charge = shipping.calculate(basket)
    total = OrderTotalCalculator().calculate(basket, charge)
    return GuardedOrderCreator().place_order(basket, total, shipping, charge)


def _assert_no_orders():
    from oscar.core.loading import get_model

    for model in ("Order", "Line", "LinePrice"):
        assert not get_model("order", model).objects.exists()


def _transactions():
    from oscar.apps.order.exceptions import UnableToPlaceOrder
    from oscar.core.loading import get_model
    from test_oscar_supplier import _record, _reserve, _stock, _trade

    from humanai_coordination.messages import Identity
    from humanai_coordination.oscar_store.checkout import GuardedOrderCreator

    stock = _record()
    category = get_model("catalogue", "ProductClass").objects.create(
        name="Other", track_stock=True
    )
    extra = type(stock).objects.create(
        product=type(stock.product).objects.create(product_class=category, title="Wipes"),
        partner=stock.partner,
        partner_sku="wipes",
        price_currency="GBP",
        price="0.99",
        num_in_stock=10,
    )
    stale = _basket((stock, 29))
    multi = _basket((stock, 28), (extra, 3))
    assert "receipt" in _reserve(*_trade(Identity.generate()))
    extra.allocate(8)
    for basket in (stale, multi):
        with pytest.raises(UnableToPlaceOrder, match="Insufficient stock"):
            _place(basket)
        _assert_no_orders()
        _stock(100, 72)  # Failure on the second line also rolls back the first.
        extra.refresh_from_db()
        assert extra.num_allocated == 8

    rows = type(stock).objects.filter(pk=stock.pk)
    rows.update(num_allocated=71)
    with pytest.raises(UnableToPlaceOrder):
        _place(stale)  # The outstanding signed hold still covers 72 units.
    _assert_no_orders()
    rows.update(num_allocated=72)
    order = _place(_basket((stock, 28), (extra, 2)))
    assert order.lines.count() == 2
    _stock(100, 100)
    extra.refresh_from_db()
    assert extra.num_allocated == 10

    # An ordinary untracked item should still go through without an allocation.
    category.track_stock = False
    category.save()
    _place(_basket((extra, 1)))
    extra.refresh_from_db()
    assert extra.num_allocated == 10

    # A shop must resolve outstanding group holds before disabling tracking.
    tracked = stock.product.product_class
    tracked.track_stock = False
    tracked.save()
    with pytest.raises(UnableToPlaceOrder, match="item changed"):
        _place(_basket((_record(), 1)))
    _stock(100, 100)

    line = stale.all_lines()[0]
    line.stockrecord_id = extra.pk + 1
    with pytest.raises(UnableToPlaceOrder, match="no longer available"):
        GuardedOrderCreator().update_stock_records(line)


def _race():
    from django.db import connection, transaction
    from oscar.apps.order.exceptions import UnableToPlaceOrder
    from oscar.apps.partner.strategy import Selector
    from oscar.core.loading import get_model
    from test_oscar_supplier import _record, _reserve, _stock, _trade

    from humanai_coordination.messages import Identity

    agent, action = _trade(Identity.generate())
    basket_id = _basket((_record(), 29)).pk
    waiting = Queue()

    def checkout():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                waiting.put(cursor.fetchone()[0])
            basket = get_model("basket", "Basket").objects.get(pk=basket_id)
            basket.strategy = Selector().strategy()
            assert basket.all_lines()[0].stockrecord.net_stock_level == 100
            with pytest.raises(UnableToPlaceOrder, match="Insufficient stock"):
                _place(basket)
        finally:
            connection.close()
            waiting.put(None)  # Wake the parent if connection setup failed.

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            assert "receipt" in _reserve(agent, action)
            result = pool.submit(checkout)
            pid = waiting.get(timeout=10)
            if pid is None:
                result.result()
                pytest.fail("Missing checkout connection")
            deadline = time.monotonic() + 10
            with connection.cursor() as cursor:
                while True:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    if result.done():
                        result.result()
                        pytest.fail("Checkout finished without waiting for the pickup")
                    assert time.monotonic() < deadline, "Expected checkout to wait for the pickup"
                    time.sleep(0.02)
        result.result(timeout=10)
    _assert_no_orders()
    _stock(100, 72)
    _place(_basket((_record(), 28)))
    _stock(100, 100)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import oscar_lab
    from django.db import connection

    if sys.argv[1] == "sqlite":
        oscar_lab.create("stock.db")
        _transactions()
    else:
        oscar_lab._configure(
            {
                "ENGINE": "django.db.backends.postgresql",
                "HOST": "127.0.0.1",
                "PORT": sys.argv[2],
                "USER": "oscar",
                "PASSWORD": sys.stdin.read(),
                "NAME": "postgres",
                "OPTIONS": {"options": "-c statement_timeout=30000 -c lock_timeout=15000"},
            }
        )
        with connection.cursor() as cursor:
            cursor.execute("SHOW data_directory")
            if Path(cursor.fetchone()[0]).resolve() != Path("db").resolve():
                raise RuntimeError("Expected a dedicated temporary PostgreSQL cluster.")
        oscar_lab._seed(100)
        _race()
    connection.close()
