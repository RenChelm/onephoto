# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""RecycleView cells: folder tiles, photo tiles and browser rows.

Folder and photo tiles can share one grid: each data item names its own
``viewclass``, and items marked ``captioned`` are given room for the folder
name under the square.

All three pull their picture through the shared ImageCache, so a cell that
scrolls back into view is repainted from disk instead of the network.  Cells
are recycled, so every async callback re-checks that the tile still shows
the item it was fetched for.

Every cell also answers a long press, which the screen uses for the
per-item menu (hide an album, share a picture, and so on).
"""

from kivy.app import App
from kivy.clock import Clock
from kivy.graphics import Color, Rectangle
from kivy.metrics import dp
from kivy.properties import BooleanProperty, NumericProperty, StringProperty
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.recycleview import RecycleView
from kivy.uix.recycleview.views import RecycleDataViewBehavior
from kivy.uix.recyclegridlayout import RecycleGridLayout
from kivy.uix.recycleboxlayout import RecycleBoxLayout
from kivy.uix.widget import Widget
from kivy.factory import Factory

from .. import theme as T
from ..cache import load_texture
from .scrolling import SafeEffect
from .widgets import Badge, Body, Icon, RoundedImage

FOLDER_CAPTION_HEIGHT = dp(40)
LONG_PRESS_SECONDS = 0.45
LONG_PRESS_SLOP = dp(12)


class _Pressable:
    """Tap and long-press for recycled cells.

    A long press calls ``rv.long_press_callback(index)`` and swallows the
    release that follows, so the menu it opens is not chased by a tap.
    Moving the finger cancels it, so it never fights with scrolling.
    """

    _lp_event = None
    _lp_touch = None
    _lp_origin = None
    _lp_fired = False

    def on_touch_down(self, touch):
        if self.collide_point(*touch.pos) and \
                not getattr(touch, "is_mouse_scrolling", False):
            self._lp_cancel()
            self._lp_fired = False
            self._lp_touch = touch
            self._lp_origin = touch.pos
            self._lp_event = Clock.schedule_once(self._lp_fire,
                                                 LONG_PRESS_SECONDS)
        return super().on_touch_down(touch)

    def on_touch_move(self, touch):
        if touch is self._lp_touch and self._lp_origin is not None:
            dx = touch.x - self._lp_origin[0]
            dy = touch.y - self._lp_origin[1]
            if abs(dx) + abs(dy) > LONG_PRESS_SLOP:
                self._lp_cancel()
        return super().on_touch_move(touch)

    def on_touch_up(self, touch):
        if touch is self._lp_touch:
            self._lp_cancel()
            self._lp_touch = None
        return super().on_touch_up(touch)

    def _lp_cancel(self):
        if self._lp_event is not None:
            self._lp_event.cancel()
            self._lp_event = None

    def _lp_fire(self, _dt):
        self._lp_event = None
        if self.state != "down":
            return                       # the scroll view took the touch
        rv = getattr(self, "rv", None)
        callback = getattr(rv, "long_press_callback", None)
        if callback is None:
            return
        self._lp_fired = True
        callback(self.index)

    def on_release(self):
        if self._lp_fired:
            self._lp_fired = False
            return
        if self.rv is not None and self.rv.select_callback:
            self.rv.select_callback(self.index)


class _Thumbed:
    """Shared async-thumbnail plumbing for the three cell types.

    ``fallback_key`` names another size of the same picture: while the
    wanted one is not on this device yet, a saved fallback is shown in its
    place, so a grid opened after the list starts from the list's small
    thumbnails instead of from blank tiles.  Every item of a viewclass must
    carry it (empty for none), since recycled cells keep old values.
    """

    fallback_key = StringProperty("")

    def reload_thumb(self):
        """The picture's file went away: fetch it again."""
        self._loaded_key = None
        self._sync_image()

    def _init_thumb(self, image, placeholder):
        self._image = image
        self._placeholder = placeholder
        self._loaded_key = None
        self._retried = False

    def _sync_image(self):
        key = self.thumb_key or ""
        if key == self._loaded_key and self._image.texture is not None:
            return
        self._loaded_key = key
        self._retried = False
        self._image.texture = None
        self._placeholder.opacity = 1
        if not key:
            return
        app = App.get_running_app()
        if app is None or getattr(app, "images", None) is None:
            return
        cache = app.images
        fallback = self.fallback_key
        if fallback and not cache.has(key) and cache.has(fallback):
            load_texture(cache.path_for(fallback),
                         lambda texture: self._on_fallback(key, texture))
        cache.request(key, self.thumb_url, self._on_file)

    def _on_fallback(self, key, texture):
        if key != (self.thumb_key or "") or texture is None or \
                self._image.texture is not None:
            return                      # recycled, or the real one landed
        self._image.texture = texture
        self._placeholder.opacity = 0

    def _on_file(self, key, path):
        if key != (self.thumb_key or ""):
            return                      # the cell was recycled meanwhile
        if not path:
            return                      # keep the placeholder
        load_texture(path, lambda texture: self._on_texture(key, texture))

    def _on_texture(self, key, texture):
        if key != (self.thumb_key or ""):
            return
        if texture is None:
            # Unreadable, or removed behind the cache's back (Android may
            # empty the cache folder): fetch it once more.
            app = App.get_running_app()
            if not self._retried and app is not None:
                self._retried = True
                app.images.forget(key)
                app.images.request(key, self.thumb_url, self._on_file)
            return
        self._image.texture = texture
        self._placeholder.opacity = 0


