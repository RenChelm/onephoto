# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Full-size pictures on this device: fetched for sharing, saved for keeps.

Sharing, opening in another app and setting a wallpaper all need the real
file rather than a thumbnail, so :class:`Originals` fetches it into the
app's cache -- the one folder the FileProvider exposes -- and keeps the most
recent few hundred megabytes, so sharing the same picture twice does not
download it twice.

:func:`save_to_device` is the "Download" button: it copies a fetched file
into the phone's own Pictures folder, where the gallery picks it up.
"""

import os
import shutil
import threading

from . import droid

ORIGINALS_MAX_BYTES = 400 * 1024 * 1024
DOWNLOAD_ALBUM = "OnePhoto"

# Formats Android's wallpaper decoder reads directly.  Anything else (camera
# RAW, TIFF) goes through a JPEG that OneDrive renders for us.
WALLPAPER_READY = {"image/jpeg", "image/png", "image/webp", "image/gif",
                   "image/bmp", "image/heic", "image/heif"}
WALLPAPER_RENDITION = "c2560x2560"


def safe_filename(name, fallback="picture"):
    """A name that is valid on Android, Windows and OneDrive alike."""
    cleaned = "".join("_" if ch in '\\/:*?"<>|' or ord(ch) < 32 else ch
                      for ch in (name or "")).strip().rstrip(".")
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    if len(cleaned) > 180:
        stem, ext = os.path.splitext(cleaned)
        cleaned = stem[:180 - len(ext)] + ext
    return cleaned


class Originals:
    """Download-on-demand store of full-resolution files."""

    # Fetches of the same file wait for each other; a fixed set of locks
    # (two files may share one) instead of a lock per file kept forever.
    LOCK_STRIPES = 64

    def __init__(self, root, graph_source, max_bytes=ORIGINALS_MAX_BYTES):
        self.root = root
        self._graph_source = graph_source      # callable -> GraphClient
        self.max_bytes = max_bytes
        self._stripes = [threading.Lock() for _ in range(self.LOCK_STRIPES)]
        # What the folder holds, so it is only scanned when it may be over
        # the cap; None until the first scan.
        self._bytes = None
        self._bytes_lock = threading.Lock()
        os.makedirs(self.root, exist_ok=True)

    def path_for(self, item, rendition=None):
        name = safe_filename(item.name)
        if rendition:
            name = os.path.splitext(name)[0] + ".jpg"
        folder = "%s-%s" % (item.id, rendition) if rendition else item.id
        return os.path.join(self.root, safe_filename(folder), name)

    def cached(self, item, rendition=None):
        """Local path if this exact file is already here, else None."""
        path = self.path_for(item, rendition)
        try:
            size = os.path.getsize(path)
        except OSError:
            return None
        # A changed original has a different size; a rendition has no size
        # of its own to compare, so any copy will do.
        if rendition or not item.size or size == item.size:
            try:
                os.utime(path, None)
            except OSError:
                pass
            return path
        return None

    def fetch(self, item, rendition=None, progress=None, cancel=None):
        """The local path of the file, downloading it first if needed."""
        path = self.path_for(item, rendition)
        with self._lock_for(path):
            hit = self.cached(item, rendition)
            if hit:
                return hit
            graph = self._graph_source()
            url = (graph.thumb_url(item.id, rendition) if rendition
                   else graph.content_url(item.id))
            graph.download(url, path, progress=progress, cancel=cancel)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        with self._bytes_lock:
            known = self._bytes
            scan = known is None or known + size > self.max_bytes
            if not scan:
                self._bytes = known + size
        if scan:
            self.prune(keep=path)
        return path

    def _lock_for(self, path):
        return self._stripes[hash(path) % self.LOCK_STRIPES]

    def prune(self, keep=None):
        entries, total = [], 0
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                full = os.path.join(dirpath, name)
                try:
                    stat = os.stat(full)
                except OSError:
                    continue
                entries.append((stat.st_mtime, stat.st_size, full))
                total += stat.st_size
        if total > self.max_bytes:
            total = self._evict(entries, total, keep)
        with self._bytes_lock:
            self._bytes = total
        return total

    def _evict(self, entries, total, keep):
        for _mtime, size, full in sorted(entries):
            if total <= self.max_bytes * 0.8:
                break
            if full == keep:
                continue
            try:
                os.remove(full)
                total -= size
                os.rmdir(os.path.dirname(full))
            except OSError:
                pass
        return total

    def clear(self):
        shutil.rmtree(self.root, ignore_errors=True)
        os.makedirs(self.root, exist_ok=True)
        with self._bytes_lock:
            self._bytes = 0


def wallpaper_rendition(item):
    """None to use the original, else the thumbnail size to fetch instead."""
    return None if item.content_type in WALLPAPER_READY else \
        WALLPAPER_RENDITION


def pictures_dir():
    """Where downloads go on the desktop (Android uses MediaStore)."""
    return os.path.expanduser(os.environ.get("ONEPHOTO_PICTURES_DIR") or
                              "~/Pictures")


def save_to_device(path, name, mime, album=DOWNLOAD_ALBUM):
    """Copy a local file into the device's pictures.  Blocking.

    ``album`` is a folder under Pictures, e.g. "OnePhoto/Iceland".  Returns
    the folder it landed in, the way the user would navigate to it.
    """
    name = safe_filename(name)
    album = "/".join(safe_filename(part) for part in album.split("/") if part)
    if droid.IS_ANDROID:
        return droid.save_to_gallery(path, name, mime, album)
    folder = os.path.join(pictures_dir(), *album.split("/"))
    os.makedirs(folder, exist_ok=True)
    target = droid.unique_path(folder, name)
    shutil.copyfile(path, target)
    return folder


__all__ = ["Originals", "save_to_device", "safe_filename", "pictures_dir",
           "wallpaper_rendition", "DOWNLOAD_ALBUM", "WALLPAPER_RENDITION"]
