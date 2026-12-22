# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""An offline stand-in for OneDrive, shared by the preview and self-test.

It subclasses the real GraphClient and ImageCache and replaces only the
network seams -- listing children, fetching bytes and the HTTP session -- so
folder listings, listing caches, uploads, downloads, layout and rendering all
run the real code paths.
"""

import os
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

from onephoto import perf
from onephoto.cache import ImageCache
from onephoto.graph import DriveItem, GraphClient, GraphError

WORK = tempfile.mkdtemp(prefix="onephoto-fake-")

PALETTES = [
    ((32, 58, 96), (120, 180, 220)), ((92, 42, 60), (232, 168, 130)),
    ((28, 84, 68), (168, 224, 150)), ((70, 52, 110), (206, 160, 240)),
    ((104, 74, 26), (240, 210, 130)), ((26, 62, 82), (150, 214, 232)),
]

# folder -> subfolders
TREE = {
    "Pictures": ["2024", "2023", "Screenshots", "Wallpapers"],
    "2024": ["Iceland", "Tokyo", "Studio"],
    "2023": ["Wedding", "Garden"],
    "Iceland": ["Reykjavik", "Vestrahorn"],
    "Tokyo": [], "Studio": [], "Wedding": [], "Garden": [],
    "Screenshots": [], "Wallpapers": [], "Reykjavik": [], "Vestrahorn": [],
}
# folder -> number of pictures sitting directly inside it
PHOTO_COUNTS = {"Pictures": 3, "2024": 0, "2023": 2, "Iceland": 6, "Tokyo": 21,
                "Studio": 9, "Wedding": 14, "Garden": 5, "Screenshots": 11,
                "Wallpapers": 7, "Reykjavik": 12, "Vestrahorn": 8}


def build_sample(with_images=True):
    """Return (children by folder id, item id -> local JPEG path)."""
    children = {}
    sources = {}
    counter = [0]

    def make_image(item_id, seed):
        if not with_images:
            return
        from PIL import Image, ImageDraw
        top, bottom = PALETTES[seed % len(PALETTES)]
        width, height = (900, 640) if seed % 3 else (640, 900)
        image = Image.new("RGB", (width, height))
        draw = ImageDraw.Draw(image)
        for y in range(height):
            ratio = y / float(height - 1)
            draw.line([(0, y), (width, y)],
                      fill=tuple(int(top[i] + (bottom[i] - top[i]) * ratio)
                                 for i in range(3)))
        for ring in range(4):
            inset = 60 + ring * 55 + (seed % 5) * 12
            draw.ellipse([inset, inset, width - inset, height - inset],
                         outline=(255, 255, 255), width=6)
        path = os.path.join(WORK, "%s.jpg" % item_id)
        image.save(path, "JPEG", quality=88)
        sources[item_id] = path

    def add_folder(name, parent_path):
        raw = {"id": name, "name": name,
               "folder": {"childCount": len(TREE.get(name, [])) +
                          PHOTO_COUNTS.get(name, 0)},
               "parentReference": {"path": "/drive/root:%s" % parent_path}}
        kids = []
        here = "%s/%s" % (parent_path.rstrip("/"), name)
        for sub in TREE.get(name, []):
            kids.append(add_folder(sub, here))
        for index in range(PHOTO_COUNTS.get(name, 0)):
            counter[0] += 1
            photo_id = "img%03d" % counter[0]
            make_image(photo_id, counter[0])
            kids.append({
                "id": photo_id,
                "name": "%s-%04d.jpg" % (name.lower(), index + 1),
                "size": 2_400_000 + index * 91_000,
                "file": {"mimeType": "image/jpeg"}, "image": {"width": 900},
                "lastModifiedDateTime": "2024-06-0%dT10:00:00Z"
                                        % (index % 9 + 1),
                "parentReference": {"path": "/drive/root:%s" % here}})
        children[name] = kids
        return raw

    root_kids = [add_folder("Pictures", "/")]
    root_kids.append({"id": "Documents", "name": "Documents",
                      "folder": {"childCount": 1},
                      "parentReference": {"path": "/drive/root:"}})
    children["Documents"] = [
        {"id": "doc1", "name": "Notes.txt", "size": 8100,
         "file": {"mimeType": "text/plain"},
         "parentReference": {"path": "/drive/root:/Documents"}}]
    for index in range(2):
        counter[0] += 1
        photo_id = "img%03d" % counter[0]
        make_image(photo_id, counter[0])
        root_kids.append({
            "id": photo_id, "name": "onedrive-%d.jpg" % (index + 1),
            "size": 1_800_000, "file": {"mimeType": "image/jpeg"},
            "image": {"width": 900},
            "parentReference": {"path": "/drive/root:"}})
    children["root"] = root_kids
    return children, sources


class FakeResponse:
    def __init__(self, status, payload=None, body=b"", headers=None):
        self.status_code = status
        self._payload = payload
        self._body = body
        self.headers = dict(headers or {})
        if body:
            self.headers.setdefault("Content-Length", str(len(body)))

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload

    def iter_content(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]

    def close(self):
        pass


class FakeHTTP:
    """Stands in for requests.Session on the Graph and upload hosts.

    Serves item lookups by path, upload sessions (checking every
    Content-Range the way OneDrive does) and file contents for downloads.
    """

    def __init__(self, sources=None):
        self.files = {}              # drive path -> bytes
        self.meta = {}               # drive path -> upload item properties
        self.sources = sources or {} # item id -> local file for downloads
        self.sessions = {}
        self.ranges = []             # every Content-Range received
        self.fail_paths = set()      # uploads to these paths answer 500
        self.drive = None            # a FakeGraph: serves changes to it
        self.changes = []            # (method, url) of each change asked
        self._lock = threading.Lock()
        self._next = 0

    @staticmethod
    def _drive_path(url):
        tail = url.split("/me/drive/root:", 1)[1]
        return unquote(tail.split(":", 1)[0])

    def request(self, method, url, headers=None, params=None, json=None,
                timeout=None, **_kwargs):
        if "/me/drive/root:" in url and url.endswith(":/createUploadSession"):
            path = self._drive_path(url)
            with self._lock:
                self._next += 1
                sid = str(self._next)
                self.sessions[sid] = {"path": path, "data": bytearray(),
                                      "item": (json or {}).get("item", {})}
            return FakeResponse(200, {"uploadUrl": "fake://upload/" + sid})
        if "/me/drive/root:" in url and method == "GET":
            path = self._drive_path(url)
            with self._lock:
                data = self.files.get(path)
            if data is None:
                return FakeResponse(404, {"error": {"code": "itemNotFound"}})
            return FakeResponse(200, _item_json(path, data))
        if method == "GET" and "/items/" in url and url.endswith("/content"):
            item_id = url.split("/items/", 1)[1].split("/", 1)[0]
            source = self.sources.get(item_id)
            if not source:
                return FakeResponse(404, {"error": {"code": "itemNotFound"}})
            with open(source, "rb") as fh:
                return FakeResponse(200, body=fh.read())
        if self.drive is not None and "/me/drive/" in url:
            answer = self.drive.change(method, url, json or {})
            if answer is not None:
                self.changes.append((method, url))
                return answer
        return FakeResponse(400, {"error": {"message": "fake: %s %s"
                                            % (method, url)}})

    def put(self, url, data=None, headers=None, timeout=None):
        if hasattr(data, "read"):
            # As requests would: read the body a block at a time.
            blocks = []
            while True:
                block = data.read(16384)
                if not block:
                    break
                blocks.append(block)
            data = b"".join(blocks)
        sid = url.rsplit("/", 1)[1]
        with self._lock:
            session = self.sessions.get(sid)
        if session is None:
            return FakeResponse(404, {"error": {"code": "itemNotFound"}})
        if session["path"] in self.fail_paths:
            return FakeResponse(500, {"error": {"code": "generalException"}})
        content_range = headers["Content-Range"]
        self.ranges.append(content_range)
        spec, total = content_range.split(" ", 1)[1].split("/")
        start, end = (int(n) for n in spec.split("-"))
        if start != len(session["data"]) or end - start + 1 != len(data):
            return FakeResponse(416, {"error": {"code": "invalidRange"}})
        session["data"] += data
        if len(session["data"]) < int(total):
            return FakeResponse(202, {"nextExpectedRanges":
                                      ["%d-" % len(session["data"])]})
        path = session["path"]
        with self._lock:
            if path in self.files and session["item"].get(
                    "@microsoft.graph.conflictBehavior") == "rename":
                stem, ext = os.path.splitext(path)
                counter = 1
                while "%s %d%s" % (stem, counter, ext) in self.files:
                    counter += 1
                path = "%s %d%s" % (stem, counter, ext)
            self.files[path] = bytes(session["data"])
            self.meta[path] = session["item"]
            self.sessions.pop(sid, None)
        return FakeResponse(201, _item_json(path, self.files[path]))

    def get(self, url, timeout=None, allow_redirects=True):
        """What an upload session has so far, or how a copy is doing."""
        if url.startswith("fake://copy/"):
            return FakeResponse(200, {"status": "completed"})
        with self._lock:
            session = self.sessions.get(url.rsplit("/", 1)[1])
        if session is None:
            return FakeResponse(404, {"error": {"code": "itemNotFound"}})
        return FakeResponse(200, {"nextExpectedRanges":
                                  ["%d-" % len(session["data"])]})

    def delete(self, url, timeout=None):
        self.sessions.pop(url.rsplit("/", 1)[1], None)
        return FakeResponse(204)


def _item_json(path, data):
    return {"id": "up-" + path, "name": path.rsplit("/", 1)[-1],
            "size": len(data), "file": {"mimeType": "image/jpeg"}}


class FakeGraph(GraphClient):
    """The real client with its HTTP listing swapped for the sample tree."""

    def __init__(self, children, latency=0.02, listings=None, sources=None):
        self.auth = None
        self.listings = listings
        self.session = FakeHTTP(sources)
        self.session.drive = self
        self.upload_http = self.session
        self.latency = latency
        self.children = children
        self.calls = []
        self.offline = False
        self.pool = ThreadPoolExecutor(max_workers=4)
        self._listed_at = {}
        self.index = None
        self._force_index_check = False
        self._big_pages = True
        # The change feed: every change made through add_item, remove_item
        # or move_item is logged with a version, and a deltaLink names the
        # version it was handed out at.
        self.delta_calls = []
        self.delta_log = []
        self.delta_version = 0
        self.delta_page_size = 7
        self.delta_expired = False       # the next deltaLink answers 410
        self.delta_fail_after = None     # first sync fails after N pages
        self._snapshot = None

    def headers(self):
        return {}

    def _fetch_children(self, item_id, select=None, cancel=None):
        self.calls.append(item_id)
        started = time.time()
        if self.latency:
            time.sleep(self.latency)
        if self.offline:
            perf.log.request("children", time.time() - started)
            raise GraphError("Network error: offline")
        perf.log.request("children", time.time() - started, 200)
        return ([DriveItem(raw) for raw in self.children.get(item_id, [])],
                True)

    # -- the change feed ---------------------------------------------------
    ROOT = "root-id"                 # the drive root's (opaque) item id

    def _parent_of(self, item_id):
        for folder_id, kids in self.children.items():
            if any(kid["id"] == item_id for kid in kids):
                return folder_id
        return None

    def _with_parent(self, raw, folder_id):
        raw = dict(raw)
        reference = dict(raw.get("parentReference") or {})
        reference["id"] = self.ROOT if folder_id == "root" else folder_id
        raw["parentReference"] = reference
        return raw

    def _all_items(self):
        items = [{"id": self.ROOT, "name": "root", "root": {},
                  "folder": {"childCount": len(self.children["root"])}}]
        pending = ["root"]
        while pending:
            folder_id = pending.pop(0)
            for kid in self.children.get(folder_id, []):
                items.append(self._with_parent(kid, folder_id))
                if kid.get("folder") is not None:
                    pending.append(kid["id"])
        return items

    def delta_page(self, url=None):
        self.delta_calls.append(url)
        perf.log.request("delta", 0, 200)
        if self.latency:
            time.sleep(self.latency)
        if self.offline:
            raise GraphError("Network error: offline")
        size = self.delta_page_size
        if url is None or url.startswith("fake-next:"):
            offset = 0 if url is None else int(url.split(":")[1])
            if url is None or self._snapshot is None:
                self._snapshot = (self._all_items(), self.delta_version)
            items, version = self._snapshot
            if self.delta_fail_after is not None and \
                    offset >= self.delta_fail_after * size:
                raise GraphError("Network error: dropped")
            page = items[offset:offset + size]
            if offset + size < len(items):
                return {"value": page,
                        "@odata.nextLink": "fake-next:%d" % (offset + size)}
            return {"value": page,
                    "@odata.deltaLink": "fake-delta:%d" % version}
        if self.delta_expired:
            error = GraphError("Resync required.")
            error.status = 410
            raise error
        since = int(url.split(":")[1])
        return {"value": [raw for version, raw in self.delta_log
                          if version > since],
                "@odata.deltaLink": "fake-delta:%d" % self.delta_version}

    def _log(self, raw):
        self.delta_version += 1
        self.delta_log.append((self.delta_version, raw))

    def add_item(self, folder_id, raw):
        self.children.setdefault(folder_id, []).append(raw)
        if raw.get("folder") is not None:
            self.children.setdefault(raw["id"], [])
        self._log(self._with_parent(raw, folder_id))

    def remove_item(self, item_id):
        folder_id = self._parent_of(item_id)
        self.children[folder_id] = [k for k in self.children[folder_id]
                                    if k["id"] != item_id]
        self._log({"id": item_id, "deleted": {}})

    def move_item(self, item_id, new_folder_id):
        folder_id = self._parent_of(item_id)
        raw = next(k for k in self.children[folder_id] if k["id"] == item_id)
        self.children[folder_id] = [k for k in self.children[folder_id]
                                    if k["id"] != item_id]
        self.children[new_folder_id].append(raw)
        self._log(self._with_parent(raw, new_folder_id))

    def get_item(self, item_id):
        if item_id in ("root", self.ROOT):
            return DriveItem({"id": self.ROOT, "name": "root", "root": {},
                              "folder": {}})
        found = self._find(item_id)
        if found is not None:
            return DriveItem(found[1])
        return DriveItem({"id": item_id, "name": item_id,
                          "folder": {"childCount": 0},
                          "parentReference": {"path": "/drive/root:"}})

    # -- changes, as Graph answers them ------------------------------------
    def _find(self, item_id):
        for folder_id, kids in self.children.items():
            for kid in kids:
                if kid["id"] == item_id:
                    return folder_id, kid
        return None

    def change(self, method, url, body):
        tail = url.split("/me/drive/", 1)[1]
        if tail.startswith("items/"):
            item_id, _, what = tail[6:].partition("/")
        elif tail.startswith("root"):
            item_id, _, what = tail.partition("/")
        else:
            return None
        taken = FakeResponse(409, {"error": {"code": "nameAlreadyExists"}})
        if method == "POST" and what == "children":
            kids = self.children.setdefault(item_id, [])
            if any(k["name"].lower() == body["name"].lower() for k in kids):
                return taken
            raw = {"id": "new-%d" % (self.delta_version + 1),
                   "name": body["name"], "folder": {"childCount": 0}}
            self.add_item(item_id, raw)
            return FakeResponse(201, dict(raw))
        found = self._find(item_id)
        if found is None:
            return FakeResponse(404, {"error": {"code": "itemNotFound"}})
        parent, raw = found
        dest = (body.get("parentReference") or {}).get("id")
        dest = "root" if dest == self.ROOT else dest
        if method == "DELETE" and not what:
            self.remove_item(item_id)
            return FakeResponse(204)
        if method == "PATCH" and not what:
            name = body.get("name", raw["name"])
            where = dest or parent
            if any(k["id"] != item_id and k["name"].lower() == name.lower()
                   for k in self.children.get(where, [])):
                return taken
            raw["name"] = name
            if dest and dest != parent:
                self.children.setdefault(dest, [])
                self.move_item(item_id, dest)
            else:
                self._log(self._with_parent(raw, parent))
            return FakeResponse(200, {"id": item_id, "name": name})
        if method == "POST" and what == "copy":
            new = dict(raw, id="copy-%d" % (self.delta_version + 1),
                       name=body["name"])
            self.add_item(dest, new)
            return FakeResponse(202, headers={
                "Location": "fake://copy/%s" % new["id"]})
        return None

    def me(self):
        return {"name": "Sample Account", "email": "sample@example.com"}

    def drive_usage(self):
        return {"used": 84_300_000_000, "total": 1_099_511_627_776}


class FakeCache(ImageCache):
    """Serves thumbnails from generated JPEGs instead of Graph."""

    def __init__(self, root, sources, **kwargs):
        self.sources = sources
        super().__init__(root, headers_provider=lambda: {}, **kwargs)

    def _download(self, key, url):
        source = self.sources.get(key.split(":")[0])
        if not source:
            return None
        target = self.path_for(key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(source, target)
        self._stored(target, os.path.getsize(target))
        perf.log.request(self.perf_kind, 0, 200)
        return target


class FakeAuth:
    client_id = "preview"
    signed_in = True
    account = {}

    def __init__(self, can_write=True):
        self.granted = (["Files.Read.All", "Files.ReadWrite", "User.Read"]
                        if can_write else ["Files.Read.All", "User.Read"])

    @property
    def can_write(self):
        return "Files.ReadWrite" in self.granted

    def access_token(self, force_refresh=False):
        return "preview-token"

    def reload(self):
        pass

    def sign_out(self):
        self.signed_in = False
