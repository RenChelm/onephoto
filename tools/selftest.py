# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Headless functional test over the fake OneDrive.

Checks the behaviour the screenshots cannot show: that photo mode really
flattens the whole subtree, that every folder is listed exactly once, that
opening a tile shows only that folder's own pictures, and that navigation
and the startup-folder setting behave.  Also: sorting, hidden albums, the
listing cache, viewer prefetch order, downloads, chunked uploads, backup of
phone folders and shared items, the write-access upgrade, and the Android
build hook.  Android-only code (pyjnius) is not exercised here.

    python tools/selftest.py
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import threading
import time
import xml.etree.ElementTree as ET

os.environ.setdefault("KIVY_NO_ARGS", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kivy.config import Config                                    # noqa: E402
Config.set("graphics", "width", "412")
Config.set("graphics", "height", "880")
Config.set("kivy", "exit_on_escape", "0")

from kivy.base import EventLoop                                   # noqa: E402
from kivy.clock import Clock                                      # noqa: E402
from kivy.core.window import Window                               # noqa: E402

import main as app_main                                           # noqa: E402
from onephoto import app_id                                       # noqa: E402
from onephoto.config import VIEW_FOLDERS, VIEW_PHOTOS             # noqa: E402
from tools import fakedrive                                       # noqa: E402

# Pretend this build was packaged with its own registration, the way a
# shipped APK is.
BAKED_ID = "00000000-1111-2222-3333-444444444444"
app_id.DEFAULT_CLIENT_ID = BAKED_ID

CHILDREN, SOURCES = fakedrive.build_sample(with_images=False)
CHECKS = []
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHONE = os.path.join(fakedrive.WORK, "phone")
os.environ["ONEPHOTO_PICTURES_DIR"] = os.path.join(fakedrive.WORK,
                                                   "downloads")


def check(label, condition, detail=""):
    CHECKS.append((label, bool(condition), detail))
    print("  %s %s%s" % ("PASS" if condition else "FAIL", label,
                         "" if condition else "  <- %s" % detail))


def pump(seconds=0.05):
    deadline = time.time() + seconds
    while time.time() < deadline:
        EventLoop.idle()
        time.sleep(1 / 240.0)


def wait_for(predicate, label, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        EventLoop.idle()
        time.sleep(1 / 240.0)
        if predicate():
            return True
    raise AssertionError("timed out waiting for %s" % label)


class TestApp(app_main.OnePhotoApp):
    @property
    def user_data_dir(self):
        path = os.path.join(fakedrive.WORK, "testdata")
        os.makedirs(path, exist_ok=True)
        return path

    def build(self):
        root = super().build()
        self.auth = fakedrive.FakeAuth()
        self.graph = fakedrive.FakeGraph(CHILDREN, latency=0,
                                         listings=self.listings)
        self.images = fakedrive.FakeCache(
            os.path.join(fakedrive.WORK, "testthumbs"), SOURCES)
        self.full_images = fakedrive.FakeCache(
            os.path.join(fakedrive.WORK, "testfull"), SOURCES)
        from onephoto.localmedia import DesktopLibrary
        self.library = DesktopLibrary(PHONE)
        self.backup.library = self.library
        # Most checks exercise ordinary listings: the drive index stays
        # detached until test_drive_index switches it on.
        self.index.graph = self.graph
        return root

    def start_index(self):
        pass


def test_first_run(app):
    print("\nfirst run")
    check("a fresh install opens on the sign-in screen",
          app.manager.current == "login", app.manager.current)
    check("a build with its own client id asks for nothing else",
          not app.login._asking_for_id and app.login.client_box.height == 0)
    check("the only action offered is signing in",
          app.login.primary.text == "Sign in with Microsoft" and
          not app.login.primary.disabled)

    app.on_signed_in()          # what the device-code flow calls on success
    wait_for(lambda: app.manager.current == "browser" and
             app.browser.entry_list.data, "the drive root")
    check("signing in lands on the main screen",
          app.manager.current == "browser")
    check("the main screen shows the OneDrive root",
          app.browser.current["id"] == "root" and
          app.browser.current["name"] == "OneDrive", str(app.browser.current))
    check("the root directory is listed",
          len(app.browser.entry_list.data) == 4,
          "%d rows" % len(app.browser.entry_list.data))
    check("a signed-in account is fetched for Settings",
          app.auth.signed_in)


def test_client_id(app):
    print("\nclient id")
    path = os.path.join(app.user_data_dir, "settings.json")
    stale = app_main.Config(path)
    stale.set("client_id", "an-old-registration")
    reloaded = app_main.Config(path)
    check("the built-in id beats a stale stored one",
          reloaded.get("client_id") == BAKED_ID, reloaded.get("client_id"))
    check("the app reports that it carries its own id",
          reloaded.client_id_is_builtin)

    app_id.DEFAULT_CLIENT_ID = ""
    try:
        without = app_main.Config(path)
        check("without a built-in id the stored one is used",
              without.get("client_id") == "an-old-registration",
              without.get("client_id"))
        check("and the app knows it must ask",
              not without.client_id_is_builtin)
    finally:
        app_id.DEFAULT_CLIENT_ID = BAKED_ID


def test_sign_in_authority(app):
    print("\nsign-in authority")
    check("personal accounts are the default authority",
          app.prefs.get("tenant") == "consumers", app.prefs.get("tenant"))
    check("the sign-in screen offers the work-account alternative",
          "work or school" in app.login.kind_button.text,
          app.login.kind_button.text)

    app.login.toggle_account_kind()
    check("switching moves to the work/school authority",
          app.prefs.get("tenant") == "organizations" and
          app.auth.tenant == "organizations", app.prefs.get("tenant"))
    check("and the button offers the way back",
          "personal" in app.login.kind_button.text, app.login.kind_button.text)

    app.login.toggle_account_kind()
    check("switching back restores personal accounts",
          app.prefs.get("tenant") == "consumers", app.prefs.get("tenant"))


def test_tally(app):
    print("\npicture counts")
    graph = app.graph
    folders, _files = graph.list_folder("Pictures")
    graph.forget_freshness()
    graph.calls = []
    steps = []
    tallies = graph.tally_folders(folders, on_progress=steps.append)
    check("every folder below is listed exactly once",
          len(graph.calls) == len(set(graph.calls)) == 11,
          "calls=%d unique=%d" % (len(graph.calls), len(set(graph.calls))))
    check("totals include subfolders at every depth",
          tallies["2024"].total == 56 and tallies["2023"].total == 21 and
          all(t.done for t in tallies.values()), str(tallies))
    check("a folder's own pictures are counted apart",
          tallies["2024"].direct == 0 and tallies["2023"].direct == 2)
    check("counts climb level by level",
          len(steps) >= 3 and steps[0]["2024"].total == 0 and
          not steps[0]["2024"].done)
    graph.calls = []
    again = graph.tally_folders(folders)
    check("folders listed moments ago are not listed again",
          graph.calls == [] and again["2024"].total == 56 and
          again["2024"].done, str(graph.calls))
    graph.forget_freshness()
    graph.calls = []
    graph.tally_folders(folders)
    check("Reload makes them count as needing a new listing",
          len(graph.calls) == 11, str(len(graph.calls)))
    saved = graph.saved_tallies(folders)
    check("finished counts are saved as small entries of their own",
          saved["2024"].total == 56 and saved["2024"].done and
          saved["2024"].direct == 0, str(saved))
    cut = graph.tally_folders(folders, limit=4, max_age=0)
    check("a tree cut short by the limit is marked unfinished",
          not cut["2024"].done and cut["2024"].total < 56 and
          cut["Screenshots"].done, str(cut))
    graph.calls = []
    cached = graph.tally_folders(folders, cached_only=True)
    check("saved listings give the same counts without the network",
          not graph.calls and cached["2024"].total == 56 and
          cached["2024"].done)


def test_photo_mode(app):
    print("\nphoto mode")
    app.prefs.set_start_folder("Pictures", "Pictures", "/Pictures")
    app.prefs.set("view_mode", VIEW_PHOTOS)
    browser = app.browser
    browser.mode = VIEW_PHOTOS
    browser.segment.value = VIEW_PHOTOS
    browser.reset_to_start()
    browser.refresh()
    wait_covers(browser)

    data = browser.grid.data
    kinds = [d["viewclass"] for d in data]
    check("the folder's subfolders come first, then its own pictures",
          kinds == ["FolderTile"] * 4 + ["GridSpacer"] * 2 +
          ["PhotoTile"] * 3, str(kinds))
    check("its pictures show straight away, with no extra tap",
          len(browser._images) == 3 and
          [d["item_id"] for d in data if d["viewclass"] == "PhotoTile"] ==
          [i.id for i in browser._images])
    check("pictures start on a row of their own",
          kinds.index("PhotoTile") % 3 == 0)
    by_title = {d["title"]: d for d in data if d["viewclass"] == "FolderTile"}
    counts = {t: d["subtitle"] for t, d in by_title.items()}
    check("each subfolder counts every picture in it, subfolders included",
          counts == {"2023": "21 photos", "2024": "56 photos",
                     "Screenshots": "11 photos", "Wallpapers": "7 photos"},
          str(counts))
    check("a subfolder with pictures is covered by one of them",
          by_title["Screenshots"]["thumb_url"])
    check("one with pictures only in its subfolders is covered by one too",
          by_title["2024"]["thumb_url"])
    check("folder tiles are taller than pictures, to fit the name",
          by_title["2023"]["height"] > browser.grid.side and
          browser.grid.layout.cols == 3)

    browser.on_tile(tile_index(browser, "2024"))
    wait_covers(browser)
    check("tapping a subfolder goes into it, like Folders does",
          browser.current["name"] == "2024" and len(browser.stack) == 2,
          str(browser.current))
    check("counts go all the way down: Iceland includes its two subfolders",
          {d["title"]: d["subtitle"] for d in browser.grid.data
           if d["viewclass"] == "FolderTile"} ==
          {"Iceland": "26 photos", "Studio": "9 photos",
           "Tokyo": "21 photos"})
    check("a folder with only subfolders shows just their tiles",
          titles(browser) == ["Iceland", "Studio", "Tokyo"] and
          not browser._images, str(titles(browser)))
    browser.on_tile(tile_index(browser, "Iceland"))
    wait_covers(browser)
    check("a folder with both shows its subfolders, then its 6 pictures",
          titles(browser) == ["Reykjavik", "Vestrahorn"] and
          len(browser._images) == 6, str(titles(browser)))

    browser.set_mode(VIEW_FOLDERS)
    wait_for(lambda: not browser.progress.active and
             browser.entry_list.data, "Iceland as a list")
    check("switching to Folders keeps the same folder",
          browser.current["name"] == "Iceland" and
          len(browser.entry_list.data) == 8,
          "%s, %d rows" % (browser.current["name"],
                           len(browser.entry_list.data)))
    browser.set_mode(VIEW_PHOTOS)
    wait_covers(browser)
    check("back goes up a folder", browser.go_back() and
          browser.current["name"] == "2024")
    wait_covers(browser)
    browser.go_back()
    wait_covers(browser)
    check("back at the top of the stack lets the app close",
          browser.current["name"] == "Pictures" and
          browser.go_back() is False)


def test_folder_mode(app):
    print("\nfolder mode")
    browser = app.browser
    # One picture the grid has already shown, so its thumbnail is saved.
    first = browser._images[0].id
    from PIL import Image
    picture = os.path.join(fakedrive.WORK, "grid-thumb.jpg")
    Image.new("RGB", (40, 40), (90, 140, 60)).save(picture)
    app.images.sources[first] = picture
    shown = []
    app.images.request(first + ":c400x400_Crop", "u",
                       lambda k, p: shown.append(p))
    wait_for(lambda: shown, "a grid thumbnail")
    browser.set_mode(VIEW_FOLDERS)
    wait_for(lambda: not browser.progress.active and browser.entry_list.data,
             "the folder listing")
    rows = browser.entry_list.data
    check("folders are listed before files",
          [r["kind"] for r in rows] == ["folder"] * 4 + ["image"] * 3,
          str([r["kind"] for r in rows]))
    check("view mode is remembered",
          app.prefs.get("view_mode") == VIEW_FOLDERS)
    images = [r for r in rows if r["kind"] == "image"]
    check("list rows reuse the grid's saved thumbnail instead of a smaller "
          "download", images and all(
              r["thumb_key"].endswith("c400x400_Crop") ==
              app.images.has(r["item_id"] + ":c400x400_Crop")
              for r in images) and any(r["thumb_key"].endswith(
                  "c400x400_Crop") for r in images),
          str([r["thumb_key"] for r in images]))

    browser.on_entry(0)
    wait_for(lambda: len(browser.stack) == 2 and browser.entry_list.data,
             "the nested folder")
    check("tapping a folder opens it", browser.current["name"] == "2023",
          str(browser.current))
    check("nested listing shows that folder's children",
          len(browser.entry_list.data) == 4,
          "%d rows" % len(browser.entry_list.data))
    check("back pops the stack", browser.go_back() and len(browser.stack) == 1)


def test_startup_folder(app):
    print("\nstartup folder")
    browser = app.browser
    wait_for(lambda: not browser.progress.active, "idle")
    browser.stack.append({"id": "Screenshots", "name": "Screenshots",
                          "path": "/Pictures/Screenshots"})
    browser.pin_current()
    check("pinning stores the folder",
          app.prefs.get("start_folder_id") == "Screenshots" and
          app.prefs.get("start_folder_path") == "/Pictures/Screenshots",
          str(app.prefs.start_folder))

    reloaded = app_main.Config(os.path.join(app.user_data_dir,
                                            "settings.json"))
    check("the choice survives a restart",
          reloaded.get("start_folder_id") == "Screenshots" and
          reloaded.get("view_mode") == VIEW_FOLDERS,
          str(reloaded.start_folder))

    browser.reset_to_start()
    check("the app opens on the pinned folder",
          browser.current["id"] == "Screenshots", str(browser.current))


def test_cache(app):
    print("\nthumbnail cache")
    from PIL import Image
    sample = os.path.join(fakedrive.WORK, "cache-source.jpg")
    Image.new("RGB", (64, 64), (80, 120, 200)).save(sample)
    app.images.sources["img001"] = sample

    got = []
    key = "img001:c400x400_Crop"
    app.images.request(key, "http://example.invalid/x", lambda k, p: got.append(p))
    wait_for(lambda: got, "the cached file")
    check("a requested thumbnail lands on disk",
          got[0] and os.path.exists(got[0]), str(got))
    check("a second request is served from disk",
          got[0] is not None and app.images.peek(key) == got[0])
    missing = []
    app.images.request("nope:c400x400_Crop", "http://example.invalid/y",
                       lambda k, p: missing.append(p))
    wait_for(lambda: missing, "the missing-thumbnail callback")
    check("a thumbnail that cannot be fetched reports None",
          missing[0] is None, str(missing))

    data_dir = app.user_data_dir
    check("thumbnails are kept in the cache directory, not the data one",
          app.thumbs_dir.startswith(os.path.join(data_dir, "cache")) and
          not app.thumbs_dir.startswith(os.path.join(data_dir, "thumbs")),
          app.thumbs_dir)
    old_thumbs = os.path.join(data_dir, "thumbs", "ab")
    os.makedirs(old_thumbs, exist_ok=True)
    with open(os.path.join(old_thumbs, "x.img"), "wb") as fh:
        fh.write(b"old")
    app_main.drop_old_thumbs(data_dir)
    check("thumbnails left in the data directory by earlier versions are "
          "deleted", not os.path.exists(os.path.join(data_dir, "thumbs")))

    # Real downloads share one pooled session instead of a connection each.
    from onephoto.cache import ImageCache
    seen = []

    class Recorder:
        def get(self, url, **_kwargs):
            seen.append(url)
            return fakedrive.FakeResponse(200, body=b"jpegbytes")

    saved_http = app.images.http
    app.images.http = Recorder()
    try:
        first = ImageCache._download(app.images, "real1:c400x400_Crop", "u1")
        second = ImageCache._download(app.images, "real2:c400x400_Crop", "u2")
    finally:
        app.images.http = saved_http
    check("thumbnail downloads reuse the cache's shared connection",
          seen == ["u1", "u2"] and first and second and
          saved_http.get_adapter("https://x").poolmanager.connection_pool_kw
          ["maxsize"] >= 4, str(seen))

    # A screen that was left queued a thumbnail; the current one wants it too.
    key = "img002:c400x400_Crop"
    app.images.sources["img002"] = sample
    stale_cb, fresh_cb = [], []
    with app.images._lock:
        old_generation = app.images._generation
        app.images._inflight[key] = [old_generation,
                                     [lambda k, p: stale_cb.append(p)]]
    app.images.invalidate_pending()             # the user navigated away
    app.images.request(key, "u3", lambda k, p: fresh_cb.append(p))
    app.images._queue.put((old_generation, key, "u3"))   # the queued job
    wait_for(lambda: fresh_cb, "the thumbnail wanted by the current screen")
    check("a thumbnail queued by a screen since left still loads for the "
          "current one", fresh_cb[0] and os.path.exists(fresh_cb[0]),
          str(fresh_cb))

    # Tiles ask several times per scroll frame: known files skip the disk.
    import onephoto.cache as cache_module
    real_exists = cache_module.os.path.exists
    disk_checks = []
    cache_module.os.path.exists = lambda p: disk_checks.append(p) or \
        real_exists(p)
    try:
        hits = []
        app.images.request(key, "u3", lambda k, p: hits.append(p))
        pump(0.1)
    finally:
        cache_module.os.path.exists = real_exists
    check("a thumbnail already known to be here is served without a disk "
          "check", hits and hits[0] and not disk_checks and
          app.images.has(key), str(disk_checks))

    # Thumbnails OneDrive cannot make are remembered across restarts.
    failed_root = os.path.join(fakedrive.WORK, "failed-test")
    shutil.rmtree(failed_root, ignore_errors=True)
    first = fakedrive.FakeCache(failed_root, {})
    first._mark_failed("gone:c400x400_Crop")
    again = fakedrive.FakeCache(failed_root, {})
    check("thumbnails OneDrive cannot make are not asked for after a "
          "restart", "gone:c400x400_Crop" in again._failed)

    # The size cap holds during a session, not only at startup.
    capped_root = os.path.join(fakedrive.WORK, "capped-test")
    shutil.rmtree(capped_root, ignore_errors=True)
    size = os.path.getsize(sample)
    capped = fakedrive.FakeCache(capped_root, {}, max_bytes=int(size * 2.5))
    pump(0.2)                                   # its startup scan
    landed = []
    for n in range(6):
        capped.sources["cap%d" % n] = sample
        capped.request("cap%d:c400x400_Crop" % n, "u",
                       lambda k, p: landed.append(p))
        wait_for(lambda n=n: len(landed) == n + 1, "capped download")
    wait_for(lambda: not capped._pruning, "the prune")
    pump(0.3)
    check("downloads past the size cap prune the cache during the session",
          capped.usage() <= size * 2.5, "%d > %d" % (capped.usage(),
                                                     size * 2.5))

    # A tile shows another saved size while its own is not here yet.
    from onephoto.ui.tiles import PhotoTile
    app.images.sources["fb1"] = sample
    got_small = []
    app.images.request("fb1:c128x128_Crop", "u",
                       lambda k, p: got_small.append(p))
    wait_for(lambda: got_small, "the small thumbnail")
    tile = PhotoTile(size=(100, 100))
    tile.fallback_key = "fb1:c128x128_Crop"
    tile.thumb_key = "nosource:c400x400_Crop"
    tile._sync_image()
    wait_for(lambda: tile._image.texture is not None, "the stand-in")
    check("a grid tile shows the list's saved thumbnail until its own loads",
          tile._image.texture is not None)

    # An unreadable file (or one Android removed) is fetched once more.
    app.images.sources["bad1"] = sample
    bad_key = "bad1:c400x400_Crop"
    bad_path = app.images.path_for(bad_key)
    os.makedirs(os.path.dirname(bad_path), exist_ok=True)
    with open(bad_path, "wb") as fh:
        fh.write(b"not a picture")
    app.images._present.add(bad_path)
    tile = PhotoTile(size=(100, 100))
    tile.thumb_key = bad_key
    tile._sync_image()
    wait_for(lambda: tile._image.texture is not None,
             "the thumbnail fetched again")
    check("an unreadable thumbnail is fetched again and shown",
          tile._image.texture is not None and tile._retried)


def wait_covers(browser, label="the photo grid"):
    """Wait for a photo-mode listing and every subfolder's full count."""
    wait_for(lambda: not browser.progress.active and
             browser._entries_src is not None and
             all(d.get("subtitle") != "..." and "+" not in d["subtitle"]
                 for d in browser.grid.data
                 if d.get("viewclass") == "FolderTile"), label)
    pump(0.1)


def open_grid(app, folder="Pictures"):
    browser = app.browser
    app.prefs.set("view_mode", VIEW_PHOTOS)
    browser.mode = VIEW_PHOTOS
    browser.segment.value = VIEW_PHOTOS
    browser.stack = [{"id": folder, "name": folder, "path": "/" + folder}]
    browser.refresh()
    wait_covers(browser, "the %s grid" % folder)
    return browser


def titles(browser):
    """Subfolder tiles of the photo grid, in order."""
    return [d["title"] for d in browser.grid.data
            if d.get("viewclass") == "FolderTile"]


def tile_index(browser, title):
    return next(i for i, d in enumerate(browser.grid.data)
                if d.get("viewclass") == "FolderTile" and
                d["title"] == title)


def test_sorting(app):
    print("\nsorting")
    from onephoto.sorting import (SORT_NAME, SORT_NAME_DESC, SORT_NEWEST,
                                  natural_key)
    names = ["img10.jpg", "IMG2.jpg", "\u00c9t\u00e9", "apple", "Zebra",
             "img1.jpg"]
    ordered = sorted(names, key=natural_key)
    check("names sort A to Z ignoring case and accents, numbers by value",
          ordered == ["apple", "\u00c9t\u00e9", "img1.jpg", "IMG2.jpg",
                      "img10.jpg", "Zebra"], str(ordered))

    browser = open_grid(app)
    expected = sorted(["2024", "2023", "Screenshots", "Wallpapers"],
                      key=natural_key)
    check("the photo grid's folders are alphabetical",
          titles(browser) == expected, str(titles(browser)))

    from onephoto.graph import Tally
    check("folders with pictures first is on by default",
          app.prefs.get("pictures_first") is True)
    browser._covers["2023"] = Tally(done=True)          # counted: empty
    browser._covers["Screenshots"] = Tally(total=0)     # still counting
    browser._rerender()
    check("a folder found to hold no pictures moves after the others",
          titles(browser) == ["2024", "Screenshots", "Wallpapers", "2023"],
          str(titles(browser)))
    app.prefs.set("pictures_first", False)
    browser.on_pre_enter()
    check("switching it off in Settings keeps the plain sort order",
          titles(browser) == expected, str(titles(browser)))
    app.prefs.set("pictures_first", True)
    browser.on_pre_enter()

    browser._covers = {}
    browser._counting = True
    browser._got_covers({"2023": Tally(done=True),
                         "Screenshots": Tally(total=0)})
    check("while counts are coming in, the plain order holds",
          titles(browser) == expected, str(titles(browser)))
    browser._got_covers({"2023": Tally(done=True),
                         "2024": Tally(total=56, done=True),
                         "Screenshots": Tally(total=11, done=True),
                         "Wallpapers": Tally(total=7, done=True)}, True)
    check("and empty folders move last once, when counting is over",
          titles(browser) == ["2024", "Screenshots", "Wallpapers", "2023"],
          str(titles(browser)))
    browser = open_grid(app)                # real counts again

    grid_data = browser.grid.data
    pictures = [d for d in grid_data if d["viewclass"] == "PhotoTile"]
    sorted_images = browser._images
    browser._got_covers({"Wallpapers": Tally(total=8, done=True)})
    after = [d for d in browser.grid.data if d["viewclass"] == "PhotoTile"]
    check("a count arriving updates its folder tile in place",
          browser.grid.data is grid_data and "8 photos" in
          [d.get("subtitle") for d in browser.grid.data])
    check("and does not re-sort or rebuild the picture tiles",
          browser._images is sorted_images and
          all(a is b for a, b in zip(after, pictures)) and
          len(after) == len(pictures) == 3)
    browser = open_grid(app)

    graph = app.graph
    graph.calls = []
    order = titles(browser)
    browser.set_mode(VIEW_FOLDERS)
    check("switching to Folders shows the list at once, without reloading",
          not browser.progress.active and len(browser.entry_list.data) == 7
          and browser._current_view is browser.entry_list)
    browser.set_mode(VIEW_PHOTOS)
    pump(0.3)
    check("and switching back neither lists nor counts anything again",
          graph.calls == [] and not browser.progress.active and
          titles(browser) == order and browser._current_view is browser.grid,
          "calls=%s order=%s" % (graph.calls, titles(browser)))

    browser.set_sort(SORT_NAME_DESC)
    kinds = [d["viewclass"] for d in browser.grid.data]
    check("Z to A reverses the folders and keeps them ahead of pictures",
          titles(browser) == expected[::-1] and
          kinds.index("PhotoTile") > max(
              i for i, k in enumerate(kinds) if k == "FolderTile"),
          str(titles(browser)))
    check("the sort order is remembered",
          app.prefs.get("sort_order") == SORT_NAME_DESC)
    browser.on_tile(tile_index(browser, "Screenshots"))
    wait_covers(browser, "the reordered tile")
    check("a tap still opens the folder under the finger after sorting",
          browser.current["name"] == "Screenshots", str(browser.current))
    browser.go_back()
    wait_covers(browser)

    browser = open_grid(app, "Tokyo")
    browser.set_sort(SORT_NEWEST)
    dates = [item.modified for item in browser._images]
    check("newest first orders a folder's pictures by date",
          dates == sorted(dates, reverse=True) and dates[0] > dates[-1],
          str(dates[:4]))
    check("the viewer gets the same order as the grid",
          [d["item_id"] for d in browser.grid.data] ==
          [i.id for i in browser._images])
    browser.set_sort(SORT_NAME)


class GraphErrorForTests(Exception):
    pass


def test_hidden_albums(app):
    print("\nhidden albums")
    browser = open_grid(app, "2024")
    index = tile_index(browser, "Tokyo")
    sheets_before = len(Window.children)
    browser.on_tile_long_press(index)
    pump(0.3)
    check("a long press on an album opens its menu",
          len(Window.children) > sheets_before)
    for child in list(Window.children):
        if child.__class__.__name__ == "BottomSheet":
            child.dismiss(animation=False)
    pump(0.2)

    browser.hide_album({"id": "Tokyo", "name": "Tokyo",
                        "path": "/Pictures/2024/Tokyo"})
    check("hiding an album removes its tile",
          "Tokyo" not in titles(browser), str(titles(browser)))
    check("the count says how many are hidden",
          "1 hidden" in browser.count_label.text, browser.count_label.text)
    reloaded = app_main.Config(os.path.join(app.user_data_dir,
                                            "settings.json"))
    check("hidden albums survive a restart", reloaded.is_hidden("Tokyo"))
    browser.set_mode(VIEW_FOLDERS)
    browser.stack.append({"id": "2024", "name": "2024",
                          "path": "/Pictures/2024"})
    browser.refresh()
    wait_for(lambda: not browser.progress.active and
             browser.entry_list.data, "2024 in folder view")
    check("folder view still lists a hidden album",
          "Tokyo" in [r["title"] for r in browser.entry_list.data])

    app.open_settings_screen()
    pump(0.4)
    wait_for(lambda: app.prefs.get("quota_cache"), "the storage figure")
    app._got_account({"name": "Sample Account",
                      "email": "sample@example.com"})
    saved_usage = app.graph.drive_usage
    app.graph.drive_usage = lambda: (_ for _ in ()).throw(
        GraphErrorForTests("offline"))
    try:
        app.settings_screen.usage_row.value = ""
        app.settings_screen.on_pre_enter()
        shown = app.settings_screen.usage_row.value
    finally:
        app.graph.drive_usage = saved_usage
    stored = app_main.Config(os.path.join(app.user_data_dir,
                                          "settings.json"))
    check("Settings shows last time's storage at once, even before (or "
          "without) OneDrive answering", shown.endswith("TB") and
          " of " in shown, shown)
    check("and the account is remembered for next time",
          stored.get("account_cache", {}).get("email") ==
          "sample@example.com")
    check("Settings counts the hidden albums",
          app.settings_screen.hidden_row.value == "1 album hidden",
          app.settings_screen.hidden_row.value)
    app.settings_screen._unhide("Tokyo")
    check("Settings can show it again", not app.prefs.is_hidden("Tokyo"))
    app.close_settings_screen()
    pump(0.4)
    browser = open_grid(app, "2024")
    check("and its tile comes back", "Tokyo" in titles(browser))

    from onephoto.ui.base import BottomSheet
    long_sheet = BottomSheet("many", [("eye", "Album %d" % n, None)
                                      for n in range(40)])
    check("a long menu (many hidden albums) scrolls instead of overflowing",
          long_sheet.height <= Window.height * BottomSheet.MAX_FRACTION)

    # Scrolling moves every tile each frame: that must not rebuild drawings.
    from onephoto.ui.widgets import Icon, RoundedImage
    picture = RoundedImage(size=(120, 120), pos=(0, 0))
    glyph = Icon(icon="folder", size=(40, 40), pos=(0, 0))
    pump(0.1)
    before = (list(picture.canvas.children), list(glyph.canvas.children))
    picture.pos = (30, 400)
    glyph.pos = (35, 410)
    pump(0.1)
    check("moving a tile keeps its drawing and only shifts it",
          before == (list(picture.canvas.children),
                     list(glyph.canvas.children)) and
          tuple(picture._translate.xy) == (30, 400) and
          tuple(glyph._translate.xy) == (35, 410))
    picture.size = (150, 150)
    pump(0.1)
    check("resizing a tile still redraws it",
          list(picture.canvas.children) != before[0])

    # The long-press machinery itself, on a real recycled cell.
    tiles = [w for w in browser.grid.layout.children
             if hasattr(w, "_lp_fire")]
    tile = tiles[0]
    pressed, tapped = [], []
    saved = (browser.grid.long_press_callback,
             browser.grid.select_callback)
    browser.grid.long_press_callback = pressed.append
    browser.grid.select_callback = tapped.append
    try:
        tile.state = "down"
        tile._lp_fire(0)
        tile.state = "normal"
        tile.on_release()
        check("a held tile fires its long press and swallows the tap",
              pressed == [tile.index] and not tapped, "%s %s" % (pressed,
                                                                 tapped))
        tile.on_release()
        check("the next tap goes through as normal", tapped == [tile.index])
    finally:
        (browser.grid.long_press_callback,
         browser.grid.select_callback) = saved
    open_grid(app)


def test_listing_cache(app):
    print("\nlisting cache")
    graph = app.graph
    check("a visited folder's listing is cached",
          graph.cached_folder("Pictures") is not None)
    from onephoto.cache import ListingCache
    scratch = ListingCache(os.path.join(fakedrive.WORK, "listing-test"),
                           memory_bytes=4000)
    scratch.clear()
    scratch.put("children", "big", ["x" * 3000])
    for n in range(50):
        scratch.put("tally", "f%d" % n, [None, 0, n])
    check("listing memory is bounded by size, not count",
          scratch._used <= 4000 and
          scratch.get("children", "big") == ["x" * 3000])
    path = scratch._path("tally", "f1")
    stamp = os.stat(path).st_mtime_ns
    time.sleep(0.02)
    scratch._memory.clear()
    scratch.put("tally", "f1", [None, 0, 1])
    unchanged = os.stat(path).st_mtime_ns == stamp
    scratch.put("tally", "f1", [None, 0, 99])
    check("an unchanged value is not written again; a changed one is",
          unchanged and os.stat(path).st_mtime_ns != stamp and
          ListingCache(scratch.root).get("tally", "f1") == [None, 0, 99])
    root = graph.listings.root
    stale = os.path.join(root, "walk-0123.json")
    with open(stale, "w") as fh:
        fh.write("{}")
    ListingCache(root)
    check("saved results of the old folder walk are cleared away",
          not os.path.exists(stale) and
          graph.cached_folder("Pictures") is not None)
    browser = app.browser
    graph.latency = 0.35
    try:
        browser.refresh()
        pump(0.12)
        check("a revisited grid paints from cache before the network answers",
              len(browser.grid.data) == 9 and browser.progress.active,
              "%d tiles, loading=%s" % (len(browser.grid.data),
                                        browser.progress.active))
        check("with the subfolder covers seen last time",
              "..." not in [d.get("subtitle") for d in browser.grid.data],
              str([d.get("subtitle") for d in browser.grid.data]))
        sizes = set()
        deadline = time.time() + 20
        while browser.progress.active and time.time() < deadline:
            pump(0.05)
            sizes.add(len(browser.grid.data))
        check("the cached grid is not torn down while revalidating",
              sizes == {9}, str(sizes))

        # Slow counts from saved data must not hold up the request.
        saved_lookup = graph.saved_tallies
        cached_runs = []

        def slow_saved(folders):
            cached_runs.append(len(folders))
            time.sleep(0.6)
            return saved_lookup(folders)

        graph.saved_tallies = slow_saved
        try:
            graph.calls = []
            browser.refresh()
            pump(0.4)
            check("the fresh listing is requested without waiting for the "
                  "count from saved listings", "Pictures" in graph.calls,
                  str(graph.calls))
            wait_covers(browser)
            check("and that count runs once per load", cached_runs == [4],
                  str(cached_runs))
        finally:
            graph.saved_tallies = saved_lookup

        browser.set_mode(VIEW_FOLDERS)
        wait_for(lambda: not browser.progress.active, "folder view")
        browser.refresh()
        pump(0.12)
        check("a revisited folder lists from cache at once",
              len(browser.entry_list.data) == 7 and browser.progress.active,
              "%d rows" % len(browser.entry_list.data))
        wait_for(lambda: not browser.progress.active, "the revalidation")
    finally:
        graph.latency = 0

    graph.offline = True
    try:
        browser.refresh()
        wait_for(lambda: not browser.progress.active, "the offline load")
        check("offline, the cached listing stays up instead of an error",
              browser._current_view is browser.entry_list and
              len(browser.entry_list.data) == 7,
              type(browser._current_view).__name__)
    finally:
        graph.offline = False

    browser.on_entry(1)                 # 2024
    wait_for(lambda: len(browser.stack) == 2 and
             not browser.progress.active, "2024")
    check("opening a folder starts at the top",
          browser.entry_list.scroll_y == 1.0, browser.entry_list.scroll_y)


def test_drive_index(app):
    print("\ndrive index")
    import copy
    from onephoto import driveindex as index_module
    from onephoto.driveindex import DriveIndex
    from onephoto.graph import GraphError
    work = os.path.join(fakedrive.WORK, "index-test")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    graph = fakedrive.FakeGraph(copy.deepcopy(CHILDREN), latency=0)
    # What ordinary listings say, to hold the index to.
    pictures, _ = graph.list_folder("Pictures")
    network = graph.tally_folders(pictures, max_age=0)

    index = DriveIndex(os.path.join(work, "drive_index.db"), graph)
    index.SAVE_EVERY_PAGES = 1
    graph.delta_fail_after = 2                  # the first sync drops out
    try:
        index.sync()
    except GraphError:
        pass
    check("an interrupted first sync leaves the index not ready, with its "
          "place saved", not index.ready and index.next_link)
    restarted = DriveIndex(index.path, graph)
    restarted.load()
    graph.delta_fail_after = None
    graph.delta_calls = []
    restarted.sync()
    check("and resumes from there after a restart, not from the start",
          restarted.ready and graph.delta_calls[0].startswith("fake-next:"),
          str(graph.delta_calls[:2]))
    index = restarted
    total_items = len(graph._all_items())
    check("the first sync holds every item on the drive",
          len(index) == total_items, "%d of %d" % (len(index), total_items))

    graph.index = index
    graph.calls = []
    folders, files = graph.list_folder("Pictures")
    by_name = {f.name: f for f in folders}
    check("listings come from the index, without listing the folder",
          not graph.calls and sorted(by_name) ==
          ["2023", "2024", "Screenshots", "Wallpapers"] and len(files) == 3,
          str(graph.calls))
    check("with paths and child counts worked out from the tree",
          by_name["2024"].path == "/Pictures/2024" and
          by_name["2024"].child_count == 3 and
          files[0].parent_path == "/Pictures",
          "%s %d" % (by_name["2024"].path, by_name["2024"].child_count))
    root_folders, _ = graph.list_folder("root")
    check("the drive's top level is found under its usual name",
          "Pictures" in [f.name for f in root_folders])
    counted = graph.tally_folders(folders)
    check("subtree counts come from memory and match a full count",
          not graph.calls and all(
              (counted[k].total, counted[k].direct, counted[k].cover_id,
               counted[k].done) ==
              (network[k].total, network[k].direct, network[k].cover_id,
               True) for k in network), str(counted))

    # Backup's "is it already there?" comes from the index too.
    lookups = []
    real_lookup = graph.item_by_path
    graph.item_by_path = lambda path: lookups.append(path) or \
        real_lookup(path)
    try:
        found = graph.find_by_path("/pictures/2024/TOKYO/tokyo-0001.jpg")
        missing = graph.find_by_path("/Pictures/2024/Tokyo/nope.jpg")
        folder = graph.find_by_path("/Pictures/2024")
    finally:
        graph.item_by_path = real_lookup
    graph.latency = 0.6
    index.synced_at = 0
    started = time.time()
    graph.find_by_path("/Pictures/2024")
    lookup_took = time.time() - started
    started = time.time()
    graph.refresh_index()
    refresh_took = time.time() - started
    graph.latency = 0
    check("backup's lookups never wait for a change check; a run makes one "
          "at its start", lookup_took < 0.2 and refresh_took >= 0.5,
          "%.2fs / %.2fs" % (lookup_took, refresh_took))
    check("backup checks a destination in the index, ignoring case like "
          "OneDrive does", found is not None and found.name ==
          "tokyo-0001.jpg" and found.size > 0 and missing is None and
          folder.is_folder and not lookups and not graph.calls,
          str(lookups))

    graph.delta_calls = []
    graph.list_folder("Pictures")
    graph.list_folder("2024")
    check("changes are checked for at most every few seconds",
          len(graph.delta_calls) <= 1, str(graph.delta_calls))

    graph.add_item("Tokyo", {
        "id": "new1", "name": "tokyo-new.jpg", "size": 1000,
        "file": {"mimeType": "image/jpeg"}, "image": {},
        "parentReference": {"path": "/drive/root:/Pictures/2024/Tokyo"}})
    graph.remove_item("Studio")
    graph.move_item("Garden", "2024")
    before = index._db.total_changes
    graph.forget_freshness()                    # as Reload does
    folders_2024, _ = graph.list_folder("2024")
    written = index._db.total_changes - before
    names = sorted(f.name for f in folders_2024)
    after = graph.tally_folders(graph.list_folder("Pictures")[0])
    check("additions, deletions and moves arrive through the change feed",
          names == ["Garden", "Iceland", "Tokyo"] and
          after["2024"].total == 56 + 1 - 9 + 5 and
          after["2023"].total == 21 - 5, "%s %s" % (names, after))
    garden = next(f for f in folders_2024 if f.name == "Garden")
    check("a moved folder's path follows it",
          garden.path == "/Pictures/2024/Garden", garden.path)
    check("and lookups by path see the change straight away",
          graph.find_by_path("/Pictures/2024/Garden") is not None and
          graph.find_by_path("/Pictures/2023/Garden") is None and
          graph.find_by_path("/Pictures/2024/Studio") is None)
    check("deleting a folder drops everything below it",
          graph.index.children("Studio") is None)

    # One addition, Studio and its 9 pictures deleted, one move, and the
    # four bookkeeping values.
    check("the sync that found changes saved just those rows, not the "
          "whole index", written == 1 + 10 + 1 + 4 and
          len(index) > 5 * written,
          "%d rows written for %d items" % (written, len(index)))
    check("so nothing is left waiting to be saved", not index._dirty)
    reopened = DriveIndex(index.path, graph)
    reopened.load()
    graph.delta_calls = []
    reopened.sync()
    check("the index survives a restart and carries on with changes only",
          reopened.ready and len(reopened) == len(index) and
          graph.delta_calls == [index.delta_link] and
          reopened.tally(folders_2024)["Garden"].total == 5,
          str(graph.delta_calls))

    graph.delta_expired = True
    graph.delta_calls = []
    reopened.sync()
    graph.delta_expired = False
    check("a change link OneDrive no longer accepts rebuilds the index",
          reopened.ready and graph.delta_calls[1] is None and
          len(reopened) == len(graph._all_items()))

    graph.offline = True
    reopened.synced_at = 0
    graph.index = reopened
    try:
        offline_listing = graph.list_folder("Pictures")
        graph.forget_freshness()                # Reload
        try:
            graph.list_folder("Pictures")
            reload_raised = False
        except GraphError:
            reload_raised = True
    finally:
        graph.offline = False
    check("offline, folders still open from the index without an error",
          len(offline_listing[0]) == 4)
    check("but Reload offline says OneDrive cannot be reached",
          reload_raised)

    # Opening a folder never waits for the change check.
    reopened._failed_at = 0
    reopened.synced_at = 0
    notices = []
    reopened.listeners.append(notices.append)
    graph.latency = 0.6
    try:
        started = time.time()
        graph.list_folder("Pictures")
        took = time.time() - started
        graph.tally_folders(graph.list_folder("2024")[0])
        took_count = time.time() - started - took
    finally:
        pass
    check("a folder opens from the index at once, the check running "
          "behind it", took < 0.2 and took_count < 0.2,
          "%.2fs, count %.2fs" % (took, took_count))
    wait_for(lambda: not reopened._background, "the first check")
    notices.clear()
    graph.add_item("Tokyo", {
        "id": "late1", "name": "late.jpg", "size": 10,
        "file": {"mimeType": "image/jpeg"}, "image": {}})
    reopened.synced_at = 0
    reopened.refresh(wait=False)
    wait_for(lambda: notices, "the change notice")
    graph.latency = 0
    check("a background check that finds changes says which folders",
          notices[-1] == {"Tokyo"} and reopened.contains("Pictures",
                                                         "Tokyo") and
          not reopened.contains("2023", "Tokyo"), str(notices))

    # Counts are remembered until something below them changes.
    tops = graph.list_folder("Pictures")[0]
    reopened.tally(tops)
    remembered = set(reopened._tallies)
    graph.add_item("Wedding", {
        "id": "late2", "name": "late2.jpg", "size": 10,
        "file": {"mimeType": "image/jpeg"}, "image": {}})
    reopened.synced_at = 0
    reopened.refresh()
    check("counts are remembered, and a change forgets only the folders "
          "above it", {"2023", "2024", "Screenshots"} <= remembered and
          "2023" not in reopened._tallies and
          "2024" in reopened._tallies and
          reopened.tally(tops)["2023"].total ==
          graph.tally_folders(tops, max_age=0)["2023"].total)
    reopened.listeners.remove(notices.append)

    tokyo = {i.name: i for i in graph.list_folder("Tokyo")[1]}
    original = {k["name"]: k for k in graph.children["Tokyo"]
                if k.get("lastModifiedDateTime")}
    check("dates kept as numbers come back exactly as OneDrive gave them",
          all(tokyo[n].modified == original[n]["lastModifiedDateTime"]
              for n in original), str(list(tokyo.values())[0].modified))

    # An index saved in the previous SQLite layout (text dates, hidden row
    # ids) is converted on load.
    import sqlite3
    old_dir = os.path.join(work, "format2")
    os.makedirs(old_dir)
    old_path = os.path.join(old_dir, "drive_index.db")
    db = sqlite3.connect(old_path)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("CREATE TABLE items (id TEXT PRIMARY KEY, name TEXT, "
               "parent TEXT, kind INTEGER, size INTEGER, modified TEXT, "
               "taken TEXT, mime TEXT)")
    db.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("format", "2"), ("root_id", reopened.root_id),
        ("delta_link", reopened.delta_link), ("next_link", None)])
    db.executemany("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
        (item_id, r[0], r[1], r[2], r[3], index_module._iso(r[4]),
         index_module._iso(r[5]), r[6])
        for item_id, r in reopened._items.items()])
    db.commit()
    db.close()
    converted = DriveIndex(old_path, graph)
    converted.load()
    layout = converted._db.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'items'").fetchone()[0]
    converted_again = DriveIndex(old_path, graph)
    converted_again.load()
    check("an index in the previous layout is converted, keeping its items",
          converted.ready and len(converted) == len(reopened) and
          "WITHOUT ROWID" in layout and len(converted_again) ==
          len(reopened) and converted_again.tally(folders_2024)
          ["Garden"].total == 5, layout)

    # An index saved by an earlier version, as one JSON file, is taken over.
    legacy_dir = os.path.join(work, "legacy")
    os.makedirs(legacy_dir)
    legacy = os.path.join(legacy_dir, index_module.LEGACY_NAME)
    with open(legacy, "w") as fh:
        json.dump({"format": 1, "root_id": reopened.root_id,
                   "delta_link": reopened.delta_link, "next_link": None,
                   "items": {k: r[:4] + [index_module._iso(r[4]),
                                         index_module._iso(r[5]), r[6]]
                             for k, r in reopened._items.items()}}, fh)
    taken = DriveIndex(os.path.join(legacy_dir, "drive_index.db"), graph)
    taken.load()
    again = DriveIndex(taken.path, graph)
    again.load()
    check("an index saved as JSON by an earlier version is imported once",
          taken.ready and len(taken) == len(reopened) and
          not os.path.exists(legacy) and again.ready and
          len(again) == len(reopened))

    # Deletions leave empty pages; a load compacts a file that is mostly so.
    sparse_path = os.path.join(work, "sparse.db")
    sparse = DriveIndex(sparse_path, graph)
    sparse._apply([{"id": "r", "name": "root", "root": {}, "folder": {}}] + [
        {"id": "s%d" % n, "name": "IMG_%05d.jpg" % n, "file": {},
         "image": {}, "parentReference": {"id": "r"}} for n in range(3000)])
    sparse.delta_link = "x"
    sparse.save()
    full_size = os.path.getsize(sparse_path)
    sparse._apply([{"id": "s%d" % n, "deleted": {}} for n in range(2800)])
    sparse.save()
    sparse._db.close()
    sparse._db = None
    compacted = DriveIndex(sparse_path, graph)
    compacted.load()
    compacted._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    check("a file left mostly empty by deletions is compacted on load",
          len(compacted) == 201 and
          os.path.getsize(sparse_path) < full_size / 3,
          "%d -> %d bytes" % (full_size, os.path.getsize(sparse_path)))

    # Big pages first, and the default size if OneDrive ever refuses them.
    from onephoto.graph import BIG_PAGE_SIZE, GraphClient, PAGE_SIZE

    class PageAuth:
        def access_token(self, force_refresh=False):
            return "token"

    class PageSession:
        def __init__(self, refuse):
            self.refuse, self.tops = refuse, []

        def request(self, method, url, params=None, **_kwargs):
            top = (params or {}).get("$top")
            self.tops.append(top)
            if self.refuse and top == BIG_PAGE_SIZE:
                return fakedrive.FakeResponse(400, {"error": {
                    "code": "invalidRequest", "message": "bad $top"}})
            return fakedrive.FakeResponse(200, {"value": [],
                                                "@odata.deltaLink": "d"})

    for refuse in (False, True):
        client = GraphClient(PageAuth())
        client.session = PageSession(refuse)
        client.delta_page()
        client._fetch_children("x")
        client.delta_page()
        if refuse:
            refused_tops = client.session.tops
        else:
            accepted_tops = client.session.tops
    check("lists and the change feed ask for big pages",
          accepted_tops == [BIG_PAGE_SIZE] * 3, str(accepted_tops))
    check("and drop back to the usual size, once, if OneDrive refuses them",
          refused_tops == [BIG_PAGE_SIZE, None, PAGE_SIZE, None],
          str(refused_tops))

    index.clear()
    check("clearing forgets the index and its file",
          not index.ready and not os.path.exists(index.path) and
          len(index) == 0)

    # The real screen, with the app's own index switched on.
    app_graph = app.graph
    app.index.clear()
    app.index.sync()
    app_graph.index = app.index
    try:
        app_graph.calls = []
        browser = open_grid(app)
        counts = {d["title"]: d["subtitle"] for d in browser.grid.data
                  if d["viewclass"] == "FolderTile"}
        check("the photo grid fills from the index with no folder listings",
              not app_graph.calls and counts["2024"] == "56 photos" and
              len(browser._images) == 3, "%s %s" % (app_graph.calls, counts))
        painted = []
        real_cached = browser._from_cache
        browser._from_cache = lambda *a: painted.append(1) or \
            real_cached(*a)
        try:
            browser.refresh()
            wait_covers(browser)
        finally:
            browser._from_cache = real_cached
        check("with the index ready a folder is painted once, not twice",
              not painted)

        # A change below the folder on screen redraws it by itself.
        app_graph.add_item("Tokyo", {
            "id": "live1", "name": "live.jpg", "size": 10,
            "file": {"mimeType": "image/jpeg"}, "image": {}})
        token = browser._token
        app.index.synced_at = 0
        app.index.refresh(wait=False)
        wait_for(lambda: browser._token != token and
                 not browser.progress.active and any(
                     d.get("subtitle") == "57 photos"
                     for d in browser.grid.data), "the redraw")
        check("a change found in the background redraws the folder on "
              "screen", True)
        app_graph.add_item("Documents", {
            "id": "live2", "name": "other.txt", "size": 10,
            "file": {"mimeType": "text/plain"}})
        token = browser._token
        app.index.synced_at = 0
        app.index.refresh()
        pump(0.3)
        check("but a change elsewhere on the drive leaves it alone",
              browser._token == token)
        app_graph.remove_item("live1")
        app_graph.remove_item("live2")
        check("the index starts loading as the app starts",
              app.index.loaded)
    finally:
        app_graph.index = None
        app.index.clear()
    check("refreshes are rare enough not to cost a request per folder",
          index_module.REFRESH_SECONDS >= 5)