def _mark(parent, badge, shown, **look):
    """Show or hide a badge, made the first time it is needed."""
    if shown and badge is None:
        badge = Badge(**look)
        parent.add_widget(badge)
    if badge is not None:
        badge.opacity = 1 if shown else 0
    return badge


def _tick(parent, badge, shown):
    return _mark(parent, badge, shown, icon="check", backing=T.ACCENT,
                 icon_scale=0.6, size=(dp(26), dp(26)),
                 pos_hint={"right": 0.95, "top": 0.95})


class FolderTile(_Pressable, RecycleDataViewBehavior, ButtonBehavior,
                 BoxLayout, _Thumbed):
    """Rounded square cover with the folder name underneath.

    Photo mode shows the current folder's subfolders as these, ahead of its
    pictures.
    """

    item_id = StringProperty("")
    title = StringProperty("")
    subtitle = StringProperty("")
    thumb_key = StringProperty("")
    thumb_url = StringProperty("")
    is_current = BooleanProperty(False)
    selected = BooleanProperty(False)
    index = NumericProperty(0)

    def __init__(self, **kwargs):
        kwargs.setdefault("orientation", "vertical")
        kwargs.setdefault("spacing", dp(6))
        super().__init__(**kwargs)
        self.rv = None

        frame = FloatLayout(size_hint_y=None)
        image = RoundedImage(radius=T.TILE_RADIUS, size_hint=(1, 1),
                             pos_hint={"x": 0, "y": 0})
        placeholder = Icon(icon="folder", color=T.TEXT_FAINT,
                           size_hint=(None, None), size=(dp(40), dp(40)),
                           pos_hint={"center_x": 0.5, "center_y": 0.5},
                           icon_scale=1.0)
        frame.add_widget(image)
        frame.add_widget(placeholder)
        self.add_widget(frame)
        self._frame = frame

        caption = BoxLayout(orientation="vertical", size_hint_y=None,
                            height=FOLDER_CAPTION_HEIGHT,
                            padding=(dp(2), 0, dp(2), 0))
        self._name = Body(font_size=T.FONT_SM, shorten=True,
                          shorten_from="right", max_lines=1)
        self._meta = Body(font_size=T.FONT_XS, color=T.TEXT_DIM, shorten=True,
                          shorten_from="right", max_lines=1)
        caption.add_widget(self._name)
        caption.add_widget(self._meta)
        self.add_widget(caption)

        self._init_thumb(image, placeholder)
        self._ticked = None
        self.bind(width=self._square, title=self._sync_text,
                  subtitle=self._sync_text, is_current=self._sync_text,
                  state=self._sync_press, selected=self._sync_selected)
        self._square()

    def _sync_selected(self, *_args):
        self._ticked = _tick(self._frame, self._ticked, self.selected)
        self._sync_press()

    def _square(self, *_args):
        self._frame.height = self.width

    def _sync_text(self, *_args):
        self._name.text = self.title
        self._name.color = T.ACCENT if self.is_current else T.TEXT
        self._meta.text = self.subtitle
        self._placeholder.icon = "image" if self.is_current else "folder"

    def _sync_press(self, *_args):
        self._image.overlay = (0.45 if self.selected else
                               0.28 if self.state == "down" else 0.0)

    def refresh_view_attrs(self, rv, index, data):
        self.rv = rv
        self._lp_fired = False
        result = super().refresh_view_attrs(rv, index, data)
        self._sync_image()
        return result


