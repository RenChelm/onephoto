# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Full-screen viewer of pictures and videos.

Photo libraries can hold thousands of items, so instead of a Carousel with
one slide per picture this pages through three reusable panes.  Each pane
shows the cached grid thumbnail immediately and swaps in a larger render as
soon as it arrives, which is what makes flicking through a folder feel like
streaming rather than downloading.

The image cache serves the newest request first, so the panes ask for their
pictures with the one on screen *last*, and the two pictures beyond the
neighbours are requested before any of them: the current picture always
wins, and the next swipes are usually already on disk.

Two fingers zoom (as does a double tap) and one then moves the picture
about.  A video shows its frame with a play button, and plays in the app's
own player.

The bar along the bottom carries what a gallery offers for one picture:
share, edit, download, delete, and under More the rest -- open in another
app, wallpaper, rename, move, copy and its details.
"""

import math
import time

from kivy.animation import Animation
from kivy.clock import Clock
from kivy.graphics import Color, Rectangle
from kivy.metrics import dp
from kivy.properties import NumericProperty
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.image import Image

from .. import perf
from .. import theme as T
from ..cache import load_texture
from .base import BottomSheet, Page
from .touches import cancelled
from .widgets import Badge, Body, Icon, IconButton, LabeledIconButton

FULL_THUMB = "c1600x1600"
GRID_THUMB = "c400x400_Crop"
ROW_THUMB = "c128x128_Crop"
PAGE_GAP = dp(18)
# A swipe moves to the next picture once it has travelled this share of
# the screen's width, however slowly...
SWIPE_FRACTION = 0.12
# ...or when it is flicked: moving at least FLING_SPEED (per second, over
# its last FLING_WINDOW seconds) the same way, having travelled FLING_MIN.
FLING_SPEED = dp(250)
FLING_WINDOW = 0.1
FLING_MIN = dp(20)
ZOOM_LEVEL = 2.6             # a double tap's
MAX_ZOOM = 8.0
ZOOM_SETTLE = 1.05           # let go below this and it is not zoomed
# Zoomed in past SHARP_FROM a sharper render is fetched.
SHARP_THUMB = "c3200x3200"
SHARP_FROM = 1.8
PLAY_SIZE = dp(76)
PREFETCH_AHEAD = 2           # pictures beyond the visible neighbours


class PhotoPane(FloatLayout):
    """One picture or video frame, zoomed by ``scale`` and moved by ``pan``.

    ``pan`` is how far the picture's middle is from the pane's.  The pager
    feeds it the fingers; the pane only does the arithmetic.
    """

    def __init__(self, app, **kwargs):
        super().__init__(**kwargs)
        self.app = app
        self.item = None
        self._key = None
        self._sharp = ""             # "", "asked" or "here"
        self._shown_at = 0.0
        self.scale = 1.0
        self.pan = (0.0, 0.0)
        # Kivy paints an Image that has no texture as a solid rectangle in
        # its colour -- white -- so the image stays hidden until a picture
        # has actually landed, and the black page shows through instead.
        self.image = Image(fit_mode="contain", size_hint=(None, None),
                           opacity=0)
        self.image.bind(texture=self._sync_visibility)
        self.add_widget(self.image)
        self.spinner = Icon(icon="image", color=T.TEXT_FAINT,
                            size_hint=(None, None), size=(dp(40), dp(40)),
                            pos_hint={"center_x": 0.5, "center_y": 0.5},
                            icon_scale=1.0)
        self.add_widget(self.spinner)
        self.play = Badge(icon="play", icon_scale=0.5, opacity=0,
                          size=(PLAY_SIZE, PLAY_SIZE),
                          pos_hint={"center_x": 0.5, "center_y": 0.5})
        self.add_widget(self.play)
        self.bind(size=self._fit, pos=self._fit)

    def _fit(self, *_args):
        self.image.size = (self.width * self.scale, self.height * self.scale)
        self.image.center = (self.center_x + self.pan[0],
                             self.center_y + self.pan[1])

    def _sync_visibility(self, _image, texture):
        self.image.opacity = 1 if texture is not None else 0

    # -- content -----------------------------------------------------------
    def show(self, item):
        self.reset_zoom()
        self.play.opacity = 1 if item is not None and item.is_video else 0
        if item is not None and self.item is not None and \
                item.id == self.item.id and self.image.texture is not None:
            # After a swipe the panes are rebound, and the one now in the
            # middle usually already shows this picture.  Keep it: clearing
            # and reloading it is what used to flash on every swipe.  A
            # sharper render still in flight lands here as before.
            self.item = item
            return
        self.item = item
        if item is None:
            self.image.texture = None
            self.spinner.opacity = 0
            self._key = None
            return
        self._key = item.id
        self._sharp = ""
        self._shown_at = time.time()
        self.image.texture = None
        # A video waiting for its frame shows just the play button.
        self.spinner.opacity = 0 if item.is_video else 1
        # A thumbnail already here stands in until the full render lands:
        # the grid's if there is one, else the list's.
        cache = self.app.images
        for size in (GRID_THUMB, ROW_THUMB):
            small = "%s:%s" % (item.id, size)
            if cache.has(small):
                load_texture(cache.path_for(small), lambda tex: self._apply(
                    item.id, tex, final=False))
                break
        key = "%s:%s" % (item.id, FULL_THUMB)
        self.app.full_images.request(
            key, self.app.graph.thumb_url(item.id, FULL_THUMB),
            self._on_file)

    def _on_file(self, key, path):
        if self.item is None or not key.startswith(self.item.id):
            return
        sharp = key.endswith(SHARP_THUMB)
        if not path:
            if not sharp:
                waiting = not self.image.texture and not self.item.is_video
                self.spinner.opacity = 1 if waiting else 0
            return
        item_id = self.item.id
        load_texture(path, lambda tex: self._apply(item_id, tex, final=True,
                                                   sharp=sharp),
                     big=True)

    def _apply(self, item_id, texture, final, sharp=False):
        if self.item is None or self.item.id != item_id or texture is None:
            return
        if sharp:
            self._sharp = "here"
        elif self._sharp == "here":
            return                       # zoomed, with a sharper one already
        if not final and self.image.texture is not None:
            return                       # a sharper render already landed
        self.image.texture = texture
        self.spinner.opacity = 0
        perf.log.sample("viewer.full.ms" if final else "viewer.preview.ms",
                        (time.time() - self._shown_at) * 1000)

    # -- zoom --------------------------------------------------------------
    @property
    def zoomed(self):
        return self.scale > 1.0

    @property
    def zoomable(self):
        return self.item is not None and not self.item.is_video

    def reset_zoom(self):
        self.scale, self.pan = 1.0, (0.0, 0.0)
        self._fit()

    def toggle_zoom(self, touch_pos):
        if self.zoomed:
            self.reset_zoom()
        elif self.zoomable:
            self.zoom_about(touch_pos, touch_pos, ZOOM_LEVEL)

    def zoom_about(self, before, after, factor):
        """Zoom by ``factor`` with the picture's point that was under
        ``before`` ending up under ``after``: a pinch's two middles."""
        scale = max(1.0, min(MAX_ZOOM, self.scale * factor))
        factor = scale / self.scale
        pan = []
        for axis, middle in enumerate((self.center_x, self.center_y)):
            offset = before[axis] - middle - self.pan[axis]
            pan.append(after[axis] - middle - offset * factor)
        self.scale = scale
        self.pan = self._clamped(pan)
        self._fit()
        if scale >= SHARP_FROM:
            self._sharpen()

    def drag(self, dx, dy):
        self.pan = self._clamped((self.pan[0] + dx, self.pan[1] + dy))
        self._fit()

    def _clamped(self, pan):
        """``pan`` kept to where the picture still covers what it can."""
        if self.scale <= 1.0:
            return (0.0, 0.0)
        width, height = self.width, self.height
        texture = self.image.texture
        if texture is not None and texture.width and texture.height:
            fit = min(width / float(texture.width),
                      height / float(texture.height))
            width, height = texture.width * fit, texture.height * fit
        room = (max(0.0, (width * self.scale - self.width) / 2.0),
                max(0.0, (height * self.scale - self.height) / 2.0))
        return tuple(max(-most, min(most, value))
                     for most, value in zip(room, pan))

    def _sharpen(self):
        if self._sharp or not self.zoomable:
            return
        self._sharp = "asked"
        self.app.full_images.request(
            "%s:%s" % (self.item.id, SHARP_THUMB),
            self.app.graph.thumb_url(self.item.id, SHARP_THUMB),
            self._on_file)

    def reload_picture(self):
        item, self.item = self.item, None
        self.image.texture = None
        self.show(item)


