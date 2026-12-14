"""Check Oscar's real allocations, transactions and retries in isolated Django processes."""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest

from humanai_coordination import alternatives, handoff, market
from humanai_coordination.messages import Identity, message_id

pytestmark = pytest.mark.skipif(find_spec("oscar") is None, reason="Requires the shop group")
LAB = Path(__file__).resolve().parents[1] / "scripts" / "oscar_lab.py"
NOW = 1_740_000_000
PICKUP = NOW + 600
POLICY = market.Supply("diapers-size-4", "north", "GBP", 100, 19, 4, ((12, 26),))


def _run(path, *args):
    result = subprocess.run(
        [sys.executable, *args], cwd=path.parent, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    path = tmp_path_factory.mktemp("oscar") / "stock.db"
    _run(path, LAB, "create", "--database", path)
    return path


@pytest.mark.parametrize(
    "scenario", ["rollback", "competition", "drift", "remap", "restart", "approval"]
)
def test_pickup_transactions(scenario, database, tmp_path):
    path = tmp_path / "stock.db"
    shutil.copyfile(database, path)
    _run(path, Path(__file__).resolve(), path, scenario)
    if scenario == "restart":
        # A third process must also recover the identical completed handoff.
        _run(path, Path(__file__).resolve(), path, "consume")
        _run(path, Path(__file__).resolve(), path, "replay")
        state = json.loads(_run(path, LAB, "show", "--database", path))
        assert state["num_in_stock"] == 50 and state["num_allocated"] == 0


@pytest.mark.parametrize("collected", [0, 50, 72])
def test_management_commands(database, tmp_path, collected):
    path = tmp_path / "stock.db"
    shutil.copyfile(database, path)
    _run(path, Path(__file__).resolve(), path, "commands", str(collected))


def _command(operation, *extra, error=None):
    from django.core.management import execute_from_command_line

    options = [
        "--round",
        "round.json",
        "--supply",
        "supply.json",
        "--key",
        "supplier.key",
        "--stockrecord",
        "1",
    ]
    argv = ["manage.py", "humanai_shop", operation, *options, *extra]
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if error:
            with pytest.raises(SystemExit) as caught:
                execute_from_command_line(argv)
            assert caught.value.code == 1 and not out.getvalue()
            assert error in err.getvalue(), err.getvalue()
            return
        try:
            execute_from_command_line(argv)
        except SystemExit as exc:
            raise AssertionError(err.getvalue()) from exc
    return json.loads(out.getvalue())


def _commands(collected):
    from humanai_coordination.oscar_store.management.commands import humanai_shop
    from humanai_coordination.oscar_store.models import GroupPickup

    seller = Identity.generate()
    agent, action = _trade(seller)
    receipt = _reserve(agent, action)["receipt"]
    seller.save(Path("supplier.key"))
    Path("round.json").write_text(json.dumps(agent.round.to_dict()), encoding="utf8")
    config = asdict(POLICY)
    config["tiers"] = [{"minimum_quantity": n, "unit_minor": p} for n, p in POLICY.tiers]
    Path("supply.json").write_text(json.dumps(config), encoding="utf8")
    before = _command("plan")
    confirm = before["pickups"][0]["receipt_id"]
    assert confirm == message_id(receipt)
    assert before["group_units"]["held"] == 72 and before["available_for_groups"] == 28

    def finish(name, *, receipt_id=confirm, error=None):
        return _command(
            "finish",
            "--confirm",
            receipt_id,
            "--collected",
            str(collected),
            "--output",
            name,
            error=error,
        )

    output = Path("handoff.json")
    finish(output.name, receipt_id="0" * 64, error="exact reservation receipt")
    assert not output.exists()
    existing = Path("existing.json")
    existing.write_bytes(b"keep")
    finish(existing.name, error="new output path")
    assert existing.read_bytes() == b"keep"
    assert _command("plan") == before
    _stock(100, 72)

    committed = None
    if collected == 50:
        # Simulate loss of the response after the database transaction commits.
        with patch.object(humanai_shop, "_write_message", side_effect=OSError("No space")):
            finish("failed.json", error="Inventory committed")
        assert not Path("failed.json").exists()
        _stock(50, 0)
        committed = GroupPickup.objects.get().handoff
        assert committed is not None

    summary = finish(output.name)
    signed = json.loads(output.read_bytes())
    assert summary == handoff.verify(agent.round, action["reservation"], receipt, signed)
    assert (summary["collected"], summary["released"]) == (collected, 72 - collected)
    assert signed == GroupPickup.objects.get().handoff
    if committed is not None:
        assert signed == committed
    after = _command("plan")
    assert (
        after["pickups"][0]["status"]
        == {0: "cancelled", 50: "partial", 72: "collected"}[collected]
    )
    assert after["group_units"] == dict(
        open=0, held=0, collected=collected, released=72 - collected
    )
    assert after["available_for_groups"] == 100 - collected
    assert finish("again.json") == summary
    assert Path("again.json").read_bytes() == output.read_bytes()
    assert _command("plan") == after
    _stock(100 - collected, 0)


def _parent(agent):
    from humanai_coordination.oscar_store.supplier import OscarSupplier

    original = replace(
        agent.round,
        round_id=agent.round.pickup.previous_round_id,
        pickup=replace(agent.round.pickup, previous_round_id=None),
    )
    return OscarSupplier(original, agent.identity, POLICY, 1)


def _trade(
    seller, round_id="round-1", *, previous=None, coordinator=None, policy=POLICY, certified=False
):
    """Ask the real shop for a quote, then gather signed approvals for 72 units."""
    from humanai_coordination.oscar_store.supplier import OscarSupplier

    coordinator = coordinator or Identity.generate()
    buyers = (Identity.generate(), Identity.generate(), Identity.generate())
    group = market.Round(
        round_id,
        POLICY.sku,
        POLICY.region,
        POLICY.currency,
        NOW + 300,
        coordinator.public_key,
        tuple(b.public_key for b in buyers),
        (seller.public_key,),
        market.Pickup("market", PICKUP, PICKUP + 3600, 1, previous),
    )
    if certified:
        group = replace(group, approval_keys=tuple(sorted(group.buyers)))
    agent = OscarSupplier(replace(group, buyers=()), seller, policy, 1)
    if previous:
        _parent(agent).respond(group.coordinator, {"close": previous}, now=NOW)
    needs = [
        market.need(
            group, buyer, quantity=units, reference_unit_minor=29, max_unit_minor=28, now=NOW
        )
        for buyer, units in zip(buyers, (24, 18, 30), strict=True)
    ]
    request = market.request(group, coordinator, needs, now=NOW)
    quote = agent.respond(group.coordinator, {"request": request}, now=NOW)["quote"]
    proposals = market.propose(group, coordinator, needs, request, [quote], now=NOW)
    approvals = [
        market.approve(group, buyer, need, offer, confirm=message_id(offer), now=NOW)
        for buyer, need, offer in zip(buyers, needs, proposals, strict=True)
    ]
    reservation = market.finalize(group, coordinator, needs, proposals, approvals, now=NOW)
    return agent, dict(request=request, quote=quote, reservation=reservation)


def _reserve(agent, action, now=NOW):
    return agent.respond(agent.round.coordinator, action, now=now)


def _record():
    from oscar.core.loading import get_model

    return get_model("partner", "StockRecord").objects.get(pk=1)


def _stock(physical, allocated):
    record = _record()
    assert (record.num_in_stock, record.num_allocated) == (physical, allocated)
    assert record.net_stock_level == physical - allocated


def _approval():
    from humanai_coordination.oscar_store.models import GroupPickup
    from humanai_coordination.oscar_store.supplier import OscarSupplier

    coordinator, seller = Identity.generate(), Identity.generate()
    penny = replace(POLICY, unit_cost_minor=0, minimum_margin_minor=1, tiers=((12, 1),))
    legacy, action = _trade(seller, "penny", coordinator=coordinator, policy=penny)
    malformed = coordinator.sign(
        "reservation",
        "penny",
        {**action["reservation"]["payload"], "unit_minor": True},
        seller.public_key,
    )
    with pytest.raises(ValueError):
        _reserve(legacy, {**action, "reservation": malformed})
    _stock(100, 0)
    receipt = _reserve(legacy, action)["receipt"]
    _stock(100, 72)
    legacy.finish(confirm=message_id(receipt), collected=0, now=NOW)
    _stock(100, 0)

    agent, action = _trade(
        seller, "certified", coordinator=coordinator, certified=True, previous="original"
    )
    substituted = (*agent.round.approval_keys[1:], Identity.generate().public_key)
    for keys in ((), substituted):
        changed = replace(agent.round, round_id="changed", approval_keys=keys)
        downgrade = OscarSupplier(changed, seller, POLICY, 1)
        with pytest.raises(ValueError, match="previous pickup"):
            downgrade.respond(changed.coordinator, {"close": changed.round_id}, now=NOW)

    order = action["reservation"]
    stripped = dict(order["payload"])
    del stripped["consent"]
    invalid = coordinator.sign("reservation", agent.round.round_id, stripped, seller.public_key)
    with pytest.raises(ValueError):
        _reserve(agent, {**action, "reservation": invalid})
    _stock(100, 0)
    receipt = _reserve(agent, action)["receipt"]
    assert "consent" not in receipt["payload"]
    assert receipt["payload"]["roster_id"] == agent.round.terms["roster_id"]
    assert _reserve(agent, action, now=PICKUP) == {"receipt": receipt}
    _stock(100, 72)

    # Re-sign both documents without the owners' evidence and simulate a stored replacement.
    reissued = seller.sign(
        "receipt",
        agent.round.round_id,
        {**stripped, "reservation_id": message_id(invalid)},
        agent.round.coordinator,
    )
    rows = GroupPickup.objects.filter(round_id=agent.round.round_id)
    rows.update(reservation=invalid, receipt=reissued)
    with pytest.raises(ValueError):
        agent.report(now=PICKUP)
    with pytest.raises(ValueError):
        agent.finish(confirm=message_id(reissued), collected=72, now=PICKUP)
    _stock(100, 72)
    rows.update(reservation=order, receipt=receipt)
    agent.finish(confirm=message_id(receipt), collected=66, now=PICKUP)
    _stock(34, 0)


def _rollback():
    agent, action = _trade(Identity.generate())
    cls = type(_record())

    def fail_allocation(record, quantity):
        allocate(record, quantity)
        _stock(100, 72)
        raise RuntimeError("Interrupted after allocation")

    allocate = cls.allocate
    with (
        patch.object(cls, "allocate", fail_allocation),
        pytest.raises(RuntimeError, match="after allocation"),
    ):
        _reserve(agent, action)
    _stock(100, 0)
    assert agent.report(now=NOW)["group_units"]["open"] == 72
    receipt = _reserve(agent, action)["receipt"]
    confirm = message_id(receipt)

    def fail_release(record, quantity):
        assert quantity == 22
        _stock(50, 22)
        raise RuntimeError("Interrupted before release")

    with (
        patch.object(cls, "cancel_allocation", fail_release),
        pytest.raises(RuntimeError, match="before release"),
    ):
        agent.finish(confirm=confirm, collected=50, now=PICKUP)
    _stock(100, 72)
    assert agent.report(now=PICKUP)["group_units"]["held"] == 72
    agent.finish(confirm=confirm, collected=50, now=PICKUP)
    _stock(50, 0)
    assert agent.report(now=PICKUP)["group_units"] == dict(
        open=0, held=0, collected=50, released=22
    )


def _competition():
    from django.db import connection

    seller = Identity.generate()
    trades = [_trade(seller, "one"), _trade(seller, "two")]
    start = Barrier(2, timeout=15)

    def reserve(trade):
        try:
            start.wait()
            return _reserve(*trade)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, trades))
    assert sorted(next(iter(row)) for row in results) == ["declined", "receipt"]
    winner = next(i for i, r in enumerate(results) if "receipt" in r)
    held = trades[winner][0]
    _stock(100, 72)
    assert held.report(now=NOW)["open_shortfall"] == 44
    key = message_id(results[winner]["receipt"])
    notice = held.finish(confirm=key, collected=0, now=NOW + 1)
    assert held.finish(confirm=key, collected=0, now=NOW + 2) == notice
    _stock(100, 0)
    assert "receipt" in _reserve(*trades[1 - winner], now=NOW + 3)
    assert _reserve(*trades[winner], now=NOW + 4) == results[winner]
    _stock(100, 72)
    assert held.report(now=NOW + 4)["group_units"] == dict(
        open=0, held=72, collected=0, released=72
    )


