# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Entry point of Android's :backup process.

BackupHost.java starts this once per process; it never returns, and waits
in awaitWork() between runs.  See onephoto/background.py.
"""

import traceback

from onephoto import droid
from onephoto.localmedia import AndroidLibrary
from onephoto.worker import RETRY_SECONDS, Worker


class AndroidHost:
    def __init__(self, java):
        self.java = java

    def stop_reason(self):
        return self.java.stopReason()

    def user_stop(self):
        self.java.userStop(self.java.context())

    def progress(self, text, done, total):
        self.java.progress(text, done, total)

    def attention(self, text):
        self.java.attention(text)


def main():
    # On this thread: others cannot resolve the APK's own classes.
    java = droid.prepare_service()
    context = java.context()
    droid.set_service_context(context)
    worker = Worker(context.getFilesDir().getAbsolutePath(), AndroidLibrary(),
                    AndroidHost(java))
    while True:
        modes = java.awaitWork()
        result = None
        left, delay = modes, RETRY_SECONDS
        try:
            result = worker.run(modes)
            left, delay = result.left, result.delay
        except Exception:                              # noqa: BLE001
            traceback.print_exc()
        finally:
            java.finished(left, delay)
        if result is not None and not result.automatic:
            # After finished(): cancelling the job a run is in would stop
            # the run and have it scheduled again.
            droid.schedule_backups(False, True)


if __name__ == "__main__":
    main()