class Pager(FloatLayout):
    """Three-pane horizontal pager over a list of DriveItems."""

    offset = NumericProperty(0.0)

    def __init__(self, app, on_change=None, on_tap=None, on_play=None,
                 **kwargs):
        super().__init__(**kwargs)
        self.app = app
        self.items = []
        self.index = 0
        self.on_change = on_change
        self.on_tap = on_tap
        self.on_play = on_play
        self._fingers = {}           # touch -> where it last was
        self._no_tap = False         # a pinch, or a touch taken away
        self.panes = [PhotoPane(app) for _ in range(3)]
        for pane in self.panes:
            self.add_widget(pane)
        self._touch_start = None
        self._trail = []             # (time, x) of the swipe's last moments
        self._moved = 0.0
        self._animating = False
        self.bind(offset=self._layout, size=self._layout, pos=self._layout)

    # -- data --------------------------------------------------------------
    def load(self, items, index):
        self.items = list(items)
        self.index = max(0, min(index, len(items) - 1))
        self.offset = 0
        self._fingers.clear()
        self._touch_start = None
        self._bind_panes()

    def remove(self, ids):
        """These are gone from the folder; False when nothing is left."""
        before = sum(1 for item in self.items[:self.index]
                     if item.id in ids)
        self.items = [item for item in self.items if item.id not in ids]
        if not self.items:
            return False
        self.index = min(self.index - before, len(self.items) - 1)
        self.offset = 0
        self._bind_panes()
        return True

    def replace(self, items):
        new = {item.id: item for item in items}
        self.items = [new.get(item.id, item) for item in self.items]
        self._bind_panes()

    def _item(self, index):
        if 0 <= index < len(self.items):
            return self.items[index]
        return None

    def _bind_panes(self):
        self._prefetch()
        # Centre pane last: the cache serves the most recent request first.
        for slot in (0, 2, 1):
            self.panes[slot].show(self._item(self.index + slot - 1))
        self._layout()
        if self.on_change:
            self.on_change(self.index, len(self.items))

    def _prefetch(self):
        """Warm the cache for the pictures a couple of swipes away."""
        cache = self.app.full_images
        graph = self.app.graph
        targets = [self.index - 2] + [self.index + 1 + n
                                      for n in range(PREFETCH_AHEAD, 0, -1)]
        for index in targets:
            item = self._item(index)
            if item is None:
                continue
            key = "%s:%s" % (item.id, FULL_THUMB)
            if cache.peek(key) is None:
                cache.request(key, graph.thumb_url(item.id, FULL_THUMB),
                              _ignore)

    def _layout(self, *_args):
        step = self.width + PAGE_GAP
        for slot, pane in enumerate(self.panes):
            pane.size = self.size
            pane.y = self.y
            pane.x = self.x + (slot - 1) * step + self.offset

    # -- paging ------------------------------------------------------------
    def go(self, delta):
        target = self.index + delta
        if not 0 <= target < len(self.items) or self._animating:
            self._settle()
            return
        step = self.width + PAGE_GAP
        self._animating = True
        anim = Animation(offset=-delta * step, d=0.18, t="out_quad")
        anim.bind(on_complete=lambda *_a: self._commit(delta))
        anim.start(self)

    def _commit(self, delta):
        self.index += delta
        self.offset = 0
        if delta > 0:
            self.panes = self.panes[1:] + self.panes[:1]
        elif delta < 0:
            self.panes = self.panes[-1:] + self.panes[:-1]
        self._animating = False
        self._bind_panes()

    def _settle(self):
        self._animating = True
        anim = Animation(offset=0, d=0.15, t="out_quad")
        anim.bind(on_complete=lambda *_a: setattr(self, "_animating", False))
        anim.start(self)

    # -- touch -------------------------------------------------------------
    # One finger swipes between pictures, or moves a zoomed one about; two
    # zoom.  Once two have touched, what is left of them is never a swipe
    # or a tap.
    @property
    def _centre(self):
        return self.panes[1]

    def on_touch_down(self, touch):
        if not self.collide_point(*touch.pos):
            return False
        if self._animating:
            return True
        centre = self._centre
        if not self._fingers:
            if touch.is_double_tap and centre.zoomable:
                centre.toggle_zoom(touch.pos)
                return True
            self._touch_start = touch.pos
            self._moved = 0.0
            self._no_tap = False
            self._trail = [(time.time(), touch.x)]
        elif len(self._fingers) >= 2:
            return True                  # a third finger adds nothing
        else:
            self._no_tap = True
            self.offset = 0
        self._fingers[touch] = touch.pos
        touch.grab(self)
        return True

    def on_touch_move(self, touch):
        if touch.grab_current is not self:
            return super().on_touch_move(touch)
        if touch not in self._fingers:
            return True
        if cancelled(touch):
            self._no_tap = True          # Android took it: where it went
            return True                  # says nothing
        was = self._fingers[touch]
        self._fingers[touch] = touch.pos
        centre = self._centre
        if len(self._fingers) == 2:
            other = next(pos for finger, pos in self._fingers.items()
                         if finger is not touch)
            if centre.zoomable:
                apart = _distance(was, other)
                factor = (_distance(touch.pos, other) / apart
                          if apart > 1 else 1.0)
                centre.zoom_about(_middle(was, other),
                                  _middle(touch.pos, other), factor)
            return True
        if self._touch_start is None:
            return True
        dx = touch.x - self._touch_start[0]
        self._moved = max(self._moved, abs(dx) + abs(touch.y -
                                                     self._touch_start[1]))
        if centre.zoomed:
            centre.drag(touch.x - was[0], touch.y - was[1])
            return True
        if self._no_tap:
            return True
        now = time.time()
        self._trail.append((now, touch.x))
        while len(self._trail) > 2 and \
                self._trail[0][0] < now - FLING_WINDOW:
            self._trail.pop(0)
        # Resist dragging past the first and last picture.
        if (dx > 0 and self.index == 0) or \
           (dx < 0 and self.index >= len(self.items) - 1):
            dx *= 0.35
        self.offset = dx
        return True

    def on_touch_up(self, touch):
        if touch.grab_current is not self:
            return super().on_touch_up(touch)
        touch.ungrab(self)
        if self._fingers.pop(touch, None) is None:
            return True
        if cancelled(touch):
            self._no_tap = True
        if self._fingers or self._touch_start is None:
            return True
        start, self._touch_start = self._touch_start, None
        centre = self._centre
        if centre.zoomed and centre.scale < ZOOM_SETTLE:
            centre.reset_zoom()
        if self._no_tap:
            if self.offset:
                self._settle()
            return True
        if self._moved < dp(10):
            self.offset = 0
            if centre.item is not None and centre.item.is_video and \
                    _distance(start, centre.center) <= PLAY_SIZE * 0.7:
                if self.on_play:
                    self.on_play(centre.item)
            elif self.on_tap:
                self.on_tap()
            return True
        if centre.zoomed:
            return True
        dx = touch.x - start[0]
        self._trail.append((time.time(), touch.x))
        step = swipe_step(dx, self._speed(), self.width)
        if step:
            self.go(step)
        else:
            self._settle()
        return True

    def _speed(self):
        """Horizontal speed (pixels a second) over the swipe's last moment."""
        trail = self._trail
        if len(trail) < 2:
            return 0.0
        (t0, x0), (t1, x1) = trail[0], trail[-1]
        return (x1 - x0) / (t1 - t0) if t1 > t0 else 0.0


