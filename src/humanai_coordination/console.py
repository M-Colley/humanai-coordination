"""Review a household need and explicitly approve an offer from a local window."""

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread

from . import buyer, household, market
from .cli import _configuration, _message, _write_message
from .messages import Identity, message_id
from .transport import Endpoint

_PHASES = {
    "collecting": "The coordinator is collecting signed needs.",
    "awaiting_quotes": "The coordinator is waiting for supplier quotes.",
    "review": "Review your verified offer before approving it.",
    "no_deal": "The coordinator reported that no eligible group offer fits the round.",
    "reserving": "Approval verified. The supplier reservation is pending.",
    "reserved": "The supplier's signed stock reservation is verified.",
    "declined": "The supplier declined the reservation.",
    "expired": "The round expired.",
    "withdrawn": "The coordinator acknowledged your signed withdrawal.",
}
_WITHDRAW_PHASES = {"collecting", "awaiting_quotes", "review"}
_PRICE_FIELDS = ("target_days", "pack_size", "reference_unit_minor", "max_unit_minor")
_DISCLOSURE = (
    "Your counts, forecast, and private key stay local. The coordinator receives your public "
    "key, quantity, reference price, price limit, and signed decisions. Suppliers receive the item, "
    "region, currency, deadline, and group total. Group totals and changes after withdrawal "
    "can reveal individual quantities."
)


@dataclass(frozen=True)
class _Owner:
    round: market.Round
    identity: Identity
    route: Endpoint
    need_path: Path
    inventory_path: Path | None
    forecast_options: dict

    def existing_need(self):
        if not os.path.lexists(self.need_path):
            return None
        need = _message(self.need_path)
        payload = market._read(
            self.round, need, "need", (self.identity.public_key,), self.round.coordinator
        )
        market._need(payload)
        return need

    def _inventory(self):
        return household.Inventory.from_dict(_configuration(self.inventory_path))

    def preview_need(self):
        return household.preview_need(
            self.round, self.identity.public_key, self._inventory(), **self.forecast_options
        )

    def sign_need(self, confirm):
        need = household.approve_need(
            self.round,
            self.identity,
            self._inventory(),
            confirm=confirm,
            **self.forecast_options,
        )
        _write_message(self.need_path, need)
        return need

    def contact(self, need, action, confirm):
        summary, _ = asyncio.run(
            buyer.contact(self.round, self.identity, self.route, need, action, confirm=confirm)
        )
        return summary


def _deadline(timestamp):
    try:
        return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return f"Unix time {timestamp}"


def _price(amount, currency):
    if currency == "GBP":
        return f"{'-' if amount < 0 else ''}£{abs(amount) // 100}.{abs(amount) % 100:02}"
    return f"{amount} {currency} minor units"


def _headline(summary, need, preview, currency):
    if summary and summary.get("terms") is not None:
        terms = summary["terms"]
        price, total, savings = (
            _price(terms[field], currency)
            for field in ("unit_minor", "total_minor", "savings_minor")
        )
        heading = "Stock reserved" if summary["phase"] == "reserved" else "Verified offer"
        return (
            f"{heading}  |  {terms['quantity']} units\n"
            f"Total {total}  |  {price} each  |  Estimated savings {savings}"
        )
    if need is not None:
        units = need["payload"]["quantity"]
        return f"Your saved need  |  {units} units"
    if preview is not None and preview["quantity"] is not None:
        low, high = preview["quantity_range"]
        return f"Proposed quantity  |  {preview['quantity']} units\nEstimated range {low} to {high} units"
    return "Review your forecast before joining."


def _forecast_lines(preview, currency):
    if preview is None:
        return ["Load a forecast to review the proposed quantity and prices."]
    details = [
        f"Latest count {preview['latest_tally']}",
        f"In stock at count {preview['on_hand']} units",
        f"Target coverage {preview['target_days']} days",
    ]
    if preview["daily_usage"] is not None:
        low, high = preview["observed_daily_range"]
        details.append(
            f"Observed use {preview['daily_usage']:.2f} units per day "
            f"(measured range {low:.2f} to {high:.2f})"
        )
    details.extend(
        [
            f"Reference unit price {_price(preview['reference_unit_minor'], currency)}",
            f"Maximum unit price {_price(preview['max_unit_minor'], currency)}",
            preview["reason"],
        ]
    )
    return details


def _outcome_lines(summary):
    details = []
    if not summary:
        return details
    if isinstance(summary.get("simulation"), str):
        details.extend(["", "Simulated supplier plan", summary["simulation"]])
    if summary.get("approved"):
        details.extend(["", "Your decision", "Your signed approval for this offer is verified."])
    if summary["phase"] == "reserved":
        details.extend(
            [
                f"Reserved group quantity {summary['group_quantity']} units",
                "Any purchase, payment or delivery requires a separate action.",
            ]
        )
    return details


