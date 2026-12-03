"""Console styling for the sanity harness (standard library only).

Colour is off when output is not a terminal or NO_COLOR is set; `set_color` overrides that.
"""
import os
import re
import shutil
import sys
import threading

USE_COLOR = False
UNICODE = (getattr(sys.stdout, "encoding", "") or "").lower().startswith("utf")
_CODES = {"bold": "1", "dim": "2", "inv": "7", "red": "31", "green": "32", "yellow": "33", "cyan": "36", "gray": "90"}

SYMBOL = {"PASS": "✔" if UNICODE else "+", "FAIL": "✘" if UNICODE else "x", "NOT_RUN": "○" if UNICODE else "-"}
LABEL = {"PASS": "PASS", "FAIL": "FAIL", "NOT_RUN": "SKIP"}
STATUS_COLOR = {"PASS": "green", "FAIL": "red", "NOT_RUN": "yellow"}


def set_color(mode: str) -> None:
    """mode: auto | always | never."""
    global USE_COLOR
    USE_COLOR = mode == "always" or (mode == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)


def paint(text: str, *styles: str) -> str:
    if not USE_COLOR or not styles:
        return text
    return "\033[" + ";".join(_CODES[s] for s in styles) + "m" + text + "\033[0m"


def bar(done: int, total: int, width: int = 12) -> str:
    filled = int(width * done / total) if total else 0
    full, empty = ("█", "░") if UNICODE else ("#", "-")
    return paint(full * filled, "green") + paint(empty * (width - filled), "gray")


def rule(width: int = 60) -> str:
    return paint(("─" if UNICODE else "-") * width, "gray")


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ERASE_LINE = "\r\x1b[2K"


class _FooterStream:
    """Stands in for sys.stdout while a LiveStatus is active: every write goes through the footer logic."""

    def __init__(self, real, live: "LiveStatus") -> None:
        self._real, self._live = real, live

    def write(self, text: str) -> int:
        return self._live._write(text)

    def flush(self) -> None:
        self._real.flush()

    def __getattr__(self, name: str):
        return getattr(self._real, name)


class LiveStatus:
    """One status line kept at the bottom of the terminal while normal output scrolls above it.

    Terminal only: it uses cursor control, so it must not be active when output goes to a file, a pipe, `tee` or CI
    (the caller decides). Nothing in the harness has to know about it: it replaces sys.stdout, erases the footer
    before every write and repaints it after every complete line and once per interval, so a long step still shows
    the elapsed time moving.
    """

    def __init__(self, render, stream=None, interval: float = 1.0) -> None:
        self._render, self._real, self._interval = render, stream or sys.stdout, interval
        self._lock = threading.RLock()
        self._visible = False
        self._at_line_start = True
        self._stop = threading.Event()
        self._thread = None
        self._saved = None

    def start(self) -> None:
        self._saved = sys.stdout
        sys.stdout = _FooterStream(self._real, self)
        with self._lock:
            self.redraw()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        with self._lock:
            self._erase()
            self._real.flush()
        if self._saved is not None:
            sys.stdout = self._saved
            self._saved = None

    def redraw(self) -> None:
        with self._lock:
            self._erase()
            self._draw()

    # -- internals
    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self.redraw()

    def _write(self, text: str) -> int:
        with self._lock:
            self._erase()
            written = self._real.write(text)
            if text:
                self._at_line_start = text.endswith("\n")
            self._draw()
            return written

    def _erase(self) -> None:
        if self._visible:
            self._real.write(ERASE_LINE)
            self._visible = False

    def _draw(self) -> None:
        if not self._at_line_start:  # in the middle of a line: drawing now would corrupt it
            return
        try:
            text = self._render()
        except Exception:  # a broken status line must never break the output
            return
        if not text:
            return
        width = shutil.get_terminal_size((100, 24)).columns - 1
        if len(_ANSI.sub("", text)) > width:
            cut = "…" if UNICODE else "..."  # the ASCII fallback must not print a character it cannot encode
            text = _ANSI.sub("", text)[:max(width - len(cut), 1)] + cut
        self._real.write(text)
        self._real.flush()
        self._visible = True


def note(text: str) -> None:
    """Dim, indented progress line printed under a step."""
    print(paint(f"      {'…' if UNICODE else '...'} {text}", "gray"), flush=True)
