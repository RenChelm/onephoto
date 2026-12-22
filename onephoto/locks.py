# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Files shared by the app and the backup process.

They are two processes, so threading locks do not reach across; these use
flock, which the system releases by itself if the holder is killed.
"""

import json
import os
from contextlib import contextmanager

try:
    import fcntl
except ImportError:                      # Windows: only ever one process
    fcntl = None


@contextmanager
def file_lock(path):
    """Hold ``path`` as a lock; waits for whoever has it."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield                            # closing the file lets go


def is_held(path):
    """Whether someone holds the lock at ``path`` right now."""
    if not fcntl:
        return False
    try:
        with open(path, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        pass
    return False


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, value):
    """Replace ``path`` whole, so a reader never sees half of it."""
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(value, fh)
    os.replace(tmp, path)


def stamp(path):
    """Changes whenever the file is replaced or removed."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_ino, info.st_mtime_ns, info.st_size


def remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