class PhotoTile(_Pressable, RecycleDataViewBehavior, ButtonBehavior,
                FloatLayout, _Thumbed):
    """Rounded square picture used inside a folder."""

    item_id = StringProperty("")
    thumb_key = StringProperty("")
    thumb_url = StringProperty("")
    title = StringProperty("")
    is_video = BooleanProperty(False)
    selected = BooleanProperty(False)
    index = NumericProperty(0)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.rv = None
        image = RoundedImage(radius=T.PHOTO_RADIUS, size_hint=(1, 1),
                             pos_hint={"x": 0, "y": 0})
        placeholder = Icon(icon="image", color=T.TEXT_FAINT,
                           size_hint=(None, None), size=(dp(30), dp(30)),
                           pos_hint={"center_x": 0.5, "center_y": 0.5},
                           icon_scale=1.0)
        self.add_widget(image)
        self.add_widget(placeholder)
        self._init_thumb(image, placeholder)
        self._ticked = self._playable = None
        self.bind(state=self._sync_press, selected=self._sync_selected,
                  is_video=self._sync_video)

    def _sync_selected(self, *_args):
        self._ticked = _tick(self, self._ticked, self.selected)
        self._sync_press()

    def _sync_video(self, *_args):
        self._playable = _mark(self, self._playable, self.is_video,
                               icon="play", icon_scale=0.5,
                               size=(dp(28), dp(28)),
                               pos_hint={"x": 0.05, "y": 0.05})
        self._placeholder.icon = "play" if self.is_video else "image"

    def _sync_press(self, *_args):
        self._image.overlay = (0.45 if self.selected else
                               0.28 if self.state == "down" else 0.0)

    def refresh_view_attrs(self, rv, index, data):
        self.rv = rv
        self._lp_fired = False
        result = super().refresh_view_attrs(rv, index, data)
        self._sync_image()
        return result


class GridSpacer(RecycleDataViewBehavior, Widget):
    """Empty cell that completes the last row of folder tiles, so the
    pictures after them always start on a row of their own."""

    index = NumericProperty(0)


for _cls in (FolderTile, PhotoTile, GridSpacer):
    # Items pick their cell by class name, which RecycleView looks up here.
    Factory.register(_cls.__name__, cls=_cls)


class EntryRow(_Pressable, RecycleDataViewBehavior, ButtonBehavior,
               BoxLayout, _Thumbed):
    """One line of the classic folder browser."""

    item_id = StringProperty("")
    title = StringProperty("")
    subtitle = StringProperty("")
    thumb_key = StringProperty("")
    thumb_url = StringProperty("")
    kind = StringProperty("folder")      # folder | image | video | file
    selected = BooleanProperty(False)
    index = NumericProperty(0)

    def __init__(self, **kwargs):
        kwargs.setdefault("orientation", "horizontal")
        kwargs.setdefault("spacing", dp(12))
        kwargs.setdefault("padding", (T.PAGE_PAD, dp(6), T.PAGE_PAD, dp(6)))
        super().__init__(**kwargs)
        self.rv = None

        frame = FloatLayout(size_hint=(None, 1), width=dp(46))
        image = RoundedImage(radius=dp(8), size_hint=(1, 1),
                             pos_hint={"x": 0, "y": 0})
        placeholder = Icon(icon="folder", color=T.TEXT_DIM,
                           size_hint=(None, None), size=(dp(26), dp(26)),
                           pos_hint={"center_x": 0.5, "center_y": 0.5},
                           icon_scale=1.0)
        frame.add_widget(image)
        frame.add_widget(placeholder)
        self.add_widget(frame)
        self._frame = frame
        self._playable = None

        text = BoxLayout(orientation="vertical", padding=(0, dp(10)))
        self._name = Body(font_size=T.FONT_MD, shorten=True,
                          shorten_from="right", max_lines=1)
        self._meta = Body(font_size=T.FONT_XS, color=T.TEXT_DIM, shorten=True,
                          shorten_from="right", max_lines=1)
        text.add_widget(self._name)
        text.add_widget(self._meta)
        self.add_widget(text)

        self._chevron = Icon(icon="chevron", color=T.TEXT_FAINT,
                             size_hint=(None, 1), width=dp(20),
                             icon_scale=0.55)
        self.add_widget(self._chevron)

        self._init_thumb(image, placeholder)
        self.bind(title=self._sync_text, subtitle=self._sync_text,
                  kind=self._sync_text, state=self._sync_press,
                  selected=self._sync_selected)
        # The highlight goes with the row: recycled rows move.
        self.bind(pos=self._sync_press, size=self._sync_press)

    def _sync_selected(self, *_args):
        self._sync_text()
        self._sync_press()

    def _sync_text(self, *_args):
        self._name.text = self.title
        self._meta.text = self.subtitle
        is_folder = self.kind == "folder"
        self._placeholder.icon = "folder" if is_folder else {
            "image": "image", "video": "play"}.get(self.kind, "photos")
        self._image.background = T.SURFACE_HI
        self._playable = _mark(self._frame, self._playable,
                               self.kind == "video", icon="play",
                               icon_scale=0.5, size=(dp(20), dp(20)),
                               pos_hint={"center_x": 0.5, "center_y": 0.5})
        self._chevron.icon = "select" if self.selected else "chevron"
        self._chevron.icon_scale = 0.9 if self.selected else 0.55
        self._chevron.color = T.ACCENT if self.selected else T.TEXT_FAINT
        self._chevron.opacity = 1 if is_folder or self.selected else 0

    def _sync_press(self, *_args):
        self.canvas.before.clear()
        if self.selected or self.state == "down":
            with self.canvas.before:
                Color(*(T.ACCENT_DIM if self.selected else T.SURFACE_HI))
                Rectangle(pos=self.pos, size=self.size)

    def refresh_view_attrs(self, rv, index, data):
        self.rv = rv
        self._lp_fired = False
        result = super().refresh_view_attrs(rv, index, data)
        self._sync_image()
        return result


