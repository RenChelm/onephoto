# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""A local copy of the drive's tree, kept current through Graph's /delta.

The first sync pages through every item on the drive once; after that, a
sync asks only for what changed since the last one, which is usually a
single small request.  With the tree on the device:

* a folder's listing comes from memory after at most one such request
  (``refresh`` asks no more often than every REFRESH_SECONDS), instead of
  a full listing of the folder;
* picture counts for a whole subtree, and covers, are worked out in memory
  with no network at all.

Until the first sync has finished, :attr:`DriveIndex.ready` is False and the
app lists folders the ordinary way.  An interrupted first sync resumes where
it stopped the next time, and an index the server no longer accepts changes
for (HTTP 410) is rebuilt from scratch.

Graph's delta feed leaves out item paths -- renaming a folder does not
report its descendants -- so items are tracked by id and parent id, and the
path is worked out from the tree whenever an item is handed out.

Items are held in memory as compact lists rather than Graph's dicts, which
matters on a phone with a drive of a hundred thousand files.  On disk they
live in SQLite, one row per item: a save writes only the rows that changed
since the last one, in a single transaction, so keeping up with a few
changes never rewrites the whole index.  An index saved by earlier versions
as one JSON file is imported the first time and that file deleted.
"""

import calendar
import json
import os
import sqlite3
import threading
import time
from urllib.parse import quote

from . import media, perf
from .graph import ROOT_ID, DriveItem, GraphError, Tally
from .sorting import EARLIEST_STAMP, natural_key, pick_cover

# 3: rows without SQLite's hidden row id, dates as seconds since 1970.
# 2: the same columns, dates as ISO text (converted on load).
# 1: one JSON file, LEGACY_NAME (imported on load).
FORMAT = 3
LEGACY_NAME = "drive_index.json"
# Listings come from the index after a change check at most this often.
REFRESH_SECONDS = 15
# The file is compacted on load once this share of it is empty pages left
# behind by deletions.
COMPACT_SHARE = 0.25
# After a change check fails (offline, say), listings are served from the
# index without asking again for this long.
RETRY_SECONDS = 5

# In a change notice: everything may have changed (a first sync finished,
# or the index was rebuilt).
EVERYTHING = "*"

# Record fields.
NAME, PARENT, KIND, SIZE, MODIFIED, TAKEN, MIME = range(7)
FILE, FOLDER, IMAGE, OTHER, VIDEO = range(5)
# Saved with the index: whose dates it holds.  Without it they are when
# each file was uploaded, and the index is rebuilt (see sync).
DATES = "file"


class DriveIndex:
    # During the first sync, progress is saved every this many pages, so an
    # interruption does not start it over.
    SAVE_EVERY_PAGES = 25

    def __init__(self, path, graph, readonly=False):
        self.path = path
        # The backup process reads the app's index and keeps what it syncs
        # to itself: the file has one writer.
        self.readonly = readonly
        self.graph = graph
        self._lock = threading.RLock()        # guards the tree
        self._sync_lock = threading.Lock()    # one sync at a time
        self._generation = 0         # bumped by clear(): abandons a sync
        self._failed_at = 0.0
        self._db = None
        self._db_lock = threading.Lock()      # one writer on the connection
        # Called with the set of folder ids a sync changed (from the
        # syncing thread), so screens can redraw what is affected.
        self.listeners = []
        self._background = False     # a background change check is running
        self._loaded = threading.Event()
        self._reset()
        self.loaded = False
        self._saved_at = 0.0

    def _reset(self):
        self._items = {}             # id -> record
        self._children = {}          # parent id -> set of child ids
        self._names = {}             # folder id -> {folded name: id}, lazily
        self._tallies = {}           # folder id -> Tally, until it changes
        self._affected = set()       # folders changed since the last notice
        self.root_id = None
        self.delta_link = None       # set once the first sync has finished
        self.next_link = None        # where an unfinished first sync resumes
        self.synced_at = 0.0
        self._outdated = False       # saved without DATES
        self._dirty = False
        # What the next save has to write: changed and deleted item ids,
        # and whether every saved row goes first (a rebuild).
        self._upserts = set()
        self._deletes = set()
        self._wipe = False

    @property
    def ready(self):
        return self.delta_link is not None

    def __len__(self):
        return len(self._items)

    # -- persistence -------------------------------------------------------
    def _connect(self):
        """The database connection, opened (and set up) on first use.

        Shared between threads; every use holds _db_lock.
        """
        if self._db is None and self.readonly:
            self._db = sqlite3.connect("file:%s?mode=ro" % quote(self.path),
                                       uri=True, check_same_thread=False)
        if self._db is None:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            db = sqlite3.connect(self.path, check_same_thread=False)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS meta "
                       "(key TEXT PRIMARY KEY, value TEXT)")
            _create_items(db)
            db.commit()
            self._db = db
        return self._db

    def load(self):
        """Read the saved index, once.  Blocking: call off the main thread."""
        if self.loaded:
            return
        self.loaded = True
        try:
            with perf.log.timed("index.load") as fields:
                self._load()
                fields["items"] = len(self._items)
                fields["ready"] = self.ready
        finally:
            self._loaded.set()

    def wait_loaded(self, timeout):
        """If loading has started, wait (up to timeout) for it to finish.

        The first folder is loaded while the app starts, which is also
        when the index loads: a moment's wait lets that folder come from
        the index rather than the network.
        """
        if self.loaded:
            self._loaded.wait(timeout)

    def _load(self):
        if not self.readonly and self._import_legacy():
            return
        if not os.path.exists(self.path):
            return
        try:
            with self._db_lock:
                db = self._connect()
                meta = dict(db.execute("SELECT key, value FROM meta"))
                version = meta.get("format")
                if version not in (str(FORMAT), "2"):
                    return
                rows = db.execute(
                    "SELECT id, name, parent, kind, size, modified, taken, "
                    "mime FROM items").fetchall()
                if self.readonly:
                    if version != str(FORMAT):
                        return           # for the app to convert
                elif version == "2":
                    # Same columns with text dates, in a table that also
                    # kept a hidden row id: rebuild it in today's layout.
                    db.execute("DROP TABLE items")
                    _create_items(db)
                    db.commit()
                    rows = [row[:5] + (_stamp(row[5]), _stamp(row[6]),
                                       row[7]) for row in rows]
                else:
                    self._compact_if_sparse(db)
        except sqlite3.Error:
            return
        with self._lock:
            self._reset()
            self.root_id = meta.get("root_id")
            self.delta_link = meta.get("delta_link")
            self.next_link = meta.get("next_link")
            for row in rows:
                record = list(row[1:])
                self._items[row[0]] = record
                self._children.setdefault(record[PARENT], set()).add(row[0])
            self._outdated = meta.get("dates") != DATES and bool(rows)
            if version == "2":
                self._upserts = set(self._items)
                self._wipe = self._dirty = True
        if version == "2":
            self.save()

    def _compact_if_sparse(self, db):
        """VACUUM once deletions have left much of the file empty."""
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        if pages and free > pages * COMPACT_SHARE:
            db.execute("VACUUM")

    def _import_legacy(self):
        """Take over an index earlier versions saved as one JSON file."""
        legacy = os.path.join(os.path.dirname(self.path), LEGACY_NAME)
        if legacy == self.path or not os.path.exists(legacy):
            return False
        try:
            with open(legacy, "r", encoding="utf-8") as fh:
                blob = json.load(fh)
        except (OSError, ValueError):
            blob = None
        imported = False
        if isinstance(blob, dict) and blob.get("format") == 1:
            with self._lock:
                self._reset()
                self.root_id = blob.get("root_id")
                self.delta_link = blob.get("delta_link")
                self.next_link = blob.get("next_link")
                for item_id, record in (blob.get("items") or {}).items():
                    if isinstance(record, list) and len(record) == 7:
                        record = list(record)
                        record[MODIFIED] = _stamp(record[MODIFIED])
                        record[TAKEN] = _stamp(record[TAKEN])
                        self._items[item_id] = record
                        self._children.setdefault(record[PARENT], set()).add(
                            item_id)
                self._upserts = set(self._items)
                self._outdated = True
                self._wipe = True
                self._dirty = True
            self.save()
            imported = True
        try:
            os.remove(legacy)
        except OSError:
            pass
        return imported

    def save(self, generation=None):
        """Write what changed since the last save, in one transaction."""
        with self._lock:
            if self.readonly:
                self._upserts, self._deletes = set(), set()
                self._dirty = False
                return
            if generation is not None and generation != self._generation:
                return                   # cleared meanwhile
            wipe, upserts, deletes = self._wipe, self._upserts, self._deletes
            rows = [(item_id,) + tuple(self._items[item_id])
                    for item_id in upserts if item_id in self._items]
            meta = [("format", str(FORMAT)), ("root_id", self.root_id),
                    ("delta_link", self.delta_link),
                    ("next_link", self.next_link),
                    ("dates", "" if self._outdated else DATES)]
            self._upserts, self._deletes, self._wipe = set(), set(), False
            self._dirty = False
        try:
            with self._db_lock:
                db = self._connect()
                with db:                 # one transaction
                    if wipe:
                        db.execute("DELETE FROM items")
                    if deletes:
                        db.executemany("DELETE FROM items WHERE id = ?",
                                       [(item_id,) for item_id in deletes])
                    if rows:
                        db.executemany(
                            "INSERT OR REPLACE INTO items VALUES "
                            "(?, ?, ?, ?, ?, ?, ?, ?)", rows)
                    db.executemany("INSERT OR REPLACE INTO meta VALUES "
                                   "(?, ?)", meta)
                if wipe or len(rows) + len(deletes) > 1000:
                    # Fold a big write back into the database file rather
                    # than leave it doubled in the write-ahead log.
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._saved_at = time.time()
        except sqlite3.Error:
            with self._lock:             # keep them for the next save
                self._wipe = self._wipe or wipe
                self._upserts |= upserts
                self._deletes |= deletes
                self._dirty = True

    def close(self):
        with self._db_lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def flush(self):
        """Save changes not written yet (the app is closing)."""
        if self._dirty:
            self.save(self._generation)

    def clear(self):
        """Forget everything (sign-out, or the user clearing the cache).

        Does not wait for a sync in progress: that sync notices and stops.
        """
        with self._lock:
            self._generation += 1
            self._reset()
        with self._db_lock:
            if self._db is not None:
                self._db.close()
                self._db = None
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.path + suffix)
                except OSError:
                    pass

    # -- syncing -----------------------------------------------------------
    def sync(self):
        """Bring the index up to date: the first sync, or just the changes.

        Returns how many items changed.  Raises GraphError or AuthError when
        OneDrive cannot be reached; whatever was applied by then is kept.
        """
        # Syncing into an index still loading would be wiped half way, and
        # would never learn of what was deleted since it was saved.
        if self.loaded:
            self._loaded.wait()
        with self._sync_lock:
            try:
                if self._outdated and not self.readonly:
                    self._rebuild()
                return self._sync()
            finally:
                self._notify()

    def _rebuild(self):
        """Replace an outdated index, serving the old one until the new is
        whole."""
        if not self.ready:
            with self._lock:             # an unfinished first sync: restart
                self._reset()
                self._wipe = self._dirty = True
            return
        generation = self._generation
        fresh = DriveIndex(self.path, self.graph, readonly=True)
        fresh._pull()
        with self._lock:
            if generation != self._generation:
                return                   # cleared meanwhile
            self._reset()
            self._items, self._children = fresh._items, fresh._children
            self.root_id = fresh.root_id
            self.delta_link = fresh.delta_link
            self._upserts = set(self._items)
            self._wipe = self._dirty = True
            self._affected.add(EVERYTHING)
        self.save(generation)

    def apply_local(self, values):
        """Changes this app just made itself, ahead of the change feed."""
        with self._lock:
            self._apply(values)
            generation = self._generation
        self.save(generation)
        self._notify()

    def resolve(self, item_id):
        with self._lock:
            return self._resolve(item_id)

    def refresh(self, max_age=REFRESH_SECONDS, wait=True):
        """Check for changes unless that was done less than max_age ago.

        With ``wait``, if another thread is syncing right now, waits for it
        instead of asking again.  Without, the check runs in the background
        and this returns at once: what the index holds is served now, and
        listeners hear about any change when the check lands.  Returns
        whether the index is ready.
        """
        if not self.ready:
            return False
        now = time.time()
        if now - self.synced_at < max_age or \
                now - self._failed_at < RETRY_SECONDS:
            return True
        if not wait:
            with self._lock:
                if self._background:
                    return True
                self._background = True
            threading.Thread(target=self._refresh_in_background,
                             args=(max_age,), daemon=True,
                             name="index-check").start()
            return True
        if not self._sync_lock.acquire(blocking=False):
            # Someone else is checking: wait for them, and only check again
            # ourselves if theirs did not succeed.
            self._sync_lock.acquire()
            if self.synced_at >= now:
                self._sync_lock.release()
                return self.ready
        try:
            self._sync()
        except Exception:
            self._failed_at = time.time()
            raise
        finally:
            self._sync_lock.release()
            self._notify()
        return self.ready

    def _refresh_in_background(self, max_age):
        try:
            self.refresh(max_age)
        except Exception:                               # noqa: BLE001
            pass                        # offline: the index is served as is
        finally:
            with self._lock:
                self._background = False

    def _notify(self):
        with self._lock:
            affected, self._affected = self._affected, set()
        if affected:
            for listener in list(self.listeners):
                try:
                    listener(affected)
                except Exception:                       # noqa: BLE001
                    pass

    def contains(self, folder_id, item_id):
        """True if item_id is folder_id or lies anywhere below it."""
        with self._lock:
            target = self._resolve(folder_id)
            current = self._resolve(item_id)
            seen = set()
            while current is not None and current not in seen:
                if current == target:
                    return True
                seen.add(current)
                record = self._items.get(current)
                current = record[PARENT] if record is not None else None
        return False

    def _sync(self):
        restarted = False
        while True:
            try:
                return self._pull()
            except GraphError as exc:
                status = getattr(exc, "status", None)
                resuming = self.delta_link or self.next_link
                if restarted or not resuming or status not in (400, 404, 410):
                    raise
                # The saved link is no longer accepted: start over.
                restarted = True
                with self._lock:
                    self._reset()
                    self._wipe = True
                    self._dirty = True

    def _pull(self):
        started = time.time()
        with self._lock:
            generation = self._generation
            first = self.delta_link is None
            url = self.delta_link or self.next_link
        changed = pages = 0
        while True:
            payload = self.graph.delta_page(url)
            with self._lock:
                if generation != self._generation:
                    return 0             # cleared meanwhile: drop it all
                changed += self._apply(payload.get("value") or [])
                pages += 1
                next_link = payload.get("@odata.nextLink")
                delta_link = payload.get("@odata.deltaLink")
                if next_link:
                    url = next_link
                    if first:
                        self.next_link = next_link
                else:
                    self.delta_link = delta_link or self.delta_link
                    self.next_link = None
                    self.synced_at = time.time()
                    if first:
                        self._affected.add(EVERYTHING)
            if next_link:
                if first and pages % self.SAVE_EVERY_PAGES == 0:
                    self.save(generation)
                continue
            break
        if self._dirty:
            # Writing only what changed is cheap, so every sync that found
            # something is saved straight away.
            self.save(generation)
        perf.log.event("index.sync", ms=(time.time() - started) * 1000,
                       first=first, pages=pages, changed=changed,
                       items=len(self._items))
        return changed

    def _apply(self, values):
        """Apply a page of changes; the caller holds the lock."""
        changed = 0
        with self._lock:
            for raw in values:
                item_id = raw.get("id")
                if not item_id:
                    continue
                changed += 1
                if raw.get("deleted") is not None:
                    self._remove(item_id)
                    continue
                parent = (raw.get("parentReference") or {}).get("id")
                if raw.get("root") is not None:
                    self.root_id = item_id
                    parent = None
                record = _record(raw, parent)
                old = self._items.get(item_id)
                self._touch(parent)
                if old is not None:
                    self._touch(old[PARENT])
                    self._names.pop(old[PARENT], None)
                    if old[PARENT] != parent:
                        self._children.get(old[PARENT], set()).discard(
                            item_id)
                self._names.pop(parent, None)
                self._items[item_id] = record
                self._children.setdefault(parent, set()).add(item_id)
                self._upserts.add(item_id)
                self._deletes.discard(item_id)
            if changed:
                self._dirty = True
        return changed

    def _touch(self, folder_id):
        """A folder's contents changed: note it, and forget the counts of
        it and every folder above it, which all include it."""
        if folder_id is None:
            return
        self._affected.add(folder_id)
        current, seen = folder_id, set()
        while current is not None and current not in seen:
            seen.add(current)
            self._tallies.pop(current, None)
            record = self._items.get(current)
            current = record[PARENT] if record is not None else None

    def _remove(self, item_id):
        """Drop an item and everything below it."""
        self._touch(item_id)
        record = self._items.pop(item_id, None)
        self._names.pop(item_id, None)
        self._tallies.pop(item_id, None)
        if record is not None:
            self._touch(record[PARENT])
            self._names.pop(record[PARENT], None)
            self._children.get(record[PARENT], set()).discard(item_id)
            self._deletes.add(item_id)
            self._upserts.discard(item_id)
        for child in list(self._children.pop(item_id, ())):
            self._remove(child)

    # -- reading -----------------------------------------------------------
    def _resolve(self, item_id):
        if not item_id or item_id == ROOT_ID:
            return self.root_id
        return item_id

    def path_of(self, folder_id):
        """'/Pictures/2024' for a folder, from the names up its parents."""
        names = []
        seen = set()
        with self._lock:
            current = folder_id
            while current and current != self.root_id and current not in seen:
                seen.add(current)
                record = self._items.get(current)
                if record is None:
                    break
                names.append(record[NAME])
                current = record[PARENT]
        return "/" + "/".join(reversed(names))

    def children(self, item_id):
        """A folder's children as DriveItems, or None if it is not known."""
        with self._lock:
            folder_id = self._resolve(item_id)
            if folder_id is None or folder_id not in self._items:
                return None
            folder_path = self.path_of(folder_id)
            parent_path = "/drive/root:" + (
                quote(folder_path, safe="/") if folder_path != "/" else "")
            return [self._item(child, folder_id, parent_path)
                    for child in self._children.get(folder_id, ())
                    if child in self._items]

    def item_at(self, path):
        """The item at a drive path such as '/Pictures/a.jpg', or None.

        Matches names without regard to case, as OneDrive's own paths do.
        """
        parts = [part for part in (path or "").split("/") if part]
        with self._lock:
            current = self.root_id
            if current is None:
                return None
            for part in parts:
                current = self._name_map(current).get(part.casefold())
                if current is None:
                    return None
            if current == self.root_id:
                return None
            parent = self._items[current][PARENT]
            folder_path = self.path_of(parent)
            parent_path = "/drive/root:" + (
                quote(folder_path, safe="/") if folder_path != "/" else "")
            return self._item(current, parent, parent_path)

    def _name_map(self, folder_id):
        """{folded name: child id} for a folder, built on first use and
        dropped whenever that folder's children change."""
        names = self._names.get(folder_id)
        if names is None:
            names = {}
            for child in self._children.get(folder_id, ()):
                record = self._items.get(child)
                if record is not None:
                    names[record[NAME].casefold()] = child
            self._names[folder_id] = names
        return names

    def _item(self, item_id, parent_id, parent_path):
        record = self._items[item_id]
        raw = {"id": item_id, "name": record[NAME], "size": record[SIZE],
               "lastModifiedDateTime": _iso(record[MODIFIED]),
               "parentReference": {"id": parent_id, "path": parent_path}}
        kind = record[KIND]
        if kind == FOLDER:
            raw["folder"] = {
                "childCount": len(self._children.get(item_id, ()))}
        elif kind != OTHER:
            raw["file"] = {"mimeType": record[MIME]} if record[MIME] else {}
        if kind == IMAGE:
            raw["image"] = {}
        elif kind == VIDEO:
            raw["video"] = {}
        if record[TAKEN]:
            raw["photo"] = {"takenDateTime": _iso(record[TAKEN])}
        return DriveItem(raw)

    def tally(self, folders):
        """Picture and video counts, and covers, worked out in memory.

        Same rules as GraphClient.tally_folders: everything at any depth
        counts, and the cover is the folder's newest picture or else the
        newest of the shallowest subfolder holding any.  Folders the index
        does not know are left out of the result.
        """
        tallies = {}
        for folder in folders:
            # One folder at a time, so a listing waiting for the lock is not
            # held up for a whole screen's worth of counting.
            with self._lock:
                folder_id = self._resolve(folder.id)
                if folder_id not in self._items:
                    continue
                tally = self._tallies.get(folder_id)
                if tally is None:
                    tally = self._tallies[folder_id] = self._tally_one(
                        folder_id)
                tallies[folder.id] = tally.copy()
        return tallies

    def _tally_one(self, folder_id):
        tally = Tally(done=True)
        level = [folder_id]
        while level:
            nxt = []
            for current in level:
                found, subs = [], []
                for child in self._children.get(current, ()):
                    record = self._items.get(child)
                    if record is None:
                        continue
                    if record[KIND] == FOLDER:
                        subs.append(child)
                        continue
                    kind = _media(record)
                    if kind:
                        found.append((child, record, kind))
                tally.total += len(found)
                tally.videos += sum(1 for entry in found
                                    if entry[2] == media.VIDEO)
                if current == folder_id:
                    tally.direct = len(found)
                if found and tally.cover_id is None:
                    tally.cover_id = pick_cover(
                        found, lambda entry: entry[2] == media.IMAGE,
                        lambda entry: _date(entry[1]),
                        lambda entry: entry[1][NAME])[0]
                subs.sort(key=lambda c: natural_key(self._items[c][NAME]))
                nxt.extend(subs)
            level = nxt
        return tally