def test_viewer(app):
    print("\nviewer")
    from onephoto.ui.viewer import FULL_THUMB
    images = app.graph.list_images("Tokyo")
    requested = []
    original = app.full_images.request

    def spy(key, url, callback):
        requested.append(key)
        return original(key, url, callback)

    app.full_images.request = spy
    try:
        app.open_viewer(images, 5)
        wait_for(lambda: app.viewer.pager.items, "the viewer")
        pump(0.2)
    finally:
        app.full_images.request = original
    full = [k.split(":")[0] for k in requested if k.endswith(FULL_THUMB)]
    ids = [item.id for item in images]
    check("full-screen renders go to a cache of their own, not the "
          "thumbnails'", len(full) == len(requested) and full and
          app.full_images.root != app.images.root)
    check("the real app gives that cache its own budget",
          app_main.FULL_CACHE_MB * 1024 * 1024 != app.images.max_bytes and
          app_main.FULL_CACHE_MB > 0)
    check("the picture on screen is requested last, so it loads first",
          full and full[-1] == ids[5], str(full))
    check("two pictures past the neighbours are prefetched",
          ids[7] in full and ids[8] in full and ids[3] in full,
          str(full))
    check("prefetches queue behind the visible panes",
          full.index(ids[8]) < full.index(ids[6]), str(full))
    check("the action bar offers share, open, edit, download and wallpaper",
          [b._label.text for b in reversed(app.viewer.actions_bar.children)]
          == ["Share", "Open in", "Edit", "Download", "Wallpaper"])

    from kivy.graphics.texture import Texture
    pager = app.viewer.pager
    nxt = pager.panes[2]
    picture = Texture.create(size=(8, 8))
    nxt.image.texture = picture         # as if the next picture had loaded
    blanked = []
    nxt.image.bind(texture=lambda _i, tex: blanked.append(tex is None))
    pager._commit(1)
    check("swiping keeps the picture already shown instead of reloading it",
          pager.panes[1] is nxt and nxt.image.texture is picture and
          not any(blanked), "blanked=%s" % blanked)
    waiting = [p for p in pager.panes if p.image.texture is None]
    check("a pane still waiting for its picture is hidden, not white",
          waiting and all(p.image.opacity == 0 for p in waiting) and
          nxt.image.opacity == 1)
    # Swiping between pictures: a modest drag, or a quick flick, is enough.
    from onephoto.ui.viewer import swipe_step
    width = 1000.0
    check("a slow drag of an eighth of the screen goes to the next picture",
          swipe_step(-130, -50, width) == 1 and
          swipe_step(130, 50, width) == -1)
    check("a short quick flick does too",
          swipe_step(-60, -900, width) == 1 and
          swipe_step(60, 900, width) == -1)
    check("a small slow nudge, or a flick against the drag, stays put",
          swipe_step(-60, -40, width) == 0 and
          swipe_step(-60, 900, width) == 0 and
          swipe_step(-5, -2000, width) == 0)

    from kivy.base import EventLoop
    from kivy.input.motionevent import MotionEvent

    class Finger(MotionEvent):
        """A touch fed through Kivy's real input dispatch."""

        def __init__(self, x, y):
            super().__init__("selftest", id(self),
                             (x / Window.width, y / Window.height))

        def depack(self, args):
            self.is_touch = True
            self.sx, self.sy = args
            super().depack(args)

        def go(self, x, y):
            self.move((x / Window.width, y / Window.height))
            EventLoop.post_dispatch_input("update", self)

    class UnitTestTouch:
        def __init__(self, x, y):
            self.finger = Finger(x, y)

        def touch_down(self):
            EventLoop.post_dispatch_input("begin", self.finger)

        def touch_move(self, x, y):
            self.finger.go(x, y)

        def touch_up(self):
            EventLoop.post_dispatch_input("end", self.finger)

    app.open_viewer(images, 3)
    pump(0.3)
    pager = app.viewer.pager

    def drag(distance, seconds, steps=6):
        start_x = pager.center_x + 100
        touch = UnitTestTouch(start_x, pager.center_y)
        touch.touch_down()
        for n in range(1, steps + 1):
            time.sleep(seconds / steps)
            touch.touch_move(start_x - distance * n / steps, pager.center_y)
        touch.touch_up()
        pump(0.5)

    drag(pager.width * 0.15, 0.6)
    after_slow = pager.index
    drag(pager.width * 0.08, 0.06)
    after_flick = pager.index
    drag(pager.width * 0.04, 0.6)
    after_nudge = pager.index
    app.close_viewer()
    pump(0.3)
    check("in the viewer: a slow 15% drag and a quick short flick each "
          "turn the page, a slow nudge does not",
          (after_slow, after_flick, after_nudge) == (4, 5, 5),
          str((after_slow, after_flick, after_nudge)))

    from kivy.cache import Cache
    from onephoto import cache as cache_module
    category = Cache._categories["kv.loader"]
    check("decoded thumbnails are kept longer, and their number capped",
          category["timeout"] == cache_module.DECODED_SECONDS > 60 and
          category["limit"] == cache_module.DECODED_LIMIT, str(category))
    from PIL import Image
    paths, loaded = [], []
    for n in range(6):
        path = os.path.join(fakedrive.WORK, "big-%d.jpg" % n)
        Image.new("RGB", (32, 32), (n * 40, 60, 90)).save(path)
        paths.append(path)
        cache_module.load_texture(path, loaded.append, big=True)
        wait_for(lambda n=n: len(loaded) == n + 1, "a full-screen picture")
    pump(0.1)
    check("only the last few full-screen pictures stay decoded",
          Cache.get("kv.loader", paths[0]) is None and
          Cache.get("kv.loader", paths[-1]) not in (None, False) and
          len(cache_module._big_paths) == cache_module.BIG_DECODED)