# ----------------------------------------------------------- containers ---
class TileGrid(RecycleView):
    """Vertically scrolling 3-per-row grid of square tiles.

    An item may name its own cell class in ``viewclass``; one with
    ``captioned`` set is ``caption_height`` taller than the square, for a
    name underneath.  Hand data over with :meth:`assign`, which works out
    those heights; it redoes them whenever the grid is resized.
    """

    extra_height = NumericProperty(0)
    caption_height = NumericProperty(0)

    def __init__(self, viewclass, extra_height=0, caption_height=0, **kwargs):
        kwargs.setdefault("effect_cls", SafeEffect)
        super().__init__(**kwargs)
        self.select_callback = None
        self.long_press_callback = None
        self.extra_height = extra_height
        self.caption_height = caption_height
        self.side = dp(100)
        self.layout = RecycleGridLayout(
            cols=T.GRID_COLUMNS, default_size=(dp(100), dp(100)),
            default_size_hint=(None, None), size_hint=(1, None),
            spacing=T.GUTTER, padding=[T.PAGE_PAD, T.PAGE_PAD])
        self.layout.bind(minimum_height=self.layout.setter("height"))
        self.add_widget(self.layout)
        # viewclass lives on the layout manager, so it can only be set once
        # the manager has been attached.
        self.viewclass = viewclass
        self.layout.key_viewclass = "viewclass"
        self.bind(width=self._resize, extra_height=self._resize,
                  caption_height=self._resize)
        self._resize()

    def _resize(self, *_args):
        cols = T.GRID_COLUMNS
        inner = self.width - 2 * T.PAGE_PAD - T.GUTTER * (cols - 1)
        side = max(dp(48), inner / float(cols))
        self.side = side
        self.layout.default_size = (side, side + self.extra_height)
        if any("captioned" in item for item in self.data):
            self.assign([dict(item) for item in self.data])

    def assign(self, data):
        """Set the data, sizing captioned items; skips an unchanged grid.

        When only a few items changed (folder counts arriving, say), those
        are replaced in place, so the grid lays out just them instead of
        every tile.  Items handed back as the very same objects are taken
        as unchanged without comparing them.
        """
        tall = self.side + self.caption_height
        for item in data:
            if item.get("captioned"):
                item["height"] = tall
            elif "captioned" in item:
                item["height"] = self.side
        old = self.data
        if old and len(old) == len(data):
            changed = [i for i, (was, now) in enumerate(zip(old, data))
                       if was is not now and was != now]
            if not changed:
                return
            if len(changed) <= max(32, len(data) // 8):
                for i in changed:
                    old[i] = data[i]
                return
        self.data = data


class EntryList(RecycleView):
    """Vertically scrolling list of browser rows."""

    def __init__(self, **kwargs):
        kwargs.setdefault("effect_cls", SafeEffect)
        super().__init__(**kwargs)
        self.select_callback = None
        self.long_press_callback = None
        self.layout = RecycleBoxLayout(
            orientation="vertical", default_size=(None, T.ROW_HEIGHT),
            default_size_hint=(1, None), size_hint=(1, None))
        self.layout.bind(minimum_height=self.layout.setter("height"))
        self.add_widget(self.layout)
        self.viewclass = EntryRow


__all__ = ["FolderTile", "PhotoTile", "GridSpacer", "EntryRow", "TileGrid",
           "EntryList",
           "FOLDER_CAPTION_HEIGHT"]
