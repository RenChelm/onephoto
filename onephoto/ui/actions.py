# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""What can be done with a picture: share, open elsewhere, save, wallpaper.

Shared by the viewer's action bar and the long-press menus.  Each action
needs the real file, not a thumbnail, so it first fetches the original into
the cache (instant when it is already there), then hands it to Android.
Network and disk work stays off the Kivy thread; results come back to it.
"""

from concurrent.futures import ThreadPoolExecutor

from kivy.clock import Clock

from .. import droid
from ..auth import AuthError
from ..device import plural
from ..graph import Cancelled
from ..transfers import (DOWNLOAD_ALBUM, save_to_device, safe_filename,
                         wallpaper_rendition)
from .base import BottomSheet
from .widgets import Toast


def _main(func, *args):
    Clock.schedule_once(lambda _dt: func(*args))


class ItemActions:
    def __init__(self, app):
        self.app = app
        self.pool = ThreadPoolExecutor(max_workers=2,
                                       thread_name_prefix="actions")
        self._saving = False

    # -- menus ------------------------------------------------------------
    def photo_menu(self, item):
        """Long-press menu for a single picture."""
        BottomSheet(item.name, [
            ("share", "Share", lambda: self.share(item)),
            ("open", "Open in another app", lambda: self.open_with(item)),
            ("edit", "Edit in another app", lambda: self.edit(item)),
            ("download", "Download to this phone", lambda: self.save([item])),
            ("wallpaper", "Set as wallpaper",
             lambda: self.wallpaper_menu(item)),
        ]).open()

    def wallpaper_menu(self, item):
        if not droid.IS_ANDROID:
            Toast.show("Wallpapers can only be set on Android")
            return
        BottomSheet("Set \"%s\" as wallpaper" % item.name, [
            ("home", "Home screen",
             lambda: self.set_wallpaper(item, droid.WALLPAPER_HOME)),
            ("phone", "Lock screen",
             lambda: self.set_wallpaper(item, droid.WALLPAPER_LOCK)),
            ("wallpaper", "Home and lock screens",
             lambda: self.set_wallpaper(item, droid.WALLPAPER_BOTH)),
            ("open", "Crop or use another app...", lambda: self.set_as(item)),
        ]).open()

    # -- fetching ---------------------------------------------------------
    def _with_file(self, item, then, rendition=None, verb="Getting"):
        """Run ``then(path)`` on the Kivy thread once the file is local."""
        originals = self.app.originals
        hit = originals.cached(item, rendition)
        if hit:
            then(hit)
            return
        Toast.show("%s %s..." % (verb, item.name), duration=30)

        def work():
            try:
                path = originals.fetch(item, rendition)
            except AuthError as exc:
                _main(self.app.require_sign_in, str(exc))
                return
            except Cancelled:
                return
            except Exception as exc:                     # noqa: BLE001
                _main(Toast.show, "Could not download %s: %s"
                      % (item.name, exc))
                return
            _main(then, path)

        self.pool.submit(work)

    # -- handing over to other apps --------------------------------------
    def share(self, item):
        def go(path):
            if droid.IS_ANDROID:
                if not droid.share_file(path, item.content_type):
                    Toast.show("Could not open the share sheet")
                    return
                Toast.show("Ready to share", duration=1.0)
                return
            # The desktop has no share sheet; the file's location is the
            # next best thing to hand over.
            from ..device import copy_text
            copy_text(path)
            Toast.show("Copied the file's location to the clipboard")

        self._with_file(item, go, verb="Preparing")

    def open_with(self, item):
        def go(path):
            if not droid.open_file(path, item.content_type):
                Toast.show("No app here can open %s" % item.name)
            else:
                Toast.show("Opening...", duration=1.0)

        self._with_file(item, go, verb="Preparing")

    def edit(self, item):
        def go(path):
            if not droid.open_file(path, item.content_type, edit=True):
                Toast.show("No editing app here can open %s" % item.name)
            else:
                Toast.show("Opening editor...", duration=1.0)

        self._with_file(item, go, verb="Preparing")

    def set_as(self, item):
        rendition = wallpaper_rendition(item)

        def go(path):
            mime = "image/jpeg" if rendition else item.content_type
            if not droid.set_as(path, mime):
                Toast.show("Could not open the \"Set as\" menu")

        self._with_file(item, go, rendition=rendition, verb="Preparing")

    def set_wallpaper(self, item, which):
        rendition = wallpaper_rendition(item)

        def apply(path):
            Toast.show("Setting wallpaper...", duration=30)

            def work():
                try:
                    droid.set_wallpaper(path, which)
                except Exception as exc:                 # noqa: BLE001
                    _main(Toast.show, "Could not set the wallpaper: %s" % exc)
                    return
                where = {droid.WALLPAPER_HOME: "home screen",
                         droid.WALLPAPER_LOCK: "lock screen"}.get(
                             which, "home and lock screens")
                _main(Toast.show, "Wallpaper set on the %s" % where)

            self.pool.submit(work)

        self._with_file(item, apply, rendition=rendition, verb="Getting")

    # -- downloads --------------------------------------------------------
    def save(self, items, album_name=None):
        """Save pictures into the phone's Pictures/OnePhoto[/album]."""
        items = [item for item in items if item is not None]
        if not items:
            return
        if self._saving:
            Toast.show("A download is already running")
            return
        if droid.needs_write_permission() and \
                not droid.has_write_permission():
            def granted(ok):
                if ok:
                    self.save(items, album_name)
                else:
                    Toast.show("Saving needs permission to use storage")
            droid.request_permissions(
                ["android.permission.WRITE_EXTERNAL_STORAGE"], granted)
            return

        album = DOWNLOAD_ALBUM
        if album_name:
            album = "%s/%s" % (DOWNLOAD_ALBUM, safe_filename(album_name))
        self._saving = True
        total = len(items)
        if total > 1:
            Toast.show("Downloading %s..." % plural(total, "picture"),
                       duration=30)
        else:
            Toast.show("Downloading %s..." % items[0].name, duration=30)

        def work():
            saved, failed, where = 0, 0, ""
            for index, item in enumerate(items):
                if total > 1:
                    _main(Toast.show, "Downloading %d of %d..."
                          % (index + 1, total), 30)
                try:
                    path = self.app.originals.fetch(item)
                    where = save_to_device(path, item.name,
                                           item.content_type, album)
                    saved += 1
                except AuthError as exc:
                    _main(self.app.require_sign_in, str(exc))
                    break
                except Exception:                        # noqa: BLE001
                    failed += 1
            _main(self._saved, saved, failed, where)

        self.pool.submit(work)

    def _saved(self, saved, failed, where):
        self._saving = False
        if saved and not failed:
            Toast.show("Saved %s to %s" % (plural(saved, "picture"), where),
                       duration=3.2)
        elif saved:
            Toast.show("Saved %d, %d could not be downloaded"
                       % (saved, failed), duration=3.2)
        else:
            Toast.show("Nothing could be downloaded", duration=3.2)

    def shutdown(self):
        self.pool.shutdown(wait=False)


__all__ = ["ItemActions"]
