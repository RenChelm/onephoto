# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""OnePhoto -- stream the pictures in your OneDrive.

Entry point for both desktop (``python main.py``) and Android, where
buildozer runs this same file.
"""

import os
import shutil
import threading
import time

# First, so the performance log's clock starts as close to launch as it can.
from onephoto import perf  # noqa: I001

from kivy.utils import platform

if platform not in ("android", "ios"):
    # A desktop run gets a phone-shaped window so the three-per-row grid and
    # the bars look the way they will on a device.  Must happen before the
    # window is created.
    from kivy.config import Config
    Config.set("graphics", "width", "412")
    Config.set("graphics", "height", "880")

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.loader import Loader
from kivy.uix.modalview import ModalView
from kivy.uix.screenmanager import (NoTransition, ScreenManager,
                                    SlideTransition)

from onephoto import __version__, droid, theme as T
from onephoto.auth import Authenticator
from onephoto.background import RemoteBackup
from onephoto.backup import BackupService, IDLE, NEEDS_ACCESS, RUNNING
from onephoto.cache import (ImageCache, ListingCache, reload_guard,
                            tune_decoded_cache)
from onephoto.config import Config
from onephoto.driveindex import DriveIndex
from onephoto.device import plural
from onephoto.graph import GraphClient
from onephoto.localmedia import make_library
from onephoto.transfers import Originals
from onephoto.ui.actions import ItemActions
from onephoto.ui.backupscreen import BackupScreen
from onephoto.ui.browser import BrowserScreen
from onephoto.ui.devicefolders import DeviceFoldersScreen
from onephoto.ui.login import LoginScreen
from onephoto.ui.manage import FileManager
from onephoto.ui.settings import PICK_STARTUP, PickerScreen, SettingsScreen
from onephoto.ui.viewer import ViewerScreen
from onephoto.ui.widgets import Toast

KEY_BACK = 27
# One back swipe arriving both as Android's back callback and as the back
# key must count once: the second within this many seconds is ignored.
BACK_DEDUPE_SECONDS = 0.5


class OnePhotoApp(App):
    title = "OnePhoto"
    version = __version__

    # -- setup -------------------------------------------------------------
    def build(self):
        Window.clearcolor = T.BG
        droid.prepare()
        # Kivy decodes two pictures at a time and uploads two textures per
        # frame by default, so a freshly cached grid paints in visible
        # stripes.  Phones can do far more than that per frame.
        Loader.num_workers = 4
        Loader.max_upload_per_frame = 8
        tune_decoded_cache()

        data_dir = self.user_data_dir
        os.makedirs(data_dir, exist_ok=True)
        cache_dir = droid.cache_dir() or os.path.join(data_dir, "cache")

        self.prefs = Config(os.path.join(data_dir, "settings.json"))
        perf.log.configure(os.path.join(data_dir, "perf.log"),
                           bool(self.prefs.get("perf_log")),
                           screen=lambda: getattr(self.manager, "current", ""))
        self.auth = Authenticator(
            client_id=self.prefs.get("client_id"),
            tenant=self.prefs.get("tenant"),
            token_path=os.path.join(data_dir, "token.json"))
        self.listings = ListingCache(os.path.join(data_dir, "listings"))
        self.graph = GraphClient(self.auth, listings=self.listings)
        # The drive's tree, kept on the device; see onephoto/driveindex.py.
        self.index = DriveIndex(os.path.join(data_dir, "drive_index.db"),
                                self.graph)
        self.graph.index = self.index
        self._indexing = False
        # Loading takes a fraction of a second; start now, so the first
        # folder can come from the index.  Syncing waits for on_start.
        threading.Thread(target=self.index.load, daemon=True,
                         name="index-load").start()
        self.index.listeners.append(lambda affected: Clock.schedule_once(
            lambda _dt: self.browser.on_index_changed(affected)))
        # Thumbnails belong in the cache directory: Android frees it when
        # storage runs low and leaves it out of the app's backup, neither of
        # which it does for the data directory they used to live in.
        self.thumbs_dir = os.path.join(cache_dir, "thumbs")
        threading.Thread(target=drop_old_thumbs, args=(data_dir,),
                         daemon=True).start()
        self.images = ImageCache(
            self.thumbs_dir,
            headers_provider=self.graph.headers,
            max_bytes=int(self.prefs.get("thumb_cache_mb", 300)) * 1024 * 1024)
        # Full-screen renders are ten times a grid thumbnail: a budget (and
        # download workers) of their own keeps flicking through a folder
        # from pushing the grid out, or the grid from queueing ahead of the
        # picture on screen.
        self.full_images = ImageCache(
            os.path.join(cache_dir, "full"),
            headers_provider=self.graph.headers,
            max_bytes=FULL_CACHE_MB * 1024 * 1024, workers=2)
        self.full_images.perf_kind = "full_image"
        # Must sit in the cache directory: it is the one folder the
        # FileProvider lets other apps read from (see droid.py).
        self.originals = Originals(
            os.path.join(cache_dir, droid.SHARED_CACHE_DIR),
            lambda: self.graph)
        self.library = make_library()
        # On Android backups have a process of their own, so that they
        # need no open app; see onephoto/background.py.
        backup_class = RemoteBackup if droid.IS_ANDROID else BackupService
        self.backup = backup_class(self, data_dir, self.library)
        self.backup.listeners.append(self._on_backup_status)
        self.actions = ItemActions(self)
        self.files = FileManager(self)
        reload_guard.on_lost = self._pictures_lost
        self.account = dict(self.prefs.get("account_cache") or {})
        # One may be under way already, started with the app closed.
        self._backup_reported = self.backup.status.state

        self.manager = ScreenManager(transition=NoTransition())
        self.login = LoginScreen(self)
        self.browser = BrowserScreen(self)
        self.viewer = ViewerScreen(self)
        self.settings_screen = SettingsScreen(self)
        self.picker = PickerScreen(self)
        self.device_folders = DeviceFoldersScreen(self)
        self.backup_screen = BackupScreen(self)
        for screen in (self.login, self.browser, self.viewer,
                       self.settings_screen, self.picker,
                       self.device_folders, self.backup_screen):
            self.manager.add_widget(screen)

        if self.auth.signed_in:
            self.browser.reset_to_start()
            self.manager.current = "browser"
            self.refresh_account()
        else:
            self.manager.current = "login"
        perf.log.event("startup.built",
                       ms=(time.time() - perf.STARTED) * 1000,
                       signed_in=self.auth.signed_in)

        Window.bind(on_keyboard=self._on_keyboard)
        # The touches that begin a back swipe are kept from the app in
        # Java: see tools/android/java/.../BackSwipeFilter.java.
        droid.bind_back(self.on_back_gesture)
        return self.manager

    def on_start(self):
        # Pictures shared into the app ("Back up to OneDrive" in Samsung
        # Gallery's share sheet) arrive as the launch intent when the app
        # was closed, and through on_new_intent when it was already open.
        droid.bind_new_intent(self._on_intent)
        Clock.schedule_once(lambda _dt: self._on_intent(
            droid.launch_intent()), 0.3)
        Clock.schedule_once(lambda _dt: self.resume_backups(), 1.5)
        Clock.schedule_once(lambda _dt: self.backup.sync_schedule(), 1.8)
        Clock.schedule_once(lambda _dt: self.start_index(), 2.0)

    def start_index(self):
        """Load the drive index and bring it up to date, in the background.

        The first sync on a large drive takes a while; until it finishes the
        app lists folders the ordinary way.  Later ones fetch only changes.
        """
        if self._indexing or not self.auth.signed_in:
            return
        self._indexing = True
        index = self.index

        def work():
            try:
                index.load()             # or waits, in sync, for the load
                index.sync()
            except Exception:                          # noqa: BLE001
                pass                    # offline: try again next time
            finally:
                self._indexing = False

        threading.Thread(target=work, daemon=True, name="drive-index").start()

    # -- navigation --------------------------------------------------------
    def _slide(self, name, direction="left"):
        self._switch(name, SlideTransition(direction=direction,
                                           duration=0.18))

    def _switch(self, name, transition=None):
        """Show screen ``name``, finishing any slide still under way first.

        ScreenManager only stops the transition it holds when the screen
        changes; swapping in a new one first would leave the old one
        running, and when it ended it would remove its outgoing screen --
        which, after a quick there-and-back (back pressed mid-slide), is
        the screen now showing, leaving no screen at all: black, and deaf
        to touches.
        """
        manager = self.manager
        if manager.transition.is_active:
            manager.transition.stop()
        manager.transition = transition or NoTransition()
        manager.current = name

    # Pictures open and close instantly: no slide.
    def open_viewer(self, items, index):
        self.viewer.load(items, index)
        self._switch("viewer")

    def close_viewer(self):
        self._switch("browser")

    def open_settings_screen(self):
        self._slide("settings", "left")

    def close_settings_screen(self):
        self._slide("browser", "right")

    # Kivy's App has a built-in settings panel and listens for the back key
    # itself, before _on_keyboard does: on every back press it calls
    # close_settings(), and on F1 open_settings().  OnePhoto's own methods
    # are therefore named *_settings_screen -- when they were called
    # close_settings, every back press first jumped to the main screen and
    # then went "back" from there, which closed the app from Settings.
    # The panel itself is never wanted, so F1 does nothing.
    def open_settings(self, *_args):
        return False

    def open_picker(self, purpose=PICK_STARTUP, folder=None):
        """Choose a OneDrive folder.  ``folder`` is the phone folder whose
        destination is being chosen, for PICK_FOLDER_DEST."""
        self.picker.purpose = purpose
        self.picker.dest_folder = folder
        self.picker.return_to = self.manager.current
        self._slide("picker", "left")

    def close_picker(self):
        self._slide(self.picker.return_to or "settings", "right")

    def pick_destination(self, title, label, items, on_pick):
        """Choose the folder to move or copy ``items`` to."""
        self.picker.set_target(title, label, items, on_pick)
        self.picker.return_to = self.manager.current
        self._slide("picker", "left")

    def files_changed(self, removed, replaced):
        """The app changed things in OneDrive."""
        self.viewer.files_changed(removed, replaced)
        self.browser.files_changed()
        if self.manager.current == "picker":
            self.picker.refresh()

    def _pictures_lost(self, paths):
        """Cached pictures had gone when the GL context was reloaded."""
        self.images.files_lost(paths)
        self.full_images.files_lost(paths)
        self.browser.reload_thumbs()
        if self.manager.current == "viewer":
            for pane in self.viewer.pager.panes:
                pane.reload_picture()

    def open_device_folders(self):
        self.device_folders.return_to = self.manager.current
        self._slide("devicefolders", "left")

    def close_device_folders(self):
        self._slide(self.device_folders.return_to or "settings", "right")

    def open_backup_screen(self):
        """The Backup screen, from the main screen or Settings."""
        if self.manager.current != "backup":
            self.backup_screen.return_to = self.manager.current
        self._slide("backup", "left")

    def close_backup_screen(self):
        self._slide(self.backup_screen.return_to or "browser", "right")

    # -- session -----------------------------------------------------------
    def on_signed_in(self):
        self.browser.reset_to_start()
        self._switch("browser")
        self.refresh_account()
        self.resume_backups()
        self.backup.sync_schedule()
        self.start_index()

    def refresh_account(self):
        def work():
            try:
                account = self.graph.me()
            except Exception:                          # noqa: BLE001
                return
            Clock.schedule_once(lambda _dt: self._got_account(account))

        threading.Thread(target=work, daemon=True).start()

    def _got_account(self, account):
        self.account = account
        self.prefs.set("account_cache", account)

    def require_sign_in(self, message=""):
        if message:
            Toast.show(message)
        self.account = {}
        self._switch("login")

    def sign_out(self):
        self.auth.sign_out()
        self.index.clear()
        self.images.clear()
        self.full_images.clear()
        self.listings.clear()
        self.originals.clear()
        self.backup.reset()
        self.browser.stack = []
        self.browser.needs_refresh = True
        self.account = {}
        self.prefs.update(account_cache={}, quota_cache={})
        self._switch("login")
        Toast.show("Signed out")

    # -- write access (needed for backup) -----------------------------------
    def request_write_access(self, reason=""):
        self._return_to = self.manager.current
        if self._return_to == "login":
            self._return_to = "browser"
        self.login.start_upgrade(reason)
        self._switch("login")

    def on_write_access_granted(self):
        self._back_from_login()
        Toast.show("OnePhoto can change your OneDrive now")
        self.backup.sync_schedule()
        self.backup.kick()
        if self.prefs.backup_folders and self._pending_folder_run:
            self.backup.start_folders()
        self._pending_folder_run = False

    def write_access_declined(self):
        self._pending_folder_run = False
        # Background runs stop asking for the rest of this session; "Back
        # up now" still asks, because that is the user asking.
        self._access_declined = True
        self._back_from_login()

    def _back_from_login(self):
        target = getattr(self, "_return_to", "browser") or "browser"
        self._switch(target)

    _pending_folder_run = False
    _access_declined = False
    _return_to = "browser"

    # -- backup ------------------------------------------------------------
    def start_backup(self, manual=False):
        """Back up the chosen folders (and anything shared in) now."""
        if not self.auth.signed_in:
            self.require_sign_in("Sign in to back up")
            return
        if not self.auth.can_write:
            self._pending_folder_run = True
            self.request_write_access()
            return
        if manual:
            Toast.show("Backing up...")
        self.backup.sync_schedule()
        self.backup.start_folders(manual=manual)
        if not manual:
            return
        if not droid.has_media_permission() or droid.has_video_permission():
            self.ask_for_notifications()
            return
        # Pictures were allowed and videos not: those would never go up.
        # One question at a time is all Android takes.
        def answered(granted):
            if granted:
                self.backup.start_folders(manual=True)
            self.ask_for_notifications()

        droid.request_permissions(["android.permission.READ_MEDIA_VIDEO"],
                                  answered)

    def resume_backups(self):
        """Finish shared items left over and run the automatic backup."""
        if not self.auth.signed_in:
            return
        if self.backup.pending_shared():
            self.backup.kick()
        if self.backup.should_auto_run():
            self.backup.start_folders(manual=False)

    def ask_for_notifications(self):
        """A backup running with the app closed shows itself by one."""
        if self.backup.background and \
                not droid.has_notification_permission():
            droid.request_permissions(
                ["android.permission.POST_NOTIFICATIONS"],
                lambda _granted: None)

    def _on_intent(self, intent):
        """Take shared URIs out of an intent, then handle them on Kivy's thread.

        Android delivers new intents on its own UI thread, and the Intent
        object is only valid for the duration of that call, so the URIs are
        read right here and everything else is scheduled.
        """
        try:
            uris = droid.shared_uris(intent)
            if uris:
                droid.mark_handled(intent)
        except Exception:                              # noqa: BLE001
            return
        if uris:
            Clock.schedule_once(lambda _dt: self._on_shared(uris))

    def _on_shared(self, uris):
        count = len(uris)
        Toast.show("Getting %s ready to back up..." % plural(count, "item"),
                   duration=30)

        def staged(done):
            if not done:
                Toast.show("Nothing that was shared could be read")
                return
            if not self.auth.signed_in:
                Toast.show("Sign in and %s will be backed up"
                           % plural(done, "item"), duration=3.6)
                return
            if not self.auth.can_write:
                self.request_write_access(
                    "To back up the %s you shared, OnePhoto needs "
                    "permission to add files to your OneDrive."
                    % plural(done, "item"))
                return
            Toast.show("Backing up %s to OneDrive..." % plural(done, "item"))

        self.backup.stage_uris(uris, on_staged=staged)

    def _on_backup_status(self, status):
        if self.manager.current == "settings":
            self.settings_screen.on_backup_status(status)
        self.browser.on_backup_status(status)
        previous, self._backup_reported = self._backup_reported, status.state
        if previous == RUNNING and status.state == IDLE and \
                status.message and (status.total or not status.quiet):
            # Not for each look Android has that finds nothing new.
            Toast.show(status.message if status.phase == "folders" else
                       "Shared items: %s" % status.message, duration=3.2)
        elif status.state == NEEDS_ACCESS and previous != NEEDS_ACCESS:
            if self.manager.current != "login" and \
                    not self._access_declined:
                self.request_write_access()

    # -- platform ----------------------------------------------------------
    _back_at = 0.0
    _back_route = ""

    def _once(self, route):
        """False if this back was just handled by the other route ("key" or
        "gesture"); two backs by the same route are two backs."""
        now = time.time()
        if route != self._back_route and \
                now - self._back_at < BACK_DEDUPE_SECONDS:
            return False
        self._back_at, self._back_route = now, route
        return True

    def _on_keyboard(self, _window, key, *_args):
        if key != KEY_BACK:
            return False
        if not self._once("key"):
            return True
        return self.go_back()  # False: Kivy puts the app in the background

    def go_back(self):
        """One step back; False if there is nothing to go back from."""
        screen = self.manager.current_screen
        handler = getattr(screen, "handle_back", None)
        return bool(handler and handler())

    def on_back_gesture(self):
        """Android's back gesture (droid.bind_back), on the Kivy thread.

        Closes the menu or dialog on top, else goes back a step, or else
        puts the app in the background itself: unlike the back key, nothing
        after this will.
        """
        if not self._once("gesture"):
            return
        for child in Window.children:
            if isinstance(child, ModalView):
                child.dismiss()          # topmost first
                return
        if not self.go_back():
            droid.move_to_back()

    def on_pause(self):
        perf.log.paused()
        self.backup.sync_schedule()
        # Android may end a paused app without calling on_stop.
        threading.Thread(target=self.index.flush, daemon=True).start()
        return True

    def on_resume(self):
        perf.log.resumed()
        self.auth.reload()     # the backup process may have refreshed it
        self.resume_backups()
        self.start_index()
        return True

    def on_stop(self):
        for closer in (self.index.flush, self.graph.shutdown,
                       self.actions.shutdown, self.files.shutdown,
                       self.backup.app_closing):
            try:
                closer()
            except Exception:                          # noqa: BLE001
                pass


FULL_CACHE_MB = 200


def drop_old_thumbs(data_dir):
    """Delete the thumbnails earlier versions kept in the data directory."""
    old = os.path.join(data_dir, "thumbs")
    if os.path.isdir(old):
        shutil.rmtree(old, ignore_errors=True)


if __name__ == "__main__":
    OnePhotoApp().run()
