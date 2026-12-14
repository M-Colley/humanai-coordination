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
