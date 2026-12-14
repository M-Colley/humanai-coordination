"""Rehearse signed buying-group coordination across separate role directories."""

import argparse
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from humanai_coordination.ledger import verify_receipt
from humanai_coordination.market import Round

_BUYER_TERMS = ((24, 31, 28), (18, 34, 29), (30, 32, 27))
_SUPPLIER_POLICIES = (
    (100, 19, 4, ((12, 29), (60, 25))),
    (80, 22, 4, ((12, 30), (60, 27))),
)
_ITEM = {"sku": "diapers-size-4", "region": "demo-pickup", "currency": "GBP"}


def _require(passed, failure):
    if not passed:
        raise ValueError(failure)


def _cli(directory, command, *arguments, error=None):
    result = subprocess.run(
        [sys.executable, "-m", "humanai_coordination.cli", command, *map(str, arguments)],
        cwd=directory,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
        check=False,
    )
    if error is None:
        _require(result.returncode == 0, f"The {command} subprocess failed.")
        return result.stdout.strip()
    _require(
        result.returncode == 1 and error in result.stderr and not result.stdout,
        f"The {command} subprocess did not reject the invalid exchange as expected.",
    )
    return None


def _new_role(directory):
    directory.mkdir(mode=0o700)
    public_key = _cli(directory, "keygen", "identity.key")
    _require(re.fullmatch(r"[0-9a-f]{64}", public_key), "A keygen result is invalid.")
    return public_key


def _signed(directory, command, output, *arguments, error=None):
    return _cli(
        directory,
        command,
        "--round",
        "round.json",
        "--key",
        "identity.key",
        "--output",
        output,
        *arguments,
        error=error,
    )


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, document):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, allow_nan=False)


def _transfer(source, inbox, name=None):
    """Hand off one signed document. Every child receives role-local filenames."""
    destination = inbox / (name or source.name)
    with destination.open("xb") as stream:
        stream.write(source.read_bytes())
    return destination.name


def _supplier_privacy(suppliers, buyers, buyer_keys, coordinator):
    buyer_seeds = [(buyer / "identity.key").read_bytes() for buyer in buyers]
    forbidden = (
        *(key.encode("ascii") for key in buyer_keys),
        *buyer_seeds,
        (coordinator / "identity.key").read_bytes(),
        b'"max_unit_minor"',
        b'"reference_unit_minor"',
        b'"savings_minor"',
        b'"need_id"',
        b'"proposal_id"',
    )
    for supplier in suppliers:
        _require(
            _json(supplier / "round.json")["buyers"] == [],
            "A supplier received the buyer roster.",
        )
        for path in supplier.iterdir():
            _require(
                not any(secret in path.read_bytes() for secret in forbidden),
                "A supplier received private buyer or coordinator material.",
            )


