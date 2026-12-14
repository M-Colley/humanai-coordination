"""Review a household need and explicitly approve an offer from a local window."""

import argparse
import asyncio
import os
import sys
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread

from . import buyer, experience, handoff, household, market, sharing
from .cli import _configuration, _message, _write_message
from .messages import Identity, message_id
from .owner_source import HistoryChanged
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
    "opted_out": "You declined the shared pickup. The coordinator closed the revised round.",
}
_CLOSED_HEADINGS = {
    "expired": "Round expired. No stock reserved.",
    "declined": "Supplier declined. No stock reserved.",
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
    source: object | None = None
    history_revision: str | None = None

    def with_costs(self, extra, minimum):
        return replace(
            self,
            forecast_options={
                **self.forecast_options,
                "extra_pickup_minor": extra,
                "minimum_gain_minor": minimum,
            },
        )

    def alternative(self, config):
        # Save a role-local round so the new need can be reopened after interruption.
        if (self.source is None and self.inventory_path is None) or any(
            self.forecast_options.get(field) is None for field in _PRICE_FIELDS
        ):
            raise ValueError(
                "Reopen with your inventory source and forecast options to review a new need."
            )
        next_round = market.Round.from_dict(config)
        path = self.need_path.with_name(self.need_path.name + ".pickup-round.json")
        if os.path.lexists(path):
            if market.Round.from_dict(_configuration(path)) != next_round:
                raise ValueError("A different pickup configuration already exists.")
        else:
            _write_message(path, next_round.to_dict())
        options = {**self.forecast_options, "extra_pickup_minor": None}
        return replace(
            self,
            round=next_round,
            need_path=self.need_path.with_name(self.need_path.name + ".pickup"),
            forecast_options=options,
        )

    def pickup_history(self, need):
        identifiers = self.forecast_options.get("outcome_ids")
        if identifiers is not None:
            return self.source.history(self.round, need, identifiers)
        return None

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
        if self.source is not None:
            return self.source.preview(self.round, self.identity, self.forecast_options)
        return household.preview_need(
            self.round, self.identity.public_key, self._inventory(), **self.forecast_options
        )

    def sign_need(self, confirm):
        if self.source is not None:
            return self.source.publish(
                self.round, self.identity, self.need_path, confirm, self.forecast_options
            )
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
        return self.contact_with_proof(need, action, confirm)[0]

    def contact_with_proof(self, need, action, confirm):
        return asyncio.run(self.exchange(self.route, need, action, confirm))

    async def exchange(self, route, need, action, confirm):
        safeguards = {}
        if action == "approve" and self.round.pickup:
            safeguards = {
                "extra_pickup_minor": self.forecast_options["extra_pickup_minor"],
                "minimum_gain_minor": self.forecast_options["minimum_gain_minor"],
            }
        if self.source is not None and action in {"join", "approve"}:
            revision = self.source.decision_revision(need, self.history_revision)
            if revision is not None:
                safeguards["send_guard"] = lambda: self.source.guard_history(revision)
        return await buyer.contact(
            self.round, self.identity, route, need, action, confirm=confirm, **safeguards
        )


def _deadline(timestamp):
    try:
        return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return f"Unix time {timestamp}"


def _handoff_text(message):
    group = message["payload"]
    return f"Verified group handoff  |  {group['collected']} collected  |  {group['released']} released"


def _price(amount, currency):
    if currency == "GBP":
        return f"{'-' if amount < 0 else ''}£{abs(amount) // 100}.{abs(amount) % 100:02}"
    return f"{amount} {currency} minor units"


def _headline(summary, need, preview, currency, costs=None):
    if summary and summary["phase"] in _CLOSED_HEADINGS:
        return _CLOSED_HEADINGS[summary["phase"]]
    if summary and summary.get("terms") is not None:
        terms = summary["terms"]
        price, total, savings = (
            _price(terms[field], currency)
            for field in ("unit_minor", "total_minor", "savings_minor")
        )
        heading = "Stock reserved" if summary["phase"] == "reserved" else "Verified offer"
        if costs is not None:
            extra, minimum = costs
            if pool := terms.get("pool"):
                floor = pool["minimum_saving_minor"] - extra
                full = terms["savings_minor"] - pool["share_minor"] - extra
                return (
                    f"{heading}  |  {terms['quantity']} units at {price}  |  Items {total}\n"
                    f"Your share {_price(pool['share_minor'], currency)}  |  Personal cost {_price(extra, currency)}\n"
                    f"Net saving at {terms['quantity']} units {_price(full, currency)}  |  "
                    f"At {pool['minimum_units']} units {_price(floor, currency)}"
                    + ("\nBelow your minimum gain" if floor < minimum else "")
                )
            net = terms["savings_minor"] - extra
            benefit = _price(net, currency)
            return (
                f"{heading}  |  {terms['quantity']} units  |  {price} each\n"
                f"Order {total}  |  Extra pickup {_price(extra, currency)}  |  Net saving {benefit} (estimate)"
                + ("\nBelow your minimum gain" if net < minimum else "")
            )
        return (
            f"{heading}  |  {terms['quantity']} units\n"
            f"Total {total}  |  {price} each  |  Estimated savings {savings}"
        )
    if need is not None:
        units = need["payload"]["quantity"]
        return f"Your saved need  |  {units} units"
    if preview is not None and preview["quantity"] is not None:
        if preview.get("status") == "history_conflict":
            return "A previous pickup would miss your target. No request will be signed."
        if preview.get("pool") and preview.get("status") == "ready":
            units = preview["minimum_units"]
            before_share = (
                units * (preview["reference_unit_minor"] - preview["max_unit_minor"])
                - preview["extra_pickup_minor"]
            )
            return (
                f"Proposed quantity  |  {preview['quantity']} units  |  "
                f"Price limit {_price(preview['max_unit_minor'], currency)} each\n"
                f"At that price for {units} units, {_price(before_share, currency)} remains before your share."
            )
        if history := preview.get("pickup_history"):
            return (
                f"Proposed quantity  |  {preview['quantity']} units  |  Price limit {_price(preview['max_unit_minor'], currency)} each\n"
                f"Lowest net saving across selected pickups {_price(history['lowest_net_at_cap_minor'], currency)}"
            )
        if preview.get("status") in ("delayed", "unaffordable"):
            return "This pickup does not meet your needs."
        if preview.get("minimum_net_saving_minor") is not None:
            return (
                f"Proposed quantity  |  {preview['quantity']} units\n"
                f"Price limit {_price(preview['max_unit_minor'], currency)} each  |  "
                f"Minimum net saving {_price(preview['minimum_net_saving_minor'], currency)}"
            )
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
            (
                f"Maximum unit price {_price(preview['max_unit_minor'], currency)}"
                if preview["max_unit_minor"] is not None
                else "No eligible price yet"
            ),
            preview["reason"],
        ]
    )
    if history := preview.get("pickup_history"):
        details.append(
            f"Limit before applying pickup history {_price(history['unadjusted_cap_minor'], currency)} each"
        )
        for scenario in history["scenarios"]:
            bound = scenario["max_unit_minor"]
            label = (
                "No feasible price" if bound is None else f"Limit {_price(bound, currency)} each"
            )
            details.append(
                f"{scenario['observed_at'][:10]}  |  Received {scenario['received']} of {scenario['reserved']}  |  "
                f"Projected {scenario['projected_units']} units  |  "
                f"Extra costs {_price(scenario['extra_and_excess_minor'], currency)}  |  {label}"
            )
    if "estimated_stock_at_pickup_end" in preview:
        details.append(
            f"Estimated stock at pickup end {preview['estimated_stock_at_pickup_end']} units"
        )
    return details