def _drift():
    agent, action = _trade(Identity.generate())
    stock = type(_record()).objects.filter(pk=1)
    for field, wrong, correct in (
        ("partner_sku", "other-size", POLICY.sku),
        ("price_currency", "EUR", POLICY.currency),
    ):
        stock.update(**{field: wrong})
        with pytest.raises(ValueError, match="does not match"):
            _reserve(agent, action)
        stock.update(**{field: correct})
        _stock(100, 0)
    stock.update(num_in_stock=71)
    assert _reserve(agent, action) == {"declined": message_id(action["reservation"])}
    _stock(71, 0)
    stock.update(num_in_stock=100)
    # An unrelated Oscar checkout holds 29 units after the signed quote.
    _record().allocate(29)
    assert "declined" in _reserve(agent, action)
    _stock(100, 29)
    _record().cancel_allocation(11)
    receipt = _reserve(agent, action)["receipt"]
    _stock(100, 90)
    assert agent.report(now=NOW)["available_for_groups"] == 10
    confirm = message_id(receipt)
    # Simulate an inventory reset that left fewer holds than the signed receipt.
    stock.update(num_allocated=71)
    with pytest.raises(ValueError, match="Reconcile"):
        agent.finish(confirm=confirm, collected=72, now=PICKUP)
    _stock(100, 71)
    stock.update(num_allocated=90)
    assert _reserve(agent, action, now=PICKUP) == {"receipt": receipt}
    agent.finish(confirm=confirm, collected=72, now=PICKUP)
    _stock(28, 18)
    _record().consume_allocation(18)
    _stock(10, 0)


