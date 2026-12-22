# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Managing what is in OneDrive: move, copy, rename, delete, new folder.

Deleting always asks, and only ever moves things to OneDrive's recycle
bin.  Nothing replaces another file: a move onto a name already taken is
refused and said, a copy gets a number after its name.

The network work runs on one thread, one change after another; the
screens are then told what changed, so they need not wait for a sync.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from kivy.clock import Clock

from ..auth import AuthError
from ..device import plural
from ..graph import DriveItem, ROOT_ID
from .dialogs import AskName, Confirm, Details
from .widgets import Toast


def _main(func, *args):
    Clock.schedule_once(lambda _dt: func(*args))


def what(items):
    """'"IMG_1.jpg"', '3 files', '2 folders and 1 file'."""
    if len(items) == 1:
        return "\"%s\"" % items[0].name
    folders = sum(1 for item in items if item.is_folder)
    parts = []
    if folders:
        parts.append(plural(folders, "folder"))
    if len(items) > folders:
        parts.append(plural(len(items) - folders, "file"))
    return " and ".join(parts)


def placed(item, parent_id, parent_path, changed=None):
    """``item`` as it is after a change, inside the folder given."""
    raw = dict(item.raw)
    if changed is not None:
        # Not the "@..." extras: listings are saved, and one is a download
        # link that needs no sign-in.
        raw.update((key, value) for key, value in changed.raw.items()
                   if not key.startswith("@"))
    path = parent_path if parent_path != "/" else ""
    raw["parentReference"] = {"id": parent_id,
                              "path": "/drive/root:" + quote(path, safe="/")}
    return DriveItem(raw)


def free_name(name, taken, is_folder=False):
    """``name``, or "name (2)" and so on if that is in ``taken``."""
    stem, ext = (name, "") if is_folder else os.path.splitext(name)
    candidate, number = name, 2
    while candidate.casefold() in taken:
        candidate = "%s (%d)%s" % (stem, number, ext)
        number += 1
    return candidate


def within(path, folder):
    path, folder = path.casefold(), folder.casefold().rstrip("/")
    return path == folder or path.startswith(folder + "/")


