# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Backups that do not need the app open: the app's side.

On Android the app never uploads.  A second process does (backupservice.py
and worker.py, hosted by tools/android/java), kept up either by a
foreground service -- started from the app, so it outlasts the app being
left or closed -- or by jobs Android runs on its own: about hourly, when a
picture is added, and to finish what was cut short.

The two share the data directory and nothing else:

* the settings, which only the app writes;
* the outbox, which the app fills and the backup empties;
* the token, which both may refresh (see auth.py);
* ``backup_status.json``, what the backup is doing, written by it;
* ``backup_run.lock``, held for as long as a run lasts, so a run whose
  process was killed cannot look as if it were still going;
* ``backup_stop``, left by the app's Stop button, and ``backup_watched``,
  touched while the app is on screen so the status is written often.
"""

import os
import shutil
import time

from . import backup as B
from . import droid, locks

# What to run: the same values as in BackupHost.java.
SHARED = 1
FOLDERS = 2
MANUAL = 4

POLL_SECONDS = 0.25
WATCH_SECONDS = 2.0
# How long a start may take to show before it is called a background start:
# a cold process has to load Python first.
START_SECONDS = 20.0
WAITING = "The backup will start in the background."
PAUSED = "Backup paused. It will carry on in the background."


class Paths:
    def __init__(self, data_dir):
        def path(name):
            return os.path.join(data_dir, name)

        self.status = path("backup_status.json")
        self.run = path("backup_run.lock")
        self.stop = path("backup_stop")
        self.watched = path("backup_watched")
        self.settings = path("settings.json")
        self.token = path("token.json")
        self.index = path("drive_index.db")
        self.perf = path("perf.log")
        self.record_lock = path("backup_state.json.lock")


def touch(path):
    try:
        with open(path, "a"):
            os.utime(path, None)
    except OSError:
        pass


def age(path):
    """Seconds since ``path`` was touched; huge if it is not there."""
    try:
        return time.time() - os.path.getmtime(path)
    except OSError:
        return float("inf")


def pack_status(status, last_run, last_summary):
    fields = {name: getattr(status, name) for name in status.__slots__}
    return {"status": fields, "written": time.time(), "last_run": last_run,
            "last_summary": last_summary}


def unpack_status(blob):
    status = B.BackupStatus()
    try:
        for name, value in blob["status"].items():
            if name == "files":
                value = tuple(B.FileProgress(*item) for item in value)
            elif name == "recent":
                value = tuple(B.Finished(*item) for item in value)
            if name in status.__slots__:
                setattr(status, name, value)
    except (TypeError, KeyError, AttributeError):
        return B.BackupStatus()
    return status


def wants_automatic(prefs, auth):
    """Whether Android should be starting backups by itself."""
    return bool(prefs.get("backup_auto") and prefs.decided_backup_folders
                and auth.signed_in and auth.can_write)


class AndroidLauncher:
    """How the app reaches the backup process."""

    def start(self, modes):
        droid.start_backup(modes)

    def schedule(self, automatic, wifi_only):
        droid.schedule_backups(automatic, wifi_only)

    def forget(self):
        droid.forget_backups()


class RemoteBackup(B.BackupService):
    """BackupService as the screens know it, with the work done elsewhere."""

    background = True

    def __init__(self, app, data_dir, library, launcher=None, clock=None):
        super().__init__(app, data_dir, library)
        self.paths = Paths(data_dir)
        self.launcher = launcher or AndroidLauncher()
        self.record = {}                 # the backup process has the record
        self._starting = 0.0
        self._watched = 0.0
        self._seen = object()
        self._blob = {}
        self._read()
        if self.status.running and not self._alive():
            self._mark_paused()
        if clock is None:
            from kivy.clock import Clock as clock
        self._event = clock.schedule_interval(lambda _dt: self.poll(),
                                              POLL_SECONDS)

    def _load_record(self):
        return {}                        # can be megabytes, and is not ours

    def _save_record(self, _generation):
        pass

    @property
    def last_run(self):
        return self._blob.get("last_run", 0)

    @property
    def last_summary(self):
        return self._blob.get("last_summary", "")

    # -- what the backup process says --------------------------------------
    def _alive(self):
        return locks.is_held(self.paths.run)

    def _read(self):
        """Take in the status file; True if it had changed."""
        stamp = locks.stamp(self.paths.status)
        if stamp == self._seen:
            return False
        self._seen = stamp
        self._blob = locks.read_json(self.paths.status) or {}
        self.status = unpack_status(self._blob)
        return True

    def _mark_paused(self):
        self.status.state = B.IDLE
        self.status.files = ()
        self.status.message = PAUSED

    def poll(self):
        """Main thread, a few times a second while the app is on screen."""
        now = time.time()
        if now - self._watched >= WATCH_SECONDS:
            self._watched = now
            touch(self.paths.watched)
        changed = self._read()
        if self._starting:
            if self._blob.get("written", 0) >= self._starting:
                self._starting = 0.0
                changed = True
            elif now - self._starting > START_SECONDS:
                self._starting = 0.0
                self.status.state = B.IDLE
                self.status.message = WAITING
                changed = True
            else:
                if not self.status.running or changed:
                    self._show_starting()
                    self._tell()
                return
        if self.status.running and not self._alive():
            # It may have finished between the read and the look at the lock.
            changed = self._read() or changed
            if self.status.running:
                self._mark_paused()
                changed = True
        if changed:
            self._tell()

    def _tell(self):
        snapshot = self.snapshot()
        for listener in list(self.listeners):
            listener(snapshot)

    def _show_starting(self):
        recent = self.status.recent
        self.status = B.BackupStatus()
        self.status.state = B.RUNNING
        self.status.message = "Starting the backup..."
        self.status.recent = recent

    def snapshot(self):
        return self.status.copy()

    # -- control -----------------------------------------------------------
    def should_auto_run(self):
        # The permission question at Back up now pauses and resumes the app:
        # that is no reason to start a second run.
        return not self._starting and super().should_auto_run()

    def kick(self):
        # Also called from the staging thread.
        if self.pending_shared():
            self._launch(SHARED)

    def start_folders(self, manual=True):
        self._launch(SHARED | FOLDERS | (MANUAL if manual else 0))

    def _launch(self, modes):
        locks.remove(self.paths.stop)
        asked = time.time()
        self.launcher.start(modes)
        if not self._alive():
            self._starting = asked       # poll() shows it

    def cancel(self):
        touch(self.paths.stop)
        if self._starting:
            self._starting = 0.0
            self.status.state = B.IDLE
            self.status.message = "Backup stopped."
            self._tell()

    def app_closing(self):
        """The app closing is no reason for the backup to stop."""
        self.sync_schedule()

    def sync_schedule(self):
        prefs = self.app.prefs
        self.launcher.schedule(wants_automatic(prefs, self.app.auth),
                               bool(prefs.get("backup_wifi_only")))

    def reset(self):
        self.launcher.forget()
        touch(self.paths.stop)
        self._starting = 0.0
        # The sign-in is already gone, so a run still going writes nothing
        # more once it sees that under this same lock.
        with locks.file_lock(self.paths.record_lock):
            locks.remove(self.state_path)
            locks.remove(self.paths.status)
            self._resumes.clear()
        shutil.rmtree(self.outbox, ignore_errors=True)
        os.makedirs(self.outbox, exist_ok=True)
        self._blob = {}
        self._seen = None
        self.status = B.BackupStatus()
        self._tell()


__all__ = ["RemoteBackup", "AndroidLauncher", "Paths", "SHARED", "FOLDERS",
           "MANUAL", "wants_automatic"]