def verify(root):
    coordinator = root / "coordinator"
    buyers = [root / f"buyer-{number}" for number in range(1, 4)]
    suppliers = [root / f"supplier-{number}" for number in range(1, 3)]
    coordinator_key = _new_role(coordinator)
    buyer_keys = [_new_role(buyer) for buyer in buyers]
    supplier_keys = [_new_role(supplier) for supplier in suppliers]
    public_round = {
        "round_id": "synthetic-cli-exchange",
        **_ITEM,
        "expires_at": int(time()) + 300,
        "coordinator": coordinator_key,
        "suppliers": supplier_keys,
    }
    _write(coordinator / "round.json", {**public_round, "buyers": buyer_keys})
    for buyer, key in zip(buyers, buyer_keys, strict=True):
        _write(buyer / "round.json", {**public_round, "buyers": [key]})
    for supplier, policy in zip(suppliers, _SUPPLIER_POLICIES, strict=True):
        _write(supplier / "round.json", {**public_round, "buyers": []})
        stock, cost, margin, tiers = policy
        _write(
            supplier / "policy.json",
            {
                **_ITEM,
                "stock": stock,
                "unit_cost_minor": cost,
                "minimum_margin_minor": margin,
                "tiers": [
                    {"minimum_quantity": quantity, "unit_minor": price}
                    for quantity, price in tiers
                ],
            },
        )

    needs = []
    for index, (buyer, prices) in enumerate(zip(buyers, _BUYER_TERMS, strict=True), 1):
        quantity, reference, cap = prices
        _signed(
            buyer,
            "need",
            "need.json",
            "--quantity",
            quantity,
            "--reference-unit-minor",
            reference,
            "--max-unit-minor",
            cap,
        )
        needs.append(_transfer(buyer / "need.json", coordinator, f"need-{index}.json"))
    _signed(coordinator, "request", "request.json", "--needs", *needs)
    aggregate = _json(coordinator / "request.json")["payload"]
    _require(
        aggregate == {**_ITEM, "expires_at": public_round["expires_at"], "quantity": 72},
        "The supplier request must contain only public terms and the group quantity.",
    )
    quotes = []
    for index, supplier in enumerate(suppliers, 1):
        _transfer(coordinator / "request.json", supplier)
        _signed(
            supplier,
            "quote",
            "quote.json",
            "--request",
            "request.json",
            "--supply",
            "policy.json",
            "--ledger",
            "stock.sqlite",
        )
        quotes.append(_transfer(supplier / "quote.json", coordinator, f"quote-{index}.json"))
    prices = [_json(coordinator / quote)["payload"]["unit_minor"] for quote in quotes]
    _require(prices == [25, 27], "The suppliers did not quote the expected volume prices.")

    _signed(
        coordinator,
        "propose",
        "proposals",
        "--needs",
        *needs,
        "--request",
        "request.json",
        "--quotes",
        *reversed(quotes),
    )
    proposals, decisions, savings = [], [], []
    for index, (buyer, key, own_terms) in enumerate(
        zip(buyers, buyer_keys, _BUYER_TERMS, strict=True), 1
    ):
        coordinator_proposal = Path("proposals", f"{key}.json")
        proposals.append(coordinator_proposal)
        _transfer(coordinator / coordinator_proposal, buyer, "proposal.json")
        review_args = ("--need", "need.json", "--proposal", "proposal.json")
        reviewed = json.loads(_cli(buyer, "review", "--round", "round.json", *review_args))
        quantity, reference, cap = own_terms
        _require(
            reviewed["supplier"] == supplier_keys[0]
            and reviewed["quantity"] == quantity
            and reviewed["unit_minor"] == min(prices) <= cap
            and reviewed["total_minor"] == 25 * quantity
            and reviewed["savings_minor"] == (reference - 25) * quantity,
            "The reviewed private offers differ in price or fail to respect signed buyer limits.",
        )
        savings.append(reviewed["savings_minor"])
        if index == 1:
            _signed(
                buyer,
                "approve",
                "wrong-approval.json",
                *review_args,
                "--confirm",
                "0" * 64,
                error="Approve the exact reviewed proposal",
            )
            _require(
                not (buyer / "wrong-approval.json").exists(),
                "A stale confirmation created a signed approval.",
            )
        _signed(
            buyer, "approve", "approval.json", *review_args, "--confirm", reviewed["proposal_id"]
        )
        decisions.append(
            _transfer(buyer / "approval.json", coordinator, f"approval-{index}.json")
        )

    finalize_args = ("--needs", *needs, "--proposals", *proposals, "--decisions")
    _signed(
        coordinator,
        "finalize",
        "partial.json",
        *finalize_args,
        *decisions[:-1],
        error="Every participating buyer must approve",
    )
    _require(
        not (coordinator / "partial.json").exists(), "Partial approvals reached reservation."
    )
    _signed(coordinator, "finalize", "reservation.json", *finalize_args, *decisions)
    supplier = suppliers[0]
    _transfer(coordinator / "reservation.json", supplier)
    reserve_args = (
        "--request",
        "request.json",
        "--quote",
        "quote.json",
        "--reservation",
        "reservation.json",
        "--supply",
        "policy.json",
        "--ledger",
        "stock.sqlite",
    )
    _signed(supplier, "reserve", "receipt.json", *reserve_args)
    _signed(supplier, "reserve", "receipt-retry.json", *reserve_args)
    _require(
        (supplier / "receipt.json").read_bytes()
        == (supplier / "receipt-retry.json").read_bytes(),
        "A retried reservation changed the signed receipt.",
    )
    with closing(sqlite3.connect(supplier / "stock.sqlite")) as db:
        stored = db.execute("SELECT count(*), sum(quantity) FROM reservations").fetchone()
    _require(stored == (1, 72), "A retried reservation did not retain one stock commitment.")
    _transfer(supplier / "receipt.json", coordinator)
    terms = verify_receipt(
        Round.from_dict(_json(coordinator / "round.json")),
        _json(coordinator / "reservation.json"),
        _json(coordinator / "receipt.json"),
    )
    _require(
        (terms["quantity"], terms["unit_minor"]) == (72, 25),
        "The authenticated receipt has unexpected settlement terms.",
    )
    _supplier_privacy(suppliers, buyers, buyer_keys, coordinator)
    return {
        "protocol": "separated-role-cli-v1",
        "synthetic": True,
        "participating_households": len(buyers),
        "reserved_units": terms["quantity"],
        "all_in_unit_minor": terms["unit_minor"],
        "currency": _ITEM["currency"],
        "household_savings_minor": savings,
        "total_household_savings_minor": sum(savings),
        "supplier_modeled_margin_minor": terms["quantity"]
        * (terms["unit_minor"] - _SUPPLIER_POLICIES[0][1]),
        "checks": {
            "aggregate_only_supplier_handoff": True,
            "lowest_quote_same_price_for_every_buyer": True,
            "wrong_confirmation_rejected": True,
            "missing_approval_blocks_reservation": True,
            "one_inventory_reservation_on_retry": True,
            "receipt_authenticated_by_coordinator": True,
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="run the same required checks")
    parser.parse_args(argv)
    try:
        with TemporaryDirectory(prefix="humanai-agent-exchange-") as folder:
            report = verify(Path(folder))
    except (OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"Coordination rehearsal failed. {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