def _record(raw, parent):
    if raw.get("folder") is not None or raw.get("root") is not None:
        kind = FOLDER
    elif raw.get("video") is not None:
        kind = VIDEO                     # ahead of photo: videos have both
    elif raw.get("image") is not None or raw.get("photo") is not None:
        kind = IMAGE
    elif raw.get("file") is not None:
        kind = FILE
    else:
        kind = OTHER
    return [raw.get("name", ""), parent, kind, raw.get("size", 0) or 0,
            _stamp((raw.get("fileSystemInfo") or {}).get(
                "lastModifiedDateTime") or raw.get("lastModifiedDateTime")),
            _stamp((raw.get("photo") or {}).get("takenDateTime")),
            ((raw.get("file") or {}).get("mimeType") or "").lower()]


def _create_items(db):
    # WITHOUT ROWID: the table is kept in id order, so the id is stored
    # once instead of in the table and again in a separate key index.
    db.execute("CREATE TABLE IF NOT EXISTS items "
               "(id TEXT PRIMARY KEY, name TEXT, parent TEXT, "
               "kind INTEGER, size INTEGER, modified INTEGER, "
               "taken INTEGER, mime TEXT) WITHOUT ROWID")


def _stamp(text):
    """'2024-06-01T10:00:00.123Z' -> seconds since 1970 (UTC); 0 if none.

    Sliced by hand: strptime would cost more than everything else in a
    first sync of a large drive.
    """
    if isinstance(text, int):
        return text
    if not text or len(text) < 19:
        return 0
    try:
        return calendar.timegm((int(text[0:4]), int(text[5:7]),
                                int(text[8:10]), int(text[11:13]),
                                int(text[14:16]), int(text[17:19]), 0, 0, 0))
    except ValueError:
        return 0


def _iso(seconds):
    """The reverse of _stamp, in the form Graph uses."""
    if not seconds:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _media(record):
    """Same test as DriveItem.kind, on a record."""
    kind = record[KIND]
    if kind == FOLDER:
        return None
    # _item() leaves the MIME type out for items that are not files.
    mime = record[MIME] if kind != OTHER else ""
    return media.kind_of(record[NAME], mime,
                         kind == IMAGE or bool(record[TAKEN]), kind == VIDEO)


def _date(record):
    """Same as sorting.item_date, on a record."""
    taken = record[TAKEN]
    return taken if taken >= EARLIEST_STAMP else record[MODIFIED]


__all__ = ["DriveIndex", "REFRESH_SECONDS", "EVERYTHING"]
