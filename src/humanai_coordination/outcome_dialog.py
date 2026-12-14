"""Review one household's private pickup report against its verified reservation."""

from datetime import UTC, datetime

from .buyer import inspect_update
from .cli import _message
from .console import _handoff_text, _price
from .experience import replay
from .messages import message_id


def _repeat(report, limit):
    # Hold the original need fixed. A real forecast also checks the new inventory.
    history = replay(
        {
            "quantity": report["reserved"],
            "reference_unit_minor": report["reference_unit_minor"],
            "max_unit_minor": limit,
            "owner_limit_minor": limit,
            "extra_pickup_minor": report["extra_minor"],
            "minimum_gain_minor": 1,
        },
        [report],
    )
    cap = history["adjusted_cap_minor"]
    if cap is None:
        return "If this repeats, no positive price within your limit gives a net saving."
    price = _price(cap, report["currency"])
    return f"If this repeats, up to {price} per unit would save money within your previous limit."


class OutcomeDialog:
    def __init__(
        self, parent, owner, need, proof, *, handoff=None, handoff_path=None, practice_extra=0
    ):
        import tkinter as tk
        from tkinter import ttk

        terms = inspect_update(owner.round, need, proof)["terms"] if owner.round.pool else None
        self.owner, self.need, self.proof = owner, need, proof
        self.handoff, self.handoff_path = handoff, handoff_path
        self.simulated_time = getattr(owner, "simulated_time", None)
        self._timer = self.reviewed = self.pending = None
        self.window = window = tk.Toplevel(parent)
        window.title("Record pickup outcome")
        if parent.winfo_viewable():
            window.transient(parent)
        window.protocol("WM_DELETE_WINDOW", self.cancel)
        window.bind("<Escape>", lambda _: self.cancel())
        window.bind("<Destroy>", self._release)
        window.columnconfigure(0, weight=1)
        frame = ttk.Frame(window, padding=16)
        frame.grid(sticky="nsew")
        frame.columnconfigure(0, weight=1)
        round_ = owner.round
        money = "pence" if round_.currency == "GBP" else f"{round_.currency} minor units"
        units = need["payload"]["quantity"]
        width = min(490, window.winfo_screenwidth() - 90)
        title = f"{round_.sku}  |  {units} reserved at {round_.pickup.site}"
        ttk.Label(frame, text=title, style="Owner.Offer.TLabel", wraplength=width).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        notice = (
            "Practice uses a simulated count one day later. The temporary vault closes and is deleted when practice ends."
            if self.simulated_time
            else "Use your count after pickup. Include every new unit in stock since your last tally."
        )
        if handoff is not None:
            notice = (
                _handoff_text(handoff)
                + "\nEnter the units your household received and your final count."
            )
        if terms:
            share = terms["pool"]["share_minor"]
            notice += (
                f"\nAgreed share {_price(share, round_.currency)}. "
                "Enter your actual share and personal expenses together as one extra cost."
            )
        self.notice = ttk.Label(frame, text=notice, wraplength=width)
        self.notice.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 10))
        self.entries = {}
        stamp = self.simulated_time or datetime.now(UTC).replace(microsecond=0)
        fields = [
            ("observed_at", "Count time with UTC offset", stamp.isoformat()),
            ("received", "Units received from this order", "24"),
            (
                "paid_minor",
                f"Total paid for items ({money})",
                str(terms["total_minor"]) if terms else "624",
            ),
            (
                "extra_minor",
                f"Extra pickup expenses ({money})",
                str(share + practice_extra) if terms else "90",
            ),
            ("other_restocked", "Other units added since last tally", "0"),
            ("on_hand", "Units on hand after pickup", "32"),
        ]
        for row, (key, label, sample) in enumerate(fields, 2):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
            entry = ttk.Entry(frame, width=30 if key == "observed_at" else 12)
            entry.grid(row=row, column=1, sticky="e", pady=2)
            if self.simulated_time or key in ("observed_at", "other_restocked"):
                entry.insert(0, sample)
            self.entries[key] = entry
        consent = (
            "Save for recall adds your count, costs and signed reservation to this encrypted Twin. "
            "The other agents receive no report."
        )
        if handoff is not None:
            consent = (
                "Save for recall stores your household report, signed reservation and group "
                "handoff in this encrypted Twin. Other agents receive no report."
            )
        ttk.Label(frame, text=consent, wraplength=width).grid(
            row=8, column=0, columnspan=2, sticky="ew", pady=(10, 6)
        )
        self.status = ttk.Label(
            frame,
            style="Owner.Section.TLabel",
            wraplength=width,
            text="Review your report before saving it.",
        )
        self.status.grid(row=9, column=0, columnspan=2, sticky="ew")
        self.note = ttk.Entry(frame)
        buttons = ttk.Frame(frame)
        buttons.grid(row=11, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        buttons.columnconfigure(0, weight=1)
        self.close_button = ttk.Button(buttons, text="Cancel", command=self.cancel)
        self.close_button.grid(row=0, column=0, sticky="w")
        self.review_button = ttk.Button(buttons, text="Review", command=self.review)
        self.review_button.grid(row=0, column=1, padx=6)
        self.save_button = ttk.Button(
            buttons, text="Save for recall", state="disabled", command=self.save
        )
        self.save_button.grid(row=0, column=2)
        window.grab_set()
        self.entries["received"].focus_set()

    def _release(self, event):
        if event.widget is self.window and self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None

    def cancel(self):
        if self.pending is None:
            self.window.destroy()

    def _edit(self, message):
        self.reviewed = None
        for entry in self.entries.values():
            entry.configure(state="normal")
        self.review_button.configure(text="Review", state="normal")
        self.save_button.configure(state="disabled")
        self.status.configure(text=message)

    def review(self):
        from .outcomes import preview

        if self.reviewed is not None:
            self._edit("Review your changes before saving.")
            return
        fields = {}
        if self.handoff is not None:
            fields["handoff"] = self.handoff
        if self.simulated_time:
            fields["now"] = self.simulated_time.timestamp()
        try:
            for key, entry in self.entries.items():
                value = entry.get().strip()
                if key == "observed_at":
                    fields[key] = value
                elif value.isascii() and value.isdigit() and len(value) <= 12:
                    fields[key] = int(value)
                else:
                    entry.focus_set()
                    raise ValueError("Enter each amount in whole units, including zero.")
            report = preview(self.owner.round, self.need, self.proof, **fields)
        except ValueError as exc:
            self.status.configure(text=str(exc))
            return
        self.reviewed = {**fields, "confirm": report["preview_id"]}
        for entry in self.entries.values():
            entry.configure(state="readonly")
        self.review_button.configure(text="Edit")
        self.save_button.configure(state="normal")
        net = _price(report["net_vs_reference_minor"], report["currency"])
        reference = _price(report["reference_unit_minor"], report["currency"])
        expense = ""
        if pool := report.get("pool"):
            expense = (
                f"Agreed share {_price(pool['share_minor'], report['currency'])}. "
                f"Actual total extra cost {_price(report['extra_minor'], report['currency'])}.\n"
            )
            if (
                report["received"] < pool["minimum_units"]
                or report.get("handoff", {}).get("released", 0) > pool["shortfall_units"]
            ):
                expense += "The shortage exceeded the allowance.\n"
        self.repeat = _repeat(report, self.need["payload"]["max_unit_minor"])
        self.status.configure(
            text=(
                f"Received {report['received']} of {report['reserved']} units. "
                f"Counted {report['on_hand']} on hand after adding {report['restocked']}.\n"
                f"{expense}Net saving after expenses is {net} against {reference} per received unit.\n"
                f"{self.repeat}"
            )
        )

    def save(self):
        if self.handoff is not None:
            try:
                current = _message(self.handoff_path)
                unchanged = message_id(current) == message_id(self.handoff)
            except (OSError, ValueError):
                unchanged = False
            if not unchanged:
                self._edit(
                    "Handoff file changed. Check the handoff and refresh status before saving."
                )
                return
        self.save_button.configure(state="disabled")
        self.review_button.configure(state="disabled")
        self.close_button.configure(state="disabled")
        self.status.configure(text="Saving your reviewed report locally.")
        self.pending = self.owner.source.save_outcome(
            self.owner.round, self.need, self.proof, **self.reviewed
        )
        self._finish()

    def _finish(self):
        if not self.pending.done():
            self._timer = self.window.after(30, self._finish)
            return
        self._timer = None
        future, self.pending = self.pending, None
        self.close_button.configure(state="normal")
        # Re-raising a worker exception can retain the Tk thread's frame in a traceback
        # cycle. A later worker collecting that cycle would also finalize the window.
        error = future.exception()
        if error is not None:
            self._edit(
                str(error) if isinstance(error, ValueError) else "Could not save the report."
            )
            return
        identifier, inserted = future.result()
        confirmation = "Saved for recall." if inserted else "Already saved for recall."
        hint = (
            "This practice note expires when the session ends."
            if self.simulated_time
            else "Keep this note ID for your next forecast."
        )
        self.status.configure(text=f"{confirmation} {hint}\n{self.repeat}")
        self.note.insert(0, identifier)
        self.note.configure(state="readonly")
        self.note.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.close_button.configure(text="Done")
        self.close_button.focus_set()
