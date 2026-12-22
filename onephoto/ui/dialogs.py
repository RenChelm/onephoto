# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""The small dialogs: a question, a name to type, the details of a file."""

import calendar
import time

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, RoundedRectangle
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.modalview import ModalView

from .. import theme as T
from ..device import human_size, media_text, plural
from .scrolling import scroll_view
from .widgets import Body, Field, RoundedButton


class Wrapped(Body):
    """Text as tall as it needs to be at the width it is given."""

    def __init__(self, **kwargs):
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("height", 0)   # empty, it takes no room
        super().__init__(**kwargs)
        self.bind(texture_size=self._fit)

    def _sync_text_size(self, *_args):
        self.text_size = (self.width, None)

    def _fit(self, *_args):
        self.height = self.texture_size[1]


class Dialog(ModalView):
    """A rounded panel, high enough up that the keyboard does not cover it."""

    TOP = 0.86                       # of the window's height

    def __init__(self, title, **kwargs):
        kwargs.setdefault("size_hint", (None, None))
        kwargs.setdefault("background", "")
        kwargs.setdefault("background_color", (0, 0, 0, 0))
        kwargs.setdefault("overlay_color", T.SCRIM)
        super().__init__(**kwargs)
        self.body = BoxLayout(orientation="vertical", size_hint=(1, None),
                              padding=(dp(20), dp(16)), spacing=dp(12))
        self.heading = Wrapped(text=title, bold=True, font_size=T.FONT_LG)
        self.body.add_widget(self.heading)
        self.add_widget(self.body)
        self.width = min(Window.width - dp(32), dp(460))
        self.body.bind(minimum_height=self._fit)
        self.bind(pos=self._redraw, size=self._redraw)
        self._redraw()

    def _fit(self, _body, height):
        self.body.height = height
        self.height = height
        self._align_center()

    def _align_center(self, *_args):
        self.center_x = Window.width / 2.0
        self.top = Window.height * self.TOP

    def _redraw(self, *_args):
        self.canvas.before.clear()
        with self.canvas.before:
            Color(*T.SURFACE)
            RoundedRectangle(pos=self.pos, size=self.size,
                             radius=[dp(18)] * 4)

    def add_buttons(self, label, action, danger=False, cancel=True):
        row = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(10))
        if cancel:
            back = RoundedButton(text="Cancel", outline=True, fg=T.TEXT)
            back.bind(on_release=lambda *_a: self.dismiss())
            row.add_widget(back)
        button = RoundedButton(text=label,
                               bg=T.DANGER if danger else T.ACCENT)
        button.bind(on_release=lambda *_a: action())
        row.add_widget(button)
        self.body.add_widget(row)
        self.ok = button


class Confirm(Dialog):
    def __init__(self, title, message, label, on_yes, danger=False,
                 **kwargs):
        super().__init__(title, **kwargs)
        self.message = Wrapped(text=message, color=T.TEXT_DIM)
        self.body.add_widget(self.message)
        self.add_buttons(label, self._yes, danger=danger)
        self._on_yes = on_yes

    def _yes(self):
        # Once: the button still takes taps while the dialog fades.
        on_yes, self._on_yes = self._on_yes, None
        self.dismiss()
        if on_yes:
            on_yes()


# What OneDrive refuses in a name.
BAD_IN_NAMES = '\\/:*?"<>|'


def name_problem(name):
    """Why ``name`` cannot be a file's or folder's, or ""."""
    if not name:
        return "Type a name."
    if any(ch in BAD_IN_NAMES or ord(ch) < 32 for ch in name):
        return "A name cannot contain  %s" % " ".join(BAD_IN_NAMES)
    if name.endswith("."):
        return "A name cannot end in a full stop."
    if len(name) > 250:
        return "That name is too long."
    return ""


class AskName(Dialog):
    def __init__(self, title, name, label, on_name, **kwargs):
        super().__init__(title, **kwargs)
        self.field = Field(text=name)
        self.field.bind(on_text_validate=lambda *_a: self.submit())
        self.body.add_widget(self.field)
        self.problem = Wrapped(text="", color=T.DANGER, font_size=T.FONT_SM)
        self.body.add_widget(self.problem)
        self.add_buttons(label, self.submit)
        self._on_name = on_name

    def on_open(self):
        # A moment later, or the tap that opened it takes the focus away.
        Clock.schedule_once(
            lambda _dt: setattr(self.field, "focus", True), 0.15)

    def submit(self):
        name = self.field.text.strip()
        self.problem.text = name_problem(name)
        if self.problem.text:
            return
        on_name, self._on_name = self._on_name, None
        self.field.focus = False
        self.dismiss()
        if on_name:
            on_name(name)