class OwnerConsole:
    """Present one buyer's local forecast, explicit decisions, and verified status."""

    def __init__(self, root, owner, need=None):
        import tkinter as tk
        from tkinter import font, ttk

        self.root = root
        self.owner = owner
        self.need = need
        self.preview = None
        self.summary = None
        self._busy = False
        self._results = SimpleQueue()

        root.title("HumanAI Coordination Owner Console")
        screen_width, screen_height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(660, screen_width - 40)}x{min(610, screen_height - 80)}")
        root.minsize(min(540, screen_width - 40), min(414, screen_height - 80))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        title_font = font.Font(root=root, font="TkDefaultFont")
        title_font.configure(size=15, weight="bold")
        offer_font = font.Font(root=root, font="TkDefaultFont")
        offer_font.configure(size=12, weight="bold")
        section_font = font.Font(root=root, font="TkDefaultFont")
        section_font.configure(weight="bold")
        self._fonts = title_font, offer_font, section_font
        style = ttk.Style(root)
        style.configure("Owner.Title.TLabel", foreground="#0d514a", font=title_font)
        style.configure("Owner.Offer.TLabel", foreground="#12443f", font=offer_font)
        style.configure("Owner.Section.TLabel", foreground="#12443f", font=section_font)
        frame = ttk.Frame(root, padding=16)
        frame.grid(sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(4, weight=1)
        heading = (
            "Practice round with simulated households and suppliers"
            if getattr(owner, "synthetic", False)
            else "Review your group purchase"
        )
        self.title_label = ttk.Label(
            frame, text=heading, style="Owner.Title.TLabel", wraplength=580
        )
        self.title_label.grid(column=0, row=0, sticky="w", pady=(0, 8))
        self.status = tk.StringVar()
        status = ttk.Label(frame, textvariable=self.status, wraplength=500)
        status.grid(column=0, row=1, sticky="ew", pady=(0, 8))
        self.headline = tk.StringVar()
        self.headline_label = ttk.Label(
            frame,
            textvariable=self.headline,
            style="Owner.Offer.TLabel",
            wraplength=500,
            justify="left",
        )
        self.headline_label.grid(column=0, row=2, sticky="ew", pady=(0, 12))
        privacy = ttk.Frame(frame)
        privacy.grid(column=0, row=3, sticky="ew", pady=(0, 10))
        privacy.columnconfigure(0, weight=1)
        ttk.Label(
            privacy, text="Who receives your information", style="Owner.Section.TLabel"
        ).grid(column=0, row=0, sticky="w", pady=(0, 3))
        self.disclosure = ttk.Label(privacy, text=_DISCLOSURE, wraplength=500, justify="left")
        self.disclosure.grid(column=0, row=1, sticky="ew")

        def resize(event):
            if event.widget is root:
                width = max(40, event.width - 40)
                status.configure(wraplength=width)
                self.title_label.configure(wraplength=width)
                self.headline_label.configure(wraplength=width)
                self.disclosure.configure(wraplength=width)

        root.bind("<Configure>", resize)
        review = ttk.Frame(frame)
        review.grid(column=0, row=4, sticky="nsew")
        review.columnconfigure(0, weight=1)
        review.rowconfigure(0, weight=1)
        self.details = tk.Text(
            review,
            wrap="word",
            height=12,
            width=56,
            font="TkDefaultFont",
            takefocus=True,
            padx=12,
            pady=10,
            background="#ffffff",
            foreground="#1a302d",
        )
        self.details.grid(column=0, row=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(review, orient="vertical", command=self.details.yview)
        scrollbar.grid(column=1, row=0, sticky="ns")
        self.details.configure(yscrollcommand=scrollbar.set)
        self.details.tag_configure(
            "heading", font=section_font, foreground="#12443f", spacing1=6, spacing3=3
        )
        self.details.tag_configure("body", spacing3=2)
        actions = ttk.Frame(frame)
        actions.grid(column=0, row=5, sticky="ew", pady=(12, 0))
        actions.columnconfigure((0, 1, 2), weight=1, uniform="action")
        self.buttons = {}
        for index, (action, label) in enumerate(
            [
                ("preview", "Refresh forecast"),
                ("join", "Join using reviewed need"),
                ("status", "Refresh status"),
                ("approve", "Approve this exact offer"),
                ("withdraw", "Withdraw my need"),
            ]
        ):
            button = ttk.Button(actions, text=label, command=lambda a=action: self.run(a))
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=2, pady=2)
            button.bind("<Return>", lambda event: event.widget.invoke())
            self.buttons[action] = button
        self.status.set(
            "Saved need verified. Refresh its status or explicitly send it."
            if need
            else "Inspect the forecast and sharing details before joining."
        )
        self.render()
        self.details.focus_set()
        if self.need is None:
            root.after_idle(lambda: self.run("preview"))

    def render(self):
        """Display one consistent decision state and enable only applicable actions."""
        round_ = self.owner.round
        saved = self.need is not None
        phase = self.summary["phase"] if self.summary else None
        self.buttons["join"].configure(
            text="Send saved need" if saved else "Join using reviewed need"
        )
        enabled = {
            "preview": not saved,
            "join": (
                phase is None
                if saved
                else self.preview is not None and self.preview["preview_id"]
            ),
            "status": saved,
            "approve": phase == "review"
            and self.summary.get("terms") is not None
            and not self.summary.get("approved"),
            "withdraw": phase in _WITHDRAW_PHASES,
        }
        for action, button in self.buttons.items():
            button.configure(state="normal" if enabled[action] and not self._busy else "disabled")
        self.headline.set(_headline(self.summary, self.need, self.preview, round_.currency))
        if saved:
            need = self.need["payload"]
            details = [
                "Saved signed need",
                f"Quantity {need['quantity']} units",
                f"Reference unit price {_price(need['reference_unit_minor'], round_.currency)}",
                f"Maximum unit price {_price(need['max_unit_minor'], round_.currency)}",
            ]
        else:
            details = _forecast_lines(self.preview, round_.currency)
        verification = []
        if saved:
            verification.append(f"Need ID {message_id(self.need)}")
        if self.summary and self.summary.get("terms") is not None:
            terms = self.summary["terms"]
            verification.extend(
                [
                    f"Supplier public key {terms['supplier']}",
                    f"Proposal ID {terms['proposal_id']}",
                ]
            )
        if self.summary and self.summary.get("receipt_id") is not None:
            verification.append(f"Receipt ID {self.summary['receipt_id']}")
        text = [
            *_outcome_lines(self.summary),
            "Round details",
            f"Item {round_.sku}  |  Region {round_.region}",
            f"Round {round_.round_id}  |  Deadline {_deadline(round_.expires_at)}",
            *details,
        ]
        if verification:
            text.extend(["", "Verification details", *verification])
        headings = {
            "Saved signed need",
            "Round details",
            "Simulated supplier plan",
            "Your decision",
            "Verification details",
        }
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        for line in text:
            self.details.insert("end", line + "\n", "heading" if line in headings else "body")
        self.details.configure(state="disabled")

    def run(self, action):
        if self.buttons[action].instate(["disabled"]):
            return
        need = self.need
        confirm = None
        if action == "join" and need is None:
            confirm = self.preview["preview_id"]
        if action == "approve":
            confirm = self.summary["terms"]["proposal_id"]
        self._busy = True
        self.status.set(
            "Reading the local inventory."
            if action == "preview"
            else "Contacting the coordinator."
        )
        self.render()

        def work():
            saved_need = need
            result, error = None, None
            try:
                if action == "preview":
                    result = self.owner.preview_need()
                else:
                    if action == "join" and saved_need is None:
                        saved_need = self.owner.sign_need(confirm)
                    result = self.owner.contact(saved_need, action, confirm)
            except Exception as exc:
                error = exc
            self._results.put((action, saved_need, result, error))

        Thread(target=work, daemon=True).start()
        self.root.after(30, self._complete)

    def _complete(self):
        try:
            action, need, result, error = self._results.get_nowait()
        except Empty:
            self.root.after(30, self._complete)
            return
        self._busy = False
        self.need = need
        if error is not None:
            if action == "preview" or need is None:
                self.preview = None
                detail = str(error) if isinstance(error, ValueError) else type(error).__name__
                self.status.set(f"Could not prepare the need. {detail}")
            else:
                self.summary = None
                self.status.set(
                    "The exchange is unconfirmed. Refresh status before retrying a decision."
                )
        elif action == "preview":
            self.preview = result
            self.status.set(result["reason"])
        else:
            self.summary = result
            self.status.set(_PHASES[result["phase"]])
        self.render()


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("round", "route", "key", "need"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, help="owner-local inventory for a new need")
    for field in _PRICE_FIELDS:
        parser.add_argument("--" + field.replace("_", "-"), type=int)
    return parser


def main(argv=None):
    """Open the local console with explicit role files and optional forecast inputs."""
    args = _parser().parse_args(argv)
    try:
        import tkinter as tk
    except ImportError:
        print("Owner console requires Python with Tk support.", file=sys.stderr)
        return 1
    try:
        round_ = market.Round.from_dict(_configuration(args.round))
        identity = Identity.load(args.key)
        if identity.public_key not in round_.buyers:
            raise ValueError("Use the buyer's own round and key.")
        owner = _Owner(
            round_,
            identity,
            Endpoint.from_dict(_configuration(args.route), args.route.parent),
            args.need,
            args.inventory,
            {field: getattr(args, field) for field in _PRICE_FIELDS},
        )
        need = owner.existing_need()
        if need is None and (
            args.inventory is None
            or any(value is None for value in owner.forecast_options.values())
        ):
            raise ValueError(
                "Provide an inventory, target days, pack size, reference price, "
                "and maximum price to create a new need."
            )
        root = tk.Tk()
        OwnerConsole(root, owner, need)
        root.mainloop()
    except (OSError, ValueError, tk.TclError) as exc:
        print(f"Owner console could not open. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
