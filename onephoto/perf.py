# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""An opt-in performance log, to find out where a real phone spends time.

Switched on from Settings, it appends one line per event to a text file the
user can then send from Settings too:

* one-off events -- startup, each folder load, view switches, drive index
  syncs -- are written as they happen, with how long they took;
* frequent ones -- network requests, thumbnail downloads, decodes, frames --
  are summed and written as one summary line per kind every few seconds
  (count, average, worst), so the log stays small and cheap to keep.

It records numbers only: timings, counts, request kinds and opaque folder
ids.  No file or folder names, no addresses, no account details.

When switched off, every call returns after one attribute check, so the
hooks can stay in hot paths.
"""

import os
import platform
import threading
import time
from contextlib import contextmanager

# Roughly when the process started: this module is imported early.
STARTED = time.time()
SUMMARY_SECONDS = 10
MAX_BYTES = 2 * 1024 * 1024
SLOW_FRAME = 1 / 30.0                # a frame longer than this is "slow"


class PerfLog:
    def __init__(self):
        self.enabled = False
        self.path = None
        self.requests = 0            # counted even when off: cheap, and
                                     # loads report how many they made
        self._lock = threading.Lock()
        self._samples = {}           # name -> [count, total, worst]
        self._frames = [0, 0, 0.0]   # frames, slow frames, worst seconds
        self._frame_event = None
        self._summary_event = None
        self._screen = lambda: ""
        self._written = 0
        self._skip_frame = False

    # -- setup -------------------------------------------------------------
    def configure(self, path, enabled, screen=None):
        self.path = path
        if screen is not None:
            self._screen = screen
        self.set_enabled(enabled)

    def set_enabled(self, enabled):
        if enabled == self.enabled:
            return
        self.enabled = enabled
        from kivy.clock import Clock
        if enabled:
            self._write_header()
            self._frame_event = Clock.schedule_interval(self._frame, 0)
            self._summary_event = Clock.schedule_interval(
                lambda _dt: self.flush(), SUMMARY_SECONDS)
        else:
            self.flush()
            for event in (self._frame_event, self._summary_event):
                if event is not None:
                    event.cancel()
            self._frame_event = self._summary_event = None

    def _write_header(self):
        from kivy.core.window import Window
        from kivy.metrics import Metrics
        from . import __version__, droid
        self.event("log.start", version=__version__,
                   platform="android" if droid.IS_ANDROID else
                   platform.system().lower(),
                   sdk=droid.sdk_int(), window="%dx%d" % tuple(Window.size),
                   density=round(Metrics.density, 2))

    # -- recording ---------------------------------------------------------
    def event(self, name, **fields):
        """Write one line now: elapsed time, name, then key=value pairs."""
        if not self.enabled:
            return
        parts = ["%9.3f" % (time.time() - STARTED), name]
        parts += ["%s=%s" % (key, _value(value))
                  for key, value in sorted(fields.items())]
        self._append(" ".join(parts) + "\n")

    def sample(self, name, value):
        """Add to a summary written every few seconds (count/avg/max)."""
        if not self.enabled:
            return
        with self._lock:
            entry = self._samples.get(name)
            if entry is None:
                self._samples[name] = [1, value, value]
            else:
                entry[0] += 1
                entry[1] += value
                if value > entry[2]:
                    entry[2] = value

    def request(self, kind, seconds, status=0):
        """A network request finished (or failed, status 0)."""
        self.requests += 1
        if not self.enabled:
            return
        self.sample("request.%s.ms" % kind, seconds * 1000)
        if status >= 400 or status == 0:
            self.sample("request.%s.failed" % kind, 1)

    @contextmanager
    def timed(self, name, **fields):
        start = time.time()
        try:
            yield fields                 # the block may add fields
        finally:
            self.event(name, ms=(time.time() - start) * 1000, **fields)

    def paused(self):
        """The app went to the background: its clock stops meanwhile."""
        self.event("app.pause", screen=self._screen())
        self.flush()

    def resumed(self):
        """Back in front.  The first frame's time is the time away, not a
        slow frame, so it is left out."""
        self._skip_frame = True
        self.event("app.resume", screen=self._screen())

    def _frame(self, dt):
        if self._skip_frame:
            self._skip_frame = False
            return
        frames = self._frames
        frames[0] += 1
        if dt > SLOW_FRAME:
            frames[1] += 1
        if dt > frames[2]:
            frames[2] = dt

    def flush(self):
        """Write the summaries gathered since the last flush."""
        with self._lock:
            samples, self._samples = self._samples, {}
            frames, self._frames = self._frames, [0, 0, 0.0]
        if not self.path:
            return
        lines = []
        stamp = "%9.3f" % (time.time() - STARTED)
        if frames[0]:
            lines.append("%s frames n=%d slow=%d worst_ms=%.1f screen=%s\n" % (
                stamp, frames[0], frames[1], frames[2] * 1000,
                self._screen()))
        for name in sorted(samples):
            count, total, worst = samples[name]
            lines.append("%s summary %s n=%d avg=%s max=%s\n" % (
                stamp, name, count, _value(total / count), _value(worst)))
        if lines:
            self._append("".join(lines))

    # -- the file ----------------------------------------------------------
    def _append(self, text):
        if not self.path:
            return
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(text)
                self._written += len(text)
                if self._written > 64 * 1024:
                    self._written = 0
                    self._trim()
            except OSError:
                pass

    def _trim(self):
        """Keep the newest half once the file passes MAX_BYTES."""
        if os.path.getsize(self.path) <= MAX_BYTES:
            return
        with open(self.path, "r", encoding="utf-8") as fh:
            text = fh.read()
        keep = text[-MAX_BYTES // 2:]
        keep = keep[keep.find("\n") + 1:]
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(keep)

    def size(self):
        try:
            return os.path.getsize(self.path) if self.path else 0
        except OSError:
            return 0

    def clear(self):
        with self._lock:
            try:
                os.remove(self.path)
            except (OSError, TypeError):
                pass


def _value(value):
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return "%.1f" % value
    return str(value).replace(" ", "_")


def request_kind(url):
    """What a Graph request was for, without any of its address."""
    if "/delta" in url:
        return "delta"
    if "/thumbnails/" in url:
        return "thumbnail"
    if "/children" in url:
        return "children"
    if url.endswith("/content") or "/content?" in url:
        return "content"
    if "createUploadSession" in url:
        return "upload_session"
    if "/me/drive" in url and ":" in url.split("/me/drive", 1)[1]:
        return "path"
    return "other"


log = PerfLog()

__all__ = ["log", "PerfLog", "request_kind", "STARTED"]
