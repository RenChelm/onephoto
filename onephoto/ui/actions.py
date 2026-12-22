# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""What can be done with a file: share, open elsewhere, edit, play, save,
wallpaper.  (Changing it in OneDrive is manage.py's.)

Shared by the viewer's action bar and the long-press menus.  Each action
needs the real file, not a thumbnail, so it first fetches the original into
the cache (instant when it is already there), then hands it to Android.
Network and disk work stays off the Kivy thread; results come back to it.
"""

from concurrent.futures import ThreadPoolExecutor

from kivy.clock import Clock

from .. import droid, media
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
    def item_menu(self, item, more=()):
        """Long-press menu for a file; ``more`` is the screen's own."""
        entries = []
        if item.is_video:
            entries.append(("play", "Play", lambda: self.play(item)))
        entries += [
            ("share", "Share", lambda: self.share(item)),
            ("open", "Open in another app", lambda: self.open_with(item)),
        ]
        if item.is_media:
            entries.append(("edit", "Edit in another app",
                            lambda: self.edit(item)))
        entries.append(("download", "Download to this phone",
                        lambda: self.save([item])))
        if item.is_image:
            entries.append(("wallpaper", "Set as wallpaper",
                            lambda: self.wallpaper_menu(item)))
        sheet = BottomSheet(item.name, entries + list(more))
        sheet.open()
        return sheet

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
            mime = media.real_type(path, item.name, item.content_type)
            if not droid.open_file(path, mime):
                Toast.show("No app here can open %s" % item.name)
            else:
                Toast.show("Opening...", duration=1.0)

        self._with_file(item, go, verb="Preparing")

    def edit(self, item):
        """Offer only the apps that can edit this very file."""
        def go(path):
            mime = media.real_type(path, item.name, item.content_type)
            if not droid.IS_ANDROID:
                if not droid.edit_file(path, mime, ""):
                    Toast.show("No app here can edit %s" % item.name)
                return
            apps = droid.editors(path, mime,
                                 exact=mime in media.RARELY_EDITABLE)
            if not apps:
                kind = mime.split("/")[-1].replace("x-", "").upper()
                Toast.show("No app on this phone supports editing %s files"
                           % kind, duration=3.2)
                return
            Toast.show("Choose an editor", duration=1.0)
            BottomSheet("Edit with", [
                ("edit", label,
                 lambda c=component: self._edit_in(item, path, mime, c))
                for component, label in apps]).open()

        self._with_file(item, go, verb="Preparing")

    def _edit_in(self, item, path, mime, component):
        if not droid.edit_file(path, mime, component):
            Toast.show("That app could not open %s" % item.name)

    # -- playing -----------------------------------------------------------
    def play(self, item):
        """Play a video in the app: from the phone if it is here, else
        streamed."""
        local = self.app.originals.cached(item)
        if local:
            self._player(item, local)
            return
        Toast.show("Opening the video...", duration=30)

        def work():
            try:
                url = self.app.graph.stream_url(item.id)
            except AuthError as exc:
                _main(self.app.require_sign_in, str(exc))
                return
            except Exception as exc:                     # noqa: BLE001
                _main(Toast.show, "Could not play %s: %s" % (item.name, exc))
                return
            _main(self._player, item, url)

        self.pool.submit(work)

    def _player(self, item, source):
        if droid.play_video(source, item.name):
            Toast.show("Playing", duration=0.6)
        else:
            Toast.show("Could not open the video player")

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
        """Save files onto the phone: Pictures/OnePhoto[/album], or Movies
        for videos."""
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
        noun = ("picture" if all(item.is_image for item in items) else
                "video" if all(item.is_video for item in items) else "file")
        if total > 1:
            Toast.show("Downloading %s..." % plural(total, noun),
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
            _main(self._saved, saved, failed, where, noun)

        self.pool.submit(work)

    def _saved(self, saved, failed, where, noun):
        self._saving = False
        if saved and not failed:
            Toast.show("Saved %s to %s" % (plural(saved, noun), where),
                       duration=3.2)
        elif saved:
            Toast.show("Saved %d, %d could not be downloaded"
                       % (saved, failed), duration=3.2)
        else:
            Toast.show("Nothing could be downloaded", duration=3.2)

    def shutdown(self):
        self.pool.shutdown(wait=False)


__all__ = ["ItemActions"]
