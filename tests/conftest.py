"""Keep one Tk interpreter alive across owner tests, including skipped cases."""

import os
import sys

import pytest


@pytest.fixture(scope="session")
def tk_session():
    # Tracebacks can retain a destroyed Tk until a network worker runs cyclic GC.
    # Keep the interpreter on its creating thread, with a new window for each test.
    tk = pytest.importorskip("tkinter")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        pytest.skip("Run under xvfb-run or provide a graphical display.")
    interpreter = tk.Tk()
    interpreter.withdraw()
    try:
        yield interpreter
    finally:
        interpreter.destroy()


@pytest.fixture
def root(tk_session):
    from tkinter import Toplevel

    window = Toplevel(tk_session)
    window.withdraw()
    try:
        yield window
    finally:
        window.destroy()
