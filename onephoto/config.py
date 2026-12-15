# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Small JSON-backed settings store.

Everything the user can change from the Settings screen lives here: which
folder the app opens on, which of the two view modes is active, how listings
are sorted, which albums are hidden, what gets backed up and the Azure
application (client) id used for sign-in.
"""

import copy
import json
import os
import threading

from . import app_id

DEFAULTS = {
    # Azure "Application (client) ID" of a public client app.  Normally this
    # comes from app_id.DEFAULT_CLIENT_ID, which is baked in at build time;
    # the stored value is only used when the app ships without one and the
    # user types it on the sign-in screen.
    "client_id": "",
    # Which sign-in authority to use.  "consumers" is the default because
    # personal Microsoft accounts are what this app is for, and "common"
    # routes them to the Entra device page, where their sign-in dead-ends on
    # "You have reached the wrong page".  The sign-in screen can switch this
    # to "organizations" for work and school accounts.
    "tenant": "consumers",
    # "folders" -> classic browser, "photos" -> flattened folder tiles
    "view_mode": "folders",
    # Folder opened on startup.  "root" is the top of the drive.
    "start_folder_id": "root",
    "start_folder_name": "OneDrive",
    "start_folder_path": "/",
    "thumb_cache_mb": 300,
    # How every listing is ordered; one of sorting.SORT_ORDERS.
    "sort_order": "name",
    # Photos view: subfolders holding pictures (at any depth) go ahead of
    # those without any; the sort order applies within each group.
    "pictures_first": True,
    # Albums (folders) left out of the photo grid: id -> {"name", "path"}.
    # The name and path are kept so Settings can list them offline.
    "hidden_albums": {},
    # Folders on the phone to back up: local id -> {"name", "path"}, plus
    # an optional "dest": a OneDrive folder path that this phone folder's
    # files go straight into instead of <backup_root>/<folder name>, and
    # "decided": True once the user has chosen where the folder goes.  A
    # folder that is not decided yet is never backed up.
    "backup_folders": {},
    # OneDrive folder that backups land in.  Each phone folder gets a
    # subfolder of its own underneath it.
    "backup_root": "/Pictures/OnePhoto Backup",
    # The signed-in account ({"name", "email"}) and its storage ({"used",
    # "total"}) as last fetched, so Settings shows them at once and then
    # refreshes them.  Cleared on sign-out.
    "account_cache": {},
    "quota_cache": {},
    # Record timings to onephoto/perf.py's log (Settings > Diagnostics).
    "perf_log": False,
    # Run a backup of the chosen folders whenever the app opens.
    "backup_auto": True,
    # ...but only when the connection is not metered.  "Back up now" always
    # runs, whatever the connection.
    "backup_wifi_only": True,
}

VIEW_FOLDERS = "folders"
VIEW_PHOTOS = "photos"


class Config:
    """Dict-like settings object that writes through to disk."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        # Deep copy: some defaults are dicts, and handing out the module's
        # own objects would let one settings instance edit another's.
        self._data = copy.deepcopy(DEFAULTS)
        self.load()

    # -- persistence ------------------------------------------------------
    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                stored = json.load(fh)
            if isinstance(stored, dict):
                self._data.update({k: v for k, v in stored.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass
        # Resolution order: environment override, then the id built into
        # this package, then whatever the user typed on the sign-in screen.
        # The built-in id wins over the stored one so that rebuilding with a
        # different registration is not shadowed by an old settings file.
        env_id = (os.environ.get("ONEPHOTO_CLIENT_ID") or "").strip()
        baked_id = (app_id.DEFAULT_CLIENT_ID or "").strip()
        if env_id:
            self._data["client_id"] = env_id
        elif baked_id:
            self._data["client_id"] = baked_id
        # "common" serves every account type but routes personal accounts to
        # the Entra device page; "consumers" uses the page personal accounts
        # actually complete on.
        env_tenant = (os.environ.get("ONEPHOTO_TENANT") or "").strip()
        if env_tenant:
            self._data["tenant"] = env_tenant
        return self._data

    @property
    def client_id_is_builtin(self):
        """True when this build carries its own id, so no prompt is needed."""
        return bool((os.environ.get("ONEPHOTO_CLIENT_ID") or "").strip()
                    or (app_id.DEFAULT_CLIENT_ID or "").strip())

    def save(self):
        with self._lock:
            tmp = self.path + ".tmp"
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2)
            os.replace(tmp, self.path)

    # -- access -----------------------------------------------------------
    def get(self, key, default=None):
        if key in self._data:
            return self._data[key]
        return copy.deepcopy(DEFAULTS.get(key, default))

    def __getitem__(self, key):
        return self.get(key)

    def set(self, key, value):
        self._data[key] = value
        self.save()

    def update(self, **kwargs):
        self._data.update(kwargs)
        self.save()

    def set_start_folder(self, item_id, name, path="/"):
        self.update(start_folder_id=item_id, start_folder_name=name,
                    start_folder_path=path)

    # -- hidden albums ----------------------------------------------------
    @property
    def hidden_albums(self):
        return dict(self.get("hidden_albums") or {})

    def is_hidden(self, item_id):
        return item_id in (self.get("hidden_albums") or {})

    def hide_album(self, item_id, name, path=""):
        hidden = self.hidden_albums
        hidden[item_id] = {"name": name, "path": path}
        self.set("hidden_albums", hidden)

    def unhide_album(self, item_id):
        hidden = self.hidden_albums
        hidden.pop(item_id, None)
        self.set("hidden_albums", hidden)

    # -- backup folders ---------------------------------------------------
    @property
    def backup_folders(self):
        return dict(self.get("backup_folders") or {})

    def set_backup_folder(self, folder_id, selected, name="", path=""):
        folders = self.backup_folders
        if selected:
            entry = dict(folders.get(folder_id) or {})
            entry.update(name=name, path=path)
            folders[folder_id] = entry
        else:
            folders.pop(folder_id, None)
        self.set("backup_folders", folders)

    def backup_decided(self, folder_id):
        """True once the user has chosen where this folder backs up to."""
        entry = (self.get("backup_folders") or {}).get(folder_id) or {}
        return bool(entry.get("decided"))

    @property
    def decided_backup_folders(self):
        """The chosen folders whose destination has been decided: only
        these are ever backed up."""
        return {fid: entry for fid, entry in self.backup_folders.items()
                if entry.get("decided")}

    @property
    def undecided_backup_folders(self):
        return {fid: entry for fid, entry in self.backup_folders.items()
                if not entry.get("decided")}

    def backup_dest(self, folder_id):
        """The OneDrive folder chosen for one phone folder, or ""."""
        entry = (self.get("backup_folders") or {}).get(folder_id) or {}
        return entry.get("dest") or ""

    def set_backup_dest(self, folder_id, dest):
        """Send one backed-up phone folder somewhere of its own.

        An empty dest means <backup_root>/<folder name>.  Either way the
        folder counts as decided from now on.  Only folders already chosen
        for backup can have one.
        """
        folders = self.backup_folders
        if folder_id not in folders:
            return
        entry = dict(folders[folder_id])
        entry["decided"] = True
        if dest:
            entry["dest"] = dest
        else:
            entry.pop("dest", None)
        folders[folder_id] = entry
        self.set("backup_folders", folders)

    @property
    def start_folder(self):
        return {
            "id": self.get("start_folder_id"),
            "name": self.get("start_folder_name"),
            "path": self.get("start_folder_path"),
        }
