# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Disk-backed thumbnail cache with a small pool of download threads.

Pictures are streamed from OneDrive on demand: a tile asks for a key, the
cache either hands back a file that is already on disk or queues a download
and calls back on the Kivy thread once the bytes have landed.  Requests are
served most-recent-first so whatever the user just scrolled to wins, and a
generation counter lets a screen abandon everything it asked for when the
user navigates away.

Folder listings get a cache of their own (:class:`ListingCache`), which is
what lets a screen paint instantly from what it saw last time while the
fresh listing is fetched behind it.
"""

import hashlib
import json
import os
import shutil
import threading
import time
import queue
import weakref
from collections import OrderedDict

import requests
from requests.adapters import HTTPAdapter
from kivy.cache import Cache
from kivy.clock import Clock
from kivy.core.image import ImageLoader
from kivy.graphics.context import get_context
from kivy.loader import Loader

from . import perf

CHUNK = 64 * 1024
# Decoded pictures Kivy's Loader keeps.  Its defaults (500 for 60 seconds)
# decode a grid again after a minute away, yet would let a quick flick
# through a folder hold hundreds of 10 MB full-screen textures.  Thumbnails
# are kept longer instead, the count is capped, and full-screen pictures
# are dropped once BIG_DECODED newer ones have loaded.
DECODED_LIMIT = 240
DECODED_SECONDS = 600
BIG_DECODED = 4
_big_paths = []


def tune_decoded_cache():
    """Apply the limits above; call once at startup, before any loading."""
    Cache.register("kv.loader", limit=DECODED_LIMIT,
                   timeout=DECODED_SECONDS)


class ImageCache:
    """Pictures fetched on demand into a size-capped folder.

    Tiles ask on the main thread several times per scroll frame, so the hot
    path never touches the disk: the cache keeps the set of files it knows
    are there, filled by the scan it runs at startup and by every download.
    A file not in that set yet is checked for on a worker thread instead.
    """

    FAILED_FILE = "failed.json"
    perf_kind = "thumbnail"          # how the performance log names them
    FAILED_LIMIT = 5000

    def __init__(self, root, headers_provider, max_bytes=300 * 1024 * 1024,
                 workers=4):
        self.root = root
        self.headers_provider = headers_provider
        self.max_bytes = max_bytes
        os.makedirs(self.root, exist_ok=True)
        self._queue = queue.LifoQueue()
        # key -> [generation, callbacks]: the newest generation that wants
        # it, and everyone waiting on it.
        self._inflight = {}
        self._lock = threading.Lock()
        self._generation = 0
        self._present = set()        # paths known to be on disk
        self._touched = set()        # paths whose time was bumped this run
        self._touch_queue = queue.Queue()
        self._bytes = 0              # estimate of what the folder holds
        self._pruning = False
        # Thumbnails OneDrive cannot make, remembered across restarts so
        # they are not asked for again on every launch.
        self._failed = self._load_failed()
        # One session for every download, so connections (and their TLS
        # handshakes) are reused: each thumbnail is a request to Graph plus
        # one to the download host it redirects to, and a fresh connection
        # for both costs more than the picture itself on a phone.
        self.http = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=workers * 2)
        self.http.mount("https://", adapter)
        self.http.mount("http://", adapter)
        self._threads = []
        for i in range(workers):
            thread = threading.Thread(target=self._worker, daemon=True,
                                      name="thumb-%d" % i)
            thread.start()
            self._threads.append(thread)
        threading.Thread(target=self._toucher, daemon=True,
                         name="thumb-touch").start()
        threading.Thread(target=self.prune, daemon=True).start()

    # -- paths ------------------------------------------------------------
    def path_for(self, key):
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
        return os.path.join(self.root, digest[:2], digest + ".img")

    def has(self, key):
        """True if the picture is known to be on disk.  Never blocks."""
        return self.path_for(key) in self._present

    def peek(self, key):
        """Local path if the image is already cached, else None.

        Checks the disk when the file is not known yet; tiles go through
        :meth:`request`, which does not.
        """
        path = self.path_for(key)
        if path in self._present:
            self._touch(path)
            return path
        if os.path.exists(path):
            self._present.add(path)
            self._touch(path)
            return path
        return None

    def forget(self, key):
        """The file turned out unreadable or gone: fetch it again next time."""
        path = self.path_for(key)
        self._present.discard(path)
        try:
            os.remove(path)
        except OSError:
            pass

    def files_lost(self, paths):
        """These files are no longer on disk."""
        self._present -= set(paths)

    def _touch(self, path):
        """Mark a file used, for pruning; once per run, off the main thread."""
        if path not in self._touched:
            self._touched.add(path)
            self._touch_queue.put(path)

    def _toucher(self):
        while True:
            path = self._touch_queue.get()
            try:
                os.utime(path, None)
            except OSError:
                pass

    # -- requests ---------------------------------------------------------
    def invalidate_pending(self):
        """Drop every queued download (called when the user navigates)."""
        with self._lock:
            self._generation += 1

    def request(self, key, url, callback):
        """Fetch ``url`` into the cache and call ``callback(key, path)``.

        The callback always runs on the Kivy main thread; ``path`` is None
        when the image could not be fetched.
        """
        path = self.path_for(key)
        if path in self._present:
            self._touch(path)
            _on_main(callback, key, path)
            return path
        with self._lock:
            if key in self._failed:
                _on_main(callback, key, None)
                return None
            generation = self._generation
            entry = self._inflight.get(key)
            if entry is not None:
                # Ride along with the queued one, and make it count for the
                # current screen even if it was asked for by one since left.
                entry[0] = max(entry[0], generation)
                entry[1].append(callback)
                return None
            self._inflight[key] = [generation, [callback]]
        self._queue.put((generation, key, url))
        return None

    # -- workers ----------------------------------------------------------
    def _worker(self):
        while True:
            queued, key, url = self._queue.get()
            path = None
            try:
                with self._lock:
                    entry = self._inflight.get(key)
                    wanted = entry[0] if entry else queued
                    stale = wanted < self._generation
                # A stale request is one whose screen has gone away; serve it
                # from disk if the bytes happen to be there, but do not spend
                # the network on it.
                path = self.peek(key)
                if path is None and not stale:
                    path = self._download(key, url)
            except Exception:
                path = None
            finally:
                with self._lock:
                    entry = self._inflight.pop(key, None)
                for callback in (entry[1] if entry else []):
                    _on_main(callback, key, path)
                self._queue.task_done()

    def _download(self, key, url):
        target = self.path_for(key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + ".part-%d" % threading.get_ident()
        resp = None
        started = time.time()
        try:
            resp = self.http.get(url, headers=self.headers_provider(),
                                 stream=True, timeout=60)
            if resp.status_code == 404:
                # OneDrive cannot render a thumbnail for this file.
                self._mark_failed(key)
                return None
            if resp.status_code >= 400:
                return None
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(CHUNK):
                    if chunk:
                        fh.write(chunk)
            size = os.path.getsize(tmp)
            if size == 0:
                raise IOError("empty response")
            os.replace(tmp, target)
            self._stored(target, size)
            perf.log.request(self.perf_kind, time.time() - started,
                             resp.status_code)
            perf.log.sample("%s.kb" % self.perf_kind, size / 1024.0)
            return target
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            perf.log.request(self.perf_kind, time.time() - started,
                             getattr(resp, "status_code", 0))
            return None
        finally:
            if resp is not None:
                resp.close()            # hand the connection back to the pool

    def _stored(self, path, size):
        """Record a new file; prune once the folder is over its cap.

        Subclasses that put files in place themselves call this too.
        """
        self._present.add(path)
        self._touched.add(path)
        with self._lock:
            self._bytes += size
            start = self._bytes > self.max_bytes and not self._pruning
            if start:
                self._pruning = True
        if start:
            threading.Thread(target=self.prune, daemon=True).start()

    # -- failures ----------------------------------------------------------
    def _load_failed(self):
        try:
            with open(os.path.join(self.root, self.FAILED_FILE), "r",
                      encoding="utf-8") as fh:
                keys = json.load(fh)
            return set(k for k in keys if isinstance(k, str))
        except (OSError, ValueError, TypeError):
            return set()

    def _mark_failed(self, key):
        with self._lock:
            self._failed.add(key)
            keys = sorted(self._failed)[-self.FAILED_LIMIT:]
        path = os.path.join(self.root, self.FAILED_FILE)
        tmp = "%s.%d.tmp" % (path, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(keys, fh)
            os.replace(tmp, path)
        except OSError:
            pass

    # -- housekeeping -----------------------------------------------------
    def usage(self):
        total = 0
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    pass
        return total

    def prune(self):
        """Drop least-recently-used files until back under the size cap.

        Also learns which files are on disk, for :meth:`has`.  Runs at
        startup and again whenever downloads take the folder over its cap.
        """
        try:
            entries = []
            total = 0
            for dirpath, _dirs, files in os.walk(self.root):
                for name in files:
                    if not name.endswith(".img"):
                        continue
                    full = os.path.join(dirpath, name)
                    try:
                        stat = os.stat(full)
                    except OSError:
                        continue
                    entries.append((stat.st_mtime, stat.st_size, full))
                    total += stat.st_size
            self._present.update(full for _m, _s, full in entries)
            if total > self.max_bytes:
                entries.sort()
                # Files used this run (likely on screen) go last, and only
                # if dropping the rest is not enough.
                for spare_used in (True, False):
                    for _mtime, size, full in entries:
                        if total <= self.max_bytes * 0.8:
                            break
                        if spare_used and full in self._touched:
                            continue
                        try:
                            os.remove(full)
                        except OSError:
                            continue
                        total -= size
                        self._present.discard(full)
            with self._lock:
                self._bytes = total
            return total
        finally:
            with self._lock:
                self._pruning = False

    def clear(self):
        with self._lock:
            self._failed.clear()
            self._generation += 1
            self._bytes = 0
        self._present.clear()
        self._touched.clear()
        shutil.rmtree(self.root, ignore_errors=True)
        os.makedirs(self.root, exist_ok=True)


class ListingCache:
    """Folder listings (and other small JSON values) in memory and on disk.

    The memory side is an LRU bounded by size rather than by count, so a
    count that reads thousands of small listings does not push out the few
    large ones being browsed.  The disk side survives restarts, so the app
    opens on a full screen even before the network answers.  Writes are
    atomic, so a crash mid-write leaves the previous copy rather than a torn
    one, and a value identical to the saved one is not written again.
    """

    def __init__(self, root, memory_bytes=8 * 1024 * 1024):
        self.root = root
        self.memory_bytes = memory_bytes
        self._memory = OrderedDict()     # slot -> (value, size, digest)
        self._used = 0
        self._lock = threading.Lock()
        os.makedirs(self.root, exist_ok=True)
        self._drop_retired()

    def _drop_retired(self):
        """Delete saved results of the old photo-mode folder walk, which
        nothing reads any more."""
        try:
            names = os.listdir(self.root)
        except OSError:
            return
        for name in names:
            if name.startswith("walk-") and name.endswith(".json"):
                try:
                    os.remove(os.path.join(self.root, name))
                except OSError:
                    pass

    def _path(self, kind, key):
        digest = hashlib.sha1(("%s:%s" % (kind, key)).encode("utf-8"))
        return os.path.join(self.root, "%s-%s.json" % (kind,
                                                        digest.hexdigest()))

    def get(self, kind, key):
        slot = (kind, key)
        with self._lock:
            if slot in self._memory:
                self._memory.move_to_end(slot)
                return self._memory[slot][0]
        try:
            with open(self._path(kind, key), "r", encoding="utf-8") as fh:
                text = fh.read()
            value = json.loads(text)
        except (OSError, ValueError):
            return None
        self._remember(slot, value, text)
        return value

    def put(self, kind, key, value):
        """Save ``value``; skipped when it matches what is already saved."""
        try:
            text = json.dumps(value, separators=(",", ":"))
        except (TypeError, ValueError):
            return
        slot = (kind, key)
        digest = _digest(text)
        with self._lock:
            known = self._memory.get(slot)
        if known is not None and known[2] == digest:
            self._remember(slot, value, text, digest)
            return
        path = self._path(kind, key)
        if known is None:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    unchanged = _digest(fh.read()) == digest
            except OSError:
                unchanged = False
            if unchanged:
                self._remember(slot, value, text, digest)
                return
        self._remember(slot, value, text, digest)
        tmp = "%s.%d.tmp" % (path, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _remember(self, slot, value, text, digest=None):
        size = len(text)
        if digest is None:
            digest = _digest(text)
        with self._lock:
            old = self._memory.pop(slot, None)
            if old is not None:
                self._used -= old[1]
            if size > self.memory_bytes:
                return                   # too big to keep; disk still has it
            self._memory[slot] = (value, size, digest)
            self._used += size
            while self._used > self.memory_bytes and self._memory:
                _slot, (_v, dropped, _d) = self._memory.popitem(last=False)
                self._used -= dropped

    def clear(self):
        with self._lock:
            self._memory.clear()
            self._used = 0
        shutil.rmtree(self.root, ignore_errors=True)
        os.makedirs(self.root, exist_ok=True)


def _digest(text):
    return hashlib.sha1(text.encode("utf-8")).digest()


def _on_main(callback, key, path):
    Clock.schedule_once(lambda _dt: callback(key, path), 0)


def _keep_big(path):
    """Remember a full-screen picture; drop the oldest past BIG_DECODED."""
    if path in _big_paths:
        _big_paths.remove(path)
    _big_paths.append(path)
    while len(_big_paths) > BIG_DECODED:
        Loader.remove_from_cache(_big_paths.pop(0))


# 1x1, transparent: what stands in for a vanished file during a reload.
_BLANK_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d4944415478da63606060600000000500017aa85750000000004945"
    "4e44ae426082")


class ReloadGuard:
    """Lets the GL context reload when thumbnails have left the cache.

    When Android has dropped the GL context while the app was away, Kivy
    reads every texture back from the file it came from -- and one file
    missing (pruned, or the cache emptied by Android) aborts the whole
    reload, leaving the app's drawing gone.  A blank stands in for the
    length of the reload, and ``on_lost`` then has the screens fetch again.
    """

    def __init__(self):
        self._paths = weakref.WeakKeyDictionary()   # texture -> its file
        self._stood_in = []
        self.on_lost = None
        self._installed = False

    def install(self):
        if self._installed:
            return
        self._installed = True
        context = get_context()
        context.add_reload_observer(self.before, before=True)
        context.add_reload_observer(self.after)

    def watch(self, texture, path):
        if texture is not None:
            self._paths[texture] = path

    def before(self, _context):
        self._stood_in = []
        for path in set(self._paths.values()):
            if os.path.exists(path):
                continue
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(_BLANK_PNG)
                self._stood_in.append(path)
            except OSError:
                pass

    def after(self, _context):
        lost, self._stood_in = self._stood_in, []
        for path in lost:
            try:
                os.remove(path)
            except OSError:
                pass
            Loader.remove_from_cache(path)
        if lost and self.on_lost:
            on_lost = self.on_lost
            Clock.schedule_once(lambda _dt: on_lost(set(lost)))


reload_guard = ReloadGuard()


def _decode(filename):
    """Loader callback: decode a file, or hand back Kivy's error image.

    Left to itself, the Loader lets a decode failure escape its worker
    thread: the picture never arrives, nobody is told, and the path stays
    marked as loading for the rest of the run.
    """
    try:
        return ImageLoader.load(filename, keep_data=True)
    except Exception:                                   # noqa: BLE001
        return Loader.error_image


def load_texture(path, callback, big=False):
    """Decode an image off the main thread and hand back its texture.

    Kivy's Loader keeps its own small texture cache, so a tile that scrolls
    back into view is usually served without touching the disk again.  The
    callback gets None when the file cannot be decoded; it is then dropped
    from that cache, so a copy fetched again under the same name loads.
    ``big`` marks a full-screen picture: only the last few of those stay.
    """
    if big:
        _keep_big(path)
    started = time.time()
    name = "decode.full.ms" if big else "decode.thumb.ms"
    def _deliver(image):
        perf.log.sample(name, (time.time() - started) * 1000)
        if image is None or image is Loader.error_image:
            Loader.remove_from_cache(path)
            callback(None)
            return
        texture = getattr(image, "texture", None)
        reload_guard.install()
        reload_guard.watch(texture, path)
        callback(texture)

    proxy = Loader.image(path, load_callback=_decode)
    if proxy.loaded:
        _deliver(proxy.image)
        return proxy
    proxy.bind(on_load=lambda image_proxy, *_a: _deliver(image_proxy.image))
    return proxy
