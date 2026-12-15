# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Choose which folders on the phone are backed up to OneDrive.

Lists every folder that directly holds pictures or videos -- DCIM/Camera,
Pictures/Screenshots, WhatsApp's media folders and so on -- with a tick box
each.  Ticking saves straight away; there is nothing to confirm.

Ticking a folder asks straight away where in OneDrive it goes: the usual
backup folder, or a OneDrive folder of its own.  Until that is answered the
folder is not backed up at all -- not by "Back up now", not automatically.
A ticked folder says where it goes, with a button beside it to change it.

Reading the phone's media needs Android's "Photos and videos" permission,
so the screen asks for it first and explains itself if it is refused.
"""

import threading

from kivy.clock import Clock
from kivy.graphics import Color, Rectangle
from kivy.metrics import dp
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.scrollview import ScrollView

from .. import theme as T
from ..device import plural
from ..transfers import safe_filename
from .base import BottomSheet, Page
from .settings import PICK_FOLDER_DEST
from .widgets import (Body, EmptyState, Icon, IconButton, ProgressStrip,
                      RoundedButton, TickBox, Toast, TopBar)

# Extra height a ticked row takes for its "Goes to ..." line.
DEST_LINE = dp(18)


class FolderCheckRow(ButtonBehavior, BoxLayout):
    def __init__(self, folder, selected, on_toggle, on_destination=None,
                 describe_dest=None, is_decided=None, **kwargs):
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("height", T.ROW_HEIGHT)
        kwargs.setdefault("spacing", dp(12))
        kwargs.setdefault("padding", (T.PAGE_PAD + dp(4), dp(8)))
        super().__init__(**kwargs)
        self.folder = folder
        self._on_toggle = on_toggle
        self._describe_dest = describe_dest or (lambda _folder: "")
        self._is_decided = is_decided or (lambda _folder: True)
        self.add_widget(Icon(icon="folder", color=T.TEXT_DIM,
                             size_hint=(None, 1), width=dp(26),
                             icon_scale=0.85))
        text = BoxLayout(orientation="vertical")
        text.add_widget(Body(text=folder.name, font_size=T.FONT_MD,
                             shorten=True, shorten_from="right", max_lines=1))
        text.add_widget(Body(
            text="%s  %s" % (plural(folder.count, "item"), folder.path),
            font_size=T.FONT_XS, color=T.TEXT_DIM, shorten=True,
            shorten_from="left", max_lines=1))
        self.dest_label = Body(text="", font_size=T.FONT_XS,
                               color=T.ACCENT, shorten=True,
                               shorten_from="left", max_lines=1)
        self._text = text
        self.add_widget(text)
        # Where this folder goes in OneDrive; only for ticked folders.
        self.dest_button = IconButton(icon="edit", color=T.TEXT_DIM,
                                      icon_scale=0.5)
        if on_destination:
            self.dest_button.bind(
                on_release=lambda *_a: on_destination(self.folder))
        dest_holder = BoxLayout(size_hint=(None, 1), width=dp(44))
        dest_holder.add_widget(self.dest_button)
        self.add_widget(dest_holder)
        holder = BoxLayout(size_hint=(None, 1), width=dp(30),
                           padding=(0, dp(12)))
        self.check = TickBox(active=selected)
        holder.add_widget(self.check)
        self.add_widget(holder)
        self.bind(state=self._redraw, pos=self._redraw, size=self._redraw)
        self.sync_dest()

    def sync_dest(self):
        """Show or hide the destination line and button."""
        selected = self.check.active
        if selected:
            if self._is_decided(self.folder):
                self.dest_label.text = "Goes to %s" % self._describe_dest(
                    self.folder)
                self.dest_label.color = T.ACCENT
                self.dest_label.shorten_from = "left"
            else:
                self.dest_label.text = "Not backed up until you choose where"
                self.dest_label.color = T.DANGER
                self.dest_label.shorten_from = "right"
            if self.dest_label.parent is None:
                self._text.add_widget(self.dest_label)
        elif self.dest_label.parent is not None:
            self._text.remove_widget(self.dest_label)
        self.height = T.ROW_HEIGHT + (DEST_LINE if selected else 0)
        self.dest_button.disabled = not selected
        self.dest_button.opacity = 1 if selected else 0

    def on_release(self):
        self.check.active = not self.check.active
        self._on_toggle(self.folder, self.check.active)
        self.sync_dest()

    def _redraw(self, *_args):
        self.canvas.before.clear()
        if self.state == "down":
            with self.canvas.before:
                Color(*T.SURFACE_HI)
                Rectangle(pos=self.pos, size=self.size)


class DeviceFoldersScreen(Page):
    def __init__(self, app, **kwargs):
        super().__init__(name="devicefolders", **kwargs)
        self.app = app
        self.return_to = "settings"
        self._token = 0
        self.rows = []

        root = BoxLayout(orientation="vertical")
        self.bar = TopBar(title="Folders to back up",
                          subtitle="Pictures and videos on this phone",
                          on_back=self.go_back)
        self.bar.show_back(True)
        root.add_widget(self.bar)
        self.progress = ProgressStrip()
        root.add_widget(self.progress)

        # A BoxLayout, not a FloatLayout: the footer sits below this area, and
        # a FloatLayout would leave a child without pos_hint at the window's
        # origin, underneath the footer.
        self.content = BoxLayout()
        root.add_widget(self.content)

        self.scroll = ScrollView(do_scroll_x=False)
        self.list = BoxLayout(orientation="vertical", size_hint_y=None,
                              padding=(0, dp(4)))
        self.list.bind(minimum_height=self.list.setter("height"))
        self.scroll.add_widget(self.list)

        footer = BoxLayout(size_hint_y=None, height=dp(74),
                           padding=(T.PAGE_PAD, dp(12)), spacing=dp(10))
        self.action = RoundedButton(text="Back up now", icon="upload")
        self.action.bind(on_release=lambda *_a: self._primary())
        footer.add_widget(self.action)
        root.add_widget(footer)
        self.add_widget(root)
        self._asking = False

    # -- lifecycle ---------------------------------------------------------
    def on_pre_enter(self, *_args):
        self._sync_action()
        library = self.app.library
        if library.needs_permission():
            self._show_permission()
            return
        self.refresh()

    def refresh(self):
        self._token += 1
        token = self._token
        self.progress.active = True
        self._asking = False
        self._sync_action()
        threading.Thread(target=self._load, args=(token,), daemon=True).start()

    def _load(self, token):
        try:
            folders = self.app.library.folders()
        except Exception as exc:                       # noqa: BLE001
            Clock.schedule_once(lambda _dt, e=exc: self._failed(token, str(e)))
            return
        Clock.schedule_once(lambda _dt: self._show(token, folders))

    def _show(self, token, folders):
        if token != self._token:
            return
        self.progress.active = False
        chosen = self.app.prefs.backup_folders
        self.list.clear_widgets()
        self.rows = []
        if not folders:
            self._set_content(EmptyState(
                icon="image", title="No pictures on this phone",
                detail="Folders with pictures or videos show up here."))
            return
        # Chosen folders first, then the rest by where they live.
        folders = sorted(folders, key=lambda f: (f.id not in chosen,
                                                 f.path.lower()))
        for folder in folders:
            row = FolderCheckRow(folder, folder.id in chosen, self._toggle,
                                 on_destination=self._destination_menu,
                                 describe_dest=self.destination_of,
                                 is_decided=self.is_decided)
            self.rows.append(row)
            self.list.add_widget(row)
        self._set_content(self.scroll)
        self.bar.subtitle = "%s with pictures or videos" % plural(
            len(folders), "folder")

    def _failed(self, token, message):
        if token != self._token:
            return
        self.progress.active = False
        self._set_content(EmptyState(icon="phone",
                                     title="Could not read this phone",
                                     detail=message))

    def _set_content(self, widget):
        self.content.clear_widgets()
        self.content.add_widget(widget)

    # -- permission --------------------------------------------------------
    def _show_permission(self):
        self._asking = True
        self._set_content(EmptyState(
            icon="phone", title="Allow access to your photos",
            detail="OnePhoto reads the pictures in the folders you choose "
                   "and uploads them to your OneDrive. Nothing else."))
        self._sync_action()

    def _request(self):
        def answered(granted):
            if granted:
                self.refresh()
            else:
                Toast.show("Without access to photos there is nothing to "
                           "back up. You can allow it in Android's app "
                           "settings.", duration=3.6)

        self.app.library.request_permission(answered)

    # -- choices -----------------------------------------------------------
    def _toggle(self, folder, selected):
        self.app.prefs.set_backup_folder(folder.id, selected, folder.name,
                                         folder.path)
        self._sync_action()
        if selected and not self.is_decided(folder):
            self._destination_menu(folder)

    def destination_of(self, folder):
        """The OneDrive folder this phone folder's files go into."""
        prefs = self.app.prefs
        return prefs.backup_dest(folder.id) or self.usual_destination(folder)

    def is_decided(self, folder):
        return self.app.prefs.backup_decided(folder.id)

    def usual_destination(self, folder):
        root = (self.app.prefs.get("backup_root") or "/").rstrip("/")
        return "%s/%s" % (root, safe_filename(folder.name, "Album"))

    def _destination_menu(self, folder):
        prefs = self.app.prefs
        if folder.id not in prefs.backup_folders:
            return
        usual = ("refresh", "Usual backup folder: %s"
                 % self.usual_destination(folder),
                 lambda: self.clear_destination(folder))
        choose = ("folder", "Choose a OneDrive folder",
                  lambda: self.choose_destination(folder))
        if not self.is_decided(folder):
            title = "Where should \"%s\" back up to?" % folder.name
            items = [usual, choose, ("close", "Decide later", None)]
        else:
            title = "\"%s\" goes to %s" % (folder.name,
                                            self.destination_of(folder))
            items = [choose]
            if prefs.backup_dest(folder.id):
                items.append(usual)
            items.append(("close", "Cancel", None))
        BottomSheet(title, items).open()

    def choose_destination(self, folder):
        self.app.open_picker(PICK_FOLDER_DEST,
                             folder={"id": folder.id, "name": folder.name})

    def clear_destination(self, folder):
        """Back this folder up into the usual backup folder."""
        self.app.prefs.set_backup_dest(folder.id, "")
        for row in self.rows:
            if row.folder.id == folder.id:
                row.sync_dest()
        self._sync_action()
        Toast.show("\"%s\" backs up into %s" % (folder.name,
                                                   self.destination_of(folder)))

    def _sync_action(self):
        if self._asking:
            self.action.text = "Allow access"
            self.action.icon = "check"
            self.action.disabled = False
            self.action.opacity = 1
            return
        prefs = self.app.prefs
        chosen = len(prefs.backup_folders)
        count = len(prefs.decided_backup_folders)
        self.action.icon = "upload"
        if count:
            self.action.text = "Back up %s now" % plural(count, "folder")
        elif chosen:
            self.action.text = "Choose where each folder goes"
        else:
            self.action.text = "Tick the folders to back up"
        self.action.disabled = chosen == 0
        self.action.opacity = 1 if chosen else 0.6

    def _primary(self):
        if self._asking:
            self._request()
            return
        prefs = self.app.prefs
        if not prefs.decided_backup_folders:
            # Nothing can go up yet: ask about the first undecided folder.
            for row in self.rows:
                if row.folder.id in prefs.undecided_backup_folders:
                    self._destination_menu(row.folder)
                    return
            return
        self.app.start_backup(manual=True)
        self.app.close_device_folders()

    def go_back(self):
        self.app.close_device_folders()
        return True

    def handle_back(self):
        return self.go_back()


__all__ = ["DeviceFoldersScreen"]
