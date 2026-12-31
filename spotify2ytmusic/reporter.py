#!/usr/bin/env python3

"""Compact terminal progress reporting for migrations.

Instead of printing several lines per track, the terminal shows a single line
per playlist.  On a terminal it is rewritten in place as tracks are processed:

    [ 3/33] My Road Trip Mix              12/40  add 11  skip 1  dup 0  err 0

When the playlist finishes the line is finalized with a check mark and a
newline, so the next playlist starts on its own line.  When output is not a
terminal (piped to a file, CI), only the final line per playlist is written.
Detailed per-track information is handled separately via the logging module.
"""

import shutil
import sys


def _term_width(default: int = 100) -> int:
    try:
        return shutil.get_terminal_size((default, 20)).columns
    except Exception:
        return default


class TerminalReporter:
    """Renders a one-line-per-playlist progress display."""

    def __init__(self, enabled: bool = True, stream=None):
        self.enabled = enabled
        self.stream = stream or sys.stdout
        self._tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self._last_len = 0
        self._processed = 0
        self.index = 0
        self.total = 0
        self.name = ""
        self.track_total = None

    # ---- playlist framing ---------------------------------------------

    def playlist_start(self, index, total, name, track_total):
        self.index = index
        self.total = total
        self.name = name or ""
        self.track_total = track_total
        self._processed = 0
        if not self.enabled:
            return
        self._render(0, {})

    def track(self, processed, counters):
        self._processed = processed
        if not self.enabled:
            return
        self._render(processed, counters)

    def playlist_finish(self, counters):
        if not self.enabled:
            return
        self._render(self._processed, counters, done=True)
        self.stream.write("\n")
        self.stream.flush()
        self._last_len = 0

    def note(self, message):
        """Print a standalone line (e.g. 'skipped, already completed')."""
        if not self.enabled:
            return
        self._clear()
        if message:
            self.stream.write(message.rstrip() + "\n")
        self.stream.flush()

    # ---- rendering ----------------------------------------------------

    def _clear(self):
        if self._tty and self._last_len:
            self.stream.write("\r" + " " * self._last_len + "\r")
        self._last_len = 0

    def _render(self, processed, c, done=False):
        if not self._tty and not done:
            return  # no in-place updates when output isn't a terminal
        total = self.track_total
        tot_str = str(total) if total is not None else "?"
        mark = "\u2713" if done else " "
        counts = (
            f"add {c.get('added', 0)}  skip {c.get('skipped', 0)}  "
            f"dup {c.get('duplicates', 0)}  err {c.get('errors', 0)}"
        )
        prefix = f"[{self.index:>2}/{self.total:<2}] "
        progress = f" {mark} {processed}/{tot_str}  {counts}"
        # Fixed-width name column so the numbers don't jitter as digits change.
        width = _term_width()
        name_space = max(10, min(40, width - len(prefix) - 52))
        name = self.name
        if len(name) > name_space:
            name = name[: name_space - 1] + "\u2026"
        line = f"{prefix}{name:<{name_space}}{progress}"
        if self._tty:
            line = line[:width]
            pad = max(0, self._last_len - len(line))
            self.stream.write("\r" + line + " " * pad)
            self._last_len = len(line)
        else:
            self.stream.write(line)
        self.stream.flush()
