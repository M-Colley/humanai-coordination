"""Review an optional comparison of household counts against a signed pickup total."""

import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from queue import Empty, SimpleQueue
from threading import Event

from . import count_client
from .cli import _configuration
from .messages import Identity
from .transport import Endpoint

_NOTICE = (
    "Your decision\n"
    "Participation is optional. Enrollment shares a signed public key. "
    "Refresh status and Review count resend your enrollment. "
    "You decide separately whether to submit your count. Random values hide each "
    "count and cancel when every household responds.\n\n"
    "What others learn\n"
    "The coordinator learns the combined count even when the totals differ. "
    "Small groups and known counts can reveal a household's quantity. "
    "This experiment assumes honest participants and a trusted coordinator. "
    "If anyone stops, the check stays incomplete.\n\n"
    "Your records\n"
    "Costs and stock stay in your vault. Closing this window cannot undo a message "
    "already sent."
)
_PRACTICE = (
    "Practice session\n"
    "Two scripted households join you on this computer. "
    "The temporary vault and session files disappear when you close this window."
)
_STATES = {
    "waiting_keys": "Waiting for every household to enroll. Refresh status later.",
    "ready": "Everyone has enrolled. Review your count before deciding whether to share it.",
    "waiting_counts": "The coordinator confirmed your count. Waiting for the remaining households.",
    "matched": "The totals match. Each household still reports its own share.",
    "discrepancy": "The totals differ. Check the delivery. Use humanai-private review for your local record.",
}


class _Worker:
    """Keep the vault and event loop on one worker. Only plain data crosses to Tk."""

    def __init__(self, args, password):
        self.uid, self.session = args.id, args.session
        self.events = SimpleQueue()
        self.answers = SimpleQueue()
        self.stopped = Event()
        self.closed = Event()
        self.running = self.vault = self.owner = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pool.submit(self._open, args, password)

    def _open(self, args, password):
        try:
            from aitwin.vault import Vault

            self.vault = Vault.open(args.vault, password)
            del password
            self.owner = Identity.load(args.key)
            self.endpoint = Endpoint.from_dict(_configuration(args.route), args.route.parent)
            revision, check = count_client._selected(self.vault, args.id, self.owner)
            with self.vault.guard_revision(revision):
                enrolled = os.path.lexists(args.session)
                if enrolled:
                    check.session(args.session)
                elif os.path.lexists(count_client._lock_path(args.session)):
                    raise ValueError("Restore the original private session before continuing.")
                title = (
                    f"{check.round.sku} at {check.round.pickup.site}\n"
                    f"Your household reported {check.received} units. "
                    f"The supplier signed a group total of {check.collected} units.\n"
                    f"{check.bounds_text()}"
                )
            self.events.put(("opened", (title, enrolled)))
        except ImportError:
            self.events.put(("failed", "Install the Twin group to open the encrypted vault."))
        except Exception as exc:
            reason = (
                str(exc) if isinstance(exc, ValueError) else "Check your vault, key and route."
            )
            self.events.put(("failed", reason))

    def _confirm(self, prompt):
        if self.stopped.is_set():
            return False
        self.events.put(("review", prompt))
        return self.answers.get() is True and not self.stopped.is_set()

    async def _request(self, action):
        self.running = (asyncio.get_running_loop(), asyncio.current_task())
        try:
            if self.stopped.is_set():
                raise asyncio.CancelledError
            summary, _ = await count_client.check_group(
                self.vault,
                self.uid,
                self.owner,
                self.endpoint,
                self.session,
                action=action,
                confirm=self._confirm,
            )
            return summary
        finally:
            self.running = None

    def request(self, action):
        self.pool.submit(self._run, action)

    def _run(self, action):
        try:
            self.events.put(("summary", asyncio.run(self._request(action))))
        except asyncio.CancelledError:
            return
        except count_client.EarlierSubmission:
            self.events.put(("earlier", None))
        except Exception as exc:
            reason = (
                str(exc)
                if isinstance(exc, ValueError)
                else (
                    "No verified response. A message may have arrived. "
                    "Keep this session and refresh status before trying again."
                )
            )
            self.events.put(("error", (reason, os.path.lexists(self.session))))

    def _release(self):
        try:
            if self.vault is not None:
                self.vault.close()
        finally:
            self.vault = self.owner = None
            self.closed.set()

    def stop(self):
        if self.stopped.is_set():
            return
        self.stopped.set()
        self.answers.put(False)
        if running := self.running:
            loop, task = running
            with suppress(RuntimeError):  # The request may have just closed its event loop.
                loop.call_soon_threadsafe(task.cancel)
        self.pool.submit(self._release)
        self.pool.shutdown(wait=False)