def test_downloads(app):
    print("\ndownloads")
    from PIL import Image
    images = app.graph.list_images("Iceland")
    for index, item in enumerate(images[:3]):
        path = os.path.join(fakedrive.WORK, "original-%d.jpg" % index)
        Image.new("RGB", (40 + index, 30), (200, 80, 40)).save(path)
        app.graph.session.sources[item.id] = path
        item.size = os.path.getsize(path)    # as OneDrive would report it
    target = os.path.join(os.environ["ONEPHOTO_PICTURES_DIR"], "OnePhoto")

    app.actions.save([images[0]])
    wait_for(lambda: os.path.exists(os.path.join(target, images[0].name)) and
             not app.actions._saving, "the download")
    check("Download saves the original into Pictures/OnePhoto",
          os.path.getsize(os.path.join(target, images[0].name)) ==
          os.path.getsize(app.graph.session.sources[images[0].id]))
    cached = app.originals.cached(images[0])
    check("the original stays in the shareable cache folder",
          cached and os.sep + "originals" + os.sep in cached, str(cached))

    app.actions.save([images[0]])
    wait_for(lambda: not app.actions._saving, "the second download")
    stem, ext = os.path.splitext(images[0].name)
    check("downloading again does not overwrite the first copy",
          os.path.exists(os.path.join(target, "%s (2)%s" % (stem, ext))))

    app.actions.save(images[1:3], "Iceland")
    wait_for(lambda: not app.actions._saving, "the album download")
    saved = sorted(os.listdir(os.path.join(target, "Iceland")))
    check("an album downloads into a folder of its own",
          saved == sorted(i.name for i in images[1:3]), str(saved))

    from onephoto.transfers import WALLPAPER_RENDITION, wallpaper_rendition
    raw = app.graph.list_images("Iceland")[0]
    raw.mime = "image/x-adobe-dng"
    check("JPEG wallpapers use the original, RAW ones a rendered JPEG",
          wallpaper_rendition(images[0]) is None and
          wallpaper_rendition(raw) == WALLPAPER_RENDITION)

    # The originals cache scans its folder only when it may be over its cap.
    import onephoto.transfers as transfers_module
    from onephoto.transfers import Originals
    store = Originals(os.path.join(fakedrive.WORK, "originals-test"),
                      lambda: app.graph)
    store.clear()
    walks = []
    real_walk = transfers_module.os.walk
    transfers_module.os.walk = lambda root: walks.append(root) or \
        real_walk(root)
    try:
        for item in images[:3]:
            store.fetch(item)
    finally:
        transfers_module.os.walk = real_walk
    check("the originals cache does not rescan its folder after every "
          "download", walks == [] and store._bytes == sum(
              os.path.getsize(store.path_for(i)) for i in images[:3]),
          str(walks))
    store.max_bytes = store._bytes             # full to the brim
    os.remove(store.path_for(images[2]))
    transfers_module.os.walk = lambda root: walks.append(root) or \
        real_walk(root)
    try:
        store.fetch(images[2])                 # may now be over the cap
    finally:
        transfers_module.os.walk = real_walk
    on_disk = sum(os.path.getsize(os.path.join(d, f))
                  for d, _s, files in real_walk(store.root) for f in files)
    check("but does once a download may take it over its cap, and then "
          "knows its size again", walks == [store.root] and
          store._bytes == on_disk, "%s %s %s" % (walks, store._bytes,
                                                  on_disk))
    check("fetches share a fixed set of locks instead of one per file",
          len(store._stripes) == Originals.LOCK_STRIPES and
          not hasattr(store, "_locks"))


