"""Exercise the local Oscar shop in fresh processes without configuring Django in pytest."""

import json
import sqlite3
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(find_spec("oscar") is None, reason="Requires the shop group")
LAB = Path(__file__).resolve().parents[1] / "scripts" / "oscar_lab.py"


def run_shop(path, command, *args, error=False):
    completed = subprocess.run(
        [sys.executable, LAB, command, "--database", path, *args],
        cwd=path.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if error:
        assert completed.returncode == 1, completed.stderr
        assert not completed.stdout and "Traceback" not in completed.stderr
        return completed.stderr
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_migrate_and_open_same_tracked_stock_after_restart(tmp_path):
    path = tmp_path / "shop.db"
    created = run_shop(path, "create", "--stock", "73")
    assert created["stockrecord_id"] > 0
    assert created == {
        "stockrecord_id": created["stockrecord_id"],
        "partner_sku": "diapers-size-4",
        "price_currency": "GBP",
        "num_in_stock": 73,
        "num_allocated": 0,
        "net_stock_level": 73,
        "tracked": True,
    }
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM oscar_store_grouppickup").fetchone() == (0,)
    finally:
        db.close()
    before = path.read_bytes()
    assert run_shop(path, "show") == created
    plan = subprocess.run(
        [sys.executable, LAB, "shop", "--database", path, "plan", "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert plan.returncode == 0, plan.stderr
    assert "--stockrecord" in plan.stdout and "--supply" in plan.stdout
    assert path.read_bytes() == before


def test_refuse_existing_or_missing_database_without_writing(tmp_path):
    path = tmp_path / "shop.db"
    run_shop(path, "show", error=True)
    assert not path.exists()
    run_shop(path, "create", "--stock", "-1", error=True)
    assert not path.exists()
    path.write_bytes(b"existing project")
    run_shop(path, "create", error=True)
    assert path.read_bytes() == b"existing project"


def test_only_lab_databases_reach_shop_commands(tmp_path):
    path = tmp_path / "unrelated.sqlite"
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE protected (id INTEGER)")
    finally:
        db.close()
    before = path.read_bytes()
    assert "Oscar lab" in run_shop(path, "shop", "--help", error=True)
    assert path.read_bytes() == before