def _pickup_text(round_):
    pickup = round_.pickup
    if pickup is None:
        return ""
    label = "handoff" if pickup.handoffs == 1 else "handoffs"
    text = (
        f"{pickup.site}  |  {pickup.handoffs} supplier {label}\n"
        f"{_deadline(pickup.starts_at)} to {_deadline(pickup.ends_at)}"
    )
    if pool := round_.pool:
        text += (
            f"\nShared cost {_price(pool.expense_minor, round_.currency)}  |  "
            f"Allow for up to {pool.shortfall_units} units missing across the group"
        )
    return text


def _sharing_text(round_):
    if round_.approval_keys:
        return (
            "The coordinator sees your quantity, reference price, price limit and signed decisions. "
            "The pinned supplier and other households see your public key and signed approval. "
            "Group totals can reveal quantities. Your counts and private key stay local."
            + (
                " Pickup terms are shared. Price limits can reveal costs."
                if round_.pickup
                else ""
            )
        )
    if round_.pool:
        return (
            "The coordinator sees your public key, quantity, price bounds, share "
            "and signed decisions. Price limits can reveal personal costs. The shop "
            "receives the group request and pickup terms. Your stock notes stay local."
        )
    if round_.pickup:
        return (
            _DISCLOSURE + " All agents see the pickup site, time window and handoff count. "
            "Price limits can reveal personal costs."
        )
    return _DISCLOSURE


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