# --------------------------------------------------------------- details
def when_text(stamp):
    """Graph's UTC time as this phone's date and time, or ""."""
    try:
        seconds = calendar.timegm(time.strptime(stamp[:19],
                                                "%Y-%m-%dT%H:%M:%S"))
        if seconds <= 0:
            return ""
        return time.strftime("%d %b %Y, %H:%M", time.localtime(seconds))
    except (ValueError, TypeError, OverflowError, OSError):
        return ""


def size_text(size):
    if size < 1024:
        return human_size(size)
    return "%s (%s bytes)" % (human_size(size), format(int(size), ","))


def length_text(milliseconds):
    seconds = int(round(milliseconds / 1000.0))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, seconds)
    return "%d:%02d" % (minutes, seconds)


def detail_rows(item, tally=None):
    """(label, value) for everything known about ``item``."""
    raw = item.raw
    rows = [("Name", item.name)]
    if item.is_folder:
        rows.append(("Type", "Folder"))
    else:
        noun = "Picture" if item.is_image else (
            "Video" if item.is_video else "File")
        kind = item.mime or item.content_type
        rows.append(("Type", "%s (%s)" % (noun, kind)))
    if item.size or not item.is_folder:
        rows.append(("Size", size_text(item.size)))
    if item.is_folder:
        if "childCount" in (raw.get("folder") or {}):
            rows.append(("Contains", plural(item.child_count, "item")))
        if tally is not None and tally.done:
            rows.append(("Pictures and videos, subfolders included",
                         media_text(tally.total, tally.videos) or "None"))
    rows.append(("Location", "OneDrive" + (
        item.parent_path if item.parent_path != "/" else "")))

    image, video = raw.get("image") or {}, raw.get("video") or {}
    photo = raw.get("photo") or {}
    width = image.get("width") or video.get("width")
    height = image.get("height") or video.get("height")
    if width and height:
        text = "%d x %d" % (width, height)
        if not item.is_video:
            text += " (%.1f MP)" % (width * height / 1e6)
        rows.append(("Resolution", text))
    if video.get("duration"):
        rows.append(("Length", length_text(video["duration"])))
    if video.get("frameRate"):
        rows.append(("Frame rate", "%.0f fps" % video["frameRate"]))

    info = raw.get("fileSystemInfo") or {}
    for label, stamp in (
            ("Taken", item.taken),
            ("Created", info.get("createdDateTime") or
             raw.get("createdDateTime")),
            ("Modified", item.modified),
            ("Added to OneDrive", raw.get("createdDateTime"))):
        text = when_text(stamp)
        if text:
            rows.append((label, text))

    camera = " ".join(part for part in (photo.get("cameraMake"),
                                        photo.get("cameraModel")) if part)
    if camera:
        rows.append(("Camera", camera))
    shot = []
    if photo.get("fNumber"):
        shot.append("f/%g" % round(photo["fNumber"], 1))
    top = photo.get("exposureNumerator")
    bottom = photo.get("exposureDenominator")
    if top and bottom:
        shot.append("1/%d s" % round(bottom / top) if bottom > top
                    else "%g s" % round(top / bottom, 1))
    if photo.get("iso"):
        shot.append("ISO %d" % photo["iso"])
    if photo.get("focalLength"):
        shot.append("%g mm" % round(photo["focalLength"], 1))
    if shot:
        rows.append(("Exposure", "  ".join(shot)))
    return rows


class Details(Dialog):
    """Shows what is known at once, and the rest when it has been fetched."""

    TOP = 0.92

    def __init__(self, item, tally=None, **kwargs):
        super().__init__("Details", **kwargs)
        self.tally = tally
        self.scroll = scroll_view(size_hint_y=None)
        self.rows = BoxLayout(orientation="vertical", size_hint_y=None,
                              spacing=dp(2))
        self.rows.bind(minimum_height=self._fit_rows)
        self.scroll.add_widget(self.rows)
        self.body.add_widget(self.scroll)
        self.note = Wrapped(text="", color=T.TEXT_FAINT, font_size=T.FONT_XS)
        self.body.add_widget(self.note)
        self.add_buttons("Close", self.dismiss, cancel=False)
        self.show(item)

    def _fit_rows(self, rows, height):
        rows.height = height
        self.scroll.height = min(height, Window.height * 0.58)

    def show(self, item, note=""):
        self.item = item
        self.values = detail_rows(item, self.tally)
        self.rows.clear_widgets()
        for label, value in self.values:
            self.rows.add_widget(Wrapped(text=label, color=T.TEXT_DIM,
                                         font_size=T.FONT_XS,
                                         padding=(0, dp(4), 0, 0)))
            self.rows.add_widget(Wrapped(text=value, font_size=T.FONT_MD))
        self.note.text = note


__all__ = ["Confirm", "AskName", "Details", "detail_rows", "name_problem"]