def _remap():
    from humanai_coordination.oscar_store.models import GroupPickup
    from humanai_coordination.oscar_store.supplier import OscarSupplier

    seller = Identity.generate()
    agent, action = _trade(seller, previous="original")
    parent = _parent(agent)
    option = alternatives.describe(agent.round)
    agent.validate_startup()
    stock = type(_record()).objects.filter(pk=1)
    stock.update(partner_sku="other-size")
    with pytest.raises(ValueError, match="does not match"):
        parent.validate_startup(option)
    stock.update(partner_sku=POLICY.sku)
    receipt = _reserve(agent, action)["receipt"]
    key = message_id(receipt)
    query = {"pickup_receipt": key}
    stock.update(partner_sku="other-size")
    agent.validate_startup()
    parent.validate_startup(option)
    with pytest.raises(ValueError, match="does not match"):
        parent.validate_startup()
    assert _reserve(agent, action, now=PICKUP) == {"receipt": receipt}
    assert _reserve(agent, query, now=PICKUP) == {"handoff": None}
    with pytest.raises(ValueError, match="does not match"):
        agent.finish(confirm=key, collected=50, now=PICKUP)
    _stock(100, 72)
    stock.update(partner_sku=POLICY.sku)
    signed = agent.finish(confirm=key, collected=50, now=PICKUP)

    for field, column, new in (
        ("sku", "partner_sku", "other-size"),
        ("currency", "price_currency", "EUR"),
    ):
        stock.update(**{column: new})
        remapped = OscarSupplier(
            replace(agent.round, **{field: new}), seller, replace(POLICY, **{field: new}), 1
        )
        report = remapped.report(now=PICKUP)
        assert report["pickups"] == []
        assert report["group_units"] == dict(open=0, held=0, collected=0, released=0)
        parent.validate_startup(option)
        assert _reserve(agent, action, now=PICKUP) == {"receipt": receipt}
        assert _reserve(agent, query, now=PICKUP) == {"handoff": signed}
        assert agent.finish(confirm=key, collected=50, now=PICKUP) == signed
        with pytest.raises(ValueError, match="different count"):
            agent.finish(confirm=key, collected=49, now=PICKUP)
        stock.update(**{column: getattr(POLICY, field)})
    _stock(50, 0)
    assert agent.report(now=PICKUP)["group_units"]["collected"] == 50
    stock.update(partner_sku="other-size")
    GroupPickup.objects.filter(round_id=agent.round.round_id).update(
        handoff={**signed, "signature": "0" * 128}
    )
    with pytest.raises(ValueError, match="signature"):
        parent.validate_startup(option)
    with pytest.raises(ValueError, match="signature"):
        _reserve(agent, query, now=PICKUP)


