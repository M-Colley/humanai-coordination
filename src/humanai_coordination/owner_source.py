"""Keep the encrypted owner vault on one worker for the lifetime of the window."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from . import twin


class StockNotes:
    def __init__(self, executor, vault, ids):
        self.executor = executor
        self.vault = vault
        self.ids = tuple(ids)

    def preview(self, round_, identity, options):
        return self.executor.submit(
            twin.preview, self.vault, round_, identity.public_key, self.ids, **options
        ).result()

    def publish(self, round_, identity, path, confirm, options):
        return self.executor.submit(
            twin.publish, self.vault, round_, identity, self.ids, path, confirm=confirm, **options
        ).result()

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
                return experience.replay(
                    {
                        **signed,
                        "owner_limit_minor": signed["max_unit_minor"],
                        "extra_pickup_minor": 0,
                        "minimum_gain_minor": 1,
                    },
                    observations,
                )

        return self.executor.submit(review).result()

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
