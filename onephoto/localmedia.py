# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""The pictures and videos stored on the phone itself, as backup sources.

A "folder" here is what a gallery app calls an album: one directory on the
phone that directly holds media, such as DCIM/Camera or
Pictures/Screenshots.  Subdirectories are folders of their own, exactly as
Android's MediaStore groups them, so choosing DCIM/Camera never drags in
some other app's cache directory underneath it.

On Android the listing comes from MediaStore, which needs the "Photos and
videos" permission.  On the desktop it walks a directory tree instead --
``~/Pictures`` unless ``ONEPHOTO_LOCAL_ROOT`` says otherwise -- so the
backup code can be developed and tested without a phone.
"""

import datetime
import mimetypes
import os

from . import droid

MEDIA_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp",
    ".dng", ".tif", ".tiff", ".mp4", ".mov", ".m4v", ".3gp", ".mkv",
    ".webm",
}


class LocalFolder:
    __slots__ = ("id", "name", "path", "count")

    def __init__(self, id, name, path, count=0):        # noqa: A002
        self.id = str(id)
        self.name = name or os.path.basename(path.rstrip("/")) or path
        self.path = path
        self.count = count

    def __repr__(self):
        return "<LocalFolder %s (%d)>" % (self.path, self.count)


class LocalEntry:
    """One file on the phone that could be backed up."""

    __slots__ = ("source", "name", "size", "modified", "mime", "folder_id",
                 "folder", "path")

    def __init__(self, source, name, size, modified, mime, folder_id, folder,
                 path):
        self.source = source            # content:// URI or file path
        self.name = name
        self.size = int(size or 0)
        self.modified = int(modified or 0)   # seconds since the epoch
        self.mime = mime or (mimetypes.guess_type(name)[0] or
                             "application/octet-stream")
        self.folder_id = str(folder_id)
        self.folder = folder            # display name, e.g. "Camera"
        self.path = path                # folder path, e.g. "DCIM/Camera"

    @property
    def key(self):
        """Stable identity for 'already backed up' bookkeeping."""
        return "%s/%s:%d" % (self.path.strip("/"), self.name, self.size)

    @property
    def modified_iso(self):
        if not self.modified:
            return None
        stamp = datetime.datetime.fromtimestamp(self.modified,
                                                datetime.timezone.utc)
        return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


class AndroidLibrary:
    """The phone's media, through MediaStore."""

    def needs_permission(self):
        return not droid.has_media_permission()

    def request_permission(self, callback):
        droid.request_permissions(droid.media_permissions(), callback)

    def folders(self):
        found = [LocalFolder(f["id"], f["name"], f["path"], f["count"])
                 for f in droid.query_media_folders()]
        return sorted(found, key=lambda f: (f.path.lower(), f.id))

    def media(self, folder_ids):
        return [LocalEntry(e["uri"], e["name"], e["size"], e["modified"],
                           e["mime"], e["folder_id"], e["folder"], e["path"])
                for e in droid.query_media(list(folder_ids))]

    def open(self, entry):
        return droid.open_uri(entry.source)


class DesktopLibrary:
    """A directory tree standing in for the phone's shared storage."""

    def __init__(self, root=None):
        self.root = os.path.abspath(os.path.expanduser(
            root or os.environ.get("ONEPHOTO_LOCAL_ROOT") or "~/Pictures"))

    def needs_permission(self):
        return False

    def request_permission(self, callback):
        callback(True)

    def _media_files(self, directory):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            return []
        return [n for n in names
                if os.path.splitext(n)[1].lower() in MEDIA_EXTENSIONS and
                os.path.isfile(os.path.join(directory, n))]

    def folders(self):
        found = []
        for dirpath, dirnames, _files in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            count = len(self._media_files(dirpath))
            if count:
                rel = os.path.relpath(dirpath, self.root)
                rel = "" if rel == "." else rel.replace(os.sep, "/")
                found.append(LocalFolder(
                    dirpath, os.path.basename(dirpath), rel or
                    os.path.basename(self.root), count))
        return found

    def media(self, folder_ids):
        entries = []
        for folder_id in folder_ids:
            if not os.path.isdir(folder_id):
                continue
            rel = os.path.relpath(folder_id, self.root)
            rel = os.path.basename(self.root) if rel == "." else \
                rel.replace(os.sep, "/")
            for name in self._media_files(folder_id):
                full = os.path.join(folder_id, name)
                try:
                    stat = os.stat(full)
                except OSError:
                    continue
                entries.append(LocalEntry(
                    full, name, stat.st_size, stat.st_mtime, None, folder_id,
                    os.path.basename(folder_id), rel))
        return entries

    def open(self, entry):
        return open(entry.source, "rb")


def make_library():
    return AndroidLibrary() if droid.IS_ANDROID else DesktopLibrary()


__all__ = ["LocalFolder", "LocalEntry", "AndroidLibrary", "DesktopLibrary",
           "make_library", "MEDIA_EXTENSIONS"]