def test_uploads(app):
    print("\nuploads")
    from onephoto.graph import GraphClient, UPLOAD_CHUNK
    client = GraphClient(fakedrive.FakeAuth())
    http = fakedrive.FakeHTTP()
    client.session = http
    client.upload_http = http
    try:
        data = os.urandom(UPLOAD_CHUNK * 2 + 12345)
        path = "/Pictures/OnePhoto Backup/Camera/big #1.jpg"
        client.upload(io.BytesIO(data), len(data), path,
                      modified="2024-01-02T03:04:05Z")
        check("a large file goes up in 10 MiB pieces, as OneDrive requires "
              "multiples of 320 KiB", len(http.ranges) == 3 and
              http.ranges[-1].endswith("/%d" % len(data)) and
              UPLOAD_CHUNK == 10 * 1024 * 1024 and
              UPLOAD_CHUNK % (320 * 1024) == 0, str(http.ranges))
        check("the bytes arrive intact at the right path",
              http.files.get(path) == data, str(list(http.files)))
        check("the file keeps its own timestamp",
              http.meta[path].get("fileSystemInfo", {}).get(
                  "lastModifiedDateTime") == "2024-01-02T03:04:05Z")
        found = client.item_by_path(path)
        check("an uploaded file can be looked up by path",
              found is not None and found.size == len(data))
        check("a missing path looks up as None",
              client.item_by_path("/Pictures/nothing.jpg") is None)
        client.upload(io.BytesIO(b"other"), 5, path)
        check("a different file with the same name is kept alongside",
              "/Pictures/OnePhoto Backup/Camera/big #1 1.jpg" in http.files,
              str(sorted(http.files)))
    finally:
        client.shutdown()