class FileManager:
    def __init__(self, app):
        self.app = app
        self.pool = ThreadPoolExecutor(max_workers=1,
                                       thread_name_prefix="manage")

    def entries(self, items, source):
        """Menu entries for items lying in the folder ``source``."""
        items = list(items)
        entries = []
        if len(items) == 1:
            entries.append(("edit", "Rename",
                            lambda: self.ask_rename(items[0], source)))
        entries += [
            ("move", "Move to...", lambda: self.choose_move(items, source)),
            ("copy", "Copy to...", lambda: self.choose_copy(items, source)),
        ]
        if len(items) == 1:
            entries.append(("info", "Details",
                            lambda: self.details(items[0])))
        entries.append(("trash", "Delete",
                        lambda: self.ask_delete(items, source), True))
        return entries

    def _allowed(self):
        app = self.app
        if not app.auth.signed_in:
            app.require_sign_in("Sign in to change your files")
            return False
        if not app.auth.can_write:
            app.request_write_access(
                "To move, rename, copy or delete files, OnePhoto needs "
                "permission to change the files in your OneDrive.")
            return False
        return True

    # -- asking ------------------------------------------------------------
    def ask_delete(self, items, source):
        items = list(items)
        if not items or not self._allowed():
            return None
        folders = [item for item in items if item.is_folder]
        lines = []
        if folders:
            lines.append("Everything inside %s goes too."
                         % ("the folder" if len(folders) == 1
                            else "those folders"))
        lines.append("It goes to OneDrive's recycle bin, where it can be "
                     "restored from for a limited time." if len(items) == 1
                     else "They go to OneDrive's recycle bin, where they "
                     "can be restored from for a limited time.")
        if any(self._backs_up_into(item.path) for item in folders):
            lines.append("Backups go into this folder: the next one will "
                         "create it again.")
        dialog = Confirm("Delete %s?" % what(items), " ".join(lines),
                         "Delete", lambda: self.delete(items, source),
                         danger=True)
        dialog.open()
        return dialog

    def _backs_up_into(self, folder_path):
        prefs = self.app.prefs
        targets = [prefs.get("backup_root")] + [
            entry.get("dest") for entry in prefs.backup_folders.values()]
        return any(within(target, folder_path) for target in targets
                   if target)

    def ask_rename(self, item, source):
        if not self._allowed():
            return None
        dialog = AskName("Rename", item.name, "Rename",
                         lambda name: self.rename(item, source, name))
        dialog.open()
        return dialog

    def ask_new_folder(self, parent, then=None):
        if not self._allowed():
            return None
        dialog = AskName("New folder", "", "Create",
                         lambda name: self.new_folder(parent, name, then))
        dialog.open()
        return dialog

    def choose_move(self, items, source):
        if items and self._allowed():
            self.app.pick_destination(
                "Move %s" % what(items), "Move here", items,
                lambda dest: self.move(items, source, dest))

    def choose_copy(self, items, source):
        if items and self._allowed():
            self.app.pick_destination(
                "Copy %s" % what(items), "Copy here", items,
                lambda dest: self.copy(items, source, dest))

    # -- doing -------------------------------------------------------------
    def _run(self, items, doing, done, change, after):
        """``change(item)`` for each on the worker thread, then
        ``after(results)`` there, then tell the user and the screens."""
        total = len(items)
        Toast.show("%s %s..." % (doing, what(items)), duration=60)

        def work():
            results, errors = [], []
            signed_out = None
            for number, item in enumerate(items):
                if total > 1:
                    _main(Toast.show, "%s %d of %d..."
                          % (doing, number + 1, total), 60)
                try:
                    results.append((item, change(item)))
                except AuthError as exc:
                    signed_out = str(exc)
                    break
                except Exception as exc:                 # noqa: BLE001
                    errors.append((item, str(exc)))
            removed, replaced = (), ()
            if results:
                removed, replaced = after(results)
            _main(self._finished, done, results, errors, removed, replaced)
            if signed_out is not None:
                _main(self.app.require_sign_in, signed_out)

        self.pool.submit(work)

    def _finished(self, done, results, errors, removed, replaced):
        if results or removed or replaced:
            self.app.files_changed(removed, replaced)
        if not errors:
            Toast.show("%s %s" % (done, what([i for i, _r in results]))
                       if results else "Nothing was changed")
        elif len(errors) == 1 and not results:
            Toast.show("\"%s\": %s" % (errors[0][0].name, errors[0][1]),
                       duration=4)
        else:
            Toast.show("%s %d, %d could not be: %s"
                       % (done, len(results), len(errors), errors[0][1]),
                       duration=4)

    def delete(self, items, source):
        graph = self.app.graph

        def after(results):
            gone = [item for item, _r in results]
            graph.note_changes(
                removed=[(source["id"], item.id) for item in gone])
            for item in gone:
                _main(self._deleted, item)
            return [item.id for item in gone], []

        self._run(items, "Deleting", "Deleted",
                  lambda item: graph.delete(item.id), after)

    def _deleted(self, item):
        if not item.is_folder:
            return
        prefs = self.app.prefs
        if prefs.get("start_folder_id") == item.id or (
                prefs.get("start_folder_id") != ROOT_ID and
                within(prefs.get("start_folder_path"), item.path)):
            prefs.set_start_folder(ROOT_ID, "OneDrive", "/")

    def rename(self, item, source, name):
        if name == item.name:
            return
        graph = self.app.graph

        def change(old):
            return placed(old, source["id"], source["path"],
                          graph.rename(old.id, name))

        def after(results):
            old, new = results[0]
            graph.note_changes(added=[(source["id"], new)],
                               removed=[(source["id"], old.id)])
            if old.is_folder:
                _main(self.app.prefs.relocate, old.path, new.path)
            return [], [new]

        self._run([item], "Renaming", "Renamed", change, after)

    def move(self, items, source, dest):
        if dest["id"] == source["id"]:
            Toast.show("Already in \"%s\"" % dest["name"])
            return
        if any(item.is_folder and within(dest["path"], item.path)
               for item in items):
            Toast.show("A folder cannot be moved into itself")
            return
        graph = self.app.graph

        def change(old):
            return placed(old, dest["id"], dest["path"],
                          graph.move(old.id, dest["id"]))

        def after(results):
            graph.note_changes(
                added=[(dest["id"], new) for _old, new in results],
                removed=[(source["id"], old.id) for old, _new in results])
            for old, new in results:
                if old.is_folder:
                    _main(self.app.prefs.relocate, old.path, new.path)
            return [old.id for old, _new in results], []

        self._run(items, "Moving", "Moved", change, after)

    def copy(self, items, source, dest):
        if any(item.is_folder and within(dest["path"], item.path)
               for item in items):
            Toast.show("A folder cannot be copied into itself")
            return
        graph = self.app.graph
        taken = set()
        listed = []

        def change(item):
            if not listed:
                taken.update(child.name.casefold()
                             for child in graph.list_children(dest["id"]))
                listed.append(True)
            name = free_name(item.name, taken, item.is_folder)
            graph.copy(item.id, dest["id"], name)
            taken.add(name.casefold())

        def after(_results):
            # The copies' ids come with the change feed.
            graph.forget_freshness()
            graph.refresh_index()
            return [], []

        self._run(items, "Copying", "Copied", change, after)

    def new_folder(self, parent, name, then=None):
        graph = self.app.graph

        def work():
            try:
                made = graph.create_folder(parent["id"], name)
                folder = placed(made, parent["id"], parent["path"])
                graph.note_changes(added=[(parent["id"], folder)])
            except AuthError as exc:
                _main(self.app.require_sign_in, str(exc))
                return
            except Exception as exc:                     # noqa: BLE001
                _main(Toast.show, "Could not create \"%s\": %s" % (name, exc))
                return
            _main(made_it, folder)

        def made_it(folder):
            Toast.show("Created \"%s\"" % folder.name)
            self.app.files_changed((), ())
            if then:
                then(folder)

        self.pool.submit(work)

    # -- details -----------------------------------------------------------
    def details(self, item, tally=None):
        if tally is None and item.is_folder:
            tally = self.app.browser.count_of(item.id)
        dialog = Details(item, tally)
        dialog.open()
        graph = self.app.graph

        def work():
            try:
                full = graph.get_item(item.id)
            except Exception:                            # noqa: BLE001
                _main(dialog.show, item,
                      "Offline: showing what is saved on this phone.")
                return
            raw = dict(item.raw)
            raw.update(full.raw)
            if item.parent_path != "/" and full.parent_path == "/":
                raw["parentReference"] = item.raw.get("parentReference")
            _main(dialog.show, DriveItem(raw))

        threading.Thread(target=work, daemon=True).start()
        return dialog

    def shutdown(self):
        self.pool.shutdown(wait=False)


__all__ = ["FileManager", "free_name"]