def _history_matches(first, second):
    if first is None or second is None:
        return first is second
    return [s["source_review"] for s in first["scenarios"]] == [
        s["source_review"] for s in second["scenarios"]
    ]


class OwnerConsole:
    """Present one buyer's local forecast, explicit decisions, and verified status."""

    def __init__(self, root, owner, need=None, *, handoff_path=None):
        import tkinter as tk
        from tkinter import font, ttk

        self.root = root
        self.owner = owner
        self.need = need
        self.reopened = need is not None
        self.history = None
        self.history_error = None
        self.preview = None
        self.summary = None
        self._proof = None
        self.handoff_path = handoff_path
        self.handoff = None
        self._busy = False
        self._results = SimpleQueue()
        self._timer = None
        self._traces = []
        root.bind("<Destroy>", self._release, add="+")

        root.title("HumanAI Coordination Owner Console")
        screen_width, screen_height = root.winfo_screenwidth(), root.winfo_screenheight()
        vertical = 125 if owner.round.pickup else 0
        root.geometry(f"{min(710, screen_width - 40)}x{min(610 + vertical, screen_height - 80)}")
        root.minsize(min(540, screen_width - 40), min(414 + vertical, screen_height - 80))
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
        frame.rowconfigure(5, weight=1)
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
        self.extra = tk.StringVar()
        self.minimum = tk.StringVar()
        self.pickup_info = tk.StringVar()
        self.cost_inputs = []
        if handoff_path:
            self.title_label.configure(text="Review a group pickup")
            self.disclosure.configure(
                text="Refresh status sends your signed status request to the coordinator. "
                "The signed handoff and your household report stay on this device."
            )
            ttk.Label(
                frame, textvariable=self.pickup_info, style="Owner.Section.TLabel", wraplength=475
            ).grid(column=0, row=4, sticky="w", pady=(0, 10))
        elif owner.round.pickup:
            options = owner.forecast_options
            extra = options.get("extra_pickup_minor")
            self.extra.set("" if extra is None else str(extra))
            self.minimum.set(str(options.get("minimum_gain_minor", 1)))
            panel = ttk.Frame(frame)
            panel.grid(row=4, column=0, sticky="ew", pady=(0, 10))
            panel.columnconfigure(0, weight=1)
            ttk.Label(
                panel, textvariable=self.pickup_info, style="Owner.Section.TLabel", wraplength=475
            ).grid(column=0, row=0, columnspan=2, sticky="w", pady=(0, 6))
            units = (
                "pence"
                if owner.round.currency == "GBP"
                else f"{owner.round.currency} minor units"
            )
            for index, (label, variable) in enumerate(
                (("Extra pickup cost", self.extra), ("Minimum net gain", self.minimum)), 1
            ):
                field = ttk.Label(panel, text=f"{label} for this order ({units})")
                field.grid(column=0, row=index, sticky="w")
                if variable is self.extra:
                    self.extra_label = field
                entry = ttk.Entry(panel, textvariable=variable, width=12)
                entry.grid(column=1, row=index, sticky="e", pady=2)
                self.cost_inputs.append(entry)
                self._traces.append((variable, variable.trace_add("write", self._cost_changed)))
        review = ttk.Frame(frame)
        review.grid(column=0, row=5, sticky="nsew")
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
        actions.grid(column=0, row=6, sticky="ew", pady=(12, 0))
        actions.columnconfigure((0, 1, 2), weight=1, uniform="action")
        self.buttons = {}
        for index, (action, label) in enumerate(
            [
                ("preview", "Refresh forecast"),
                ("join", "Join using reviewed need"),
                ("status", "Refresh status"),
                ("approve", "Approve this exact offer"),
                ("withdraw", "Withdraw my need"),
                ("alternative", "Review other pickup"),
            ]
        ):
            button = ttk.Button(actions, text=label, command=lambda a=action: self.run(a))
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=2, pady=2)
            button.bind("<Return>", lambda event: event.widget.invoke())
            self.buttons[action] = button
        if not owner.round.pickup:
            self.buttons["alternative"].grid_remove()
        elif owner.source is not None:
            button = ttk.Button(
                actions, text="Record outcome", command=lambda: self.run("outcome")
            )
            button.grid(row=1, column=2, sticky="ew", padx=2, pady=2)
            button.bind("<Return>", lambda event: event.widget.invoke())
            self.buttons["outcome"] = button
        self.status.set(
            "Saved request verified. Sending it uses the saved terms without checking the original counts."
            if need
            else "Inspect the forecast and sharing details before joining."
        )
        if handoff_path:
            self.status.set(
                "Your saved request is verified. Refresh its status to check the handoff file."
            )
            for key, button in self.buttons.items():
                if key not in ("status", "outcome"):
                    button.grid_remove()
            actions.columnconfigure(2, weight=0, uniform="")
            self.buttons["status"].grid(row=0, column=0)
            self.buttons["outcome"].grid(row=0, column=1)
        elif need:
            self._read_saved_history()
        self.render()
        self.details.focus_set()
        if self.need is None:
            if owner.round.pickup and self._costs() is None:
                self.status.set(
                    "Enter your own extra pickup cost, including zero. Refresh the forecast to continue."
                )
            else:
                self._timer = root.after_idle(lambda: self.run("preview"))

    def _release(self, event):
        if event.widget is not self.root:
            return
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        for variable, trace in self._traces:
            variable.trace_remove("write", trace)
        self._traces.clear()
        # Tk objects must be finalized by the creating thread, even on a late response.
        self.status = self.headline = self.extra = self.minimum = self.pickup_info = None
        self._fonts = ()

    def _costs(self):
        if not self.owner.round.pickup:
            return None
        values = (self.extra.get(), self.minimum.get())
        if not all(s.isascii() and s.isdigit() and len(s) <= 12 for s in values):
            return None
        extra, minimum = map(int, values)
        return (extra, minimum) if minimum > 0 else None

    def _cost_changed(self, *_):
        if self._busy:
            return
        if self.summary and (
            self.summary["phase"] == "opted_out" or self.summary["phase"] in _CLOSED_HEADINGS
        ):
            return
        if self.need is None:
            self.preview = None
            self.status.set("Review your costs and refresh the forecast before joining.")
        elif self.summary and self.summary.get("terms"):
            self.status.set(
                "Your recalculation leaves your signed decision unchanged."
                if self.summary.get("approved")
                else "Review the updated net saving before deciding."
            )
        if self._costs() is None:
            self.status.set(
                "Enter whole amounts. Extra cost can be zero. Minimum gain must be positive."
            )
        self.render()

    def _read_saved_history(self):
        if self.owner.forecast_options.get("outcome_ids") is None:
            return
        try:
            self.history = self.owner.pickup_history(self.need)
        except (OSError, ValueError):
            self.history_error = (
                "Selected pickup history unavailable. Reopen with current outcomes."
            )

    def _change_round(self):
        try:
            selected = self.owner.alternative(self.summary["alternative"])
            saved = selected.existing_need()
            old = self.owner.round.pickup
            new = selected.round.pickup
            if selected.forecast_options.get("outcome_ids") and (old.site, old.handoffs) != (
                new.site,
                new.handoffs,
            ):
                from tkinter import messagebox

                if not messagebox.askyesno(
                    "Different pickup conditions",
                    "The selected pickup history uses a different site or handoff count. "
                    "Review this round without those cost scenarios? Choose No to keep the "
                    "current view. You can reopen the saved pickup round with matching outcomes.",
                    parent=self.root,
                    default="no",
                ):
                    return
                options = dict(selected.forecast_options)
                options.pop("outcome_ids")
                selected = replace(selected, forecast_options=options)
        except (OSError, ValueError) as exc:
            self.status.set(f"Could not open the alternative. {exc}")
            return
        self.owner = selected
        self.need = saved
        self.reopened = saved is not None
        self.history = self.history_error = None
        if saved:
            self._read_saved_history()
        self.preview = self.summary = None
        self.extra.set("")
        self.status.set(
            "New pickup. Enter your extra cost and refresh the forecast."
            if not saved
            else "Saved pickup need. Enter your costs and refresh status."
        )
        self.render()
        self.cost_inputs[0].focus_set()

    def render(self):
        """Display one consistent decision state and enable only applicable actions."""
        round_ = self.owner.round
        saved = self.need is not None
        phase = self.summary["phase"] if self.summary else None
        self.buttons["join"].configure(
            text="Send saved need" if saved else "Join using reviewed need"
        )
        costs = self._costs()
        pickup = round_.pickup is not None
        if not self.handoff_path:
            self.disclosure.configure(text=_sharing_text(round_))
        if pickup:
            self.pickup_info.set(_pickup_text(round_))
            if not self.handoff_path:
                units = "pence" if round_.currency == "GBP" else f"{round_.currency} minor units"
                label = (
                    "Personal cost beyond your share"
                    if round_.pool
                    else "Extra pickup cost for this order"
                )
                self.extra_label.configure(text=f"{label} ({units})")
        acceptable = not pickup or costs is not None
        terms = self.summary.get("terms") if self.summary else None
        pool = terms.get("pool") if terms else None
        if pickup and costs is not None and terms:
            saving = pool["minimum_saving_minor"] if pool else terms["savings_minor"]
            acceptable = saving - costs[0] >= costs[1]
        if pickup and saved and phase is None and costs is not None:
            signed = self.need["payload"]
            shortfall = round_.pool.shortfall_units if round_.pool else 0
            saving = sharing.floor_gain(signed, signed["max_unit_minor"], shortfall)
            acceptable = saving - costs[0] >= costs[1]
        lowest = None
        if saved and costs is not None and self.history and phase not in _CLOSED_HEADINGS:
            signed = self.need["payload"]
            price = terms["unit_minor"] if terms else signed["max_unit_minor"]
            expense = costs[0] + (pool["share_minor"] if pool else 0)
            lowest = experience.lowest_gain(
                self.history,
                signed["reference_unit_minor"],
                price,
                expense,
                share=pool["share_minor"] if pool else 0,
            )
            acceptable = acceptable and lowest >= costs[1]
        if self.history_error:
            acceptable = False
        can_decline = bool(
            pickup and round_.pickup.previous_round_id and not saved and phase is None
        )
        withdraw = "Withdraw and end round" if round_.approval_keys else "Withdraw my need"
        self.buttons["withdraw"].configure(text="Decline new round" if can_decline else withdraw)
        for entry in self.cost_inputs:
            entry.configure(
                state="disabled"
                if self._busy or phase == "opted_out" or phase in _CLOSED_HEADINGS
                else "normal"
            )
        enabled = {
            "preview": not saved and acceptable and phase is None,
            "join": (
                phase is None and acceptable
                if saved
                else phase is None and self.preview is not None and self.preview["preview_id"]
            ),
            "status": saved,
            "alternative": phase == "no_deal" and "alternative" in self.summary,
            "approve": acceptable
            and phase == "review"
            and self.summary.get("terms") is not None
            and not self.summary.get("approved"),
            "withdraw": can_decline or phase in _WITHDRAW_PHASES,
        }
        if self.handoff_path:
            enabled = {action: action == "status" and saved for action in enabled}
        if "outcome" in self.buttons:
            enabled["outcome"] = (
                phase == "reserved"
                and self._proof is not None
                and (not self.handoff_path or self.handoff is not None)
            )
            shown, hidden = (
                ("outcome", "alternative")
                if self.handoff_path or enabled["outcome"]
                else ("alternative", "outcome")
            )
            self.buttons[hidden].grid_remove()
            self.buttons[shown].grid()
        for action, button in self.buttons.items():
            button.configure(state="normal" if enabled[action] and not self._busy else "disabled")
        self.headline.set(
            _headline(self.summary, self.need, self.preview, round_.currency, costs)
        )
        if phase == "opted_out":
            self.headline.set("No new need was shared. No stock was reserved.")
        if pickup and saved and costs is None and phase not in _CLOSED_HEADINGS:
            self.headline.set("Enter your pickup expenses to check your net saving.")
        elif pickup and saved and phase is None and not acceptable:
            self.headline.set("Your saved price limit may fall short of your net saving target.")
        if phase == "no_deal" and round_.approval_keys:
            self.headline.set("Round closed. No stock reserved.")
        elif phase == "withdrawn":
            self.headline.set(
                "Withdrawal verified. The round ended for everyone."
                if round_.approval_keys
                else "Withdrawal verified. This need is no longer active."
            )
        elif self.history_error and (phase is None or phase in _WITHDRAW_PHASES):
            self.headline.set(self.history_error)
        elif lowest is not None:
            note = " (below target)" if lowest < costs[1] else ""
            if round_.pool and not pool:
                note += " before your share"
            self.headline.set(
                self.headline.get()
                + f"\nLowest net saving across selected pickups {_price(lowest, round_.currency)}{note}"
            )
        if self.handoff_path:
            self.headline.set(
                _handoff_text(self.handoff)
                if self.handoff
                else "Refresh status to verify the group handoff."
            )
        if round_.approval_keys:
            if phase == "reserved":
                count = self.summary["verified_approvals"]
                self.headline.set(
                    self.headline.get()
                    + f"\nVerified all {count} household approvals for this plan."
                )
            elif phase is None or phase in _WITHDRAW_PHASES or phase == "reserving":
                self.headline.set(
                    self.headline.get()
                    + f"\nAll {len(round_.approval_keys)} households must approve the same plan."
                )
        if saved:
            need = self.need["payload"]
            details = [
                "Saved signed need",
                *(
                    ["Reopened file. Original count permissions are not rechecked."]
                    if self.reopened
                    else []
                ),
                f"Quantity {need['quantity']} units",
                f"Reference unit price {_price(need['reference_unit_minor'], round_.currency)}",
                f"Maximum unit price {_price(need['max_unit_minor'], round_.currency)}",
            ]
        else:
            details = _forecast_lines(self.preview, round_.currency)
        verification = []
        if saved:
            verification.append(f"Need ID {message_id(self.need)}")
        if terms is not None:
            if "plan_id" in terms:
                verification.append(f"Group plan ID {terms['plan_id']}")
            if pool and pool["allocation_id"] != terms.get("plan_id"):
                verification.append(f"Allocation ID {pool['allocation_id']}")
            verification.extend(
                [
                    f"Supplier public key {terms['supplier']}",
                    f"Proposal ID {terms['proposal_id']}",
                ]
            )
        if self.summary and self.summary.get("receipt_id") is not None:
            verification.append(f"Receipt ID {self.summary['receipt_id']}")
        if self.handoff:
            verification.append(f"Group handoff ID {message_id(self.handoff)}")
        text = [
            *_outcome_lines(self.summary),
            "Round details",
            f"Item {round_.sku}  |  Region {round_.region}",
            f"Round {round_.round_id}  |  Deadline {_deadline(round_.expires_at)}",
            *details,
        ]
        if round_.pool and phase not in _CLOSED_HEADINGS:
            text = [
                "Shared expense",
                (
                    f"You agreed to a share of {_price(pool['share_minor'], round_.currency)}."
                    if pool and self.summary.get("approved")
                    else "Each household reviews its share before approving the offer."
                ),
                "Savings assume payment only for units received and a fixed share of the "
                "group cost. The estimate excludes the cost of replacing missing units.",
                "",
                *text,
            ]
        if round_.approval_keys and (phase is None or phase in _WITHDRAW_PHASES):
            text = [
                "Group approval",
                "The supplier checks every signature before holding stock. "
                "Withdrawing ends this round for everyone.",
                "",
                *text,
            ]
        if can_decline:
            text = [
                "Declining ends this revised round for the group. Only your refusal is sent.",
                *text,
            ]
        if phase == "opted_out":
            text = [
                "Your decision",
                "You declined before joining the revised round.",
                f"Refusal ID {self.summary['decline_id']}",
            ]
        if phase == "no_deal" and "alternative" in self.summary and not self.handoff_path:
            proposed = market.Round.from_dict(self.summary["alternative"])
            text = [
                "Available alternative",
                _pickup_text(proposed),
                "Review the new terms first. Choose Join to send a new request.",
                "",
                *text,
            ]
        if enabled.get("outcome"):
            text.insert(0, "After pickup, record actual counts and costs privately in your Twin.")
        if pickup and not self.handoff_path:
            text.append(
                "Your personal expense stays local. The derived limit goes to the coordinator."
            )
        if verification:
            text.extend(["", "Verification details", *verification])
        headings = {
            "Group approval",
            "Available alternative",
            "Shared expense",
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
        self.details.yview_moveto(0)
        self.details.configure(state="disabled")

    def run(self, action):
        if self.buttons[action].instate(["disabled"]):
            return
        if action == "outcome":
            from .outcome_dialog import OutcomeDialog

            if (
                not getattr(self.owner, "synthetic", False)
                and datetime.now(UTC).timestamp() < self.owner.round.pickup.starts_at
            ):
                self.status.set(
                    "Record the actual count once pickup starts. Your reservation is verified."
                )
                return
            self.outcome_dialog = OutcomeDialog(
                self.root,
                self.owner,
                self.need,
                self._proof,
                handoff=self.handoff,
                handoff_path=self.handoff_path,
                practice_extra=(self._costs() or (0, 0))[0],
            )
            return
        if action == "alternative":
            self._change_round()
            return
        if action in {"preview", "approve"} and self.owner.round.pickup:
            # Capture the current entries before handing control to the worker.
            self.owner = self.owner.with_costs(*self._costs())
        need = self.need
        confirm = None
        if action == "withdraw" and need is None:
            action = "decline-pickup"
            confirm = self.owner.round.round_id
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

        # A network operation can outlive its window. Hold only the non-GUI inputs.
        owner, results, history = self.owner, self._results, self.history

        def work():
            saved_need = need
            result, proof, error = None, None, None
            try:
                if action == "preview":
                    result = owner.preview_need()
                else:
                    if action == "join" and saved_need is None:
                        saved_need = owner.sign_need(confirm)
                    sender = owner
                    if action in {"join", "approve"} and history is not None:
                        try:
                            current = owner.pickup_history(saved_need)
                        except (ValueError, OSError):
                            current = None
                        if not _history_matches(current, history):
                            raise HistoryChanged("The selected pickup history changed.")
                        sender = replace(owner, history_revision=current["source_revision"])
                    if owner.round.pickup and owner.source is not None:
                        result, proof = sender.contact_with_proof(saved_need, action, confirm)
                    else:
                        result = sender.contact(saved_need, action, confirm)
            except HistoryChanged:
                results.put(("history_changed", saved_need, None, None, None))
                return
            except Exception as exc:
                error = exc.with_traceback(None)
            results.put((action, saved_need, result, error, proof))

        Thread(target=work, daemon=True).start()
        self._timer = self.root.after(30, self._complete)

    def _complete(self):
        self._timer = None
        try:
            action, need, result, error, proof = self._results.get_nowait()
        except Empty:
            self._timer = self.root.after(30, self._complete)
            return
        self._busy = False
        self.need = need
        self._proof = proof if result and result.get("phase") == "reserved" else None
        self.handoff = None
        if action == "history_changed":
            self.history = self.preview = None
            self.history_error = (
                "Vault history changed. Review current counts and outcomes before sending."
            )
            self.status.set(
                "No new decision was sent. For a fresh request, close this window and use a new filename."
                if self.summary is None
                else "No new decision was sent. You can check status or withdraw this need."
            )
        elif error is not None:
            if action == "decline-pickup":
                self.preview = None
                self.status.set("Refusal unconfirmed. Retry the same refusal to check it.")
            elif action == "preview" or need is None:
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
            self.history = result.get("pickup_history")
            self.status.set(result["reason"])
        else:
            self.summary = result
            self.status.set(
                "No deal. You can review another pickup without joining."
                if "alternative" in result and not self.handoff_path
                else _PHASES[result["phase"]]
            )
            if self.owner.round.approval_keys:
                if result["phase"] == "no_deal" and "alternative" not in result:
                    self.status.set("The coordinator closed the round without a reservation.")
                elif result["phase"] == "review" and result.get("approved"):
                    self.status.set(
                        "Your approval is recorded. Refresh status to check the group decision."
                    )
                elif result["phase"] == "reserving":
                    self.status.set(
                        "Your approval is verified. The supplier reservation is pending."
                    )
            if self.history_error and result["phase"] in _WITHDRAW_PHASES:
                self.status.set(
                    "Approval is unavailable. You can withdraw this need or check its status."
                )
            if self.handoff_path and self._proof:
                signed = self._proof["payload"]["result"]
                try:
                    message = _message(self.handoff_path)
                    handoff.verify(
                        self.owner.round, signed["reservation"], signed["receipt"], message
                    )
                except (ValueError, OSError):
                    self.status.set(
                        "Could not verify the handoff. Check the file and refresh status."
                    )
                else:
                    self.handoff = message
                    self.status.set(
                        "The supplier signed the group handoff. Report your household count separately."
                    )
        self.render()


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("round", "route", "key", "need"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--inventory", type=Path, help="owner-local inventory for a new need")
    source.add_argument("--vault", type=Path, help="encrypted Twin inventory")
    counts = parser.add_mutually_exclusive_group()
    counts.add_argument("--ids", nargs="+", help="selected stock note IDs in date order")
    counts.add_argument(
        "--choose-counts",
        action="store_true",
        help="review counts privately in the window for a new need",
    )
    parser.add_argument(
        "--handoff",
        type=Path,
        help="review a signed pickup from a saved need and report it in your vault",
    )
    parser.add_argument(
        "--outcomes", nargs="+", help="Use these selected outcome IDs for a new pickup forecast"
    )
    parser.add_argument("--extra-pickup-minor", type=int)
    parser.add_argument("--minimum-gain-minor", type=int, default=1)
    for field in _PRICE_FIELDS:
        parser.add_argument("--" + field.replace("_", "-"), type=int)
    return parser


def main(argv=None):
    """Open the local console with explicit role files and optional forecast inputs."""
    args = _parser().parse_args(argv)
    with ExitStack() as stack:
        return _launch(args, stack)


def _launch(args, stack):
    try:
        import tkinter as tk
        from tkinter import simpledialog
    except ImportError:
        print("Owner console requires Python with Tk support.", file=sys.stderr)
        return 1
    try:
        round_ = market.Round.from_dict(_configuration(args.round))
        identity = Identity.load(args.key)
        if identity.public_key not in round_.buyers:
            raise ValueError("Use the buyer's own round and key.")
        if args.choose_counts and (not args.vault or args.handoff):
            raise ValueError("Use --choose-counts with --vault for a new need.")
        if args.handoff:
            if not args.vault or round_.pickup is None:
                raise ValueError("Use --handoff with a Twin vault and pickup round.")
        elif bool(args.vault) != bool(args.ids or args.choose_counts):
            raise ValueError(
                "Use --vault and --ids together, or select --vault with --choose-counts."
            )
        prices = {field: getattr(args, field) for field in _PRICE_FIELDS}
        if args.outcomes is not None:
            if not args.vault or round_.pickup is None:
                raise ValueError("Select outcomes with a Twin vault and a pickup round.")
            prices["outcome_ids"] = args.outcomes
        if round_.pickup is None and (
            args.extra_pickup_minor is not None or args.minimum_gain_minor != 1
        ):
            raise ValueError("Pickup costs require agreed pickup terms.")
        owner = _Owner(
            round_,
            identity,
            Endpoint.from_dict(_configuration(args.route), args.route.parent),
            args.need,
            args.inventory,
            {
                **prices,
                "extra_pickup_minor": args.extra_pickup_minor,
                "minimum_gain_minor": args.minimum_gain_minor,
            },
        )
        need = owner.existing_need()
        if args.choose_counts and need is not None:
            raise ValueError(
                "Use a new need file with the count picker. Review saved needs separately."
            )
        if args.handoff and need is None:
            raise ValueError("Choose your saved pickup need to verify a handoff.")
        if need is None and (
            not (args.inventory or args.vault) or any(value is None for value in prices.values())
        ):
            raise ValueError(
                "Provide inventory counts or selected notes, target days, pack size, "
                "reference price and maximum price to create a new need."
            )
        root = tk.Tk()
        if args.vault:
            from .owner_source import stock_notes

            root.withdraw()
            password = simpledialog.askstring(
                "Unlock selected stock notes", "Vault passphrase", show="*", parent=root
            )
            if not password:
                root.destroy()
                return 0
            try:
                source = stack.enter_context(stock_notes(args.vault, args.ids or (), password))
            except Exception:
                root.destroy()
                raise
            finally:
                del password
            if args.choose_counts:
                from .stock_picker import choose_counts

                source = choose_counts(root, source, round_.sku)
                if source is None:
                    root.destroy()
                    return 0
            owner = replace(owner, source=source)
            root.deiconify()
        OwnerConsole(root, owner, need, handoff_path=args.handoff)
        root.mainloop()
    except (OSError, ValueError, tk.TclError) as exc:
        print(f"Owner console could not open. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