def make_phone():
    from PIL import Image
    shutil.rmtree(PHONE, ignore_errors=True)
    layout = {"DCIM/Camera": ["20240101_120000.jpg", "20240102_090000.jpg",
                              "20240103_180000.jpg"],
              "Pictures/Screenshots": ["shot1.png", "shot2.png"],
              "Download": [], ".thumbnails": ["junk.jpg"]}
    for folder, names in layout.items():
        os.makedirs(os.path.join(PHONE, folder), exist_ok=True)
        for index, name in enumerate(names):
            Image.new("RGB", (20 + index, 20), (index * 40, 90, 160)).save(
                os.path.join(PHONE, folder, name))
    with open(os.path.join(PHONE, "Download", "notes.txt"), "w") as fh:
        fh.write("not a picture")


def run_backup(app, start):
    """Start a backup and wait for it to finish; returns the final status."""
    events = []
    app.backup.listeners.append(events.append)
    try:
        start()
        wait_for(lambda: any(e.state == "running" for e in events) and
                 events[-1].state != "running", "the backup run")
    finally:
        app.backup.listeners.remove(events.append)
    return events[-1]


def test_backup(app):
    print("\nbackup")
    make_phone()
    folders = {f.name: f for f in app.library.folders()}
    check("folders holding pictures are offered, nothing else",
          sorted(folders) == ["Camera", "Screenshots"], str(sorted(folders)))
    check("each folder reports its picture count",
          folders["Camera"].count == 3 and folders["Screenshots"].count == 2)

    app.open_settings_screen()
    pump(0.3)
    app.open_device_folders()
    wait_for(lambda: app.device_folders.rows, "the device folder list")
    row = next(r for r in app.device_folders.rows
               if r.folder.name == "Camera")
    row.on_release()
    pump(0.2)
    check("ticking a folder chooses it for backup",
          folders["Camera"].id in app.prefs.backup_folders)
    sheets = open_sheets()
    check("and asks straight away where it should go in OneDrive",
          len(sheets) == 1 and not app.prefs.backup_decided(
              folders["Camera"].id))
    for sheet in sheets:
        sheet.dismiss(animation=False)      # "Decide later"
    pump(0.2)
    check("until then the row says it will not be backed up",
          "Not backed up" in row.dest_label.text, row.dest_label.text)
    check("and there is nothing to back up yet",
          not app.prefs.decided_backup_folders and
          "Choose where" in app.device_folders.action.text,
          app.device_folders.action.text)
    app.close_device_folders()
    pump(0.3)

    app.auth.granted = ["Files.Read.All", "User.Read", "Files.ReadWrite"]
    app.backup.record["last_run"] = 0
    check("the automatic backup does not run for an undecided folder",
          not app.backup.should_auto_run())
    events = []
    app.backup.listeners.append(events.append)
    try:
        app.backup.start_folders()
        wait_for(lambda: events, "the backup to answer")
    finally:
        app.backup.listeners.remove(events.append)
    check("nor does a backup started by hand",
          all(e.state != "running" for e in events) and
          "Choose where" in events[-1].message and
          not app.graph.session.files, events[-1].message)
    app.backup.record["last_run"] = 0
    app.backup.record["last_summary"] = ""

    app.open_device_folders()
    wait_for(lambda: app.device_folders.rows and
             not app.device_folders.progress.active, "the device folders")
    app.device_folders.clear_destination(folders["Camera"])
    check("choosing the usual backup folder decides it",
          app.prefs.backup_decided(folders["Camera"].id) and
          "Back up 1 folder now" in app.device_folders.action.text,
          app.device_folders.action.text)
    app.close_device_folders()
    pump(0.3)

    app.auth.granted = ["Files.Read.All", "User.Read"]
    app.start_backup(manual=True)
    pump(0.2)
    check("a read-only sign-in is asked to approve write access first",
          app.manager.current == "login" and app.login.upgrading,
          app.manager.current)
    check("that screen says why and offers \"Not now\"",
          "permission to add files" in app.login.notice.text and
          app.login.later_button.opacity == 1)
    app.auth.granted.append("Files.ReadWrite")
    status = run_backup(app, app.login._succeed)
    check("approving goes back to where the user was",
          app.manager.current == "settings", app.manager.current)
    files = app.graph.session.files
    camera = sorted(p for p in files if "/Camera/" in p)
    check("the chosen folder is uploaded into Backup/<folder name>",
          camera == ["/Pictures/OnePhoto Backup/Camera/%s" % n for n in
                     ("20240101_120000.jpg", "20240102_090000.jpg",
                      "20240103_180000.jpg")], str(camera))
    check("folders that were not chosen are left alone",
          not any("Screenshots" in p for p in files))
    check("the run reports what it did",
          status.uploaded == 3 and "3 uploaded" in status.message,
          status.message)
    check("Settings shows the result",
          "3 uploaded" in app.settings_screen.backup_now_row.value,
          app.settings_screen.backup_now_row.value)

    status = run_backup(app, app.backup.start_folders)
    check("a second run uploads nothing new",
          status.uploaded == 0 and status.total == 0, status.message)

    app.backup.record["done"] = {}       # as after a reinstall
    status = run_backup(app, app.backup.start_folders)
    check("files already in OneDrive are recognised, not duplicated",
          status.skipped == 3 and status.uploaded == 0 and
          len([p for p in files if "/Camera/" in p]) == 3,
          "%d skipped" % status.skipped)

    from PIL import Image
    Image.new("RGB", (64, 64)).save(os.path.join(PHONE, "DCIM", "Camera",
                                                 "20240104_070000.jpg"))
    status = run_backup(app, app.backup.start_folders)
    check("a new picture is the only thing uploaded next time",
          status.uploaded == 1 and status.total == 1, status.message)

    asked = []
    real_find = app.graph.find_by_path
    app.graph.find_by_path = lambda path: asked.append(path) or \
        real_find(path)
    app.backup.record["done"] = {}
    try:
        status = run_backup(app, app.backup.start_folders)
    finally:
        app.graph.find_by_path = real_find
    check("backup checks each destination through the index-aware lookup",
          len(asked) == 4 and status.skipped == 4, "%d asked" % len(asked))

    # Several files go up at once.
    from onephoto import backup as backup_module
    from onephoto import perf
    from onephoto.auth import AuthError
    camera_paths = [p for p in files if "/Camera/" in p]

    def forget_uploads():
        for path in camera_paths:
            files.pop(path, None)
        app.backup.record["done"] = {}

    real_upload = app.graph.upload
    active, peak, events = [0], [0], []
    lock = threading.Lock()

    def slow_upload(fh, size, path, **kwargs):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        try:
            deadline = time.time() + 0.4
            while time.time() < deadline:
                if kwargs.get("cancel") and kwargs["cancel"].is_set():
                    from onephoto.graph import Cancelled
                    raise Cancelled()
                time.sleep(0.02)
            return real_upload(fh, size, path, **kwargs)
        finally:
            with lock:
                active[0] -= 1

    real_event = perf.log.event
    perf.log.event = lambda name, **f: events.append((name, f))
    forget_uploads()
    app.graph.upload = slow_upload
    try:
        started = time.time()
        status = run_backup(app, app.backup.start_folders)
        took = time.time() - started
    finally:
        app.graph.upload = real_upload
        perf.log.event = real_event
    check("up to three files upload at the same time",
          peak[0] == backup_module.UPLOAD_PARALLEL == 3 and
          status.uploaded == 4, "peak %d, %d uploaded" % (peak[0],
                                                         status.uploaded))
    check("which takes about half as long as one at a time",
          took < 4 * 0.4 * 0.75, "%.2fs" % took)
    runs = [f for name, f in events if name == "backup.run"]
    check("the log says how much went up, in how many pieces",
          runs and runs[-1]["uploaded"] == 4 and runs[-1]["mb"] > 0 and
          runs[-1]["pieces"] == 4 and runs[-1]["parallel"] == 3,
          str(runs[-1:]))

    # One upload finding the sign-in gone stops the others, and says so.
    forget_uploads()

    def failing_upload(fh, size, path, **kwargs):
        if path.endswith("20240102_090000.jpg"):
            time.sleep(0.1)
            raise AuthError("Signed out. Please sign in again.")
        return slow_upload(fh, size, path, **kwargs)

    app.graph.upload = failing_upload
    try:
        status = run_backup(app, app.backup.start_folders)
        pump(0.5)
        status = app.backup.status
    finally:
        app.graph.upload = real_upload
    check("a sign-in problem in one upload stops the others and keeps its "
          "message", status.state == "signed_out" and "sign in" in
          status.message and active[0] == 0, "%s: %s" % (status.state,
                                                         status.message))

    forget_uploads()
    app.graph.upload = slow_upload
    try:
        app.backup.start_folders()
        wait_for(lambda: active[0] >= 2, "uploads under way")
        app.backup.cancel()
        wait_for(lambda: active[0] == 0 and not app.backup.status.running,
                 "the stop")
        pump(0.3)
        status = app.backup.status
    finally:
        app.graph.upload = real_upload
    check("Stop ends a run with several uploads under way",
          status.state == "idle" and status.message == "Backup stopped.",
          "%s: %s" % (status.state, status.message))
    forget_uploads()
    status = run_backup(app, app.backup.start_folders)
    check("and the next run picks up what was left",
          status.uploaded == 4, status.message)

    # A folder sent to a OneDrive folder of its own.
    app.open_device_folders()
    wait_for(lambda: app.device_folders.rows and
             not app.device_folders.progress.active, "the device folders")
    camera_folder = folders["Camera"]
    check("a ticked folder says where it goes by default",
          app.device_folders.destination_of(camera_folder) ==
          "/Pictures/OnePhoto Backup/Camera")
    app.device_folders.choose_destination(camera_folder)
    wait_for(lambda: app.manager.current == "picker" and
             not app.picker.progress.active, "the destination picker")
    check("the picker offers to send that folder there",
          "Camera" in app.picker.use_button.text, app.picker.use_button.text)
    app.picker.stack.append({"id": "x", "name": "Camera Roll",
                             "path": "/Camera Roll"})
    app.picker._choose()
    pump(0.3)
    check("choosing a destination saves it and returns to the folder list",
          app.prefs.backup_dest(camera_folder.id) == "/Camera Roll" and
          app.manager.current == "devicefolders", app.manager.current)
    row = next(r for r in app.device_folders.rows
               if r.folder.id == camera_folder.id)
    check("the folder's row shows its new destination",
          "/Camera Roll" in row.dest_label.text, row.dest_label.text)
    status = run_backup(app, app.backup.start_folders)
    rolled = sorted(p for p in files if p.startswith("/Camera Roll/"))
    check("that folder's files go straight into its own OneDrive folder",
          status.uploaded == 4 and len(rolled) == 4 and
          "/Camera Roll/20240104_070000.jpg" in rolled, str(rolled))
    status = run_backup(app, app.backup.start_folders)
    check("and are not uploaded again next time",
          status.uploaded == 0 and status.total == 0, status.message)
    app.device_folders.clear_destination(camera_folder)
    check("the usual destination can be restored",
          app.prefs.backup_dest(camera_folder.id) == "" and
          "OnePhoto Backup/Camera" in row.dest_label.text)
    status = run_backup(app, app.backup.start_folders)
    check("going back finds the files already in the usual folder",
          status.skipped == 4 and status.uploaded == 0, status.message)
    app.close_device_folders()
    pump(0.3)

    album = os.path.join(fakedrive.WORK, "shared", "Holidays")
    os.makedirs(album, exist_ok=True)
    shared = os.path.join(album, "beach.jpg")
    Image.new("RGB", (30, 30), (10, 200, 10)).save(shared)
    staged = []
    status = run_backup(app, lambda: app.backup.stage_files(
        [shared], on_staged=staged.append))
    check("a shared picture is backed up into its album's folder",
          "/Pictures/OnePhoto Backup/Holidays/beach.jpg" in files,
          str(sorted(files)))
    check("and leaves the outbox empty",
          app.backup.pending_shared() == 0 and staged == [1])

    blocked = os.path.join(album, "blocked.jpg")
    Image.new("RGB", (31, 31)).save(blocked)
    app.graph.session.fail_paths.add(
        "/Pictures/OnePhoto Backup/Holidays/blocked.jpg")
    import onephoto.graph as graph_module
    sleep = graph_module.time.sleep
    graph_module.time.sleep = lambda _s: None
    try:
        run_backup(app, lambda: app.backup.stage_files([blocked]))
    finally:
        graph_module.time.sleep = sleep
    check("an item that fails to upload stays in the outbox for next time",
          app.backup.pending_shared() == 1)
    app.graph.session.fail_paths.clear()
    run_backup(app, app.backup.kick)
    check("and goes up once OneDrive accepts it",
          app.backup.pending_shared() == 0 and
          "/Pictures/OnePhoto Backup/Holidays/blocked.jpg" in files)
    app.close_settings_screen()
    pump(0.3)


