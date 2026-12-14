"""Exercise owner-selected stock notes from the installed Twin CLI to a signed need."""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_agent_exchange import _ITEM, _json, _require
from verify_live import _check_forecast

from humanai_coordination import market, stock_book
from humanai_coordination.messages import Identity, decode_message, verify_message
from humanai_coordination.owner_source import stock_notes

_PASSWORD = "disposable stock note rehearsal"
_SKU = _ITEM["sku"]


def _cli(path, *args, note=None):
    # Keep the passphrase and tally out of command arguments and shell history.
    completed = subprocess.run(
        [sys.executable, "-m", "aitwin.cli", "--vault", path, "--password-stdin", *args],
        cwd=path.parent,
        input=f"{_PASSWORD}\n" + (f"{note}\n" if note else ""),
        text=True,
        capture_output=True,
        timeout=60,
    )
    _require(completed.returncode == 0, f"Twin {args[0]} failed. {completed.stderr.strip()}")
    if note:
        # Interactive note entry prints its prompt before the JSON confirmation.
        return json.loads(completed.stdout[completed.stdout.index("{") :])["id"]


def _inventory(path, today):
    _cli(path, "init")

    def tally(days_ago, count, restocked=0, *, sku=_SKU, use="recall"):
        day = today - timedelta(days=days_ago)
        return _cli(
            path,
            "note",
            "--at",
            f"{day.isoformat()}T00:00:00+00:00",
            "--tag",
            "stock-count",
            "--tag",
            sku,
            "--use",
            use,
            note=f"On hand {count} restocked {restocked}",
        )

    # Insert out of date order. Six new units entered stock before the second count.
    latest = tally(0, 13)
    selected = [tally(9, 43), tally(6, 37, 6), tally(3, 25), latest]
    tally(5, 105, sku="other-item")
    tally(4, 205, use="none")
    _require(b"On hand " not in path.read_bytes(), "Readable tallies persisted in the vault.")
    return selected


def _reject(action, destination, message):
    try:
        action()
    except ValueError:
        _require(not destination.exists(), "An unapproved request was written.")
    else:
        raise ValueError(message)


def _select(source, book):
    return stock_book.select(source, _SKU, book, tuple(range(len(book.rows))))


def verify(root):
    path, need_path = root / "owner.vault", root / "need.json"
    now = datetime.now(UTC)
    ids = _inventory(path, now.date())
    owner = Identity.generate()
    role = market.Round(
        **_ITEM,
        round_id="stock-note-rehearsal",
        coordinator=Identity.generate().public_key,
        buyers=(owner.public_key,),
        suppliers=(Identity.generate().public_key,),
        expires_at=int(now.timestamp()) + 3600,
    )
    options = dict(
        now=now.timestamp(),
        target_days=9,
        pack_size=6,
        reference_unit_minor=29,
        max_unit_minor=28,
    )

    with stock_notes(path, (), _PASSWORD) as source:
        book = stock_book.read(source, _SKU)
        chosen = _select(source, book)
        _require(chosen.ids == tuple(ids), "A withheld or unrelated tally reached the selection.")
        original = chosen.preview(role, owner, options)
        _check_forecast(original, 24)
        _require(original["daily_usage"] == 4, "The forecast missed the restock.")
        _reject(
            lambda: chosen.publish(role, owner, need_path, None, options),
            need_path,
            "The agent published a request without owner confirmation.",
        )

        # Withdraw a real grant in a separate process while the owner window's vault is open.
        _cli(path, "edit", ids[1], "--use", "none")
        _reject(
            lambda: chosen.publish(role, owner, need_path, original["preview_id"], options),
            need_path,
            "A withdrawn tally reached a signed request.",
        )
        _reject(lambda: _select(source, book), need_path, "A stale list remained selectable.")
        _require(
            len(stock_book.read(source, _SKU).rows) == 3, "A withdrawn count stayed visible."
        )

        _cli(path, "edit", ids[1], "--use", "recall")
        current = stock_book.read(source, _SKU)
        restored = _select(source, current)
        fresh = restored.preview(role, owner, options)
        _check_forecast(fresh, 24)
        _require(
            current.revision != book.revision and fresh["preview_id"] != original["preview_id"],
            "Restoring a grant reused a previous review.",
        )
        _reject(
            lambda: restored.publish(role, owner, need_path, original["preview_id"], options),
            need_path,
            "Restoring a grant revived the old confirmation.",
        )
        restored.publish(role, owner, need_path, fresh["preview_id"], options)

    wire = need_path.read_bytes()
    need = verify_message(decode_message(wire), owner.public_key, role.coordinator)
    _require(
        need["kind"] == "need"
        and need["round_id"] == role.round_id
        and need["payload"] == {"quantity": 24, "reference_unit_minor": 29, "max_unit_minor": 28}
        and all(value.encode() not in wire for value in [*ids, fresh["preview_id"], "On hand "]),
        "The signed request differs from the reviewed terms or reveals private source data.",
    )
    return {
        "protocol": "twin-stock-notes-v1",
        "synthetic": True,
        "notes_written_via_cli": 6,
        "selected_observations": len(chosen.ids),
        "signed_need": need["payload"],
        "checks": {
            "other_items_and_ungranted_notes_excluded": True,
            "restock_included_in_forecast": True,
            "missing_confirmation_blocked": True,
            "withdrawal_blocked_publication_and_reselection": True,
            "restored_permission_required_fresh_review": True,
            "signed_request_omits_source_notes_and_identifiers": True,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare with the synthetic report")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="humanai-stock-notes-") as folder:
        report = verify(Path(folder))
    if args.check:
        reference = Path(__file__).resolve().parents[1] / "research" / "stock-notes.json"
        _require(report == _json(reference), "Stock note rehearsal results changed.")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
