# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""The main screen: the folder browser and the photo-first grid.

Two view modes share one screen because they share one navigation stack:

* **Folders** -- the classic layout.  Subfolders and files of the current
  folder as a list; tapping a folder opens it.
* **Photos** -- the same folder as a three-per-row grid of rounded
  squares: its subfolders first, A to Z, as tiles covered by a picture
  from inside them and counting everything inside them, subfolders
  included, then its own pictures and videos, newest first.  Tapping a
  subfolder opens it, exactly like Folders does, so switching modes only
  changes how the folder looks.  The count above the grid is the same one
  the folder's tile showed: everything in it, subfolders included.

Every load is *stale-while-revalidate*: whatever this device saw last time
is painted at once from the listing cache, and the fresh listing replaces
it when it arrives.  Offline, the cached copy simply stays up.  Subfolder
covers and counts work the same way: each subfolder's tree is listed in the
background for its cover and picture count, and whatever this device has
already listed is counted straight away.

A long press opens an item's menu, from which several can be selected to
move, copy, delete or download together (the changes are manage.py's).

Albums (folders) can be hidden from the photo grid with a long press; the
classic folder list still shows everything, the way a phone's file manager
still shows folders its gallery hides.
"""

import threading
import time

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout

from .. import perf
from .. import theme as T
from ..auth import AuthError
from ..config import VIEW_FOLDERS, VIEW_PHOTOS
from ..driveindex import EVERYTHING
from ..device import human_size, media_text, plural
from ..graph import Cancelled, DriveItem, GraphError, ROOT_ID
from ..sorting import (SORT_LABELS, SORT_NEWEST, SORT_ORDERS, normalise_order,
                       sort_files, sort_items)
from .base import BottomSheet, Page
from .scrolling import safe_position
from .tiles import FOLDER_CAPTION_HEIGHT, EntryList, PhotoTile, TileGrid
from .widgets import (Body, EmptyState, IconButton, LabeledIconButton,
                      ProgressStrip, SegmentedControl, Toast, TopBar)

GRID_THUMB = "c400x400_Crop"
ROW_THUMB = "c128x128_Crop"


class BrowserScreen(Page):
    def __init__(self, app, **kwargs):
        super().__init__(name="browser", **kwargs)
        self.app = app
        self.stack = []              # breadcrumb of dicts, shared by both modes
        self.mode = app.prefs.get("view_mode", VIEW_FOLDERS)
        self.folder_sort, self.media_sort = self._saved_orders()
        self.empty_last = bool(app.prefs.get("empty_folders_last"))
        self.selected = None         # id -> DriveItem while selecting
        self.needs_refresh = True
        self._token = 0
        self._cancel = threading.Event()
        self._images = []            # the pictures and videos behind the
                                     # viewer, in order
        self._tiles = []             # per grid tile: ("folder", item),
                                     # ("photo", position) or None
        self._covers = {}            # folder id -> graph.Tally
        self._counting = False       # subfolder counts still on their way
        self._counted = set()        # folders counted afresh by this load
        self._photo_cache = None     # see _photo_part
        self._load_started = 0.0     # for the performance log
        self._load_requests = 0
        self._first_painted = False
        self._rows = []              # row dicts backing the folder-mode list
        self._row_items = []         # DriveItem per row
        self._entries_src = None     # (folders, files) last rendered
        self._showing_cached = False
        self._scroll_memory = {}     # view key -> scroll_y to come back to
        self._pending_scroll = None

        root = BoxLayout(orientation="vertical")
        self.bar = TopBar(on_back=self.go_back)
        # The Backup screen; the button turns blue while a backup runs.
        self.backup_button = self.bar.add_action(
            "upload", lambda: app.open_backup_screen(), color=T.TEXT_DIM)
        self.bar.add_action("pin", self.pin_current)
        self.bar.add_action("dots", self.open_menu)
        root.add_widget(self.bar)
        self._root = root

        tools = BoxLayout(size_hint_y=None, height=dp(48),
                          padding=(T.PAGE_PAD, dp(5), dp(2), dp(5)),
                          spacing=dp(6))
        self.segment = SegmentedControl(
            [(VIEW_FOLDERS, "Folders", "list"), (VIEW_PHOTOS, "Photos", "grid")],
            on_change=self.set_mode, size_hint_x=None, width=dp(184),
            height=dp(38))
        tools.add_widget(self.segment)
        self.count_label = Body(text="", halign="right", color=T.TEXT_DIM,
                                font_size=T.FONT_SM, shorten=True,
                                shorten_from="left", max_lines=1)
        tools.add_widget(self.count_label)
        self.sort_button = IconButton(icon="sort", color=T.TEXT_DIM,
                                      size=(dp(40), dp(38)))
        self.sort_button.bind(on_release=lambda *_a: self.open_sort_menu())
        tools.add_widget(self.sort_button)
        root.add_widget(tools)

        self.progress = ProgressStrip()
        root.add_widget(self.progress)

        self.content = FloatLayout()
        root.add_widget(self.content)
        self.add_widget(root)

        self.entry_list = EntryList()
        self.entry_list.select_callback = self.on_entry
        self.entry_list.long_press_callback = self.on_entry_long_press
        # Photo mode: subfolder tiles, then the folder's own pictures.
        self.grid = TileGrid(PhotoTile,
                             caption_height=FOLDER_CAPTION_HEIGHT + dp(6))
        self.grid.select_callback = self.on_tile
        self.grid.long_press_callback = self.on_tile_long_press
        self.empty = EmptyState()
        self._current_view = None

        self.select_bar = BoxLayout(size_hint_y=None, height=dp(64),
                                    padding=(dp(4), 0))
        for icon, label, handler in (
                ("select", "All", self.select_all),
                ("move", "Move", self._move_selected),
                ("copy", "Copy", self._copy_selected),
                ("download", "Download", self._download_selected),
                ("trash", "Delete", self._delete_selected)):
            button = LabeledIconButton(
                icon=icon, text=label,
                color=T.DANGER if icon == "trash" else T.TEXT)
            button.bind(on_release=lambda _b, h=handler: h())
            self.select_bar.add_widget(button)

        self.segment.value = self.mode

    # -- navigation state --------------------------------------------------
    @property
    def current(self):
        return self.stack[-1] if self.stack else {"id": ROOT_ID,
                                                  "name": "OneDrive",
                                                  "path": "/"}

    def _view_key(self):
        return (self.mode, self.current["id"])

    def _remember_scroll(self):
        view = self._current_view
        if view is not None and hasattr(view, "scroll_y"):
            self._scroll_memory[self._view_key()] = safe_position(
                view.scroll_y)

    def _saved_orders(self):
        prefs = self.app.prefs
        return (normalise_order(prefs.get("folder_sort")),
                normalise_order(prefs.get("media_sort"), SORT_NEWEST))

    def count_of(self, folder_id):
        """The count known for a folder, if there is one."""
        return self._covers.get(folder_id)

    def reset_to_start(self):
        self._end_selection()
        start = self.app.prefs.start_folder
        self.stack = [{"id": start["id"], "name": start["name"],
                       "path": start["path"]}]
        self._scroll_memory.clear()
        self.needs_refresh = True

    def on_pre_enter(self, *_args):
        if not self.stack:
            self.reset_to_start()
        if self.mode != self.app.prefs.get("view_mode"):
            self.mode = self.app.prefs.get("view_mode")
            self.segment.value = self.mode
        orders = self._saved_orders()
        last = bool(self.app.prefs.get("empty_folders_last"))
        if orders != (self.folder_sort, self.media_sort) or \
                last != self.empty_last:
            self.folder_sort, self.media_sort = orders
            self.empty_last = last
            self._rerender()
        if self.needs_refresh:
            self.refresh()

    def handle_back(self):
        return self.go_back()

    def go_back(self):
        if self.selected is not None:
            self.cancel_selection()
            return True
        if len(self.stack) > 1:
            self._scroll_memory.pop(self._view_key(), None)
            self.stack.pop()
            self.refresh()
            return True
        return False

    def set_mode(self, mode):
        if mode == self.mode:
            return
        self._remember_scroll()
        self.mode = mode
        self.segment.value = mode      # in step when called from code too
        self.app.prefs.set("view_mode", mode)
        if self._entries_src is None or self.progress.active:
            self.refresh()             # nothing finished loading to reuse
            return
        # Both views show the same listing: switching only redraws it.
        # Photos view counts just the subfolders it has no count for yet.
        self._pending_scroll = self._scroll_memory.get(self._view_key(), 1.0)
        switched = time.time()
        folders, files = self._entries_src
        if mode == VIEW_PHOTOS:
            # A count from an earlier load may be out of date.
            missing = [f for f in folders if f.id not in self._counted]
            self._counting = bool(missing)
            if missing:
                token, cancel = self._token, self._cancel
                threading.Thread(target=self._count_missing,
                                 args=(token, cancel, missing),
                                 daemon=True).start()
        self._show_listing(folders, files)
        perf.log.event("view.switch", ms=(time.time() - switched) * 1000,
                       mode=mode, items=len(folders) + len(files))

    def _count_missing(self, token, cancel, folders):
        self._post_cached_covers(token, folders)
        self._scan_covers(token, cancel, folders)

    # -- loading -----------------------------------------------------------
    def reload(self):
        """Refresh, counting every subfolder afresh as well."""
        self.app.graph.forget_freshness()
        self.refresh()

    def on_backup_status(self, status):
        self.backup_button.color = T.ACCENT if status.running else \
            T.TEXT_DIM

    def on_index_changed(self, affected):
        """The drive index changed: redraw if it touched this folder.

        Folder counts include everything below, so a change anywhere under
        the folder on screen counts.  Runs on the main thread.
        """
        index = self.app.graph.index
        if index is None:
            return
        current = self.current["id"]
        if EVERYTHING not in affected and not any(
                index.contains(current, folder) for folder in affected):
            return
        if self.app.manager.current != "browser":
            self.needs_refresh = True
            return
        self._remember_scroll()
        # Same folder: keep whatever thumbnails are downloading.
        self.refresh(keep_downloads=True)

    def refresh(self, *_args, keep_downloads=False):
        self.needs_refresh = False
        self._token += 1
        token = self._token
        self._cancel.set()
        self._cancel = threading.Event()
        if not keep_downloads:
            self.app.images.invalidate_pending()
        # Forget what the previous folder was built from (the widgets keep
        # showing it until the new data lands, so nothing flashes blank).
        self._images = []
        self._entries_src = None
        self._counted = set()
        self._showing_cached = False
        # Photos view holds off putting empty folders last until the counts
        # are in, so the grid reorders once instead of at every batch.
        self._counting = self.mode == VIEW_PHOTOS
        self._pending_scroll = self._scroll_memory.get(self._view_key(), 1.0)
        self._load_started = time.time()
        self._load_requests = perf.log.requests
        self.progress.active = True
        self._sync_bar()
        threading.Thread(target=self._load,
                         args=(token, self._cancel, self.mode),
                         daemon=True).start()

    def _load(self, token, cancel, mode):
        graph = self.app.graph
        photos = mode == VIEW_PHOTOS
        try:
            folder_id = self.current["id"]
            index = graph.index
            if index is not None:
                index.wait_loaded(1.5)
            if index is not None and index.ready:
                # The listing is in memory and current: one paint, one count.
                folders, files = graph.list_folder(folder_id, cancel=cancel)
                self._post(token, self._fresh, self._show_listing, folders,
                           files)
                if photos:
                    self._scan_covers(token, cancel, folders)
                return
            cached = graph.cached_folder(folder_id)
            known = set()
            if cached is not None:
                self._post(token, self._from_cache, self._show_listing,
                           *cached)
                if photos:
                    # Counting from saved listings can mean reading many
                    # files: do it alongside the network request, not
                    # before it.
                    known = {f.id for f in cached[0]}
                    threading.Thread(target=self._post_cached_covers,
                                     args=(token, cached[0]),
                                     daemon=True).start()
            folders, files = graph.list_folder(folder_id, cancel=cancel)
            self._post(token, self._fresh, self._show_listing, folders, files)
            if photos:
                # Only subfolders the saved listing did not have yet.
                new = [f for f in folders if f.id not in known]
                if new:
                    self._post_cached_covers(token, new)
                self._scan_covers(token, cancel, folders)
        except Cancelled:
            pass                         # the user has moved on
        except AuthError as exc:
            self._post(token, self.app.require_sign_in, str(exc))
        except GraphError as exc:
            self._post(token, self._show_error, str(exc))
        except Exception as exc:                        # noqa: BLE001
            self._post(token, self._show_error, str(exc))

    def _post(self, token, func, *args):
        """Hop back to the Kivy thread, dropping results from stale loads."""
        def run(_dt):
            if token == self._token:
                func(*args)
        Clock.schedule_once(run, 0)

    def _from_cache(self, render, *args):
        self._showing_cached = True
        render(*args)
        self._log_load("folder.cached", args)

    def _fresh(self, render, *args):
        self._showing_cached = False
        self.progress.active = False
        render(*args)
        self._log_load("folder.loaded", args)

    def _log_load(self, name, listing):
        """A folder painted: how long since the load began, and its cost."""
        if not perf.log.enabled:
            return
        folders, files = listing
        index = self.app.graph.index
        perf.log.event(
            name, ms=(time.time() - self._load_started) * 1000,
            mode=self.mode, folders=len(folders), files=len(files),
            depth=len(self.stack),
            source="index" if index is not None and index.ready
            else "network",
            requests=perf.log.requests - self._load_requests)

    def _apply_scroll(self, view):
        """Restore (or reset) the scroll position once per load."""
        target = self._pending_scroll
        if target is None:
            return
        self._pending_scroll = None
        target = safe_position(target)
        view.scroll_y = target
        Clock.schedule_once(lambda _dt: setattr(view, "scroll_y", target), 0)

    @staticmethod
    def _assign(view, data):
        """Set RecycleView data, skipping the redraw if nothing changed."""
        if view.data != data:
            view.data = data

    def _rerender(self):
        """Paint the data already loaded again, e.g. after a sort change."""
        if self._entries_src is not None:
            self._show_listing(*self._entries_src)

    def _show_listing(self, folders, files):
        if self.mode == VIEW_PHOTOS:
            self._entries_src = (folders, files)
            self._render_grid()
        else:
            self._show_entries(folders, files)

    # -- photo mode: one grid, subfolders then pictures --------------------
    def _post_cached_covers(self, token, folders):
        """Counts and covers this device already knows.

        Saved final counts first; only folders without one are counted
        from saved listings, which means reading every listing below them.
        """
        graph = self.app.graph
        tallies = graph.saved_tallies(folders)
        rest = [f for f in folders if f.id not in tallies]
        if rest:
            tallies.update(graph.tally_folders(rest, cached_only=True))
        if tallies:
            self._post(token, self._got_saved_covers, tallies)

    def _got_saved_covers(self, tallies):
        # Runs alongside the count itself, and must not undo it.
        fresh = {folder_id: tally for folder_id, tally in tallies.items()
                 if folder_id not in self._counted}
        if fresh:
            self._got_covers(fresh)

    def _scan_covers(self, token, cancel, folders):
        """Count every picture under each subfolder, and find its cover.

        Runs on the loader thread.  Counts reach the grid after each level
        of the trees, at most four times a second, so they climb on screen
        without the grid being redrawn for every folder listed.
        """
        last = [0.0]

        def progress(tallies):
            if time.time() - last[0] > 0.25:
                last[0] = time.time()
                self._post(token, self._got_covers, tallies)

        tallies = self.app.graph.tally_folders(folders, cancel=cancel,
                                               on_progress=progress)
        if not cancel.is_set():
            self._post(token, self._got_covers, tallies, True)

    def _got_covers(self, tallies, final=False):
        for folder_id, tally in tallies.items():
            known = self._covers.get(folder_id)
            # A count remembered from last time stays up until the fresh
            # one is finished or has passed it, so it never drops and
            # climbs, and a finished count is never swapped for a partial.
            if known is None or tally.done or tally.total > known.total or \
                    (not known.done and tally.total == known.total):
                self._covers[folder_id] = tally
        if final:
            self._counting = False
            self._counted.update(folder_id for folder_id, tally
                                 in tallies.items() if tally.done)
            perf.log.event("folder.counted",
                           ms=(time.time() - self._load_started) * 1000,
                           folders=len(tallies),
                           requests=perf.log.requests - self._load_requests)
        if self.mode == VIEW_PHOTOS and self._entries_src is not None:
            self._render_grid()

    def _render_grid(self):
        folders, files = self._entries_src
        prefs = self.app.prefs
        visible = [f for f in folders if not prefs.is_hidden(f.id)]
        hidden_here = len(folders) - len(visible)
        visible = sort_items(visible, self.folder_sort)
        if self.empty_last and self._order_settled(visible):
            # Stable, so the sort order still holds within each group.
            visible.sort(key=lambda f: not self._has_pictures(f.id))
        picked = self.selected or {}
        data, tiles = [], []
        for folder in visible:
            tally = self._covers.get(folder.id)
            cover = tally.cover_id if tally else None
            data.append({
                "viewclass": "FolderTile",
                "captioned": True,
                "item_id": folder.id,
                "title": folder.name,
                "subtitle": _folder_subtitle(tally),
                "thumb_key": _thumb_key(cover, GRID_THUMB),
                "thumb_url": _thumb_url(self.app, cover, GRID_THUMB),
                "is_current": False,
                "selected": folder.id in picked,
            })
            tiles.append(("folder", folder))
        if visible and any(f.is_media for f in files):
            # Finish the last row of folders so pictures start a fresh row.
            while len(data) % T.GRID_COLUMNS:
                data.append({"viewclass": "GridSpacer", "captioned": True})
                tiles.append(None)
        for index, entry in enumerate(data):
            entry["index"] = index
        images, photo_data, photo_tiles = self._photo_part(files, len(data))
        self._images = images
        if picked:
            photo_data = [dict(entry, selected=True)
                          if entry["item_id"] in picked else entry
                          for entry in photo_data]
        data.extend(photo_data)
        tiles.extend(photo_tiles)
        self._tiles = tiles

        parts = []
        if visible:
            parts.append(plural(len(visible), "folder"))
        counted = self._count_here(folders, images)
        if counted:
            parts.append(counted)
        if hidden_here:
            parts.append("%d hidden" % hidden_here)
        self.count_label.text = "  ".join(parts)
        self._sync_bar()

        if not data:
            if hidden_here:
                self._show_empty("eyeoff", "Every album here is hidden",
                                 "Show them again from Settings > Hidden "
                                 "albums.")
            elif files:
                self._show_empty("image", "No pictures or videos here",
                                 "Switch to Folders to see the other files "
                                 "in \"%s\"." % self.current["name"])
            else:
                self._show_empty("folder", "This folder is empty", "")
            return
        self.grid.assign(data)
        self._set_view(self.grid)
        self._apply_scroll(self.grid)

    def _count_here(self, folders, own):
        """Everything in this folder, subfolders included, as its tile says.

        Until the subfolders are counted, the count its tile showed stands,
        so that the number does not change on the way in.
        """
        total, done = len(own), True
        videos = sum(1 for item in own if item.is_video)
        for folder in folders:
            tally = self._covers.get(folder.id)
            if tally is None:
                done = False
                continue
            total += tally.total
            videos += tally.videos
            done = done and tally.done
        if not done:
            before = self._covers.get(self.current["id"])
            if before is not None and before.done and before.total >= total:
                return media_text(before.total, before.videos)
        return media_text(total, videos, partial=not done)

    def _has_pictures(self, folder_id):
        """True unless the folder is known to hold no pictures at all."""
        tally = self._covers.get(folder_id)
        return tally is None or tally.total > 0 or not tally.done

    def _order_settled(self, folders):
        """Whether empty folders can be put last yet.

        Only once every folder is known to have pictures or not, or the
        counting is over (a folder that could not be read then stays with
        the ones that have pictures).  Until then the plain sort order
        holds, so the grid reorders once rather than at every batch.
        """
        if not self._counting:
            return True
        for folder in folders:
            tally = self._covers.get(folder.id)
            if tally is None or not (tally.done or tally.total):
                return False
        return True

    def _photo_part(self, files, offset):
        """(pictures in order, their tiles' data, their tile owners).

        Counts arrive several times a second while a folder is counted, and
        only the folder tiles change: the pictures are sorted and their
        tiles built once per listing, sort order and position, and the same
        objects are handed back after that, which also lets the grid see at
        a glance that they did not change.
        """
        key = (self.media_sort, offset)
        cached = self._photo_cache
        if cached is not None and cached[0] is files and cached[1] == key:
            return cached[2:]
        images = sort_items([f for f in files if f.is_media],
                            self.media_sort)
        data = [{
            "viewclass": "PhotoTile",
            "item_id": item.id,
            "title": item.name,
            "thumb_key": _thumb_key(item.id, GRID_THUMB),
            "thumb_url": _thumb_url(self.app, item.id, GRID_THUMB),
            # The list's small thumbnail stands in until this one loads.
            "fallback_key": _thumb_key(item.id, ROW_THUMB),
            "is_video": item.is_video,
            "selected": False,
            "index": offset + position,
        } for position, item in enumerate(images)]
        tiles = [("photo", position) for position in range(len(images))]
        self._photo_cache = (files, key, images, data, tiles)
        return images, data, tiles

    def _tile(self, index):
        if 0 <= index < len(self._tiles):
            return self._tiles[index]
        return None

    def on_tile(self, index):
        tile = self._tile(index)
        if tile is None:
            return
        kind, target = tile
        if self.selected is not None:
            self.toggle_selected(target if kind == "folder"
                                 else self._images[target])
            return
        self._remember_scroll()
        if kind == "folder":
            self.open_folder(target)
        else:
            self.app.open_viewer(self._images, target)

    def on_tile_long_press(self, index):
        tile = self._tile(index)
        if tile is None:
            return
        kind, target = tile
        item = target if kind == "folder" else self._images[target]
        self.item_menu(item)

    def item_menu(self, item):
        """The long-press menu of anything in either view."""
        if self.selected is not None:
            self.toggle_selected(item)
            return
        source = dict(self.current)
        select = ("select", "Select", lambda: self.start_selection(item))
        manage = self.app.files.entries([item], source)
        if not item.is_folder:
            self.app.actions.item_menu(item, [select] + manage)
            return
        album = {"id": item.id, "name": item.name, "path": item.path}
        tally = self._covers.get(item.id)
        entries = [("folder", "Open", lambda: self.open_folder(item)),
                   select]
        # Downloading takes the folder's own pictures, not its subfolders'.
        count = tally.direct if tally and tally.done else None
        if count is None or count:
            label = "Download its photos and videos"
            if count and not tally.videos:
                label = "Download %s" % plural(count, "photo")
            entries.append(("download", label,
                            lambda: self.download_album(album)))
        hidden = self.app.prefs.is_hidden(item.id)
        entries += [
            ("eye", "Show in Photos view", lambda: self.unhide_album(album))
            if hidden else
            ("eyeoff", "Hide album" if self.mode == VIEW_PHOTOS
             else "Hide from Photos view", lambda: self.hide_album(album)),
            ("pin", "Open on startup", lambda: self._pin(album)),
        ]
        BottomSheet(item.path or item.name, entries + manage).open()

    def open_folder(self, item):
        """Go into a subfolder; both view modes share this."""
        self._end_selection()
        self._remember_scroll()
        self.stack.append({"id": item.id, "name": item.name,
                           "path": item.path})
        self.refresh()

    # -- folder mode -------------------------------------------------------
    def _show_entries(self, folders, files):
        self._entries_src = (folders, files)
        folders = sort_items(folders, self.folder_sort)
        files = sort_files(files, self.media_sort, self.folder_sort)
        self._images = [f for f in files if f.is_media]
        picked = self.selected or {}
        rows, owners = [], []
        for folder in folders:
            rows.append({
                "item_id": folder.id,
                "title": folder.name,
                "subtitle": plural(folder.child_count, "item"),
                "kind": "folder",
                "selected": folder.id in picked,
                "thumb_key": "",
                "thumb_url": "",
                "index": len(rows),
            })
            owners.append(folder)
        cache = self.app.images
        for item in files:
            is_media = item.is_media
            size = ROW_THUMB
            if is_media and cache.has(_thumb_key(item.id, GRID_THUMB)):
                # The grid's thumbnail is already here: use it rather than
                # download a smaller one.
                size = GRID_THUMB
            rows.append({
                "item_id": item.id,
                "title": item.name,
                "subtitle": human_size(item.size),
                "kind": item.kind or "file",
                "selected": item.id in picked,
                "thumb_key": _thumb_key(item.id, size) if is_media else "",
                "thumb_url": (_thumb_url(self.app, item.id, size)
                              if is_media else ""),
                "index": len(rows),
            })
            owners.append(item)
        self._assign(self.entry_list, rows)
        self._rows = rows
        self._row_items = owners
        parts = []
        if folders:
            parts.append(plural(len(folders), "folder"))
        if files:
            parts.append(plural(len(files), "file"))
        self.count_label.text = "  ".join(parts)
        self._sync_bar()
        if not rows:
            self._show_empty("folder", "This folder is empty", "")
        else:
            self._set_view(self.entry_list)
            self._apply_scroll(self.entry_list)

    def on_entry(self, index):
        if not 0 <= index < len(self._rows):
            return
        item = self._row_items[index]
        if self.selected is not None:
            self.toggle_selected(item)
        elif item.is_folder:
            self.open_folder(item)
        elif item.is_media:
            for position, picture in enumerate(self._images):
                if picture.id == item.id:
                    self._remember_scroll()
                    self.app.open_viewer(self._images, position)
                    break
        else:
            self.item_menu(item)         # nothing to show: what can be done

    def on_entry_long_press(self, index):
        if 0 <= index < len(self._rows):
            self.item_menu(self._row_items[index])

    # -- selecting ---------------------------------------------------------
    def start_selection(self, item=None):
        if self.selected is None:
            self.selected = {}
            self._root.add_widget(self.select_bar)
        if item is not None:
            self.selected[item.id] = item
        self._rerender()
        self._sync_bar()

    def toggle_selected(self, item):
        if self.selected.pop(item.id, None) is None:
            self.selected[item.id] = item
        self._remember_scroll()
        self._rerender()
        self._sync_bar()

    def select_all(self):
        if self.selected is None or self._entries_src is None:
            return
        if self.mode == VIEW_PHOTOS:
            prefs = self.app.prefs
            every = [f for f in self._entries_src[0]
                     if not prefs.is_hidden(f.id)] + self._images
        else:
            every = list(self._row_items)
        if all(item.id in self.selected for item in every):
            self.selected.clear()
        else:
            self.selected.update((item.id, item) for item in every)
        self._rerender()
        self._sync_bar()

    def _end_selection(self):
        if self.selected is None:
            return False
        self.selected = None
        self._root.remove_widget(self.select_bar)
        return True

    def cancel_selection(self):
        if self._end_selection():
            self._rerender()
            self._sync_bar()

    def _picked(self):
        items = list((self.selected or {}).values())
        if not items:
            Toast.show("Tap what you want to select")
        return items

    def _move_selected(self):
        items = self._picked()
        if items:
            self.app.files.choose_move(items, dict(self.current))

    def _copy_selected(self):
        items = self._picked()
        if items:
            self.app.files.choose_copy(items, dict(self.current))

    def _delete_selected(self):
        items = self._picked()
        if items:
            self.app.files.ask_delete(items, dict(self.current))

    def _download_selected(self):
        items = self._picked()
        if not items:
            return
        files = [item for item in items if not item.is_folder]
        if not files:
            Toast.show("A folder is downloaded from its long-press menu")
            return
        self.cancel_selection()
        self.app.actions.save(files)

    def files_changed(self):
        """The app changed something in OneDrive: show it."""
        self._end_selection()
        self._sync_bar()
        if self.app.manager.current != "browser":
            self.needs_refresh = True
            return
        self._remember_scroll()
        self.refresh(keep_downloads=True)

    def reload_thumbs(self):
        for view in (self.grid, self.entry_list):
            for cell in list(view.layout.children):
                if hasattr(cell, "reload_thumb"):
                    cell.reload_thumb()

    # -- albums ------------------------------------------------------------
    def hide_album(self, album):
        self.app.prefs.hide_album(album["id"], album["name"],
                                  album.get("path", ""))
        Toast.show("\"%s\" is hidden. Settings > Hidden albums brings it "
                   "back." % album["name"], duration=3.2)
        self._rerender()

    def unhide_album(self, album):
        self.app.prefs.unhide_album(album["id"])
        Toast.show("\"%s\" is back in Photos view" % album["name"])
        self._rerender()

    def download_album(self, album):
        """Save an album's pictures and videos into OnePhoto/<album>."""
        cached = self.app.graph.cached_media(album["id"])
        if cached:
            self.app.actions.save(cached, album["name"])
            return
        Toast.show("Listing \"%s\"..." % album["name"], duration=30)

        def work():
            try:
                images = self.app.graph.list_media(album["id"])
            except Exception as exc:                    # noqa: BLE001
                Clock.schedule_once(lambda _dt, e=exc: Toast.show(
                    "Could not list \"%s\": %s" % (album["name"], e)))
                return
            if not images:
                Clock.schedule_once(lambda _dt: Toast.show(
                    "\"%s\" has no pictures or videos of its own"
                    % album["name"]))
                return
            Clock.schedule_once(
                lambda _dt: self.app.actions.save(images, album["name"]))

        threading.Thread(target=work, daemon=True).start()

    # -- sorting -----------------------------------------------------------
    def open_sort_menu(self):
        entries = []
        for which, current, setter in (
                ("Photos and videos", self.media_sort, self.set_media_sort),
                ("Folders", self.folder_sort, self.set_folder_sort)):
            for value, label in SORT_ORDERS:
                entries.append(("check" if value == current else "none",
                                "%s: %s" % (which, label),
                                lambda v=value, f=setter: f(v)))
        BottomSheet("Sort", entries).open()

    def set_folder_sort(self, order):
        order = normalise_order(order)
        if order != self.folder_sort:
            self.folder_sort = order
            self._sorted("folder_sort", order, "Folders")

    def set_media_sort(self, order):
        order = normalise_order(order, SORT_NEWEST)
        if order != self.media_sort:
            self.media_sort = order
            self._sorted("media_sort", order, "Photos and videos")

    def _sorted(self, key, order, which):
        self.app.prefs.set(key, order)
        self._pending_scroll = 1.0
        self._rerender()
        Toast.show("%s: %s" % (which, SORT_LABELS[order].lower()),
                   duration=1.4)

    # -- chrome ------------------------------------------------------------
    def _set_view(self, widget):
        if not self._first_painted:
            self._first_painted = True
            perf.log.event("startup.first_folder",
                           ms=(time.time() - perf.STARTED) * 1000,
                           mode=self.mode)
        if self._current_view is widget:
            return
        self.content.clear_widgets()
        # Placed, not just sized: the area moves when the selection bar shows.
        widget.pos_hint = {"x": 0, "y": 0}
        self.content.add_widget(widget)
        self._current_view = widget

    def _show_empty(self, icon, title, detail):
        self.empty = EmptyState(icon=icon, title=title, detail=detail,
                                pos_hint={"x": 0, "y": 0})
        self.content.clear_widgets()
        self.content.add_widget(self.empty)
        self._current_view = self.empty

    def _show_error(self, message):
        self.progress.active = False
        if self._counting:
            self._counting = False         # no counts are coming now
            if self.mode == VIEW_PHOTOS and self._entries_src is not None:
                self._render_grid()
        if self._showing_cached:
            # Keep the saved copy on screen; it is better than an error.
            Toast.show("Showing the copy saved on this phone. %s" % message,
                       duration=3.2)
            return
        self._show_empty("cloud", "Could not load this folder", message)
        self.count_label.text = ""

    def _sync_bar(self):
        if self.selected is not None:
            self.bar.title = "%d selected" % len(self.selected)
            self.bar.subtitle = "Tap to add or remove, back to finish"
            self.bar.show_back(True)
            return
        self.bar.title = self.current["name"]
        self.bar.subtitle = self.current["path"]
        self.bar.show_back(len(self.stack) > 1)

    # -- actions -----------------------------------------------------------
    def _pin_target(self):
        return self.current

    def _pin(self, target):
        self.app.prefs.set_start_folder(target["id"], target["name"],
                                         target.get("path", "/"))
        Toast.show("\"%s\" opens on startup" % target["name"])

    def pin_current(self):
        self._pin(self._pin_target())

    def go_home(self):
        self.reset_to_start()
        self.refresh()

    def open_menu(self):
        target = dict(self._pin_target())
        entries = [
            ("plus", "New folder",
             lambda: self.app.files.ask_new_folder(target)),
            ("select", "Select", self.start_selection),
            ("pin", "Set \"%s\" as startup folder" % target["name"],
             self.pin_current),
            ("home", "Go to startup folder", self.go_home),
        ]
        if self.mode == VIEW_PHOTOS and self._images:
            own = media_text(len(self._images),
                             sum(1 for i in self._images if i.is_video))
            entries.append(("download", "Download all %s" % own,
                            lambda: self.app.actions.save(
                                list(self._images), target["name"])))
        if target["id"] != ROOT_ID:
            entries.append(("info", "Folder details",
                            lambda: self._folder_details(target)))
        entries += [
            ("sort", "Sort", self.open_sort_menu),
            ("refresh", "Reload", self.reload),
            ("settings", "Settings", self.app.open_settings_screen),
        ]
        BottomSheet(target.get("path", "/"), entries).open()

    def _folder_details(self, folder):
        parent = (folder.get("path") or "/").rsplit("/", 1)[0]
        self.app.files.details(DriveItem({
            "id": folder["id"], "name": folder["name"], "folder": {},
            "parentReference": {"path": "/drive/root:" + parent}}))


def _folder_subtitle(tally):
    """A subfolder tile's caption: everything in it and its subfolders.

    "40+ photos" while part of the tree is still being counted.
    """
    if tally is None:
        return "..."
    if not tally.done:
        return media_text(tally.total, tally.videos, partial=True) or "..."
    return media_text(tally.total, tally.videos) or "no photos"


def _thumb_key(item_id, size):
    return "%s:%s" % (item_id, size) if item_id else ""


def _thumb_url(app, item_id, size):
    return app.graph.thumb_url(item_id, size) if item_id else ""


__all__ = ["BrowserScreen"]