def test_scopes(app):
    print("\nsign-in scopes")
    import json
    from onephoto.auth import Authenticator, _scope_names
    check("granted scopes are read from either spelling",
          _scope_names("https://graph.microsoft.com/Files.Read.All "
                       "Files.ReadWrite openid") ==
          ["Files.Read.All", "Files.ReadWrite", "openid"])
    path = os.path.join(fakedrive.WORK, "legacy-token.json")
    with open(path, "w") as fh:
        json.dump({"client_id": "cid", "refresh_token": "r",
                   "access_token": "a", "expires_at": 0}, fh)
    legacy = Authenticator("cid", token_path=path)
    check("a token from before backup existed is treated as read-only",
          legacy.signed_in and not legacy.can_write)
    check("and refreshes with only what it was granted",
          legacy._refresh_scopes() == "offline_access Files.Read.All "
                                      "User.Read", legacy._refresh_scopes())
    legacy._absorb({"access_token": "b", "expires_in": 3600,
                    "scope": "Files.Read.All Files.ReadWrite User.Read "
                             "offline_access"})
    again = Authenticator("cid", token_path=path)
    check("an approved upgrade is remembered across restarts",
          again.can_write)


def test_android_build(app):
    print("\nandroid build files")
    spec = importlib.util.spec_from_file_location(
        "p4a_hook", os.path.join(ROOT_DIR, "tools", "android", "p4a_hook.py"))
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    dist = os.path.join(fakedrive.WORK, "dist")
    os.makedirs(os.path.join(dist, "src", "main"), exist_ok=True)
    rendered = os.path.join(
        ROOT_DIR, ".buildozer", "android", "platform",
        "build-arm64-v8a_armeabi-v7a", "dists", "onephoto", "src", "main",
        "AndroidManifest.xml")
    manifest = os.path.join(dist, "src", "main", "AndroidManifest.xml")
    if os.path.exists(rendered):
        shutil.copyfile(rendered, manifest)
    else:
        with open(manifest, "w") as fh:
            fh.write('<manifest xmlns:android="http://schemas.android.com/'
                     'apk/res/android"><application></application>'
                     '</manifest>')
    here = os.getcwd()
    os.chdir(dist)
    try:
        hook.after_apk_build(None)
        hook.after_apk_build(None)
    finally:
        os.chdir(here)
    spec_text = open(os.path.join(ROOT_DIR, "buildozer.spec")).read()
    requirements = next(line for line in spec_text.splitlines()
                        if line.startswith("requirements"))
    check("the build includes SQLite, which the drive index is stored in",
          "sqlite3" in requirements.split("=", 1)[1].split(","))
    text = open(manifest).read()
    check("the hook adds the FileProvider exactly once",
          text.count("androidx.core.content.FileProvider") == 1)
    application = ET.fromstring(text.encode("utf-8")).find("application")
    check("and opts in to Android's back callback, exactly once, so back "
          "swipes reach the app", text.count(
              "enableOnBackInvokedCallback") == 1 and application.get(
              "{http://schemas.android.com/apk/res/android}"
              "enableOnBackInvokedCallback") == "true")
    ET.fromstring(text.encode("utf-8"))
    check("the patched manifest is still well-formed XML", True)
    paths = os.path.join(dist, "src", "main", "res", "xml",
                         "onephoto_file_paths.xml")
    from onephoto import droid
    check("the provider serves the originals folder the app shares from",
          'path="%s/"' % droid.SHARED_CACHE_DIR in open(paths).read())
    filters = open(os.path.join(ROOT_DIR, "tools", "android",
                                "intent_filters.xml")).read()
    root = ET.fromstring(
        '<activity xmlns:android="http://schemas.android.com/apk/res/'
        'android">%s</activity>' % filters)
    actions = [a.get("{http://schemas.android.com/apk/res/android}name")
               for a in root.iter("action")]
    check("the share sheet filters accept single and multiple pictures",
          actions == ["android.intent.action.SEND",
                      "android.intent.action.SEND_MULTIPLE"], str(actions))


