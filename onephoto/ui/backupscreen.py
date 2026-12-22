# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""The Backup screen: what is going up, how fast, and what is done.

Opened from the upload button on the main screen (and from Settings).  At
the top, the run as a whole -- an overall progress bar, files and bytes
done, the upload speed and the time left -- with the button that starts or
stops it.  Below, a row for each file going up, with its own progress bar
and speed; how many are still waiting; and the files finished lately, with
how long each took.

The backup service hands over a snapshot a few times a second at most, and
the screen updates from it.  Rows are never rebuilt: an upload's row passes
to the next file in the same place, so the page does not bounce between
files, and the finished list has rows only for the part of it in view.
"""

import time

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.widget import Widget

from .. import backup as B
from .. import theme as T
from ..device import human_size, plural
from .base import Page
from .scrolling import scroll_view
from .settings import Card, _section
from .widgets import Body, Icon, FillBar, RoundedButton, TopBar


ROW_HEIGHT = dp(64)
# Finished rows kept ready above and below the part of the list in view.
SPARE_ROWS = 2


def speed_text(bytes_per_second):
    if bytes_per_second <= 0:
        return ""
    return "%s/s" % human_size(bytes_per_second)


def time_left_text(seconds):
    if seconds <= 0:
        return ""
    if seconds < 60:
        return "under a minute left"
    minutes = int(round(seconds / 60.0))
    if minutes < 60:
        return "about %s left" % plural(minutes, "minute")
    hours, minutes = divmod(minutes, 60)
    if minutes == 0:
        return "about %s left" % plural(hours, "hour")
    return "about %d h %d min left" % (hours, minutes)


def duration_text(seconds):
    if seconds < 1:
        return "under a second"
    if seconds < 60:
        return "%d s" % round(seconds)
    return "%d min %d s" % divmod(int(round(seconds)), 60)


# How a finished file is shown: icon, colour, words.
OUTCOMES = {
    B.UPLOADED: ("check", T.ACCENT, "Uploaded"),
    B.SKIPPED: ("check", T.TEXT_DIM, "Already in OneDrive"),
    B.MISSING: ("eyeoff", T.TEXT_DIM, "No longer on this phone"),
    B.ERROR: ("close", T.DANGER, "Failed: will try again next time"),
    B.STOPPED: ("close", T.TEXT_DIM, "Stopped"),
}


class FileRow(BoxLayout):
    """One file: icon, name, a line of detail, and a bar while uploading."""

    def __init__(self, **kwargs):
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("height", ROW_HEIGHT)
        kwargs.setdefault("spacing", dp(12))
        kwargs.setdefault("padding", (dp(16), dp(8)))
        super().__init__(**kwargs)
        self.icon = Icon(icon="upload", color=T.ACCENT, size_hint=(None, 1),
                         width=dp(24), icon_scale=0.8)
        self.add_widget(self.icon)
        text = BoxLayout(orientation="vertical", spacing=dp(3))
        self.name = Body(font_size=T.FONT_MD, shorten=True,
                         shorten_from="right", max_lines=1)
        self.detail = Body(font_size=T.FONT_XS, color=T.TEXT_DIM,
                           shorten=True, shorten_from="right", max_lines=1)
        self.bar = FillBar(height=dp(4))
        text.add_widget(self.name)
        text.add_widget(self.detail)
        text.add_widget(self.bar)
        self.add_widget(text)

    def show_progress(self, upload):
        self.name.text = upload.name
        self.icon.icon = "upload"
        self.icon.color = T.ACCENT
        self.bar.opacity = 1
        if upload.state == B.CHECKING:
            self.bar.value = 0
            self.detail.text = "%s, checking OneDrive" % human_size(
                upload.size)
            return
        self.bar.value = upload.sent / float(upload.size or 1)
        bits = ["%s of %s" % (human_size(upload.sent),
                              human_size(upload.size))]
        if upload.speed:
            bits.append(speed_text(upload.speed))
        elif not upload.sent:
            bits.append("starting")
        self.detail.text = "  ".join(bits)

    def show_finished(self, finished):
        icon, color, words = OUTCOMES.get(finished.outcome,
                                          OUTCOMES[B.STOPPED])
        self.name.text = finished.name
        self.icon.icon = icon
        self.icon.color = color
        self.bar.opacity = 0
        self.bar.value = 0
        if finished.outcome == B.UPLOADED:
            bits = [human_size(finished.size),
                    "in %s" % duration_text(finished.seconds)]
            if finished.speed:
                bits.append(speed_text(finished.speed))
            self.detail.text = "  ".join(bits)
        else:
            self.detail.text = "%s  %s" % (human_size(finished.size), words)


class FinishedList(Widget):
    """The finished files, with rows only for those in or near view.

    As tall as the whole list, inside the page's ScrollView.  Not a
    RecycleView: that has to do the scrolling itself, and it fills its rows
    by position, so one new file at the top would redraw every row's text.
    Here a row stays with its file for as long as that is in view.
    """

    def __init__(self, scroll, page, **kwargs):
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("height", 0)
        super().__init__(**kwargs)
        self.files = ()
        self._scroll, self._page = scroll, page
        self._rows = {}              # id(Finished) -> (Finished, FileRow)
        # Rows out of use.  How many are in view varies while scrolling, and
        # dropped widgets would pile up for the garbage collector to stop on.
        self._pool = []
        self._trigger = Clock.create_trigger(self._place, -1)
        self.bind(pos=self._trigger, size=self._trigger)
        scroll.bind(scroll_y=self._trigger, size=self._trigger)
        page.bind(size=self._trigger)

    def show(self, files):
        if files == self.files:
            return
        self.files = files
        self.height = len(files) * ROW_HEIGHT
        self._trigger()

    def _in_view(self):
        """The indexes of the files to have rows for."""
        view = self._scroll.height
        bottom = self._scroll.scroll_y * (self._page.height - view)
        first = int((self.top - bottom - view) // ROW_HEIGHT) - SPARE_ROWS
        last = int((self.top - bottom) // ROW_HEIGHT) + SPARE_ROWS
        return range(max(0, first), min(len(self.files), last + 1))

    def _place(self, *_args):
        wanted = [(index, self.files[index]) for index in self._in_view()]
        keep = {id(finished) for _index, finished in wanted}
        spare = [self._rows.pop(key)[1] for key in list(self._rows)
                 if key not in keep]
        for index, finished in wanted:
            held = self._rows.get(id(finished))
            if held is None:
                if spare:
                    row = spare.pop()
                else:
                    row = (self._pool.pop() if self._pool
                           else FileRow(size_hint_x=None))
                    self.add_widget(row)
                row.show_finished(finished)
                # Holding the file keeps its id from being reused.
                held = self._rows[id(finished)] = (finished, row)
            row = held[1]
            row.width = self.width
            row.pos = (self.x, self.top - (index + 1) * ROW_HEIGHT)
        for row in spare:
            self.remove_widget(row)
            self._pool.append(row)


class BackupScreen(Page):
    def __init__(self, app, **kwargs):
        super().__init__(name="backup", **kwargs)
        self.app = app
        self.return_to = "browser"
        self.status = app.backup.status
        self._rows = {}              # key -> FileRow for uploads under way
        self._free_rows = []         # still shown, waiting for the next file

        root = BoxLayout(orientation="vertical")
        self.bar = TopBar(title="Backup", on_back=self.go_back)
        self.bar.show_back(True)
        root.add_widget(self.bar)

        scroll = scroll_view()
        body = BoxLayout(orientation="vertical", size_hint_y=None,
                         padding=(T.PAGE_PAD, dp(10), T.PAGE_PAD, dp(24)),
                         spacing=dp(8))
        body.bind(minimum_height=body.setter("height"))

        # -- the run as a whole ------------------------------------------
        summary = Card(padding=(dp(16), dp(14)), spacing=dp(8))
        self.headline = Body(font_size=T.FONT_LG, bold=True,
                             size_hint_y=None, height=dp(28), shorten=True,
                             shorten_from="right", max_lines=1)
        self.overall = FillBar(height=dp(8))
        self.amounts = Body(font_size=T.FONT_SM, size_hint_y=None,
                            height=dp(20), shorten=True,
                            shorten_from="right", max_lines=1)
        self.rate = Body(font_size=T.FONT_SM, color=T.ACCENT,
                         size_hint_y=None, height=dp(20), shorten=True,
                         shorten_from="right", max_lines=1)
        self.counts = Body(font_size=T.FONT_XS, color=T.TEXT_DIM,
                           size_hint_y=None, height=dp(18), shorten=True,
                           shorten_from="right", max_lines=1)
        for widget in (self.headline, self.overall, self.amounts, self.rate,
                       self.counts):
            summary.add_widget(widget)
        body.add_widget(summary)

        buttons = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(10))
        self.action = RoundedButton(text="Back up now", icon="upload")
        self.action.bind(on_release=lambda *_a: self._primary())
        buttons.add_widget(self.action)
        folders = RoundedButton(text="Folders", icon="folder", outline=True,
                                fg=T.TEXT, size_hint_x=0.55)
        folders.bind(on_release=lambda *_a: app.open_device_folders())
        buttons.add_widget(folders)
        body.add_widget(buttons)

        # -- files ---------------------------------------------------------
        self.active_title = _section("Uploading")
        self.active_card = Card()
        self.waiting = Body(font_size=T.FONT_SM, color=T.TEXT_DIM,
                            size_hint_y=None, height=dp(24),
                            padding=(dp(6), 0))
        self.recent_title = _section("Finished")
        self.recent_card = Card()
        self.recent_list = FinishedList(scroll, body)
        self.recent_card.add_widget(self.recent_list)
        for widget in (self.active_title, self.active_card, self.waiting,
                       self.recent_title, self.recent_card):
            body.add_widget(widget)

        scroll.add_widget(body)
        root.add_widget(scroll)
        self.add_widget(root)
        app.backup.listeners.append(self.on_status)
        self.render(self.status)

    # -- updates -----------------------------------------------------------
    def on_status(self, status):
        self.status = status
        if self.manager is not None and self.manager.current == self.name:
            self.render(status)

    def on_pre_enter(self, *_args):
        self.render(self.app.backup.snapshot())

    def render(self, status):
        self._render_summary(status)
        unfinished = status.total - status.done if status.running else 0
        # Between one file ending and the next starting its row stays put.
        slots = max(len(status.files), min(unfinished, B.UPLOAD_PARALLEL))
        self._render_active(status.files, slots)
        left = unfinished - len(self._rows) - len(self._free_rows)
        if left > 0:
            self.waiting.text = "%s waiting" % plural(left, "more file")
            self.waiting.opacity, self.waiting.height = 1, dp(24)
        else:
            self.waiting.opacity, self.waiting.height = 0, 0
        self._render_recent(status.recent)

    def _render_summary(self, status):
        service = self.app.backup
        running = status.running
        if running and status.total:
            self.headline.text = "Backing up %d of %s" % (
                min(status.done + 1, status.total),
                plural(status.total, "file"))
        elif running:
            self.headline.text = status.message or "Looking for new pictures"
        elif status.message:
            self.headline.text = status.message
        elif service.pending_shared():
            self.headline.text = "%s waiting to upload" % plural(
                service.pending_shared(), "shared item")
        elif service.last_run:
            self.headline.text = "Last backup %s" % time.strftime(
                "%d %b, %H:%M", time.localtime(service.last_run))
        else:
            self.headline.text = "Not backed up yet"
        self.bar.subtitle = ("Uploading %s at a time" % B.UPLOAD_PARALLEL
                             if running else
                             service.last_summary if service.last_run
                             else "")

        if status.bytes_total:
            self.overall.value = status.bytes_done / float(status.bytes_total)
        elif status.total:
            self.overall.value = status.done / float(status.total)
        else:
            self.overall.value = 1.0 if service.last_run and not running \
                else 0.0
        self.overall.opacity = 1 if running or status.total else 0.4

        if status.total:
            self.amounts.text = "%d of %s  %s of %s" % (
                status.done, plural(status.total, "file"),
                human_size(status.bytes_done),
                human_size(status.bytes_total))
        elif not running:
            chosen = self.app.prefs.decided_backup_folders
            names = sorted(f.get("name") or "?" for f in chosen.values())
            self.amounts.text = ("Backing up %s" % ", ".join(names) if names
                                 else "No folders chosen yet: tap Folders")
        else:
            self.amounts.text = ""
        if running and status.speed:
            self.rate.text = "  ".join(t for t in (
                speed_text(status.speed), time_left_text(status.eta)) if t)
        elif running:
            self.rate.text = "Working out the speed..."
        elif status.bytes_sent:
            self.rate.text = "Sent %s" % human_size(status.bytes_sent)
        else:
            self.rate.text = ""
        self.counts.text = "%d uploaded  %d already there  %d failed" % (
            status.uploaded, status.skipped, status.failed) \
            if status.total else ""

        for line, height in ((self.amounts, dp(20)), (self.rate, dp(20)),
                             (self.counts, dp(18))):
            # Lines with nothing to say take no room.
            line.height = height if line.text else 0
            line.opacity = 1 if line.text else 0
        self.overall.height = dp(8) if running or status.total else 0
        if running:
            self.action.text, self.action.icon = "Stop", "close"
            self.action.bg = T.DANGER
        else:
            self.action.text, self.action.icon = "Back up now", "upload"
            self.action.bg = T.ACCENT

    def _render_active(self, files, slots):
        """A row per upload, and no fewer than ``slots`` of those there are."""
        keys = {upload.key for upload in files}
        for key in list(self._rows):
            if key not in keys:
                self._free_rows.append(self._rows.pop(key))
        for upload in files:
            row = self._rows.get(upload.key)
            if row is None:
                if self._free_rows:
                    row = self._free_rows.pop(0)
                else:
                    row = FileRow()
                    self.active_card.add_widget(row)
                self._rows[upload.key] = row
            row.show_progress(upload)
        while self._free_rows and \
                len(self._rows) + len(self._free_rows) > slots:
            self.active_card.remove_widget(self._free_rows.pop())
        shown = bool(self._rows or self._free_rows)
        self.active_title.opacity = 1 if shown else 0
        self.active_title.height = dp(28) if shown else 0
        self.active_card.opacity = 1 if shown else 0

    def _render_recent(self, recent):
        self.recent_list.show(recent)
        shown = bool(recent)
        self.recent_title.opacity = 1 if shown else 0
        self.recent_title.height = dp(28) if shown else 0
        self.recent_card.opacity = 1 if shown else 0

    # -- actions -----------------------------------------------------------
    def _primary(self):
        service = self.app.backup
        if service.status.running:
            service.cancel()
            return
        self.app.start_backup(manual=True)

    def go_back(self):
        self.app.close_backup_screen()
        return True

    def handle_back(self):
        return self.go_back()


__all__ = ["BackupScreen", "FileRow", "FinishedList", "speed_text",
           "time_left_text"]
