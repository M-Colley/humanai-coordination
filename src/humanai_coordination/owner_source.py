"""Keep the encrypted owner vault on one worker for the lifetime of the window."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

from . import twin
from .messages import message_id


class HistoryChanged(ValueError):
    """Selected history lost its publication guard before the decision was sent."""


class StockNotes:
    def __init__(self, executor, vault, ids, *, selection_revision=None):
        self.executor = executor
        self.vault = vault
        self.ids = tuple(ids)
        self.selection_revision = selection_revision
        self._issued = {}

    def preview(self, round_, identity, options):
        return self.executor.submit(
            twin.preview,
            self.vault,
            round_,
            identity.public_key,
            self.ids,
            expected_revision=self.selection_revision,
            **options,
        ).result()

    def publish(self, round_, identity, path, confirm, options):
        need, revision = self.executor.submit(
            twin.publish,
            self.vault,
            round_,
            identity,
            self.ids,
            path,
            confirm=confirm,
            expected_revision=self.selection_revision,
            **options,
        ).result()

        self._issued[message_id(need)] = revision
        return need

    def decision_revision(self, need, history_revision):
        # Files opened in another session have an independent lifetime.
        revision = self._issued.get(message_id(need))
        if revision is None and self.selection_revision is not None:
            raise HistoryChanged("This need came from a different selection.")
        if revision is not None and history_revision not in (None, revision):
            raise HistoryChanged("Review the counts and outcomes together.")
        return revision if revision is not None else history_revision

    def history(self, round_, need, identifiers):
        from datetime import UTC, datetime

        from . import experience

        def review():
            stamp = datetime.now(UTC)
            revision = self.vault.revision()
            observations = experience.selected(
                self.vault, round_, need["sender"], identifiers, stamp, stamp.date()
            )
            with self.vault.guard_revision(revision):
                signed = need["payload"]
                history = experience.replay(
                    {
                        **signed,
                        "owner_limit_minor": signed["max_unit_minor"],
                        "extra_pickup_minor": 0,
                        "minimum_gain_minor": 1,
                    },
                    observations,
                )

                history["source_revision"] = revision
                return history

        return self.executor.submit(review).result()

    @contextmanager
    def guard_history(self, revision):
        """Keep the vault on its worker while the network thread sends one decision."""
        locked = Future()
        finished = Event()

        def protect():
            try:
                with self.vault.guard_revision(revision):
                    locked.set_result(None)
                    finished.wait()
            except BaseException as exc:
                if locked.done():
                    raise
                locked.set_exception(exc)

        task = self.executor.submit(protect)
        try:
            try:
                locked.result()
            except ValueError as exc:
                raise HistoryChanged("Review the current pickup history.") from exc
            yield
        finally:
            finished.set()
            task.result()

    def save_outcome(self, round_, need, proof, *, confirm, **fields):
        from .outcomes import save

        return self.executor.submit(
            save, self.vault, round_, need, proof, confirm=confirm, **fields
        )


@contextmanager
def stock_notes(path, ids, password):
    try:
        from aitwin.vault import Vault
    except ImportError:
        raise ValueError("Install the Twin group with uv sync --locked --group twin.") from None
    with ThreadPoolExecutor(max_workers=1) as executor:
        vault = executor.submit(Vault.open, path, password).result()
        del password
        try:
            yield StockNotes(executor, vault, ids)
        finally:
            executor.submit(vault.close).result()