def press_back():
    """The Android back key, through Kivy's real dispatch.

    Going through Window.dispatch matters: Kivy's App listens for the key
    too, ahead of OnePhoto's own handler.  Returns True if something
    consumed it; if nothing does, Android sends the app to the background.
    """
    consumed = Window.dispatch("on_keyboard", 27, 41, None, [])
    pump(0.35)                       # let slide transitions finish
    return bool(consumed)


def open_sheets():
    from onephoto.ui.base import BottomSheet
    return [c for c in Window.children if isinstance(c, BottomSheet)]


def test_backup_screen(app):
    print("\nbackup screen")
    from onephoto import backup as B
    from onephoto.graph import GraphClient
    from onephoto import theme as T
    from onephoto.ui.backupscreen import speed_text, time_left_text

    # Progress inside a piece, not just once per piece.
    client = GraphClient(fakedrive.FakeAuth())
    http = fakedrive.FakeHTTP()
    client.session = client.upload_http = http
    seen = []
    data = os.urandom(300000)
    try:
        client.upload(io.BytesIO(data), len(data), "/p/one.jpg",
                      progress=lambda sent, total: seen.append(sent))
    finally:
        client.shutdown()
    check("an upload reports progress as its bytes go out",
          len(seen) > 10 and seen[-1] == len(data) and seen == sorted(seen),
          "%d reports" % len(seen))

    browser = app.browser
    app.manager.current = "browser"
    pump(0.2)
    browser.backup_button.dispatch("on_release")
    pump(0.4)
    check("the main screen's upload button opens the Backup screen",
          app.manager.current == "backup")
    check("back returns to the main screen",
          press_back() and app.manager.current == "browser")

    # A run with slow uploads, to watch it in flight.
    files = app.graph.session.files
    for path in [p for p in files if "/Camera/" in p]:
        files.pop(path, None)
    app.backup.record["done"] = {}
    real_upload = app.graph.upload
    release = threading.Event()

    def slow_upload(fh, size, path, **kwargs):
        progress = kwargs.get("progress")
        time.sleep(0.15)
        if progress:
            progress(size // 2, size)        # half way, then wait
        release.wait(5)
        return real_upload(fh, size, path, **kwargs)

    app.open_backup_screen()
    pump(0.4)
    screen = app.backup_screen
    app.graph.upload = slow_upload
    try:
        app.backup.start_folders()
        wait_for(lambda: len(screen.status.files) == 3 and all(
            f.sent for f in screen.status.files), "three uploads half way")
        pump(0.4)
        status = screen.status
        rows = list(screen._rows.values())
        check("each file going up has its own row and progress bar",
              len(rows) == 3 and all(0.4 < r.bar.value < 0.6 for r in rows)
              and all(" of " in r.detail.text for r in rows),
              str([r.detail.text for r in rows]))
        check("with its own upload speed",
              all("/s" in r.detail.text for r in rows),
              str([r.detail.text for r in rows]))
        check("the run shows bytes done and the overall speed",
              status.bytes_total > 0 and 0 < status.bytes_done <
              status.bytes_total and status.speed > 0 and
              "/s" in screen.rate.text and "of" in screen.amounts.text,
              "%s | %s" % (screen.amounts.text, screen.rate.text))
        check("and how many are still waiting",
              "1 more file waiting" in screen.waiting.text,
              screen.waiting.text)
        check("the main screen's upload button turns blue meanwhile",
              tuple(browser.backup_button.color) == tuple(T.ACCENT))
        check("while running, the button stops the backup",
              screen.action.text == "Stop")
    finally:
        release.set()
        wait_for(lambda: not app.backup.status.running, "the run")
        app.graph.upload = real_upload
    pump(0.4)
    recent = screen.status.recent
    finished_rows = screen.recent_card.children
    check("finished files are listed, newest first, with how long they took",
          len(recent) >= 4 and recent[0].outcome == B.UPLOADED and
          recent[0].seconds > 0 and finished_rows and
          " in " in finished_rows[-1].detail.text,
          finished_rows[-1].detail.text if finished_rows else "")
    check("no rows are left for uploads under way",
          not screen._rows and screen.action.text == "Back up now" and
          tuple(browser.backup_button.color) == tuple(T.TEXT_DIM))

    screen.app.open_device_folders()
    pump(0.4)
    app.close_device_folders()
    pump(0.4)
    check("Folders from the Backup screen comes back to it",
          app.manager.current == "backup", app.manager.current)
    press_back()
    pump(0.3)

    app.open_settings_screen()
    pump(0.3)
    app.settings_screen.backup_screen_row.dispatch("on_release")
    pump(0.4)
    check("Settings opens it too, and back returns to Settings",
          app.manager.current == "backup" and press_back() and
          app.manager.current == "settings")
    app.close_settings_screen()
    pump(0.3)
    check("speeds and time left read naturally",
          speed_text(2.5 * 1048576) == "2.5 MB/s" and
          time_left_text(30) == "under a minute left" and
          time_left_text(600) == "about 10 minutes left" and
          time_left_text(5400) == "about 1 h 30 min left",
          "%s | %s" % (speed_text(2.5 * 1048576), time_left_text(5400)))


def test_perf_log(app):
    print("\nperformance log")
    from onephoto import perf
    log = perf.log
    log.clear()
    check("the performance log is off by default and records nothing",
          app.prefs.get("perf_log") is False and not log.enabled and
          log.size() == 0)

    app.open_settings_screen()
    pump(0.3)
    app.settings_screen._flip_perf()
    check("Settings switches it on and remembers that",
          log.enabled and app.prefs.get("perf_log") is True and
          "log.start" in open(log.path).read())
    app.close_settings_screen()
    pump(0.3)

    browser = open_grid(app)
    browser.set_mode(VIEW_FOLDERS)
    pump(0.2)
    browser.set_mode(VIEW_PHOTOS)
    pump(0.6)
    log.flush()
    text = open(log.path).read()
    loads = [line for line in text.splitlines() if " folder.loaded " in line]
    check("each folder load is timed, with its size, source and requests",
          loads and all(k in loads[-1] for k in
                        ("ms=", "folders=4", "files=3", "source=network",
                         "requests=", "mode=photos")), loads[-1:])
    check("view switches and subfolder counts are timed too",
          " view.switch " in text and " folder.counted " in text)
    check("frequent things go into summaries: frames and requests",
          " frames n=" in text and "summary request." in text)
    names = ["Pictures", "Tokyo", "Iceland", "Sample Account",
             "sample@example.com", ".jpg", "graph.microsoft.com"]
    check("the log holds no file, folder or account names, nor addresses",
          not [n for n in names if n in text],
          str([n for n in names if n in text]))

    app.on_pause()
    app.on_resume()
    log._frames = [0, 0, 0.0]
    log._frame(25.0)                     # the time spent away
    log._frame(0.016)
    lines = open(log.path).read()
    check("pauses and resumes are logged, and time away is not a slow frame",
          " app.pause " in lines and " app.resume " in lines and
          log._frames == [1, 0, 0.016], str(log._frames))

    sent = app.settings_screen.perf_copy()
    check("Send copies the log where other apps may read it",
          sent and sent.startswith(app.originals.root) and
          open(sent).read() == open(log.path).read())

    saved_max = perf.MAX_BYTES
    perf.MAX_BYTES = 4000
    try:
        for n in range(400):
            log.event("filler", n=n)
        log._written = 10 ** 9
        log.event("filler", n=400)
    finally:
        perf.MAX_BYTES = saved_max
    check("the log trims itself, keeping the newest lines",
          log.size() <= 4000 and "n=400" in open(log.path).read())

    app.open_settings_screen()
    pump(0.3)
    app.settings_screen._flip_perf()
    app.settings_screen._clear_perf()
    check("switching it off stops recording, and Delete removes it",
          not log.enabled and log.size() == 0 and
          app.prefs.get("perf_log") is False)
    app.close_settings_screen()
    pump(0.3)
    log.event("after", n=1)
    check("nothing more is written once it is off", log.size() == 0)


def test_back_key(app):
    print("\nandroid back key")
    from onephoto import droid as droid_module
    from onephoto.ui.settings import PICK_BACKUP
    browser = app.browser
    browser.set_mode(VIEW_FOLDERS)
    browser.stack = [{"id": "Pictures", "name": "Pictures",
                      "path": "/Pictures"},
                     {"id": "2023", "name": "2023", "path": "/Pictures/2023"}]
    browser.refresh()
    wait_for(lambda: not browser.progress.active, "a nested folder")
    app.manager.current = "browser"
    pump(0.3)

    app.open_settings_screen()
    pump(0.35)
    check("back from Settings returns to the main screen, not out of the app",
          press_back() and app.manager.current == "browser" and
          len(browser.stack) == 2,
          "%s, %d deep" % (app.manager.current, len(browser.stack)))

    app.open_settings_screen()
    pump(0.35)
    app.open_picker(PICK_BACKUP)            # starts at the top of the drive
    wait_for(lambda: app.picker.list.data and
             not app.picker.progress.active, "the picker")
    depth = len(app.picker.stack)
    app.picker.on_entry(0)
    wait_for(lambda: len(app.picker.stack) == depth + 1 and
             not app.picker.progress.active, "a picker subfolder")
    check("back in the folder picker goes up one folder",
          press_back() and app.manager.current == "picker" and
          len(app.picker.stack) == depth)
    for _ in range(len(app.picker.stack) - 1):   # bounded: a broken back
        press_back()                             # key must fail, not hang
    check("back from the picker's top returns to Settings",
          press_back() and app.manager.current == "settings",
          app.manager.current)

    app.open_device_folders()
    pump(0.35)
    check("back from the phone-folder list returns to Settings",
          press_back() and app.manager.current == "settings",
          app.manager.current)
    app.settings_screen._choose_sort()
    pump(0.3)
    check("back with a menu open closes just the menu",
          press_back() and not open_sheets() and
          app.manager.current == "settings")
    check("and the next back leaves Settings for the main screen",
          press_back() and app.manager.current == "browser" and
          len(browser.stack) == 2)

    browser.open_menu()
    pump(0.3)
    check("back closes the main menu without navigating",
          press_back() and not open_sheets() and len(browser.stack) == 2)
    check("back in a subfolder goes up one level",
          press_back() and app.manager.current == "browser" and
          len(browser.stack) == 1)

    browser = open_grid(app, "2024")
    browser.on_tile(tile_index(browser, "Iceland"))
    wait_covers(browser, "Iceland")
    first = [d["viewclass"] for d in browser.grid.data].index("PhotoTile")
    browser.on_tile(first + 1)
    check("tapping a picture in the grid opens it in the viewer",
          app.manager.current == "viewer")
    wait_for(lambda: app.viewer.pager.items, "the viewer")
    pump(0.3)
    centre = app.viewer.pager.panes[1]
    centre.toggle_zoom(centre.center)
    check("back in a zoomed picture zooms out first",
          press_back() and app.manager.current == "viewer" and
          not centre.zoomed)
    app.actions.wallpaper_menu(app.viewer.current_item)    # desktop: toast
    check("back closes the viewer and stays in the folder",
          press_back() and app.manager.current == "browser" and
          browser.current["name"] == "Iceland",
          "%s %s" % (app.manager.current, browser.current))
    check("back from a folder returns to the one above",
          press_back() and browser.current["name"] == "2024")
    check("back on the first screen lets Android put the app away",
          not press_back() and app.manager.current == "browser")

    app.request_write_access()
    pump(0.3)
    check("back on \"approve backup\" means Not now and returns",
          press_back() and app.manager.current == "browser" and
          not app.login.upgrading, app.manager.current)
    app._access_declined = False
    app.manager.current = "login"
    pump(0.3)
    check("back on the real sign-in screen leaves the app",
          not press_back() and app.manager.current == "login")
    app.manager.current = "browser"
    pump(0.3)

    Window.dispatch("on_keyboard", 282, 58, None, [])       # F1
    pump(0.3)
    from kivy.uix.settings import Settings as KivySettings
    check("F1 does not open Kivy's own settings panel",
          app.manager.current == "browser" and
          not any(isinstance(c, KivySettings) for c in Window.children))

    # Pictures open and close at once, with no slide.
    browser = open_grid(app, "Iceland")
    first = [d["viewclass"] for d in browser.grid.data].index("PhotoTile")
    browser.on_tile(first)
    pump(0.02)                                   # one frame
    opened = (app.manager.current, [c.name for c in app.manager.children],
              app.manager.transition.is_active)
    press_back()
    pump(0.02)
    closed = (app.manager.current, [c.name for c in app.manager.children],
              app.manager.transition.is_active)
    check("a picture opens and closes instantly, without a slide",
          opened == ("viewer", ["viewer"], False) and
          closed == ("browser", ["browser"], False),
          "%s %s" % (opened, closed))

    # A screen left again before its slide finished (the touch that starts
    # a back swipe can open one; the back lands mid-slide).
    app.open_backup_screen()
    pump(0.05)                                   # mid-slide
    sliding = app.manager.transition.is_active
    press_back()
    pump(0.6)
    shown = [c for c in app.manager.children]
    check("going back while a screen is still sliding in leaves the right "
          "screen showing", sliding and app.manager.current == "browser" and
          shown == [app.browser] and not app.manager.transition.is_active,
          "sliding=%s current=%s shown=%s" % (
              sliding, app.manager.current, [c.name for c in shown]))
    app.open_settings_screen()
    app.close_settings_screen()
    app.open_settings_screen()
    pump(0.6)
    check("and so does switching several times within one slide",
          [c.name for c in app.manager.children] == ["settings"])
    app.close_settings_screen()
    pump(0.6)

    # The touch that begins a back swipe arrives as a tap first.
    class EdgeTouch:
        def __init__(self, x):
            self.x, self.y = x, 400

    def photos_in(folder_parent, folder):
        browser = open_grid(app, folder_parent)
        browser.on_tile(tile_index(browser, folder))
        wait_covers(browser, folder)
        return browser, [d["viewclass"] for d in
                         browser.grid.data].index("PhotoTile")

    check("off Android there is no gesture edge zone",
          app.edge_zone == (0, 0) and droid_module.gesture_edges() is None)
    app.edge_zone = (30, 30)
    try:
        browser, first = photos_in("2024", "Iceland")
        app._note_touch(None, EdgeTouch(10))     # the swipe's first touch
        browser.on_tile(first)                   # ...cancelled into a tap
        pump(0.05)
        app._back_at = 0
        app.on_back_gesture()                    # ...then the back itself
        wait_covers(browser, "2024")
        pump(0.5)                                # let the slides finish
        check("a back swipe whose first touch opened a picture goes back "
              "from where the swipe began", app.manager.current == "browser"
              and browser.current["name"] == "2024" and
              [c.name for c in app.manager.children] == ["browser"],
              "%s %s" % (app.manager.current, browser.current["name"]))

        browser, first = photos_in("2024", "Iceland")
        app._note_touch(None, EdgeTouch(200))    # an ordinary tap
        browser.on_tile(first)
        pump(0.4)
        app._back_at = 0
        app.on_back_gesture()
        pump(0.4)
        check("a tap away from the edges then back just closes the picture",
              app.manager.current == "browser" and
              browser.current["name"] == "Iceland", browser.current["name"])

        app._note_touch(None, EdgeTouch(Window.width - 5))  # right edge
        app._back_at = 0
        app.on_back_gesture()
        wait_covers(browser, "2024")
        check("an edge touch that opened nothing is an ordinary back",
              browser.current["name"] == "2024", browser.current["name"])

        browser, first = photos_in("2024", "Iceland")
        app._note_touch(None, EdgeTouch(10))
        browser.on_tile(first)
        pump(0.4)
        app._edge_touch = (app._edge_touch[0] - 5, app._edge_touch[1])
        app._back_at = 0
        app.on_back_gesture()
        pump(0.4)
        check("an edge touch from a while ago is left alone",
              app.manager.current == "browser" and
              browser.current["name"] == "Iceland", browser.current["name"])
    finally:
        app.edge_zone = (0, 0)
        app._edge_touch = None

    # Android 13+ back swipes come through a callback, not the back key.
    import main as main_module
    from onephoto import droid
    check("off Android, no back callback is registered",
          droid.bind_back(lambda: None) is False)
    moved = []
    real_move = droid.move_to_back
    droid.move_to_back = lambda: moved.append(1) or True
    try:
        browser = open_grid(app, "2024")
        browser.on_tile(tile_index(browser, "Iceland"))
        wait_covers(browser, "Iceland")
        app._back_at = 0
        app.on_back_gesture()
        wait_covers(browser, "2024 again")
        check("a back swipe in Photos view goes up a folder",
              browser.current["name"] == "2024" and not moved and
              app.manager.current == "browser", browser.current["name"])
        app._back_at = 0
        app.on_back_gesture()
        pump(0.2)
        check("and at the top puts the app in the background itself, "
              "rather than letting Android end it", moved == [1] and
              app.manager.current == "browser")

        browser.on_tile(tile_index(browser, "Iceland"))
        wait_covers(browser, "Iceland")
        browser.stack.insert(0, {"id": "Pictures", "name": "Pictures",
                                 "path": "/Pictures"})
        app._back_at = 0
        app.on_back_gesture()
        doubled = press_back()               # the same swipe, as a key
        pump(0.3)
        check("one swipe arriving both as the callback and as the back key "
              "counts once", doubled and browser.current["name"] == "2024",
              browser.current["name"])
        app.on_back_gesture()
        app.on_back_gesture()
        pump(0.3)
        check("while two swipes are two steps",
              len(moved) == 2 and browser.current["name"] == "Pictures",
              "%s %d" % (browser.current["name"], len(moved)))
    finally:
        droid.move_to_back = real_move
    check("doubles are told apart within half a second",
          main_module.BACK_DEDUPE_SECONDS == 0.5)


def main():
    app = TestApp()

    def script(_dt):
        try:
            test_first_run(app)
            test_sign_in_authority(app)
            test_client_id(app)
            test_tally(app)
            test_photo_mode(app)
            test_folder_mode(app)
            test_startup_folder(app)
            test_cache(app)
            test_sorting(app)
            test_hidden_albums(app)
            test_listing_cache(app)
            test_drive_index(app)
            test_viewer(app)
            test_downloads(app)
            test_uploads(app)
            test_backup(app)
            test_scopes(app)
            test_android_build(app)
            test_backup_screen(app)
            test_perf_log(app)
            test_back_key(app)
        except Exception as exc:                       # noqa: BLE001
            import traceback
            traceback.print_exc()
            check("test run completed", False, str(exc))
        failed = [c for c in CHECKS if not c[1]]
        print("\n%d checks, %d failed" % (len(CHECKS), len(failed)))
        app.stop()
        sys.exit(1 if failed else 0)

    Clock.schedule_once(script, 0.6)
    app.run()


if __name__ == "__main__":
    main()
