# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""The Backup screen: what is going up, how fast, and what is done.

Opened from the upload button on the main screen (and from Settings).  At
the top, the run as a whole -- an overall progress bar, files and bytes
done, the upload speed and the time left -- with the button that starts or
stops it.  Below, a row for each file going up, with its own progress bar
and speed; how many are still waiting; and the files finished lately, with
how long each took.

The backup service publishes a snapshot whenever something changes (file
progress at most a few times a second); the screen redraws from it.  Rows
for uploads in progress are kept and updated rather than rebuilt, so their
bars move smoothly.
"""

import time

from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.scrollview import ScrollView

from .. import backup as B
from .. import theme as T
from ..device import human_size, plural
from .base import Page
from .settings import Card, _section
from .widgets import Body, Icon, FillBar, RoundedButton, TopBar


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
        kwargs.setdefault("height", dp(64))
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


class BackupScreen(Page):
    def __init__(self, app, **kwargs):
        super().__init__(name="backup", **kwargs)
        self.app = app
        self.return_to = "browser"
        self.status = app.backup.status
        self._rows = {}              # key -> FileRow for uploads under way
        self._recent_keys = None

        root = BoxLayout(orientation="vertical")
        self.bar = TopBar(title="Backup", on_back=self.go_back)
        self.bar.show_back(True)
        root.add_widget(self.bar)

        scroll = ScrollView(do_scroll_x=False)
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
        self.render(self.app.backup.status)

    def render(self, status):
        self._render_summary(status)
        self._render_active(status.files)
        left = status.total - status.done - len(status.files)
        if status.running and left > 0:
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

    def _render_active(self, files):
        keys = [upload.key for upload in files]
        for key in list(self._rows):
            if key not in keys:
                self.active_card.remove_widget(self._rows.pop(key))
        for upload in files:
            row = self._rows.get(upload.key)
            if row is None:
                row = self._rows[upload.key] = FileRow()
                self.active_card.add_widget(row)
            row.show_progress(upload)
        shown = bool(files)
        self.active_title.opacity = 1 if shown else 0
        self.active_title.height = dp(28) if shown else 0
        self.active_card.opacity = 1 if shown else 0

    def _render_recent(self, recent):
        keys = tuple((f.key, f.outcome) for f in recent)
        if keys == self._recent_keys:
            return
        self._recent_keys = keys
        self.recent_card.clear_widgets()
        for finished in recent:
            row = FileRow()
            row.show_finished(finished)
            self.recent_card.add_widget(row)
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


__all__ = ["BackupScreen", "FileRow", "speed_text", "time_left_text"]
