# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Microsoft Graph client covering the slice of OneDrive this app needs.

Thumbnails and originals are fetched straight from the Graph *content*
endpoints (``/thumbnails/0/{size}/content``) rather than from the
pre-authenticated URLs returned by ``$expand=thumbnails``.  That keeps
listings small and means a URL never goes stale -- the downloader simply
attaches the current bearer token.

Every complete folder listing is also handed to an optional
:class:`~onephoto.cache.ListingCache`, so a screen can paint what it saw last
time straight away and revalidate in the background.
"""

import mimetypes
import os
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote

import requests

from . import media, perf
from .auth import AuthError
from .sorting import item_date, natural_key, pick_cover

GRAPH = "https://graph.microsoft.com/v1.0"
ROOT_ID = "root"

# Fields needed to render a row or a tile.  Keeping the projection tight
# matters: photo mode lists every subfolder for its cover.
CHILD_SELECT = ("id,name,size,folder,file,image,photo,video,"
                "lastModifiedDateTime,fileSystemInfo,parentReference")
# The change feed also has to say what was deleted and which item is root.
DELTA_SELECT = CHILD_SELECT + ",deleted,root"

PAGE_SIZE = 200
# Asked for first, so a big folder or the first sync of a big drive takes a
# fifth of the round trips.  If OneDrive ever refuses it (HTTP 400), the
# client drops back to its default page size for the rest of the run.
BIG_PAGE_SIZE = 999
# Most folders tally_folders lists for one screen: a pathological tree is
# shown as "N+ photos" rather than listed for minutes.
TALLY_LIMIT = 2000
# A folder listed this recently is taken from the saved listing by
# tally_folders instead of being listed again: going one folder deeper would
# otherwise list again every folder the parent's count just listed.
FRESH_SECONDS = 180
# Upload sessions take fragments in multiples of 320 KiB (up to 60 MiB);
# 32 of them is a 10 MiB piece, so a typical photo goes up in one request
# rather than two or three -- each one waits on the server's reply -- while
# three uploads at once still hold only 30 MiB in memory.
UPLOAD_CHUNK = 320 * 1024 * 32
DOWNLOAD_CHUNK = 256 * 1024
# A copy is done by OneDrive in the background: how long to follow it.
COPY_WAIT = 10 * 60
DOWNLOAD_URL = "@microsoft.graph.downloadUrl"


class GraphError(Exception):
    pass


class Cancelled(Exception):
    """A download or upload was stopped on purpose."""


class DriveItem:
    """A single OneDrive file or folder."""

    __slots__ = ("id", "name", "size", "is_folder", "child_count", "mime",
                 "modified", "taken", "parent_path", "drive_id",
                 "kind", "raw")

    def __init__(self, raw):
        self.raw = raw                  # kept so listings can be cached
        self.id = raw.get("id", "")
        self.name = raw.get("name", "")
        self.size = raw.get("size", 0) or 0
        folder = raw.get("folder")
        self.is_folder = folder is not None
        self.child_count = (folder or {}).get("childCount", 0)
        self.mime = ((raw.get("file") or {}).get("mimeType") or "").lower()
        # The file's own date: OneDrive's is when it was uploaded, which
        # would put everything just backed up first under "newest".
        self.modified = ((raw.get("fileSystemInfo") or {}).get(
            "lastModifiedDateTime") or raw.get("lastModifiedDateTime", ""))
        # Camera time when OneDrive read it from the EXIF data; sorting by
        # date prefers it, so a picture edited later keeps its place.
        self.taken = (raw.get("photo") or {}).get("takenDateTime", "") or ""
        parent = raw.get("parentReference") or {}
        self.parent_path = _readable_path(parent.get("path", ""))
        self.drive_id = parent.get("driveId", "")
        self.kind = None if self.is_folder else media.kind_of(
            self.name, self.mime,
            raw.get("image") is not None or raw.get("photo") is not None,
            raw.get("video") is not None)

    @property
    def is_image(self):
        return self.kind == media.IMAGE

    @property
    def is_video(self):
        return self.kind == media.VIDEO

    @property
    def is_media(self):
        return self.kind is not None

    @property
    def content_type(self):
        """MIME type, guessed from the name when OneDrive gave none."""
        if self.mime:
            return self.mime
        guessed, _enc = mimetypes.guess_type(self.name)
        if guessed:
            return guessed
        if self.is_video:
            return "video/mp4"
        return "image/jpeg" if self.is_image else "application/octet-stream"

    @property
    def path(self):
        base = self.parent_path or "/"
        return (base.rstrip("/") + "/" + self.name) or "/"

    def __repr__(self):
        return "<DriveItem %s %r>" % ("dir" if self.is_folder else "file",
                                      self.name)


class Tally:
    """Pictures and videos in one folder and everything below it.

    ``total`` counts the folder's own and those of every subfolder at any
    depth, ``videos`` how many of those are videos; ``direct`` only the
    folder's own.  ``done`` is False while part of the tree is still
    uncounted (or could not be read), so ``total`` is a lower bound until
    then.  ``cover_id`` is the folder's newest picture, or failing that one
    from the shallowest subfolder that has any.
    """

    __slots__ = ("cover_id", "direct", "total", "videos", "done")

    def __init__(self, cover_id=None, direct=0, total=0, done=False,
                 videos=0):
        self.cover_id = cover_id
        self.direct = direct
        self.total = total
        self.videos = videos
        self.done = done

    def copy(self):
        return Tally(self.cover_id, self.direct, self.total, self.done,
                     self.videos)

    def __repr__(self):
        return "<Tally %d%s>" % (self.total, "" if self.done else "+")


class GraphClient:
    def __init__(self, auth, workers=6, listings=None):
        self.auth = auth
        self.listings = listings
        self.session = requests.Session()
        self.session.headers["Accept"] = "application/json"
        # Upload-session URLs are pre-authenticated and must not be sent the
        # bearer token, so they get a session of their own.
        self.upload_http = requests.Session()
        self.pool = ThreadPoolExecutor(max_workers=workers,
                                       thread_name_prefix="graph")
        self._listed_at = {}         # folder id -> when it was last listed
        self._big_pages = True       # False once OneDrive refuses them
        self._force_index_check = False   # set by Reload
        # A DriveIndex, once the app attaches one: when it is ready,
        # listings and counts come from it instead of folder listings.
        self.index = None

    # -- plumbing ---------------------------------------------------------
    def headers(self):
        return {"Authorization": "Bearer " + self.auth.access_token()}

    def _request(self, method, url, **kwargs):
        """One Graph call, with token refresh, throttling and retries."""
        kwargs.setdefault("timeout", 45)
        # For what must not be done twice: a request whose answer was lost
        # may well have been carried out.
        once = kwargs.pop("once", False)
        extra = dict(kwargs.pop("headers", None) or {})
        last_error = None
        for attempt in range(4):
            started = time.time()
            try:
                headers = dict(extra)
                headers.update(self.headers())
                resp = self.session.request(method, url, headers=headers,
                                            **kwargs)
            except AuthError:
                raise
            except requests.RequestException as exc:
                perf.log.request(perf.request_kind(url),
                                 time.time() - started)
                last_error = GraphError("Network error: %s" % exc)
                if once:
                    raise last_error
                time.sleep(0.6 * (attempt + 1))
                continue
            perf.log.request(perf.request_kind(url), time.time() - started,
                             resp.status_code)
            if resp.status_code == 401 and attempt == 0:
                self.auth.access_token(force_refresh=True)
                continue
            if resp.status_code in (429, 503, 504):
                delay = _retry_after(resp, 2 * (attempt + 1))
                time.sleep(min(delay, 20))
                last_error = GraphError("OneDrive is throttling requests.")
                continue
            if resp.status_code >= 400:
                raise _graph_error(resp)
            return resp
        raise last_error or GraphError("Request failed.")

    def _get_json(self, url, params=None):
        return self._request("GET", url, params=params).json()

    # -- account ----------------------------------------------------------
    def me(self):
        data = self._get_json(GRAPH + "/me")
        return {
            "name": data.get("displayName") or "OneDrive user",
            "email": data.get("userPrincipalName") or data.get("mail") or "",
        }

    def drive_usage(self):
        quota = self._get_json(GRAPH + "/me/drive").get("quota") or {}
        return {"used": quota.get("used", 0), "total": quota.get("total", 0)}

    # -- items ------------------------------------------------------------
    @staticmethod
    def item_url(item_id):
        if not item_id or item_id == ROOT_ID:
            return GRAPH + "/me/drive/root"
        return GRAPH + "/me/drive/items/" + item_id

    def get_item(self, item_id):
        return DriveItem(self._get_json(self.item_url(item_id)))

    def list_children(self, item_id, select=CHILD_SELECT, cancel=None,
                      max_age=None):
        """Every child of a folder; a complete listing is also cached.

        With ``max_age``, a folder listed (in full) by this session less than
        that many seconds ago comes from the saved listing instead.
        """
        key = item_id or ROOT_ID
        index = self.index
        if index is not None and select == CHILD_SELECT and index.ready:
            # Served from the index at once; the change check (at most every
            # few seconds) runs in the background and the index tells its
            # listeners if it changes anything.  Right after Reload the
            # check is waited for instead, and raises when OneDrive cannot
            # be reached, as a listing would.
            forced, self._force_index_check = self._force_index_check, False
            index.refresh(wait=forced)
            items = index.children(key)
            if items is not None:
                return items
        if max_age and select == CHILD_SELECT and \
                time.time() - self._listed_at.get(key, 0) < max_age:
            cached = self.cached_children(key)
            if cached is not None:
                return cached
        items, complete = self._fetch_children(item_id, select, cancel)
        if not complete:
            # Never half a listing passed off as the folder: that is how a
            # count cut short by opening a folder was saved as final, as 0.
            raise Cancelled()
        if self.listings is not None and select == CHILD_SELECT:
            self.listings.put("children", key, [item.raw for item in items])
            self._listed_at[key] = time.time()
        return items

    def forget_freshness(self):
        """Make every folder count as needing a new listing."""
        self._listed_at.clear()
        if self.index is not None:
            self.index.synced_at = 0.0
            self.index._failed_at = 0.0
            self._force_index_check = True

    def delta_page(self, url=None):
        """One page of the drive's change feed.

        ``url`` is a nextLink or deltaLink from an earlier page; None starts
        from the beginning, which lists every item on the drive.
        """
        if url is None:
            return self._first_page(GRAPH + "/me/drive/root/delta",
                                    {"$select": DELTA_SELECT}, None)
        return self._get_json(url)       # links carry their own page size

    def _first_page(self, url, params, fallback_size):
        """GET the first page of a list, asking for big pages if allowed.

        ``fallback_size`` is the $top to use without big pages (None for
        the server's default).
        """
        if self._big_pages:
            try:
                return self._get_json(url, dict(params,
                                                **{"$top": BIG_PAGE_SIZE}))
            except GraphError as exc:
                if getattr(exc, "status", None) != 400:
                    raise
                self._big_pages = False
        if fallback_size:
            params = dict(params, **{"$top": fallback_size})
        return self._get_json(url, params)

    def _fetch_children(self, item_id, select=CHILD_SELECT, cancel=None):
        """(children, complete) straight from Graph, following nextLink."""
        url = self.item_url(item_id) + "/children"
        items = []
        first = True
        while url:
            if cancel is not None and cancel.is_set():
                return items, False
            if first:
                payload = self._first_page(url, {"$select": select},
                                           PAGE_SIZE)
                first = False
            else:
                payload = self._get_json(url)  # nextLink carries the rest
            items.extend(DriveItem(raw) for raw in payload.get("value", []))
            url = payload.get("@odata.nextLink")
        return items, True

    def list_folder(self, item_id, cancel=None):
        """Children split into (folders, files), each naturally sorted."""
        return _split(self.list_children(item_id, cancel=cancel))

    def list_media(self, item_id, cancel=None):
        """The pictures and videos sitting directly inside this folder."""
        children = self.list_children(item_id, cancel=cancel)
        return sorted((c for c in children if c.is_media), key=_sort_key)

    def tally_folders(self, folders, cancel=None, on_progress=None,
                      cached_only=False, limit=TALLY_LIMIT,
                      max_age=FRESH_SECONDS):
        """Count the pictures and videos in each of ``folders``, subfolders
        included.

        Returns ``{folder id: Tally}``.  The trees are listed breadth-first,
        one level of all of them at a time on the shared pool, and each
        descendant folder is listed exactly once.  ``on_progress(tallies)``
        gets a copy after every level, so counts can climb on screen.

        With ``cached_only`` nothing touches the network: only listings saved
        on this device are used, and a tree with a folder never listed here
        stays not done.  At most ``limit`` folders are listed per call; any
        tree cut short by that is left not done.  Folders listed less than
        ``max_age`` seconds ago are read from their saved listing.
        """
        index = self.index
        if index is not None and index.ready:
            # The whole tree is on the device: count it there.
            if not cached_only:
                index.refresh(wait=False)    # never holds up a count
            known = index.tally(folders)
            rest = [f for f in folders if f.id not in known]
            if not rest:
                if on_progress:
                    on_progress({k: t.copy() for k, t in known.items()})
                return known
            folders = rest
        else:
            known = {}
        tallies = {f.id: Tally() for f in folders}
        pending = {f.id: 0 for f in folders}   # folders left to list, per tree
        level = []
        for folder in folders:
            if folder.child_count:
                level.append((folder.id, folder.id))
                pending[folder.id] = 1
            else:
                tallies[folder.id].done = True
        listed = 0

        def children_of(folder_id):
            if cached_only:
                return self.cached_children(folder_id)
            return self.list_children(folder_id, cancel=cancel,
                                      max_age=max_age)

        while level and listed < limit:
            if cancel is not None and cancel.is_set():
                break
            level = level[:max(0, limit - listed)]
            listed += len(level)
            if cached_only:
                results = [(fid, top, _call(children_of, fid))
                           for fid, top in level]
            else:
                futures = [(fid, top, self.pool.submit(children_of, fid))
                           for fid, top in level]
                results = [(fid, top, _result(future))
                           for fid, top, future in futures]
            nxt = []
            for fid, top, children in results:
                tally = tallies[top]
                pending[top] -= 1
                if children is None:
                    pending[top] += 1          # unread: this tree stays open
                    continue
                found = [c for c in children if c.is_media]
                tally.total += len(found)
                tally.videos += sum(1 for c in found if c.is_video)
                if fid == top:
                    tally.direct = len(found)
                if found and tally.cover_id is None:
                    tally.cover_id = pick_cover(
                        found, lambda c: c.is_image, item_date,
                        lambda c: c.name).id
                for sub in sorted((c for c in children if c.is_folder),
                                  key=_sort_key):
                    if sub.child_count:
                        nxt.append((sub.id, top))
                        pending[top] += 1
            for top, left in pending.items():
                if not left:
                    tallies[top].done = True
            if cancel is not None and cancel.is_set():
                break
            if on_progress:
                on_progress({k: t.copy() for k, t in tallies.items()})
            level = nxt
        if self.listings is not None:
            for folder_id, tally in tallies.items():
                if tally.done:
                    self.listings.put("tally", folder_id, [
                        tally.cover_id, tally.direct, tally.total,
                        tally.videos])
        tallies.update(known)
        return tallies

    def saved_tallies(self, folders):
        """Finished counts saved by earlier tally_folders calls, by id.

        One small read per folder, where counting from saved listings means
        reading every listing below it.
        """
        index = self.index
        if index is not None and index.ready:
            return index.tally(folders)          # current, and just as cheap
        found = {}
        if self.listings is None:
            return found
        for folder in folders:
            saved = self.listings.get("tally", folder.id)
            # Three values is how versions that could save an interrupted
            # count as a final one wrote them: not to be believed.
            if isinstance(saved, list) and len(saved) == 4:
                found[folder.id] = Tally(saved[0], saved[1], saved[2], True,
                                         saved[3])
        return found

    # -- cached copies ----------------------------------------------------
    # These never touch the network.  They return None when the folder has
    # not been listed on this device yet.
    def cached_children(self, item_id):
        index = self.index
        if index is not None and index.ready:
            items = index.children(item_id or ROOT_ID)
            if items is not None:
                return items
        if self.listings is None:
            return None
        raws = self.listings.get("children", item_id or ROOT_ID)
        if raws is None:
            return None
        return [DriveItem(raw) for raw in raws]

    def cached_folder(self, item_id):
        children = self.cached_children(item_id)
        return None if children is None else _split(children)

    def cached_media(self, item_id):
        children = self.cached_children(item_id)
        if children is None:
            return None
        return sorted((c for c in children if c.is_media), key=_sort_key)

    # -- changing the drive -----------------------------------------------
    # One request each; nothing here replaces or permanently deletes a file.
    def real_id(self, item_id):
        """The drive's root by its own id, which moves and copies need."""
        if item_id and item_id != ROOT_ID:
            return item_id
        index = self.index
        if index is not None and index.root_id:
            return index.root_id
        return self.get_item(ROOT_ID).id

    def create_folder(self, parent_id, name):
        return DriveItem(self._request(
            "POST", self.item_url(parent_id) + "/children", once=True,
            json={"name": name, "folder": {},
                  "@microsoft.graph.conflictBehavior": "fail"}).json())

    def rename(self, item_id, name):
        return DriveItem(self._request(
            "PATCH", self.item_url(_not_root(item_id)),
            json={"name": name}).json())

    def move(self, item_id, dest_id):
        return DriveItem(self._request(
            "PATCH", self.item_url(_not_root(item_id)),
            json={"parentReference": {"id": self.real_id(dest_id)}}).json())

    def delete(self, item_id):
        """Into OneDrive's recycle bin; already gone counts as done."""
        try:
            self._request("DELETE", self.item_url(_not_root(item_id)))
        except GraphError as exc:
            if getattr(exc, "status", None) != 404:
                raise

    def copy(self, item_id, dest_id, name):
        """Copy as ``name`` and wait for OneDrive to have done it."""
        resp = self._request(
            "POST", self.item_url(_not_root(item_id)) + "/copy", once=True,
            json={"parentReference": {"id": self.real_id(dest_id)},
                  "name": name})
        monitor = resp.headers.get("Location")
        deadline = time.time() + COPY_WAIT
        pause = 0.3
        while monitor and time.time() < deadline:
            try:
                # Pre-authenticated, so without the token; when it is done
                # it may redirect to the new item, which would need one.
                state = self.upload_http.get(monitor, timeout=30,
                                             allow_redirects=False)
            except requests.RequestException as exc:
                raise GraphError("Lost track of the copy: %s" % exc)
            if 300 <= state.status_code < 400:
                return
            try:
                status = state.json().get("status")
            except ValueError:
                status = None
            if status == "completed":
                return
            if status in ("failed", "deleteFailed", "cancelled") or \
                    state.status_code >= 400:
                raise GraphError("OneDrive could not copy it.")
            time.sleep(pause)
            pause = min(pause * 1.5, 3.0)
        if monitor:
            raise GraphError("OneDrive is still copying it.")

    def note_changes(self, added=(), removed=()):
        """Reflect this app's own changes at once, before any sync says so.

        ``added`` are (parent id, DriveItem), ``removed`` (parent id, item
        id); a move or a rename is one of each.
        """
        gone = {}
        for parent, item_id in removed:
            gone.setdefault(parent or ROOT_ID, set()).add(item_id)
        new = {}
        for parent, item in added:
            new.setdefault(parent or ROOT_ID, []).append(item)
        if self.listings is not None:
            for parent in set(gone) | set(new):
                raws = self.listings.get("children", parent)
                if raws is None:
                    continue
                out = gone.get(parent, set()) | {
                    item.id for item in new.get(parent, ())}
                self.listings.put("children", parent, [
                    raw for raw in raws if raw.get("id") not in out] + [
                    item.raw for item in new.get(parent, ())])
        self._listed_at.clear()          # counts above them all changed
        index = self.index
        if index is not None and index.ready:
            kept = {item.id for _parent, item in added}
            index.apply_local(
                [dict(item.raw, parentReference=dict(
                    item.raw.get("parentReference") or {},
                    id=index.resolve(parent)))
                 for parent, item in added] +
                [{"id": item_id, "deleted": {}}
                 for _parent, item_id in removed if item_id not in kept])

    def stream_url(self, item_id):
        """An address a video player can stream from, good for about an
        hour and needing no token."""
        url = self._get_json(self.item_url(item_id)).get(DOWNLOAD_URL)
        if not url:
            raise GraphError("OneDrive gave no address to play it from.")
        return url

    # -- binaries ---------------------------------------------------------
    @staticmethod
    def thumb_url(item_id, size="c400x400_Crop"):
        """Graph renders (and caches) thumbnails server side at any size."""
        return "%s/me/drive/items/%s/thumbnails/0/%s/content" % (
            GRAPH, item_id, size)

    @staticmethod
    def content_url(item_id):
        return "%s/me/drive/items/%s/content" % (GRAPH, item_id)

    def download(self, url, target, progress=None, cancel=None):
        """Stream ``url`` (a content or thumbnail URL) into ``target``.

        The content endpoint answers with a redirect to a pre-authenticated
        download host; requests drops the bearer token when it follows a
        redirect to another host, which is exactly what that host wants.
        """
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        tmp = target + ".part"
        resp = self._request("GET", url, stream=True, timeout=90,
                             headers={"Accept": "*/*"})
        total = int(resp.headers.get("Content-Length") or 0)
        written = 0
        try:
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(DOWNLOAD_CHUNK):
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    if chunk:
                        fh.write(chunk)
                        written += len(chunk)
                        if progress:
                            progress(written, total)
            if written == 0:
                raise GraphError("OneDrive sent an empty file.")
            os.replace(tmp, target)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        finally:
            resp.close()
        return target

    # -- uploads ----------------------------------------------------------
    @staticmethod
    def path_url(path):
        """Graph address of a drive path such as '/Pictures/Backup/a.jpg'."""
        clean = "/" + "/".join(part for part in path.split("/") if part)
        if clean == "/":
            return GRAPH + "/me/drive/root"
        return GRAPH + "/me/drive/root:" + quote(clean, safe="/") + ":"

    def find_by_path(self, path):
        """Like item_by_path, but from the drive index when it is ready.

        Backup asks this before every upload; with the index that is a
        lookup in memory (after at most one change check every few
        seconds) instead of a request per file.  An index a moment behind
        is harmless: uploads never overwrite, so the worst case is a copy
        under a new name.
        """
        index = self.index
        if index is not None and index.ready:
            # Never waits: a backup run brings the index up to date once at
            # its start (refresh_index), and checks after that run behind.
            index.refresh(wait=False)
            return index.item_at(path)
        return self.item_by_path(path)

    def refresh_index(self):
        """Bring the drive index up to date now, if there is one."""
        index = self.index
        if index is not None and index.ready:
            try:
                index.refresh()
            except (GraphError, AuthError):
                pass                    # uploads will report it

    def item_by_path(self, path):
        """The item at a drive path, or None if nothing is there."""
        try:
            return DriveItem(self._get_json(
                self.path_url(path),
                params={"$select": "id,name,size,file,folder"}))
        except GraphError as exc:
            if getattr(exc, "status", None) == 404:
                return None
            raise

    def upload(self, fileobj, size, path, modified=None, conflict="rename",
               progress=None, cancel=None, resume=None, on_resume=None):
        """Upload ``size`` bytes from ``fileobj`` to the drive ``path``.

        Uses an upload session whatever the size: it is the only upload
        call that also takes the file's own timestamp, and it survives a
        dropped connection one chunk at a time.  Missing parent folders are
        created by OneDrive.  Returns the new DriveItem.

        ``progress(sent, size)`` is called as the bytes go out -- every few
        kilobytes, not just once per piece, since a photo is usually a
        single piece -- from the uploading thread.

        ``resume`` (get(), put(url), forget()) remembers the session, so an
        upload cut short -- cancelled, offline, the process killed -- goes
        on from the last piece OneDrive has.  ``on_resume(offset)`` says
        where that is.
        """
        if size <= 0:
            raise GraphError("Empty files are not uploaded.")
        item = {"@microsoft.graph.conflictBehavior": conflict}
        if modified:
            item["fileSystemInfo"] = {"lastModifiedDateTime": modified}
        upload_url, offset = None, 0
        saved = resume.get() if resume else None
        if saved:
            offset = self._uploaded_so_far(saved, size)
            if offset is None:
                resume.forget()
                offset = 0
            else:
                upload_url = saved
                _skip(fileobj, offset)
                if on_resume and offset:
                    on_resume(offset)
        if not upload_url:
            session = self._request(
                "POST", self.path_url(path) + "/createUploadSession",
                json={"item": item}).json()
            upload_url = session.get("uploadUrl")
            if not upload_url:
                raise GraphError("OneDrive did not open an upload session.")
            if resume:
                resume.put(upload_url)

        try:
            while offset < size:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                chunk = fileobj.read(min(UPLOAD_CHUNK, size - offset))
                if not chunk:
                    raise GraphError("The file got shorter while uploading.")
                end = offset + len(chunk) - 1
                sent = None
                if progress:
                    sent = (lambda n, base=offset: progress(base + n, size))
                resp = self._put_chunk(upload_url, chunk, offset, end, size,
                                       sent, cancel)
                offset = end + 1
                if progress:
                    progress(offset, size)
                if resp.status_code in (200, 201):
                    if resume:
                        resume.forget()
                    return DriveItem(resp.json())
            raise GraphError("OneDrive did not confirm the upload.")
        except BaseException as exc:
            if resume:
                if not getattr(exc, "status", None):
                    raise              # kept, to go on from here next time
                resume.forget()        # refused: start afresh next time
            try:                       # free the half-written session
                self.upload_http.delete(upload_url, timeout=15)
            except Exception:          # noqa: BLE001
                pass
            raise

    def _uploaded_so_far(self, url, size):
        """Bytes a saved session holds, or None if it is no longer usable."""
        try:
            resp = self.upload_http.get(url, timeout=30)
        except requests.RequestException as exc:
            raise GraphError("Network error: %s" % exc)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise GraphError("OneDrive is busy (HTTP %d)." % resp.status_code)
        if resp.status_code != 200:
            return None
        try:
            offset = int(resp.json()["nextExpectedRanges"][0].split("-")[0])
        except (ValueError, KeyError, IndexError):
            return None
        return offset if 0 <= offset < size else None

    def _put_chunk(self, url, chunk, start, end, total, sent=None,
                   cancel=None):
        headers = {"Content-Length": str(len(chunk)),
                   "Content-Range": "bytes %d-%d/%d" % (start, end, total)}
        last = None
        for attempt in range(4):
            started = time.time()
            # A fresh body each attempt, so a retry counts from zero again.
            body = _ProgressBody(chunk, sent, cancel) if sent else chunk
            try:
                resp = self.upload_http.put(url, data=body, headers=headers,
                                            timeout=120)
                perf.log.request("upload_chunk", time.time() - started,
                                 resp.status_code)
            except requests.RequestException as exc:
                perf.log.request("upload_chunk", time.time() - started)
                last = GraphError("Network error: %s" % exc)
                _pause(1.5 * (attempt + 1), cancel)
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                last = GraphError("OneDrive is busy (HTTP %d)."
                                  % resp.status_code)
                _pause(min(_retry_after(resp, 2 * (attempt + 1)), 20),
                       cancel)
                continue
            if resp.status_code >= 400:
                raise _graph_error(resp)
            return resp
        raise last or GraphError("Upload failed.")

    def shutdown(self):
        self.pool.shutdown(wait=False)


class _ProgressBody:
    """A piece's bytes as a file, reporting how much has been read.

    requests sends a body with read() and __len__ as a stream of blocks of a
    few kilobytes, with Content-Length from len(); each read is reported.
    Cancelling takes effect at the next read, not the next 10 MiB piece:
    Android gives a stopped backup seconds, and Wi-Fi may be what went.
    """

    def __init__(self, data, sent, cancel=None):
        self._data = data
        self._sent = sent
        self._cancel = cancel
        self._pos = 0

    def __len__(self):
        return len(self._data)

    def read(self, size=-1):
        if self._cancel is not None and self._cancel.is_set():
            raise Cancelled()
        if size is None or size < 0:
            size = len(self._data) - self._pos
        block = self._data[self._pos:self._pos + size]
        self._pos += len(block)
        if block:
            self._sent(self._pos)
        return block


def _pause(seconds, cancel=None):
    """Sleep, unless cancelled meanwhile."""
    left = seconds
    while True:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if left <= 0:
            return
        step = min(left, 0.25)
        time.sleep(step)
        left -= step


def _skip(fileobj, count):
    """Move past the first ``count`` bytes, by reading if it cannot seek."""
    try:
        fileobj.seek(count)
        return
    except (AttributeError, OSError):
        pass
    while count:
        block = fileobj.read(min(count, 1024 * 1024))
        if not block:
            raise GraphError("The file got shorter while uploading.")
        count -= len(block)


def _not_root(item_id):
    if not item_id or item_id == ROOT_ID:
        raise GraphError("The top of your OneDrive cannot be changed.")
    return item_id


def _call(func, *args):
    """func(*args), or None if it fails."""
    try:
        return func(*args)
    except (GraphError, AuthError):
        return None


def _result(future):
    """A pool job's result, or None if it failed."""
    try:
        return future.result()
    except Exception:                                   # noqa: BLE001
        return None


def _sort_key(item):
    return natural_key(item.name)


def _split(children):
    folders = sorted((c for c in children if c.is_folder), key=_sort_key)
    files = sorted((c for c in children if not c.is_folder), key=_sort_key)
    return folders, files


def _graph_error(resp):
    error = GraphError(_error_message(resp))
    error.status = resp.status_code
    return error


def _retry_after(resp, fallback):
    try:
        return float(resp.headers.get("Retry-After", fallback))
    except (TypeError, ValueError):
        return fallback


def _readable_path(raw_path):
    """'/drive/root:/Pictures/2024' -> '/Pictures/2024'."""
    if not raw_path:
        return "/"
    idx = raw_path.find("root:")
    if idx == -1:
        return "/"
    return unquote(raw_path[idx + len("root:"):]) or "/"


def _error_message(resp):
    try:
        payload = resp.json().get("error", {})
        message = payload.get("message") or payload.get("code")
    except ValueError:
        message = None
    if resp.status_code == 404:
        return "That item no longer exists in OneDrive."
    if resp.status_code == 403:
        return "Access denied for this item."
    if resp.status_code == 409:
        return "There is already something with that name there."
    return str(message or "OneDrive returned HTTP %s" % resp.status_code)
