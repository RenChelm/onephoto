# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Backups that do not need the app open: the backup process's side.

One call to :meth:`Worker.run` is one run.  Everything is read afresh for
it -- settings, sign-in, record -- since the app may have changed any of
them since the last.  No Kivy in this process: it would cost memory, and
its start-up writes files the app's Kivy also writes.

``host`` is BackupHost.java on a phone, anything alike in tests:
``stop_reason()``, ``user_stop()``, ``progress(text, done, total)`` and
``attention(text)``.
"""

import threading
import time
import traceback
from types import SimpleNamespace

from . import backup as B
from . import droid, locks, perf
from .auth import Authenticator
from .background import (FOLDERS, MANUAL, PAUSED, SHARED, Paths, age,
                         pack_status, unpack_status, wants_automatic)
from .config import Config
from .driveindex import DriveIndex
from .graph import GraphClient

STOPPED_BY_USER = 1
STOPPED_BY_SYSTEM = 2

TICK_SECONDS = 0.25
# The status is written this often when nobody is looking: it is flash.
UNWATCHED_SECONDS = 5.0
WATCHED_FOR = 5.0                # the app was on screen this recently
NETWORK_SECONDS = 3.0
NOTIFY_SECONDS = 1.0
# Said again this often even if unchanged: it also renews the wake lock,
# which one long video would otherwise outlast.
RENOTIFY_SECONDS = 60.0
# A Stop older than this was meant for an earlier run.
STOP_FOR = 60.0
# The drive index takes a second and tens of megabytes to load: for a few
# new pictures, asking OneDrive about each is cheaper.
INDEX_FROM = 20
RESUME_SECONDS = 60              # cut short by Android
RETRY_SECONDS = 15 * 60          # OneDrive could not be reached

NO_PHOTOS = ("Allow OnePhoto all photos and videos: access to only some "
             "ends when the app closes.")
WAITING_FOR_WIFI = "Backup paused until there is Wi-Fi."


class Result:
    def __init__(self, left=0, delay=0, automatic=False):
        self.left = left             # modes still to do
        self.delay = delay           # seconds before trying them
        self.automatic = automatic   # whether jobs should keep coming


class _Service(B.BackupService):
    """BackupService that reports through the status file."""

    def __init__(self, app, data_dir, library, paths):
        self.changed = True
        self.paths = paths
        super().__init__(app, data_dir, library)

    def _publish(self):
        self.changed = True

    def _still_ours(self):
        return self.app.auth.same_session()

    def _prepare_lookups(self, count):
        graph = self.app.graph
        if graph.index is None and count >= INDEX_FROM:
            index = DriveIndex(self.paths.index, graph, readonly=True)
            index.load()
            if index.ready:
                graph.index = index
        graph.refresh_index()


class Worker:
    def __init__(self, data_dir, library, host):
        self.data_dir = data_dir
        self.library = library
        self.host = host
        self.paths = Paths(data_dir)

    def run(self, modes):
        with locks.file_lock(self.paths.run):
            try:
                return self._run(modes)
            finally:
                locks.remove(self.paths.stop)

    def _run(self, modes):
        prefs = Config(self.paths.settings)
        auth = Authenticator(client_id=prefs.get("client_id"),
                             tenant=prefs.get("tenant"),
                             token_path=self.paths.token)
        if locks.stamp(self.paths.token) is None:
            return Result()              # signed out: nothing to back up to
        auth.pin()
        perf.log.path = self.paths.perf
        perf.log.enabled = bool(prefs.get("perf_log"))   # events only here

        manual = bool(modes & MANUAL)
        folders = bool(modes & FOLDERS) and (
            manual or bool(prefs.get("backup_auto") and
                           prefs.decided_backup_folders))
        wifi_only = not manual and bool(prefs.get("backup_wifi_only"))
        no_wifi = folders and wifi_only and droid.is_metered()
        if no_wifi:
            folders = False

        app = SimpleNamespace(prefs=prefs, auth=auth,
                              graph=GraphClient(auth))
        service = _Service(app, self.data_dir, self.library, self.paths)
        before = locks.read_json(self.paths.status)
        if before:
            # The Finished list carries over from run to run.
            service._recent.extend(reversed(unpack_status(before).recent))
        try:
            if not folders and not service.pending_shared():
                # Nothing to do; but an app on screen may be waiting to hear.
                if manual or before is None or \
                        age(self.paths.watched) < WATCHED_FOR:
                    self._write(service)
                return Result(FOLDERS if no_wifi else 0, RESUME_SECONDS,
                              self._automatic(auth))
            return self._back_up(service, modes, folders, wifi_only, no_wifi)
        finally:
            index = app.graph.index
            if index is not None:
                index.close()
            app.graph.shutdown()

    def _back_up(self, service, modes, folders, wifi_only, no_wifi):
        auth = service.app.auth
        status = service.status
        status.quiet = not modes & MANUAL
        status.state = B.RUNNING
        status.phase = "folders" if folders else "shared"
        self._write(service)

        over = threading.Event()
        watcher = threading.Thread(target=self._watch,
                                   args=(service, wifi_only, over),
                                   name="backup-watch", daemon=True)
        watcher.start()
        try:
            service.run(folders)
        finally:
            over.set()
            watcher.join()
        self._write(service)

        status = service.status
        automatic = self._automatic(auth)
        if service._cancel.is_set() or not auth.same_session():
            return Result(automatic=automatic)
        problem = ""
        left = delay = 0
        if status.state == B.NO_PERMISSION:
            problem = NO_PHOTOS
        elif status.state == B.NEEDS_ACCESS:
            problem = status.message
        elif status.state == B.SIGNED_OUT and not auth.signed_in:
            problem = "Sign in to OneDrive again to carry on backing up."
        elif service._paused_message == WAITING_FOR_WIFI:
            # Without MANUAL or SHARED, so that it waits for Wi-Fi.
            left, delay = FOLDERS, RESUME_SECONDS
        elif service._paused_message:
            left, delay = modes, RESUME_SECONDS
        elif service.retry_later or status.state == B.SIGNED_OUT:
            # SIGNED_OUT yet still signed in: the token service had a bad
            # moment, not the user.
            left, delay = modes, RETRY_SECONDS
        elif no_wifi:
            left, delay = FOLDERS, RESUME_SECONDS
        self.host.attention(problem)
        return Result(left, delay, automatic)

    def _automatic(self, auth):
        # Read again: it may have been switched on during the run.
        return wants_automatic(Config(self.paths.settings), auth)

    def _watch(self, service, wifi_only, over):
        """Alongside a run: pass on stops, and say how it is going."""
        wrote = checked = notified = 0.0
        said = None
        while not over.wait(TICK_SECONDS):
            try:
                now = time.time()
                reason = self.host.stop_reason()
                if age(self.paths.stop) < STOP_FOR and \
                        not service._cancel.is_set():
                    self.host.user_stop()
                    service.cancel()
                elif reason == STOPPED_BY_USER:
                    service.cancel()
                elif reason == STOPPED_BY_SYSTEM:
                    service.interrupt(PAUSED)
                if now - checked >= NETWORK_SECONDS:
                    checked = now
                    if not service.app.auth.same_session():
                        service.cancel()
                    elif (wifi_only and service.status.phase == "folders"
                          and droid.is_metered()):
                        service.interrupt(WAITING_FOR_WIFI)
                if service.changed:
                    every = (B.UPDATE_SECONDS if age(self.paths.watched) <
                             WATCHED_FOR else UNWATCHED_SECONDS)
                    if now - wrote >= every:
                        wrote = now
                        self._write(service)
                if now - notified >= NOTIFY_SECONDS:
                    status = service.status
                    say = (("%d of %d" % (status.done, status.total))
                           if status.total else "Looking for new pictures",
                           status.done, status.total)
                    if say != said or now - notified >= RENOTIFY_SECONDS:
                        notified, said = now, say
                        self.host.progress(*say)
            except Exception:                          # noqa: BLE001
                traceback.print_exc()  # stops must go on being heard

    def _write(self, service):
        service.changed = False
        blob = pack_status(service.snapshot(), service.last_run,
                           service.last_summary)
        with locks.file_lock(self.paths.record_lock):
            if service.app.auth.same_session():
                locks.write_json(self.paths.status, blob)


__all__ = ["Worker", "Result", "SHARED", "FOLDERS", "MANUAL"]
