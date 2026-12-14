"""Choose dated counts for one local forecast without putting note IDs on the command line."""

from datetime import UTC, datetime
from queue import Empty, SimpleQueue
from threading import Thread

from . import household, stock_book

_GREEN = "#12443f"


def _run(results, function, *args):
    # The source dispatches to its own vault worker. Keep both waits outside Tk.
    try:
        value = function(*args)
    except stock_book.BookChanged as exc:
        results.put((stock_book.BookChanged, str(exc)))
    except ValueError as exc:
        results.put((None, str(exc)))
    except Exception:
        results.put(
            (None, "Could not complete the local operation. Scan again to check the counts.")
        )
    else:
        results.put((value, None))


class StockPicker:
    def __init__(self, parent, source, sku):
        import tkinter as tk
        from tkinter import font, ttk

        self.source, self.sku = source, sku
        self.book = self.result = self.pending = self._timer = None
        self._results = SimpleQueue()
        self._closing = False
        self._selected = False
        self.window = win = tk.Toplevel(parent)
        win.title("Choose stock counts")
        if parent.winfo_viewable():
            win.transient(parent)
        win.protocol("WM_DELETE_WINDOW", self.cancel)
        win.bind("<Escape>", lambda _: self.cancel())
        win.bind("<Destroy>", self._release)
        width = min(730, win.winfo_screenwidth() - 56)
        height = min(645, win.winfo_screenheight() - 96)
        win.geometry(f"{width}x{height}")
        win.minsize(min(575, width), min(545, height))
        win.rowconfigure(0, weight=1)
        win.columnconfigure(0, weight=1)
        body = ttk.Frame(win, padding=16)
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)
        title = font.Font(root=win, font="TkDefaultFont")
        title.configure(size=15, weight="bold")
        bold = font.Font(root=win, font="TkDefaultFont")
        bold.configure(weight="bold")
        self._fonts = title, bold
        ttk.Label(body, text="Choose stock counts", font=title, foreground=_GREEN).grid(
            row=0, sticky="w"
        )
        privacy = ttk.Label(
            body,
            text=(
                f"A scan decrypts your vault locally. It shows only {sku} counts you approved "
                "for recall. Nothing is sent to other agents."
            ),
        )
        privacy.grid(row=1, sticky="ew", pady=(4, 10))

        bar = ttk.Frame(body)
        bar.grid(row=2, sticky="ew", pady=(0, 6))
        bar.columnconfigure(1, weight=1)
        self.scan_button = ttk.Button(bar, text="Scan counts", command=self.scan)
        self.scan_button.grid(row=0, column=0, sticky="w")
        self.summary = ttk.Label(bar, font=bold, foreground=_GREEN)
        self.summary.grid(row=0, column=1, sticky="w", padx=12)
        self.all_button = ttk.Button(bar, text="Select all", command=self.select_all)
        self.all_button.grid(row=0, column=2, padx=(0, 6))
        self.clear_button = ttk.Button(bar, text="Clear", command=self.clear)
        self.clear_button.grid(row=0, column=3)

        table = ttk.Frame(body)
        table.grid(row=3, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        style = ttk.Style(win)
        style.configure("Stock.Treeview", rowheight=bold.metrics("linespace") + 10)
        style.map(
            "Stock.Treeview",
            background=[("selected", "#196456")],
            foreground=[("selected", "#ffffff")],
        )
        columns = (
            ("day", "Date (UTC)", 132),
            ("on_hand", "On hand", 90),
            ("restocked", "Restocked", 100),
            ("kind", "Source", 92),
        )
        self.rows = ttk.Treeview(
            table,
            columns=[c[0] for c in columns],
            show="headings",
            height=4,
            style="Stock.Treeview",
            selectmode="extended",
        )
        for key, label, space in columns:
            self.rows.heading(key, text=label)
            self.rows.column(key, width=space, anchor="center")
        self.rows.tag_configure("stripe", background="#edf5f3")
        self.rows.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(table, command=self.rows.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.rows.configure(yscrollcommand=scrollbar.set)
        self.rows.bind("<<TreeviewSelect>>", self._controls)
        self.rows.bind("<Button-1>", self._toggle)
        self.rows.bind("<space>", self._toggle)
        self.rows.bind("<Up>", self._move)
        self.rows.bind("<Down>", self._move)
        self.empty = ttk.Label(
            table,
            text="Scan to view counts here.",
            background="white",
            foreground="#52605d",
            padding=4,
        )
        self.empty.place(relx=0.5, rely=0.58, anchor="center")
        guidance = ttk.Label(
            body,
            text=(
                "Click rows or press Space to select one count per date. Include every date in "
                "the range. A forecast needs at least three usable intervals across seven days."
            ),
        )
        guidance.grid(row=4, sticky="ew", pady=(6, 10))

        form = ttk.LabelFrame(body, text="Add a count to your vault", padding=(10, 6))
        form.grid(row=5, sticky="ew")
        self.entries = {}
        for column, (key, label) in enumerate(
            (("day", "UTC date (YYYY-MM-DD)"), ("on_hand", "On hand"), ("restocked", "Restocked"))
        ):
            form.columnconfigure(column, weight=1)
            ttk.Label(form, text=label).grid(row=0, column=column, sticky="w")
            entry = ttk.Entry(form, width=14 if key == "day" else 8)
            entry.grid(row=1, column=column, sticky="ew", padx=(0, 10), pady=(3, 0))
            self.entries[key] = entry
        self.entries["day"].insert(0, datetime.now(UTC).date().isoformat())
        self.save_button = ttk.Button(form, text="Save for recall", command=self.save)
        self.save_button.grid(row=1, column=3, sticky="e")
        note = ttk.Label(
            form,
            text=(
                "Under Restocked, enter every unit added since your previous count. Enter zero "
                "for your first count. Cancel keeps any counts you saved."
            ),
        )
        note.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(5, 0))
        self.status = ttk.Label(
            body,
            font=bold,
            foreground=_GREEN,
            text="Scan to begin. You choose which counts to use.",
        )
        self.status.grid(row=6, sticky="ew", pady=(10, 8))
        actions = ttk.Frame(body)
        actions.grid(row=7, sticky="ew")
        actions.columnconfigure(0, weight=1)
        self.cancel_button = ttk.Button(actions, text="Cancel", command=self.cancel)
        self.cancel_button.grid(row=0, column=0, sticky="w")
        self.choose_button = ttk.Button(actions, text="Use selected counts", command=self.choose)
        self.choose_button.grid(row=0, column=1, sticky="e")

        def resize(event):
            if event.widget is win:
                for label in (privacy, guidance, self.status):
                    label.configure(wraplength=event.width - 42)
                note.configure(wraplength=event.width - 66)

        win.bind("<Configure>", resize)
        self._controls()
        win.grab_set()
        self.scan_button.focus_set()

    def _release(self, event):
        if event.widget is self.window:
            if self._timer is not None:
                self.window.after_cancel(self._timer)
            self._fonts = ()

    def _controls(self, event=None):
        busy = self.pending is not None
        ready = self.book is not None and not busy
        total = len(self.book.rows) if self.book else 0
        count = len(self.rows.selection())
        self.summary.configure(text=f"{count} of {total} selected" if self.book else "")
        if event and ready and total and (count or self._selected):
            self._status(
                "Check the selected dates before reviewing your local forecast."
                if count
                else "Choose counts for your forecast."
            )
        self._selected = bool(count)
        self.scan_button.configure(state="disabled" if busy else "normal")
        for widget in (*self.entries.values(), self.save_button):
            widget.configure(state="normal" if ready else "disabled")
        self.all_button.configure(state="normal" if ready and total > count else "disabled")
        for button in (self.clear_button, self.choose_button):
            button.configure(state="normal" if ready and count else "disabled")

    def _move(self, event):
        # Let the owner navigate with arrows without clearing earlier selections.
        current = self.rows.focus()
        if current:
            item = self.rows.next(current) if event.keysym == "Down" else self.rows.prev(current)
            if item:
                self.rows.focus(item)
                self.rows.see(item)
        return "break"

    def _toggle(self, event):
        if self.pending is not None:
            return "break"
        item = self.rows.focus() if event.keysym == "space" else self.rows.identify_row(event.y)
        if item:
            self.rows.focus_set()
            self.rows.focus(item)
            self.rows.selection_toggle(item)
        return "break"

    def select_all(self):
        self.rows.selection_set(self.rows.get_children())

    def clear(self):
        self.rows.selection_set(())

    def _status(self, text, error=False):
        self.status.configure(text=text, foreground="#993716" if error else _GREEN)

    def _start(self, action, message, function, *args):
        if self.pending is not None:
            return
        self.pending = action
        self.rows.configure(selectmode="none")
        if action == "scan":
            self.book = None
            self.rows.delete(*self.rows.get_children())
            self.empty.place_forget()
        self._controls()
        self._status(message)
        Thread(
            target=_run, args=(self._results, function, self.source, self.sku, *args), daemon=True
        ).start()
        self._timer = self.window.after(30, self._finish)

    def scan(self):
        self._start("scan", "Reading counts on this device…", stock_book.read)

    def save(self):
        try:
            day = household._day(self.entries["day"].get().strip())
            amounts = [self.entries[key].get().strip() for key in ("on_hand", "restocked")]
            if not all(
                value.isascii() and value.isdigit() and len(value) <= 7 for value in amounts
            ):
                raise ValueError("Enter whole quantities, including zero.")
        except ValueError as exc:
            self._status(str(exc), error=True)
            return
        self._start(
            "save",
            "Saving your count locally…",
            stock_book.add,
            self.book,
            day,
            *map(int, amounts),
        )

    def choose(self):
        selected = tuple(sorted(map(int, self.rows.selection())))
        if selected:
            self._start(
                "choose", "Checking your selection…", stock_book.select, self.book, selected
            )

    def cancel(self):
        if self.pending is None:
            self.window.destroy()
            return
        self._closing = True
        self.cancel_button.configure(state="disabled")
        self._status(
            "Closing after this local operation finishes. Any saved count stays in the vault."
        )

    def _finish(self):
        self._timer = None
        try:
            value, error = self._results.get_nowait()
        except Empty:
            self._timer = self.window.after(30, self._finish)
            return
        action, self.pending = self.pending, None
        if self._closing:
            self.window.destroy()
            return
        if error is not None:
            if value is stock_book.BookChanged:
                self.book = None
                self.rows.delete(*self.rows.get_children())
                self.empty.place_forget()
            self._status(error or "Check the counts and try again.", error=True)
        elif action == "choose":
            self.result = value
            self.window.destroy()
            return
        else:
            self.book = value
            self.rows.delete(*self.rows.get_children())
            for i, row in enumerate(value.rows):
                self.rows.insert(
                    "",
                    "end",
                    iid=str(i),
                    values=(
                        row.day.isoformat(),
                        row.on_hand,
                        row.restocked,
                        "Pickup" if row.pickup else "Stock note",
                    ),
                    tags=("stripe",) if i % 2 else (),
                )
            if value.rows:
                self.empty.place_forget()
                self.rows.focus("0")
                self.rows.focus_set()
            else:
                self.empty.configure(text="No eligible counts yet. Add one below.")
                self.empty.place(relx=0.5, rely=0.58, anchor="center")
            self.scan_button.configure(text="Scan again")
            self._status(
                "Choose counts for your forecast."
                if value.rows
                else "Enter your first count below."
            )
        self.rows.configure(selectmode="extended")
        self._controls()
        if action == "save" and error is None:
            for key in ("on_hand", "restocked"):
                self.entries[key].delete(0, "end")
            self.rows.yview_moveto(1)
            self._status("Saved for recall. Choose counts from the updated list.")


def choose_counts(parent, source, sku):
    """Return the owner-selected stock source. Cancel leaves the forecast closed."""
    dialog = StockPicker(parent, source, sku)
    parent.wait_window(dialog.window)
    return dialog.result
