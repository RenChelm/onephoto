# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Back pictures up from the phone into OneDrive.

Two ways in, one worker:

* **Shared items.**  Choosing "Back up to OneDrive" in Samsung Gallery's
  share sheet (or any app's) hands OnePhoto a list of content:// URIs.
  Those grants only last while this app is running, so every item is copied
  into an *outbox* in private storage straight away.  The outbox survives a
  restart: anything not uploaded yet goes up the next time the app runs.
* **Chosen folders.**  The phone folders picked in Settings are compared
  with a record of what has already been uploaded, and anything new goes
  up.  This runs from "Back up now", and on its own when the app opens if
  the user left that switched on.  A folder is only backed up once the
  user has decided where in OneDrive it goes; until then every run,
  automatic or not, leaves it alone.

Every upload lands in ``<backup root>/<album>/<file name>`` -- the album
being the phone folder's name, so Camera, Screenshots and WhatsApp Images
stay apart in OneDrive too.  A chosen folder can instead be given a
OneDrive folder of its own, and then its files go straight into that.

Before uploading, the worker checks whether that path already holds a file
of the same size -- in the drive index when it is ready, else by asking
OneDrive -- and skips it if so, which is what makes reinstalling the app,
or sharing the same picture twice, not produce duplicates.  A different file with the same name is
uploaded alongside it under a new name rather than over it.

Up to UPLOAD_PARALLEL files go up at once.  A large photo spends most of its
time sending data, but every file also waits on round trips -- opening the
upload, the server's reply to each piece -- and a small one (a screenshot,
a messaging app's picture) does little else; while one waits another can
send.  Results are handled one at a time on the backup thread, in the order
they finish.
"""

import json
import math
import os
import shutil
import threading
import time
import uuid
from collections import OrderedDict, deque, namedtuple
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from kivy.clock import Clock

from . import droid, perf
from .auth import AuthError
from .graph import UPLOAD_CHUNK, Cancelled, GraphError
from .transfers import safe_filename

# "Back up when the app opens" does not rescan more often than this.
AUTO_INTERVAL = 10 * 60
SHARED_ALBUM = "Shared"
# Give up on a run after this many failures in a row: the network is gone.
MAX_CONSECUTIVE_FAILURES = 3
# Files uploading at the same time.
UPLOAD_PARALLEL = 3
# Upload speed is averaged over this many seconds.
SPEED_WINDOW = 5.0
# Finished files listed on the Backup screen, newest first.
RECENT_LIMIT = 60
# Progress within files reaches the screen at most this often.
PROGRESS_SECONDS = 0.25

# What a file is doing (FileProgress.state) or how it ended (Finished.outcome)
CHECKING = "checking"        # is it already in OneDrive?
UPLOADING = "uploading"
UPLOADED = "uploaded"
SKIPPED = "skipped"          # already there
MISSING = "missing"          # gone from the phone since it was listed
ERROR = "error"
STOPPED = "stopped"

# A file being uploaded, as the Backup screen shows it.
FileProgress = namedtuple("FileProgress", "key name size sent state speed")
# A file this session has finished with.
Finished = namedtuple("Finished", "key name size outcome seconds speed")

IDLE = "idle"
RUNNING = "running"
NEEDS_ACCESS = "needs_access"      # signed in, but read-only
SIGNED_OUT = "signed_out"
NO_PERMISSION = "no_permission"    # Android has not allowed reading photos
FAILED = "failed"


def remote_path(root, album, name):
    """``<root>/<album>/<name>``; with no album, ``<root>/<name>``."""
    parts = [p for p in (root or "/").split("/") if p]
    if album:
        parts.append(safe_filename(album, "Album"))
    parts.append(safe_filename(name))
    return "/" + "/".join(parts)


class BackupStatus:
    """A snapshot of the backup, handed to listeners on the main thread.

    ``files`` are the uploads in progress (FileProgress), ``recent`` what
    finished lately (Finished, newest first).  ``bytes_total`` is the size
    of everything this run has to look at and ``bytes_done`` how much of
    that is dealt with, counting the bytes of uploads under way; ``speed``
    is bytes per second over the last few seconds and ``eta`` the seconds
    left at that speed (0 when unknown).
    """

    __slots__ = ("state", "phase", "done", "total", "uploaded", "skipped",
                 "failed", "current", "message", "bytes_total", "bytes_done",
                 "bytes_sent", "speed", "eta", "files", "recent", "started")

    def __init__(self):
        self.state = IDLE
        self.phase = ""
        self.done = self.total = 0
        self.uploaded = self.skipped = self.failed = 0
        self.current = ""
        self.message = ""
        self.bytes_total = self.bytes_done = self.bytes_sent = 0
        self.speed = self.eta = 0.0
        self.files = ()
        self.recent = ()
        self.started = 0.0

    def copy(self):
        twin = BackupStatus()
        for name in self.__slots__:
            setattr(twin, name, getattr(self, name))
        return twin

    @property
    def running(self):
        return self.state == RUNNING


class BackupService:
    def __init__(self, app, data_dir, library):
        self.app = app
        self.library = library
        self.outbox = os.path.join(data_dir, "outbox")
        self.state_path = os.path.join(data_dir, "backup_state.json")
        os.makedirs(self.outbox, exist_ok=True)
        self.status = BackupStatus()
        self.listeners = []
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._cancel = threading.Event()      # the user stopped the backup
        # Ends a run without a word: set when one upload has already said
        # why the run stops (signed out, say), so the others just stop.
        self._abort = threading.Event()
        self._status_lock = threading.Lock()
        self._run_bytes = self._run_pieces = 0
        # Per-file progress, for the Backup screen.
        self._active = OrderedDict()     # key -> _Upload
        self._recent = deque(maxlen=RECENT_LIMIT)
        self._samples = deque()          # (time, bytes sent) for the speed
        self._published_at = 0.0
        self._publish_due = False        # a throttled update is scheduled
        self._want_folders = False
        self._generation = 0
        self._thread = None
        self.record = self._load_record()

    # -- the record of what is already up ---------------------------------
    def _load_record(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                record = json.load(fh)
            if isinstance(record, dict):
                record.setdefault("done", {})
                return record
        except (OSError, ValueError):
            pass
        return {"done": {}, "root": "", "last_run": 0, "last_summary": ""}

    def _save_record(self, generation):
        with self._lock:
            if generation != self._generation:
                return                     # signed out meanwhile
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.record, fh)
            os.replace(tmp, self.state_path)

    @property
    def last_run(self):
        return self.record.get("last_run", 0)

    @property
    def last_summary(self):
        return self.record.get("last_summary", "")

    # -- intake: shared items ---------------------------------------------
    def stage_uris(self, uris, on_staged=None):
        """Copy shared content:// URIs into the outbox, then upload them."""
        def opener(uri):
            return lambda: droid.open_uri(uri)

        def describe():
            sources = []
            for uri in uris:
                try:
                    info = droid.describe_uri(uri)
                except Exception:                       # noqa: BLE001
                    continue
                info["open"] = opener(uri)
                sources.append(info)
            return sources

        self._stage_async(describe, on_staged)

    def stage_files(self, paths, on_staged=None):
        """Same as stage_uris for plain files (desktop and tests)."""
        def describe():
            return [{"name": os.path.basename(p),
                     "album": os.path.basename(os.path.dirname(p)),
                     "modified": int(os.path.getmtime(p)), "mime": "",
                     "open": (lambda path=p: open(path, "rb"))}
                    for p in paths if os.path.isfile(p)]

        self._stage_async(describe, on_staged)

    def _stage_async(self, describe, on_staged):
        def work():
            staged = 0
            for source in describe():
                if self._stage_one(source):
                    staged += 1
            if on_staged:
                Clock.schedule_once(lambda _dt: on_staged(staged))
            if staged:
                self.kick()

        threading.Thread(target=work, daemon=True,
                         name="backup-stage").start()

    def _stage_one(self, source):
        name = safe_filename(source.get("name") or "shared")
        slot = os.path.join(self.outbox, "%d-%s" % (time.time() * 1000,
                                                    uuid.uuid4().hex[:8]))
        os.makedirs(slot, exist_ok=True)
        target = os.path.join(slot, name)
        try:
            with source["open"]() as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            size = os.path.getsize(target)
            if size <= 0:
                raise OSError("empty")
            meta = {"name": name, "size": size,
                    "album": source.get("album") or "",
                    "modified": int(source.get("modified") or 0),
                    "mime": source.get("mime") or ""}
            with open(os.path.join(slot, "meta.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(meta, fh)
            return True
        except Exception:                                # noqa: BLE001
            shutil.rmtree(slot, ignore_errors=True)
            return False

    def pending_shared(self):
        try:
            return sum(1 for name in os.listdir(self.outbox)
                       if os.path.exists(os.path.join(self.outbox, name,
                                                      "meta.json")))
        except OSError:
            return 0

    # -- control ----------------------------------------------------------
    def kick(self):
        """Upload whatever is waiting in the outbox."""
        self._ensure_thread()
        self._wake.set()

    def start_folders(self):
        """Back up the chosen phone folders (after any shared items)."""
        self._want_folders = True
        self.kick()

    def cancel(self):
        self._want_folders = False
        self._cancel.set()

    def reset(self):
        """Forget everything: used when the user signs out."""
        self.cancel()
        with self._lock:
            self._generation += 1
            self.record = {"done": {}, "root": "", "last_run": 0,
                           "last_summary": ""}
            try:
                os.remove(self.state_path)
            except OSError:
                pass
        shutil.rmtree(self.outbox, ignore_errors=True)
        os.makedirs(self.outbox, exist_ok=True)
        self.status = BackupStatus()
        self._publish()

    def should_auto_run(self):
        """True when "back up when the app opens" ought to start now."""
        prefs = self.app.prefs
        if not prefs.get("backup_auto") or \
                not prefs.decided_backup_folders:
            return False
        auth = self.app.auth
        if not auth.signed_in or not auth.can_write or self.status.running:
            return False
        if time.time() - self.last_run < AUTO_INTERVAL:
            return False
        if prefs.get("backup_wifi_only") and droid.is_metered():
            return False
        return not self.library.needs_permission()

    def _ensure_thread(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="backup")
            self._thread.start()

    # -- status -----------------------------------------------------------
    def _publish(self):
        now = time.time()
        with self._status_lock:
            self._published_at = now
            self._publish_due = False
            status = self.status
            while self._samples and self._samples[0][0] < now - SPEED_WINDOW:
                self._samples.popleft()
            window = min(SPEED_WINDOW, now - status.started) \
                if status.started else SPEED_WINDOW
            status.speed = (sum(n for _t, n in self._samples) /
                            max(window, 1.0)) if status.running else 0.0
            left = max(0, status.bytes_total - status.bytes_done)
            status.eta = left / status.speed if status.speed > 0 else 0.0
            status.files = tuple(upload.snapshot(now)
                                 for upload in self._active.values())
            status.recent = tuple(reversed(self._recent))
            snapshot = status.copy()

        def deliver(_dt):
            for listener in list(self.listeners):
                listener(snapshot)

        Clock.schedule_once(deliver)

    def _set(self, **changes):
        with self._status_lock:
            for name, value in changes.items():
                setattr(self.status, name, value)
        self._publish()

    def _count(self, **steps):
        """Add to status counters; safe from several uploads at once."""
        with self._status_lock:
            for name, step in steps.items():
                setattr(self.status, name, getattr(self.status, name) + step)
        self._publish()

    # -- per-file progress ----------------------------------------------------
    def _file_begin(self, key, name, size):
        with self._status_lock:
            self._active[key] = _Upload(key, name, size)
        self._publish()

    def _file_uploading(self, key):
        with self._status_lock:
            upload = self._active.get(key)
            if upload is not None:
                upload.state = UPLOADING
                upload.started = time.time()
        self._publish()

    def _file_progress(self, key, sent):
        """Bytes went out (an upload thread, every few kilobytes)."""
        now = time.time()
        with self._status_lock:
            upload = self._active.get(key)
            if upload is None:
                return
            step = sent - upload.sent
            if step <= 0:
                upload.sent = sent       # a retried piece starts again
                return
            upload.sent = sent
            self.status.bytes_done += step
            self.status.bytes_sent += step
            self._samples.append((now, step))
            due = now - self._published_at >= PROGRESS_SECONDS
            later = not due and not self._publish_due
            if later:
                self._publish_due = True
        if due:
            self._publish()
        elif later:
            # Too soon after the last update: send this one a moment later,
            # so the last progress before a pause is not lost.
            Clock.schedule_once(lambda _dt: self._publish(), PROGRESS_SECONDS)

    def _file_end(self, key, outcome):
        now = time.time()
        with self._status_lock:
            upload = self._active.pop(key, None)
            if upload is None:
                return
            # The whole file is dealt with, however it ended.
            self.status.bytes_done += upload.size - upload.sent
            seconds = now - (upload.started or upload.created)
            speed = upload.sent / seconds if outcome == UPLOADED and \
                seconds > 0 else 0.0
            self._recent.append(Finished(key, upload.name, upload.size,
                                         outcome, seconds, speed))
        self._publish()

    def _stopping(self):
        return self._cancel.is_set() or self._abort.is_set()

    def _run_parallel(self, jobs, handle):
        """Run ``jobs`` -- (key, callable) pairs -- UPLOAD_PARALLEL at a time.

        ``handle(key, outcome)`` runs here, on the backup thread, as each
        finishes.  An exception from a job or from handle (normally _Stop)
        stops the rest: those running are told to abort and waited for,
        and the exception carries on up.
        """
        jobs = iter(jobs)
        with ThreadPoolExecutor(max_workers=UPLOAD_PARALLEL,
                                thread_name_prefix="upload") as pool:
            running = {}
            try:
                while True:
                    while len(running) < UPLOAD_PARALLEL and \
                            not self._stopping():
                        job = next(jobs, None)
                        if job is None:
                            break
                        running[pool.submit(job[1])] = job[0]
                    if not running:
                        return
                    finished, _rest = wait(running,
                                           return_when=FIRST_COMPLETED)
                    for future in finished:
                        key = running.pop(future)
                        handle(key, future.result())
            except BaseException:
                self._abort.set()
                raise

    # -- the worker -------------------------------------------------------
    def _loop(self):
        while True:
            self._wake.wait()
            self._wake.clear()
            self._cancel.clear()
            self._abort.clear()
            generation = self._generation
            try:
                self._drain_outbox(generation)
                if self._want_folders:
                    self._want_folders = False
                    self._backup_folders(generation)
                elif self.status.state == RUNNING:
                    self._set(state=IDLE, current="")
            except _Stop:
                pass
            except Exception as exc:                     # noqa: BLE001
                self._set(state=FAILED, current="",
                          message="Backup stopped: %s" % exc)

    def _ready(self):
        """Check the session can upload; publish why not if it cannot."""
        auth = self.app.auth
        if not auth.signed_in:
            self._set(state=SIGNED_OUT, current="",
                      message="Sign in to back up.")
            return False
        if not auth.can_write:
            self._set(state=NEEDS_ACCESS, current="",
                      message="OnePhoto needs permission to add files to "
                              "your OneDrive.")
            return False
        return True

    def _drain_outbox(self, generation):
        slots = sorted(name for name in os.listdir(self.outbox)
                       if os.path.exists(os.path.join(self.outbox, name,
                                                      "meta.json")))
        if not slots:
            return
        if not self._ready():
            raise _Stop()
        self.app.graph.refresh_index()
        root = self.app.prefs.get("backup_root")
        staged = []
        for slot_name in slots:
            slot = os.path.join(self.outbox, slot_name)
            try:
                with open(os.path.join(slot, "meta.json"),
                          encoding="utf-8") as fh:
                    staged.append((slot, json.load(fh)))
            except (OSError, ValueError):
                shutil.rmtree(slot, ignore_errors=True)
        self._begin("shared", len(staged),
                    bytes_total=sum(m.get("size", 0) for _s, m in staged))

        def jobs():
            for slot, meta in staged:
                path = os.path.join(slot, meta["name"])
                target = remote_path(root, meta.get("album") or SHARED_ALBUM,
                                     meta["name"])
                yield slot, (lambda p=path, m=meta, t=target:
                             self._upload_one(lambda: open(p, "rb"),
                                              m["name"], m["size"], t,
                                              _iso(m.get("modified"))))

        strikes = [0]

        def handle(slot, outcome):
            if outcome == "error":
                strikes[0] += 1
                if strikes[0] >= MAX_CONSECUTIVE_FAILURES:
                    self._finish("Some shared items are still waiting; "
                                 "they will go up next time.", generation,
                                 record_run=False)
                    raise _Stop()
                return
            strikes[0] = 0
            shutil.rmtree(slot, ignore_errors=True)

        self._run_parallel(jobs(), handle)
        self._finish(self._summary("shared"), generation, record_run=False)

    def _backup_folders(self, generation):
        prefs = self.app.prefs
        if not prefs.backup_folders:
            self._set(state=IDLE, message="Choose folders to back up first.")
            return
        # Folders whose destination is still undecided wait.
        folders = prefs.decided_backup_folders
        waiting = len(prefs.backup_folders) - len(folders)
        if not folders:
            self._set(state=IDLE, current="",
                      message="Choose where each folder goes in OneDrive "
                              "first.")
            return
        if not self._ready():
            return
        if self.library.needs_permission():
            self._set(state=NO_PERMISSION, current="",
                      message="Allow OnePhoto to read your photos to back "
                              "them up.")
            return
        root = self.app.prefs.get("backup_root")
        self.record["root"] = root
        self.app.graph.refresh_index()

        def target_for(entry):
            dest = (folders.get(entry.folder_id) or {}).get("dest")
            if dest:
                return remote_path(dest, "", entry.name)
            return remote_path(root, entry.folder, entry.name)

        self._begin("folders", 0, message="Looking for new pictures...")
        entries = self.library.media(list(folders))
        done = self.record["done"]
        # A file counts as backed up only where it is meant to be now:
        # pointing a folder (or the backup root) somewhere new sends its
        # files there again.
        todo = [(e, target_for(e)) for e in entries if e.size > 0]
        todo = [(e, t) for e, t in todo if done.get(e.key) != t]
        self._set(total=len(todo), message="",
                  bytes_total=sum(e.size for e, _t in todo))
        jobs = (((entry, target),
                 lambda e=entry, t=target: self._upload_one(
                     lambda: self.library.open(e), e.name, e.size, t,
                     e.modified_iso))
                for entry, target in todo)
        strikes = [0]
        last_save = [time.time()]

        def handle(key, outcome):
            entry, target = key
            if outcome == "error":
                strikes[0] += 1
                if strikes[0] >= MAX_CONSECUTIVE_FAILURES:
                    self._finish("Backup paused: OneDrive could not be "
                                 "reached.", generation)
                    raise _Stop()
                return
            strikes[0] = 0
            if outcome == "missing":
                return                 # try again next run, if it is back
            done[entry.key] = target
            if time.time() - last_save[0] > 5:
                self._save_record(generation)
                last_save[0] = time.time()

        self._run_parallel(jobs, handle)
        summary = self._summary("folders")
        if waiting:
            summary += ("" if summary.endswith(".") else ".")
            summary += " %d %s still need%s a OneDrive folder." % (
                waiting, "folder" if waiting == 1 else "folders",
                "s" if waiting == 1 else "")
        self._finish(summary, generation)

    def _begin(self, phase, total, message="", bytes_total=0):
        self._run_started = time.time()
        self._run_bytes = self._run_pieces = 0
        with self._status_lock:
            self._active.clear()
            self._samples.clear()
            self.status = BackupStatus()
            self.status.started = self._run_started
        self._set(state=RUNNING, phase=phase, total=total, message=message,
                  bytes_total=bytes_total)

    def _upload_one(self, opener, name, size, target, modified):
        """'uploaded', 'skipped', 'missing' or 'error'.

        'missing' means the local file could not be read (deleted since it
        was listed); 'error' means OneDrive could not be reached, and enough
        of those in a row end the run.  Raises _Stop to end it at once.
        Runs on an upload thread, several at a time.
        """
        if self._cancel.is_set():
            self._set(state=IDLE, current="", message="Backup stopped.")
            raise _Stop()
        if self._abort.is_set():
            raise _Stop()
        graph = self.app.graph
        key = target
        self._file_begin(key, name, size)
        self._set(current=name)
        outcome = STOPPED
        try:
            existing = graph.find_by_path(target)
            if existing is not None and not existing.is_folder and \
                    existing.size == size:
                self._count(done=1, skipped=1)
                outcome = SKIPPED
                return SKIPPED
            self._file_uploading(key)
            with opener() as fh:
                graph.upload(fh, size, target, modified=modified,
                             cancel=_Either(self._cancel, self._abort),
                             progress=lambda sent, _total:
                             self._file_progress(key, sent))
            outcome = UPLOADED
        except Cancelled:
            if self._cancel.is_set():
                self._set(state=IDLE, current="", message="Backup stopped.")
            raise _Stop()
        except AuthError as exc:
            self._abort.set()
            self._set(state=SIGNED_OUT, current="", message=str(exc))
            raise _Stop()
        except OSError:
            self._count(done=1, failed=1)
            outcome = MISSING
            return MISSING
        except GraphError as exc:
            if getattr(exc, "status", None) == 403:
                # A read-only grant that slipped through: ask for access.
                self._abort.set()
                self._set(state=NEEDS_ACCESS, current="",
                          message="OnePhoto needs permission to add files "
                                  "to your OneDrive.")
                raise _Stop()
            self._count(done=1, failed=1)
            outcome = ERROR
            return ERROR
        finally:
            self._file_end(key, outcome)
        with self._status_lock:
            self._run_bytes += size
            self._run_pieces += max(1, math.ceil(size / UPLOAD_CHUNK))
        self._count(done=1, uploaded=1)
        return UPLOADED

    def _summary(self, phase):
        status = self.status
        if not status.total:
            return ("Everything is already backed up." if phase == "folders"
                    else "")
        bits = ["%d uploaded" % status.uploaded]
        if status.skipped:
            bits.append("%d already there" % status.skipped)
        if status.failed:
            bits.append("%d failed" % status.failed)
        return ", ".join(bits)

    def _finish(self, message, generation, record_run=True):
        status = self.status
        perf.log.event("backup.run", phase=status.phase,
                       ms=(time.time() - getattr(self, "_run_started",
                                                 time.time())) * 1000,
                       uploaded=status.uploaded, skipped=status.skipped,
                       failed=status.failed,
                       mb=self._run_bytes / 1048576.0,
                       pieces=self._run_pieces, parallel=UPLOAD_PARALLEL)
        if record_run:
            self.record["last_run"] = time.time()
            self.record["last_summary"] = message
        self._save_record(generation)
        self._set(state=IDLE, current="", message=message)


class _Upload:
    """A file being worked on, inside the service (under its lock)."""

    __slots__ = ("key", "name", "size", "sent", "state", "created",
                 "started")

    def __init__(self, key, name, size):
        self.key, self.name, self.size = key, name, size
        self.sent = 0
        self.state = CHECKING
        self.created = time.time()
        self.started = 0.0

    def snapshot(self, now):
        seconds = now - self.started if self.started else 0
        speed = self.sent / seconds if seconds > 0.2 else 0.0
        return FileProgress(self.key, self.name, self.size, self.sent,
                            self.state, speed)


class _Either:
    """Looks like one Event: set when either of two is."""

    def __init__(self, first, second):
        self._events = (first, second)

    def is_set(self):
        return any(event.is_set() for event in self._events)


class _Stop(Exception):
    """Ends the current run early; the status already says why."""


def _iso(seconds):
    if not seconds:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(seconds)))


__all__ = ["BackupService", "BackupStatus", "remote_path", "IDLE", "RUNNING",
           "NEEDS_ACCESS", "SIGNED_OUT", "NO_PERMISSION", "FAILED"]