class CountWindow:
    """Show the owner's local evidence before offering any network action."""

    def __init__(self, root, args, password):
        import tkinter as tk
        from tkinter import font, ttk

        self.root = root
        self.action = "open"
        self.reviewing = self.failed = self.enrolled = self.earlier = False
        self.summary = self.timer = None
        practice = getattr(args, "practice", False)
        self.heading = "Synthetic pickup practice" if practice else "Check the group pickup total"
        self.notice = (
            _PRACTICE + "\n\n" + _NOTICE
            if practice
            else _NOTICE + " Keep the private session file and its .sent file together."
        )
        root.title(self.heading)
        root.protocol("WM_DELETE_WINDOW", self.close)
        width = min(680, root.winfo_screenwidth() - 44)
        height = min(605, root.winfo_screenheight() - 90)
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, 430), min(height, 365))
        root.rowconfigure(0, weight=1)
        root.columnconfigure(0, weight=1)
        frame = ttk.Frame(root, padding=16)
        frame.grid(sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(3, weight=1)
        title = font.Font(root=root, font="TkDefaultFont")
        title.configure(size=16, weight="bold")
        section = font.Font(root=root, font="TkDefaultFont")
        section.configure(size=10, weight="bold")
        body = font.Font(root=root, font="TkTextFont")
        body.configure(size=10)
        self._fonts = title, section, body
        self.title = ttk.Label(frame, text=self.heading, font=title, foreground="#0d514a")
        self.title.grid(sticky="ew")
        self.outcome = ttk.Label(frame, wraplength=width - 40, font=body)
        self.outcome.grid(row=1, sticky="ew", pady=(5, 8))
        self.progress = ttk.Label(
            frame, wraplength=width - 40, font=section, foreground="#12443f"
        )
        self.progress.grid(row=2, sticky="ew", pady=(0, 6))
        pane = ttk.Frame(frame)
        pane.grid(row=3, sticky="nsew")
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(0, weight=1)
        self.details = tk.Text(
            pane,
            width=32,
            height=5,
            font=body,
            background="#ffffff",
            foreground="#243942",
            wrap="word",
            takefocus=True,
            padx=14,
            pady=12,
            relief="flat",
            borderwidth=0,
            spacing2=2,
            highlightthickness=1,
            highlightbackground="#b9cdca",
        )
        self.details.tag_configure("heading", font=section, foreground="#0d514a", spacing3=3)
        self.details.tag_configure("identifier", font="TkFixedFont", foreground="#384e57")
        scroll = ttk.Scrollbar(pane, command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set)
        self.details.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.details.bind("<Tab>", self._next)
        self.details.bind("<Shift-Tab>", self._previous)
        if root.tk.call("tk", "windowingsystem") == "x11":
            self.details.bind("<ISO_Left_Tab>", self._previous)
        self._text(self.notice)
        self.status = ttk.Label(
            frame,
            text="Checking the selected outcome locally.",
            wraplength=width - 40,
            font=section,
            foreground="#12443f",
        )
        self.status.grid(row=4, sticky="ew", pady=(10, 8))
        self.controls = controls = ttk.Frame(frame)
        controls.grid(row=5, sticky="ew")
        controls.columnconfigure((0, 1), weight=1, uniform="action")
        self.buttons = {}
        for name, label, command, row, col in (
            ("enroll", "Review enrollment", lambda: self.start("enroll"), 0, 0),
            ("status", "Refresh status", lambda: self.start("status"), 0, 1),
            ("submit", "Review count", lambda: self.start("submit"), 1, 0),
            ("close", "Close", self.close, 1, 1),
            ("decline", "Cancel", lambda: self._answer(False), 0, 0),
            ("accept", "Enroll", lambda: self._answer(True), 0, 1),
        ):
            button = ttk.Button(controls, text=label, command=command)
            button.grid(row=row, column=col, sticky="ew", padx=3, pady=3)
            self.buttons[name] = button
        self._controls()
        root.bind("<Configure>", self._resize, add="+")
        root.bind("<Destroy>", self._destroy, add="+")
        root.bind("<Escape>", self._escape)
        self.worker = _Worker(args, password)
        self.timer = root.after(30, self._poll)

    @staticmethod
    def _next(event):
        event.widget.tk_focusNext().focus_set()
        return "break"

    @staticmethod
    def _previous(event):
        event.widget.tk_focusPrev().focus_set()
        return "break"

    def _resize(self, event):
        if event.widget is self.root:
            for label in (self.outcome, self.progress, self.status):
                label.configure(wraplength=max(100, event.width - 40))

    def _text(self, text):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        for i, block in enumerate(text.split("\n\n")):
            if i:
                self.details.insert("end", "\n\n")
            heading, newline, body = block.partition("\n")
            if newline:
                self.details.insert("end", heading + "\n", "heading")
                tag = "identifier" if len(body) == 64 and body.isalnum() else ()
                self.details.insert("end", body, tag)
            else:
                self.details.insert("end", block)
        self.details.configure(state="disabled")
        self.details.yview_moveto(0)

    def close(self):
        self.root.withdraw()
        self.stop()
        self._finish_close()

    def _finish_close(self):
        # A disposable practice directory can be removed once SQLite releases the vault.
        if self.worker.closed.is_set():
            self.timer = None
            self.root.destroy()
        else:
            self.timer = self.root.after(25, self._finish_close)

    def _destroy(self, event):
        if event.widget is self.root:
            self.stop()
            self._fonts = ()

    def stop(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        self.worker.stop()

    def _escape(self, _):
        if self.reviewing:
            self._answer(False)
        else:
            self.close()

    def _controls(self):
        ready = self.enrolled and self.summary is not None and self.summary["status"] == "ready"
        self.buttons["submit"].configure(
            text="Review earlier result" if self.earlier else "Review count"
        )
        enabled = {
            "enroll": not self.enrolled,
            "status": self.enrolled,
            "submit": ready or self.earlier,
        }
        for name, allowed in enabled.items():
            button = self.buttons[name]
            if self.reviewing:
                button.grid_remove()
            else:
                button.grid()
            active = allowed and self.action is None and not self.failed
            button.configure(state="normal" if active else "disabled")
        for name in ("decline", "accept"):
            button = self.buttons[name]
            if self.reviewing:
                button.grid()
            else:
                button.grid_remove()
            button.configure(state="normal" if self.reviewing else "disabled")

    def start(self, action):
        if self.action is not None or self.buttons[action].instate(["disabled"]):
            return
        self.action = action
        self.status.configure(
            text="Preparing enrollment."
            if action == "enroll"
            else "Checking the signed group status."
        )
        self._controls()
        self.worker.request("link" if action == "submit" and self.earlier else action)
        self.timer = self.root.after(30, self._poll)

    def _answer(self, accepted):
        if not self.reviewing:
            return
        self.reviewing = False
        self._controls()
        self.title.configure(text=self.heading)
        self._text(self.notice)
        self.status.configure(text="Waiting for confirmation." if accepted else "Cancelling.")
        self.worker.answers.put(accepted)
        self.timer = self.root.after(30, self._poll)

    def _poll(self):
        self.timer = None
        try:
            event, data = self.worker.events.get_nowait()
        except Empty:
            self.timer = self.root.after(30, self._poll)
            return
        if event == "review":
            self.reviewing = True
            enrolling = self.action == "enroll"
            if enrolling:
                title, accept = "Review enrollment", "Enroll"
            elif self.earlier:
                title, accept = "Review earlier result", "Save local status"
            else:
                title, accept = "Review your contribution", "Submit masked count"
            self.title.configure(text=title)
            self.buttons["accept"].configure(text=accept)
            self.status.configure(text="Read the details before you decide. Escape cancels.")
            self._text(data)
            self._controls()
            self.buttons["decline"].focus_set()
            return
        self.action = None
        if event == "opened":
            title, self.enrolled = data
            self.outcome.configure(text=title)
            data = "Refresh status to resume." if self.enrolled else "Review enrollment to begin."
        elif event == "failed":
            self.failed = True
            data = f"Could not open this outcome. {data}"
        elif event == "earlier":
            self.earlier = self.enrolled = True
            self.summary = None
            self.progress.configure(text="")
            data = (
                "You submitted this count before local reviews were available. "
                "Choose Review earlier result to save its status in your vault."
            )
        elif event == "error":
            data, self.enrolled = data
            if not data.startswith("Cancelled"):
                self.earlier = False
                self.summary = None
                self.progress.configure(text="")
        else:
            self.earlier = False
            self.summary = data
            self.enrolled = True
            self.progress.configure(
                text=(
                    f"{data['enrolled']} of {data['members']} households enrolled. "
                    f"{data['submitted']} of {data['members']} counts submitted."
                )
            )
            data = _STATES[data["status"]]
        terminal = (self.summary or {}).get("status")
        color = (
            "#873709" if terminal == "discrepancy" or event in ("failed", "error") else "#0d514a"
        )
        if terminal in ("matched", "discrepancy"):
            self.title.configure(
                text="Pickup totals match"
                if terminal == "matched"
                else "Check the pickup records",
                foreground=color,
            )
        else:
            self.title.configure(text=self.heading, foreground=color)
        self.status.configure(text=data, foreground=color)
        self._controls()
        for name in ("enroll", "submit", "status", "close"):
            if not self.buttons[name].instate(["disabled"]):
                self.buttons[name].focus_set()
                break


def launch(args) -> int:
    """Ask for a hidden vault passphrase and open a single outcome."""
    try:
        import tkinter as tk
        from tkinter import simpledialog
    except ImportError:
        print("The group window requires Python with Tk support.", file=sys.stderr)
        return 1
    root = ui = None
    try:
        root = tk.Tk()
        root.withdraw()
        if getattr(args, "practice", False):
            password = args.practice_passphrase
        else:
            password = simpledialog.askstring(
                "Unlock pickup outcome", "Vault passphrase", show="*", parent=root
            )
        if not password:
            return 0
        try:
            ui = CountWindow(root, args, password)
        finally:
            del password
        root.deiconify()
        root.mainloop()
        return int(ui.failed)
    except tk.TclError:
        print("Could not open the group window. Check your display.", file=sys.stderr)
        return 1
    finally:
        if ui:
            ui.stop()
        if root:
            with suppress(tk.TclError):
                root.destroy()