def _distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _middle(a, b):
    return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)


def swipe_step(dx, speed, width):
    """+1 for the next picture, -1 for the previous, 0 to stay.

    ``dx`` is how far the finger travelled (negative is leftwards, towards
    the next picture), ``speed`` how fast it was moving as it lifted.
    """
    if abs(dx) >= width * SWIPE_FRACTION:
        return 1 if dx < 0 else -1
    if abs(dx) >= FLING_MIN and abs(speed) >= FLING_SPEED and \
            (speed < 0) == (dx < 0):
        return 1 if dx < 0 else -1
    return 0


class ViewerScreen(Page):
    def __init__(self, app, **kwargs):
        super().__init__(name="viewer", **kwargs)
        self.app = app
        self._chrome_visible = True
        self.source = None           # the folder these items are in
        with self.canvas.before:
            Color(0, 0, 0, 1)
            self._black = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._sync_black, size=self._sync_black)

        self.pager = Pager(app, on_change=self._on_change,
                           on_tap=self.toggle_chrome, on_play=self._play)
        self.add_widget(self.pager)

        self.chrome = BoxLayout(size_hint=(1, None), height=dp(56),
                                pos_hint={"top": 1}, padding=(dp(4), 0),
                                spacing=dp(4))
        with self.chrome.canvas.before:
            Color(0, 0, 0, 0.55)
            self._chrome_bg = Rectangle(pos=self.chrome.pos,
                                        size=self.chrome.size)
        self.chrome.bind(pos=self._sync_chrome, size=self._sync_chrome)
        close = IconButton(icon="close", color=(1, 1, 1, 1))
        close.bind(on_release=lambda *_a: self.app.close_viewer())
        self.chrome.add_widget(close)
        self.title = Body(text="", color=(1, 1, 1, 1), font_size=T.FONT_MD,
                          shorten=True, shorten_from="right", max_lines=1)
        self.chrome.add_widget(self.title)
        self.counter = Body(text="", color=T.TEXT_DIM, font_size=T.FONT_SM,
                            halign="right", size_hint_x=None, width=dp(84))
        self.chrome.add_widget(self.counter)
        self.add_widget(self.chrome)

        self.actions_bar = BoxLayout(size_hint=(1, None), height=dp(68),
                                     pos_hint={"y": 0}, padding=(dp(6), 0),
                                     spacing=dp(2))
        with self.actions_bar.canvas.before:
            Color(0, 0, 0, 0.55)
            self._actions_bg = Rectangle(pos=self.actions_bar.pos,
                                         size=self.actions_bar.size)
        self.actions_bar.bind(pos=self._sync_actions,
                              size=self._sync_actions)
        for icon, label, handler in (
                ("share", "Share", self._share),
                ("edit", "Edit", self._edit),
                ("download", "Download", self._download),
                ("trash", "Delete", self._delete),
                ("dots", "More", self._more)):
            button = LabeledIconButton(icon=icon, text=label)
            button.bind(on_release=lambda _b, h=handler: h())
            self.actions_bar.add_widget(button)
        self.add_widget(self.actions_bar)

    def _sync_black(self, *_args):
        self._black.pos = self.pos
        self._black.size = self.size

    def _sync_chrome(self, *_args):
        self._chrome_bg.pos = self.chrome.pos
        self._chrome_bg.size = self.chrome.size

    def _sync_actions(self, *_args):
        self._actions_bg.pos = self.actions_bar.pos
        self._actions_bg.size = self.actions_bar.size

    def load(self, items, index):
        self.source = dict(self.app.browser.current)
        self._chrome_visible = True
        for bar in (self.chrome, self.actions_bar):
            Animation.cancel_all(bar)
            bar.opacity = 1
            bar.disabled = False
        Clock.schedule_once(lambda _dt: self.pager.load(items, index), 0)

    # -- actions on the picture on screen ----------------------------------
    @property
    def current_item(self):
        pager = self.pager
        if 0 <= pager.index < len(pager.items):
            return pager.items[pager.index]
        return None

    def _share(self):
        if self.current_item is not None:
            self.app.actions.share(self.current_item)

    def _edit(self):
        if self.current_item is not None:
            self.app.actions.edit(self.current_item)

    def _download(self):
        if self.current_item is not None:
            self.app.actions.save([self.current_item])

    def _play(self, item):
        self.app.actions.play(item)

    def _delete(self):
        if self.current_item is not None:
            self.app.files.ask_delete([self.current_item], self.source)

    def more_entries(self, item):
        actions = self.app.actions
        entries = [("open", "Open in another app",
                    lambda: actions.open_with(item))]
        if item.is_image:
            entries.append(("wallpaper", "Set as wallpaper",
                            lambda: actions.wallpaper_menu(item)))
        manage = self.app.files.entries([item], self.source)
        return entries + manage[:-1]     # Delete is on the bar

    def _more(self):
        item = self.current_item
        if item is not None:
            BottomSheet(item.name, self.more_entries(item)).open()

    def files_changed(self, removed, replaced):
        pager = self.pager
        changed = {item.id for item in replaced}
        if any(item.id in changed for item in pager.items):
            pager.replace(replaced)
        if removed and any(item.id in removed for item in pager.items):
            if not pager.remove(set(removed)) and \
                    self.app.manager.current == "viewer":
                self.app.close_viewer()

    def _on_change(self, index, total):
        item = self.pager.items[index] if 0 <= index < total else None
        self.title.text = item.name if item else ""
        self.counter.text = "%d / %d" % (index + 1, total) if total else ""

    def toggle_chrome(self):
        self._chrome_visible = not self._chrome_visible
        for bar in (self.chrome, self.actions_bar):
            Animation.cancel_all(bar)
            bar.disabled = not self._chrome_visible
            Animation(opacity=1 if self._chrome_visible else 0,
                      d=0.15).start(bar)

    def handle_back(self):
        centre = self.pager.panes[1]
        if centre.zoomed:
            centre.reset_zoom()
            return True
        self.app.close_viewer()
        return True


def _ignore(_key, _path):
    """Callback for prefetches: landing on disk is all they are for."""


__all__ = ["ViewerScreen", "Pager", "PhotoPane", "swipe_step"]