def _restart(path):
    seller = Identity.generate()
    seller.save(path.parent / "supplier.key")
    agent, action = _trade(seller)
    receipt = _reserve(agent, action)["receipt"]
    _stock(100, 72)
    (path.parent / "evidence.json").write_text(
        json.dumps(
            {
                "round": agent.round.to_dict(),
                "action": action,
                "receipt": receipt,
            }
        ),
        encoding="utf8",
    )


def _recover(path, replay):
    from humanai_coordination.oscar_store.supplier import OscarSupplier

    evidence = json.loads((path.parent / "evidence.json").read_text(encoding="utf8"))
    role = market.Round.from_dict(evidence["round"])
    seller = Identity.load(path.parent / "supplier.key")
    agent = OscarSupplier(role, seller, POLICY, 1)
    receipt = evidence["receipt"]
    action = evidence["action"]
    _stock(*((50, 0) if replay else (100, 72)))
    assert _reserve(agent, action, now=PICKUP + 600) == {"receipt": receipt}
    confirm = message_id(receipt)
    now = PICKUP + 7200 if replay else PICKUP + 600
    signed = agent.finish(confirm=confirm, collected=50, now=now)
    summary = handoff.verify(role, action["reservation"], receipt, signed, now=now)
    assert summary["released"] == 22 and summary["collected"] == 50
    saved = path.parent / "handoff.json"
    if replay:
        assert signed == json.loads(saved.read_text(encoding="utf8"))
        with pytest.raises(ValueError, match="different count"):
            agent.finish(confirm=confirm, collected=49, now=now)
    else:
        saved.write_text(json.dumps(signed), encoding="utf8")
    _stock(50, 0)


if __name__ == "__main__":
    sys.path.insert(0, str(LAB.parent))
    import oscar_lab

    path = Path(sys.argv[1])
    oscar_lab.setup(path)
    scenario = sys.argv[2]
    if scenario == "commands":
        _commands(int(sys.argv[3]))
    elif scenario == "restart":
        _restart(path)
    elif scenario in ("consume", "replay"):
        _recover(path, scenario == "replay")
    else:
        {
            "rollback": _rollback,
            "competition": _competition,
            "drift": _drift,
            "remap": _remap,
            "approval": _approval,
        }[scenario]()
