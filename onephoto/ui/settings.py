# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Settings screen, and the folder picker used for the startup folder, the
backup destination and where files are moved or copied to."""

import os
import shutil
import threading
import time

from kivy.clock import Clock
from kivy.graphics import Color, RoundedRectangle
from kivy.metrics import dp
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.widget import Widget

from .. import backup as B
from .. import droid, perf
from .. import theme as T
from ..config import VIEW_FOLDERS, VIEW_PHOTOS
from ..device import human_size, plural
from ..graph import ROOT_ID
from ..sorting import SORT_LABELS, SORT_NEWEST, SORT_ORDERS, normalise_order
from .base import BottomSheet, Page
from .scrolling import scroll_view
from .tiles import EntryList
from .widgets import (Body, Icon, ProgressStrip, RoundedButton,
                      SegmentedControl, Toast, Toggle, TopBar)

PICK_STARTUP = "startup"
PICK_BACKUP = "backup"
# Where one backed-up phone folder's files go (PickerScreen.dest_folder).
PICK_FOLDER_DEST = "folder_dest"
PICK_TARGET = "target"           # of a move or copy


def _usage_text(usage):
    return "%s of %s" % (human_size(usage["used"]),
                         human_size(usage["total"]))


class Card(BoxLayout):
    """Rounded panel grouping related settings."""

    def __init__(self, **kwargs):
        kwargs.setdefault("orientation", "vertical")
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("padding", (0, dp(4)))
        super().__init__(**kwargs)
        self.bind(minimum_height=self.setter("height"), pos=self._redraw,
                  size=self._redraw)
        self._redraw()

    def _redraw(self, *_args):
        self.canvas.before.clear()
        with self.canvas.before:
            Color(*T.SURFACE)
            RoundedRectangle(pos=self.pos, size=self.size,
                             radius=[dp(16)] * 4)


class SettingRow(ButtonBehavior, BoxLayout):
    """Title plus current value, optionally tappable."""

    def __init__(self, icon, title, value="", danger=False, chevron=True,
                 toggle=None, **kwargs):
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("height", dp(60))
        kwargs.setdefault("spacing", dp(14))
        kwargs.setdefault("padding", (dp(16), dp(8)))
        super().__init__(**kwargs)
        tint = T.DANGER if danger else T.TEXT
        self.add_widget(Icon(icon=icon, color=tint, size_hint=(None, 1),
                             width=dp(22), icon_scale=0.85))
        text = BoxLayout(orientation="vertical")
        self._title = Body(text=title, color=tint, font_size=T.FONT_MD,
                           shorten=True, shorten_from="right", max_lines=1)
        self._value = Body(text=value, color=T.TEXT_DIM, font_size=T.FONT_XS,
                           shorten=True, shorten_from="left", max_lines=1)
        text.add_widget(self._title)
        text.add_widget(self._value)
        self.add_widget(text)
        self.toggle = None
        if toggle is not None:
            # A switch row: tapping anywhere on it flips the switch.
            holder = BoxLayout(size_hint=(None, 1), width=dp(48),
                               padding=(0, dp(9)))
            self.toggle = Toggle(active=bool(toggle))
            holder.add_widget(self.toggle)
            self.add_widget(holder)
        else:
            self._chevron = Icon(icon="chevron", color=T.TEXT_FAINT,
                                 size_hint=(None, 1), width=dp(18),
                                 icon_scale=0.55,
                                 opacity=1 if chevron else 0)
            self.add_widget(self._chevron)
        self.bind(state=self._redraw, pos=self._redraw, size=self._redraw)

    @property
    def value(self):
        return self._value.text

    @value.setter
    def value(self, text):
        self._value.text = text
        self._value.opacity = 1 if text else 0

    @property
    def title(self):
        return self._title.text

    @title.setter
    def title(self, text):
        self._title.text = text

    def _redraw(self, *_args):
        self.canvas.before.clear()
        if self.state == "down":
            with self.canvas.before:
                Color(*T.SURFACE_HI)
                RoundedRectangle(pos=self.pos, size=self.size,
                                 radius=[dp(10)] * 4)


def _section(text):
    return Body(text=text.upper(), color=T.TEXT_FAINT, font_size=T.FONT_XS,
                bold=True, size_hint_y=None, height=dp(28),
                padding=(dp(6), 0))


class SettingsScreen(Page):
    def __init__(self, app, **kwargs):
        super().__init__(name="settings", **kwargs)
        self.app = app

        root = BoxLayout(orientation="vertical")
        self.bar = TopBar(title="Settings", on_back=app.close_settings_screen)
        root.add_widget(self.bar)

        scroll = scroll_view()
        body = BoxLayout(orientation="vertical", size_hint_y=None,
                         padding=(T.PAGE_PAD, dp(6), T.PAGE_PAD, dp(24)),
                         spacing=dp(6))
        body.bind(minimum_height=body.setter("height"))

        # -- account --------------------------------------------------------
        body.add_widget(_section("Account"))
        account = Card()
        self.account_row = SettingRow("cloud", "OneDrive", "Loading account...",
                                      chevron=False)
        account.add_widget(self.account_row)
        self.usage_row = SettingRow("photos", "Storage used", "",
                                    chevron=False)
        account.add_widget(self.usage_row)
        sign_out = SettingRow("signout", "Sign out", "", danger=True,
                              chevron=False)
        sign_out.bind(on_release=lambda *_a: self._confirm_sign_out())
        account.add_widget(sign_out)
        body.add_widget(account)

        # -- browsing -------------------------------------------------------
        body.add_widget(_section("Browsing"))
        browsing = Card()
        self.start_row = SettingRow("pin", "Startup folder", "")
        self.start_row.bind(
            on_release=lambda *_a: app.open_picker(PICK_STARTUP))
        browsing.add_widget(self.start_row)
        reset_row = SettingRow("home", "Use the top of my OneDrive", "",
                               chevron=False)
        reset_row.bind(on_release=lambda *_a: self._reset_start())
        browsing.add_widget(reset_row)

        mode_box = BoxLayout(orientation="vertical", size_hint_y=None,
                             height=dp(84), padding=(dp(16), dp(8)),
                             spacing=dp(6))
        mode_box.add_widget(Body(text="Default view", color=T.TEXT,
                                 font_size=T.FONT_MD, size_hint_y=None,
                                 height=dp(22)))
        self.mode_segment = SegmentedControl(
            [(VIEW_FOLDERS, "Folders", "list"),
             (VIEW_PHOTOS, "Photos", "grid")],
            on_change=self._set_mode, height=dp(40))
        mode_box.add_widget(self.mode_segment)
        browsing.add_widget(mode_box)
        self.sort_row = SettingRow("sort", "Photo and video order", "")
        self.sort_row.bind(on_release=lambda *_a: self._choose_sort())
        browsing.add_widget(self.sort_row)
        self.folder_sort_row = SettingRow("folder", "Folder order", "")
        self.folder_sort_row.bind(
            on_release=lambda *_a: self._choose_sort("folder_sort"))
        browsing.add_widget(self.folder_sort_row)
        self.first_row = SettingRow(
            "photos", "Empty folders last",
            "In Photos view, ahead of the folder order",
            toggle=app.prefs.get("empty_folders_last"))
        self.first_row.bind(
            on_release=lambda *_a: self._flip("empty_folders_last",
                                              self.first_row))
        browsing.add_widget(self.first_row)
        self.hidden_row = SettingRow("eyeoff", "Hidden albums", "")
        self.hidden_row.bind(on_release=lambda *_a: self._show_hidden())
        browsing.add_widget(self.hidden_row)
        body.add_widget(browsing)

        # -- backup ---------------------------------------------------------
        body.add_widget(_section("Backup"))
        backup = Card()
        self.backup_folders_row = SettingRow("phone", "Folders on this phone",
                                             "")
        self.backup_folders_row.bind(
            on_release=lambda *_a: app.open_device_folders())
        backup.add_widget(self.backup_folders_row)
        self.backup_screen_row = SettingRow(
            "upload", "Backup progress",
            "Every file, its progress and the upload speed")
        self.backup_screen_row.bind(
            on_release=lambda *_a: app.open_backup_screen())
        backup.add_widget(self.backup_screen_row)
        self.backup_now_row = SettingRow("upload", "Back up now", "",
                                         chevron=False)
        self.backup_now_row.bind(on_release=lambda *_a: self._backup_now())
        backup.add_widget(self.backup_now_row)
        closed_too = app.backup.background
        self.backup_auto_row = SettingRow(
            "refresh", "Back up automatically" if closed_too
            else "Back up when OnePhoto opens",
            "New pictures, even with OnePhoto closed" if closed_too
            else "New pictures in the chosen folders",
            toggle=app.prefs.get("backup_auto"))
        self.backup_auto_row.bind(
            on_release=lambda *_a: self._flip("backup_auto",
                                              self.backup_auto_row))
        backup.add_widget(self.backup_auto_row)
        self.backup_wifi_row = SettingRow(
            "cloud", "Only on Wi-Fi", "Automatic backups skip mobile data",
            toggle=app.prefs.get("backup_wifi_only"))
        self.backup_wifi_row.bind(
            on_release=lambda *_a: self._flip("backup_wifi_only",
                                              self.backup_wifi_row))
        backup.add_widget(self.backup_wifi_row)
        self.backup_root_row = SettingRow("folder", "Back up into", "")
        self.backup_root_row.bind(
            on_release=lambda *_a: app.open_picker(PICK_BACKUP))
        backup.add_widget(self.backup_root_row)
        body.add_widget(backup)
        body.add_widget(Body(
            text="Samsung Gallery and other apps can also send pictures "
                 "here: choose Share, then \"Back up to OneDrive\".",
            color=T.TEXT_FAINT, font_size=T.FONT_XS, size_hint_y=None,
            height=dp(36), padding=(dp(6), 0)))

        # -- storage --------------------------------------------------------
        body.add_widget(_section("Storage"))
        storage = Card()
        self.cache_row = SettingRow("trash", "Clear cached pictures",
                                    "Measuring...", chevron=False)
        self.cache_row.bind(on_release=lambda *_a: self._clear_cache())
        storage.add_widget(self.cache_row)
        body.add_widget(storage)

        # -- diagnostics ----------------------------------------------------
        body.add_widget(_section("Diagnostics"))
        diagnostics = Card()
        self.perf_row = SettingRow(
            "sort", "Performance log", "",
            toggle=bool(app.prefs.get("perf_log")))
        self.perf_row.bind(on_release=lambda *_a: self._flip_perf())
        diagnostics.add_widget(self.perf_row)
        self.perf_send_row = SettingRow("share", "Send performance log", "",
                                        chevron=False)
        self.perf_send_row.bind(on_release=lambda *_a: self._send_perf())
        diagnostics.add_widget(self.perf_send_row)
        self.perf_clear_row = SettingRow("trash", "Delete performance log",
                                         "", chevron=False)
        self.perf_clear_row.bind(on_release=lambda *_a: self._clear_perf())
        diagnostics.add_widget(self.perf_clear_row)
        body.add_widget(diagnostics)
        body.add_widget(Body(
            text="Records how long things take -- timings and counts only, "
                 "no names of files, folders or accounts.",
            color=T.TEXT_FAINT, font_size=T.FONT_XS, size_hint_y=None,
            height=dp(36), padding=(dp(6), 0)))

        body.add_widget(_section("About"))
        about = Card()
        about.add_widget(SettingRow("image", "OnePhoto",
                                    "Version %s" % app.version,
                                    chevron=False))
        body.add_widget(about)
        body.add_widget(Widget(size_hint_y=None, height=dp(8)))

        scroll.add_widget(body)
        root.add_widget(scroll)
        self.add_widget(root)

    # -- lifecycle ---------------------------------------------------------
    def on_pre_enter(self, *_args):
        start = self.app.prefs.start_folder
        self.start_row.value = start["path"] or start["name"]
        self.start_row.title = "Startup folder: %s" % start["name"]
        self.mode_segment.value = self.app.prefs.get("view_mode")
        account = self.app.account or {}
        if account:
            self.account_row.title = account.get("name", "OneDrive")
            self.account_row.value = account.get("email", "")
        prefs = self.app.prefs
        quota = prefs.get("quota_cache") or {}
        if quota.get("total"):
            # Last time's figure until the fresh one arrives.
            self.usage_row.value = _usage_text(quota)
        self.sort_row.value = SORT_LABELS[normalise_order(
            prefs.get("media_sort"), SORT_NEWEST)]
        self.folder_sort_row.value = SORT_LABELS[normalise_order(
            prefs.get("folder_sort"))]
        hidden = prefs.hidden_albums
        self.hidden_row.value = (plural(len(hidden), "album") + " hidden"
                                 if hidden else "None")
        folders = prefs.backup_folders
        if folders:
            names = sorted(f.get("name") or "?" for f in folders.values())
            waiting = len(prefs.undecided_backup_folders)
            self.backup_folders_row.value = ", ".join(names) + (
                "  (%d without a OneDrive folder yet)" % waiting
                if waiting else "")
        else:
            self.backup_folders_row.value = "None chosen yet"
        self.backup_root_row.value = prefs.get("backup_root") or "/"
        self.first_row.toggle.active = bool(prefs.get("empty_folders_last"))
        self._sync_perf()
        self.backup_auto_row.toggle.active = bool(prefs.get("backup_auto"))
        self.backup_wifi_row.toggle.active = bool(
            prefs.get("backup_wifi_only"))
        self.on_backup_status(self.app.backup.status)
        threading.Thread(target=self._load_stats, daemon=True).start()

    def on_backup_status(self, status):
        """Keep the "Back up now" row in step with the backup worker."""
        if status.state == B.RUNNING:
            self.backup_now_row.title = "Stop backup"
            if status.total:
                text = "Uploading %d of %d" % (min(status.done + 1,
                                                   status.total),
                                               status.total)
                if status.current:
                    text += ": %s" % status.current
            else:
                text = status.message or "Starting..."
            self.backup_now_row.value = text
            return
        self.backup_now_row.title = "Back up now"
        pending = self.app.backup.pending_shared()
        if status.state in (B.NEEDS_ACCESS, B.SIGNED_OUT, B.NO_PERMISSION,
                            B.FAILED) and status.message:
            self.backup_now_row.value = status.message
        elif pending:
            self.backup_now_row.value = "%s waiting to upload" % plural(
                pending, "shared item")
        elif status.message:
            self.backup_now_row.value = status.message
        elif self.app.backup.last_run:
            self.backup_now_row.value = "Last backup %s. %s" % (
                time.strftime("%d %b, %H:%M",
                              time.localtime(self.app.backup.last_run)),
                self.app.backup.last_summary)
        else:
            self.backup_now_row.value = "Not backed up yet"

    def _load_stats(self):
        size = self.app.images.usage() + self.app.full_images.usage()
        Clock.schedule_once(
            lambda _dt: setattr(self.cache_row, "value",
                                "%s on this device" % human_size(size)))
        try:
            usage = self.app.graph.drive_usage()
        except Exception:                              # noqa: BLE001
            return
        Clock.schedule_once(lambda _dt: self._got_usage(usage))

    def _got_usage(self, usage):
        self.usage_row.value = _usage_text(usage)
        self.app.prefs.set("quota_cache", {"used": usage["used"],
                                           "total": usage["total"]})

    def handle_back(self):
        self.app.close_settings_screen()
        return True

    # -- actions -----------------------------------------------------------
    def _set_mode(self, mode):
        self.app.prefs.set("view_mode", mode)
        self.app.browser.mode = mode
        self.app.browser.segment.value = mode
        self.app.browser.needs_refresh = True

    def _reset_start(self):
        self.app.prefs.set_start_folder(ROOT_ID, "OneDrive", "/")
        self.on_pre_enter()
        self.app.browser.reset_to_start()
        Toast.show("Startup folder reset to the top of your OneDrive")

    def _clear_cache(self):
        self.app.images.clear()
        self.app.full_images.clear()
        self.app.listings.clear()
        self.app.index.clear()
        self.app.start_index()          # rebuild it in the background
        self.app.originals.clear()
        self.cache_row.value = "0 B on this device"
        Toast.show("Cached pictures and folder listings removed")

    # -- performance log ---------------------------------------------------
    def _sync_perf(self):
        on = bool(self.app.prefs.get("perf_log"))
        size = perf.log.size()
        self.perf_row.toggle.active = on
        self.perf_row.value = (("Recording, %s so far" % human_size(size))
                               if on else "Off")
        self.perf_send_row.value = (human_size(size) if size
                                    else "Nothing recorded yet")
        self.perf_clear_row.value = ""

    def _flip_perf(self):
        on = not bool(self.app.prefs.get("perf_log"))
        self.app.prefs.set("perf_log", on)
        perf.log.set_enabled(on)
        if on:
            Toast.show("Recording. Use the app as usual, then send the log.",
                       duration=3)
        self._sync_perf()

    def perf_copy(self):
        """Copy the log where other apps may read it; returns the path."""
        perf.log.flush()
        if not perf.log.size():
            return None
        target = os.path.join(self.app.originals.root,
                              "onephoto-performance.log")
        shutil.copyfile(perf.log.path, target)
        return target

    def _send_perf(self):
        try:
            path = self.perf_copy()
        except OSError as exc:
            Toast.show("Could not prepare the log: %s" % exc)
            return
        if path is None:
            Toast.show("Nothing recorded yet. Switch the log on first.")
            return
        if not droid.share_file(path, "text/plain",
                                title="Send performance log"):
            Toast.show("Log saved to %s" % path, duration=4)

    def _clear_perf(self):
        perf.log.clear()
        Toast.show("Performance log deleted")
        self._sync_perf()

    def _choose_sort(self, key="media_sort"):
        default = SORT_NEWEST if key == "media_sort" else SORT_ORDERS[0][0]
        current = normalise_order(self.app.prefs.get(key), default)
        BottomSheet(
            "Photos and videos by" if key == "media_sort" else "Folders by",
            [("check" if value == current else "none", label,
              lambda v=value: self._set_sort(key, v))
             for value, label in SORT_ORDERS]).open()

    def _set_sort(self, key, order):
        self.app.prefs.set(key, order)
        self.on_pre_enter()

    def _show_hidden(self):
        hidden = self.app.prefs.hidden_albums
        if not hidden:
            Toast.show("No albums are hidden. Long-press an album in "
                       "Photos view to hide it.", duration=3.2)
            return
        entries = []
        for item_id, info in sorted(hidden.items(),
                                    key=lambda kv: kv[1].get("name", "")):
            label = info.get("name") or item_id
            entries.append(("eye", "Show \"%s\" again" % label,
                            lambda i=item_id: self._unhide(i)))
        BottomSheet("Tap an album to show it again", entries).open()

    def _unhide(self, item_id):
        info = self.app.prefs.hidden_albums.get(item_id, {})
        self.app.prefs.unhide_album(item_id)
        self.app.browser.needs_refresh = True
        self.on_pre_enter()
        Toast.show("\"%s\" is back in Photos view" % info.get("name", ""))

    def _flip(self, key, row):
        value = not bool(self.app.prefs.get(key))
        self.app.prefs.set(key, value)
        row.toggle.active = value
        if key in ("backup_auto", "backup_wifi_only"):
            self.app.backup.sync_schedule()
            if key == "backup_auto" and value:
                self.app.ask_for_notifications()

    def _backup_now(self):
        service = self.app.backup
        if service.status.running:
            service.cancel()
            Toast.show("Stopping the backup...")
            return
        if not self.app.prefs.backup_folders and \
                not service.pending_shared():
            Toast.show("Choose folders on this phone to back up first")
            self.app.open_device_folders()
            return
        if not self.app.prefs.decided_backup_folders and \
                not service.pending_shared():
            Toast.show("Choose where each folder goes in OneDrive first")
            self.app.open_device_folders()
            return
        self.app.start_backup(manual=True)

    def _confirm_sign_out(self):
        BottomSheet("Sign out of OneDrive?", [
            ("signout", "Sign out", self.app.sign_out, True),
            ("close", "Cancel", None),
        ]).open()


class PickerScreen(Page):
    """Browse folders only, to choose the startup or backup folder."""

    def __init__(self, app, **kwargs):
        super().__init__(name="picker", **kwargs)
        self.app = app
        self.purpose = PICK_STARTUP
        self.dest_folder = None         # {"id", "name"} for PICK_FOLDER_DEST
        self.target = None              # for PICK_TARGET: see set_target
        self.return_to = "settings"
        self.stack = [{"id": ROOT_ID, "name": "OneDrive", "path": "/"}]
        self._token = 0
        self._folders = []

        root = BoxLayout(orientation="vertical")
        self.bar = TopBar(title="Choose folder", on_back=self.go_back)
        self.bar.add_action("plus", self._new_folder)
        root.add_widget(self.bar)
        self.progress = ProgressStrip()
        root.add_widget(self.progress)
        self.list = EntryList()
        self.list.select_callback = self.on_entry
        root.add_widget(self.list)

        footer = BoxLayout(size_hint_y=None, height=dp(74),
                           padding=(T.PAGE_PAD, dp(12)), spacing=dp(10))
        self.use_button = RoundedButton(text="Open this folder on startup",
                                        icon="pin")
        self.use_button.bind(on_release=lambda *_a: self._choose())
        footer.add_widget(self.use_button)
        root.add_widget(footer)
        self.add_widget(root)

    @property
    def current(self):
        return self.stack[-1]

    def on_pre_enter(self, *_args):
        self.stack = [{"id": ROOT_ID, "name": "OneDrive", "path": "/"}]
        if self.purpose == PICK_BACKUP:
            self.use_button.text = "Back up into this folder"
            self.use_button.icon = "upload"
        elif self.purpose == PICK_TARGET:
            self.use_button.text = self.target["label"]
            self.use_button.icon = "move"
        elif self.purpose == PICK_FOLDER_DEST:
            self.use_button.text = "Send \"%s\" here" % (
                (self.dest_folder or {}).get("name") or "this folder")
            self.use_button.icon = "upload"
        else:
            self.use_button.text = "Open this folder on startup"
            self.use_button.icon = "pin"
            start = self.app.prefs.start_folder
            if start["id"] != ROOT_ID:
                self.stack.append(dict(id=start["id"], name=start["name"],
                                       path=start["path"]))
        self.refresh()

    def refresh(self):
        self._token += 1
        token = self._token
        self.progress.active = True
        self.bar.title = self.current["name"]
        self.bar.subtitle = self.current["path"]
        if self.purpose == PICK_TARGET:
            self.bar.subtitle = "%s to %s" % (self.target["title"],
                                              self.current["path"])
        self.bar.show_back(True)
        threading.Thread(target=self._load, args=(token,), daemon=True).start()

    def _load(self, token):
        try:
            folders, _files = self.app.graph.list_folder(self.current["id"])
        except Exception as exc:                        # noqa: BLE001
            Clock.schedule_once(lambda _dt, e=exc: self._failed(token, str(e)))
            return
        Clock.schedule_once(lambda _dt: self._show(token, folders))

    def _show(self, token, folders):
        if token != self._token:
            return
        self.progress.active = False
        if self.purpose == PICK_TARGET:
            # A folder cannot go inside itself.
            moving = self.target["ids"]
            folders = [f for f in folders if f.id not in moving]
        self._folders = folders
        self.list.data = [{
            "item_id": folder.id,
            "title": folder.name,
            "subtitle": plural(folder.child_count, "item"),
            "kind": "folder",
            "thumb_key": "",
            "thumb_url": "",
            "index": index,
        } for index, folder in enumerate(folders)]

    def _failed(self, token, message):
        if token != self._token:
            return
        self.progress.active = False
        Toast.show(message)

    def on_entry(self, index):
        if 0 <= index < len(self._folders):
            folder = self._folders[index]
            self.stack.append({"id": folder.id, "name": folder.name,
                               "path": folder.path})
            self.refresh()

    def go_back(self):
        if len(self.stack) > 1:
            self.stack.pop()
            self.refresh()
            return True
        self.app.close_picker()
        return True

    def handle_back(self):
        return self.go_back()

    def set_target(self, title, label, items, on_pick):
        self.purpose = PICK_TARGET
        self.dest_folder = None
        self.target = {"title": title, "label": label, "pick": on_pick,
                       "ids": {item.id for item in items}}

    def _new_folder(self):
        self.app.files.ask_new_folder(dict(self.current), self._enter)

    def _enter(self, folder):
        if self.app.manager.current != self.name:
            return
        self.stack.append({"id": folder.id, "name": folder.name,
                           "path": folder.path})
        self.refresh()

    def _choose(self):
        target = self.current
        if self.purpose == PICK_TARGET:
            pick = self.target["pick"]
            self.app.close_picker()
            pick(dict(target))
            return
        if self.purpose == PICK_BACKUP:
            self.app.prefs.set("backup_root", target["path"] or "/")
            Toast.show("Backups go into %s" % (target["path"] or "/"))
            self.app.close_picker()
            return
        if self.purpose == PICK_FOLDER_DEST:
            folder = self.dest_folder or {}
            path = target["path"] or "/"
            if folder.get("id"):
                self.app.prefs.set_backup_dest(folder["id"], path)
                Toast.show("\"%s\" now backs up into %s"
                           % (folder.get("name", ""), path))
            self.app.close_picker()
            return
        self.app.prefs.set_start_folder(target["id"], target["name"],
                                         target["path"])
        self.app.browser.reset_to_start()
        Toast.show("\"%s\" opens on startup" % target["name"])
        self.app.close_picker()


__all__ = ["SettingsScreen", "PickerScreen", "PICK_STARTUP", "PICK_BACKUP",
           "PICK_FOLDER_DEST"]
