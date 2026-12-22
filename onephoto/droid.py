# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Everything that talks to Android through pyjnius, in one place.

The rest of the app never imports jnius.  Every function here is safe to
call on the desktop, where it reports that the feature is unavailable
(returns False / None / an empty list) instead of raising.

Three rules this module keeps, all learned the hard way on device:

* **Classes from the APK resolve on the main thread only.**  JNI FindClass
  on a Python worker thread uses the system class loader, which cannot see
  androidx or org.kivy classes.  :func:`prepare` therefore resolves those at
  start-up; worker threads only touch android.* and java.* classes, which
  live on the boot class path.
* **Files cross into Java as file descriptors, not as byte arrays.**
  ``ContentResolver.openFileDescriptor`` plus ``detachFd`` hands Python a
  raw descriptor it can ``os.fdopen``, so pictures are read and written at
  native speed instead of one JNI call per buffer.
* **Other apps get content:// URIs from a FileProvider.**  file:// URIs
  into app-private storage are refused outright on Android 7 and later.
  The provider is declared by tools/android/p4a_hook.py at build time and
  serves only the ``originals/`` folder of the app's cache directory.
"""

import os

# Kivy's own test, without importing Kivy: the backup process does without.
IS_ANDROID = "ANDROID_ARGUMENT" in os.environ

# Where the classes in tools/android/java live.
_JAVA = "org.onephoto.onephoto."

# WallpaperManager.FLAG_SYSTEM / FLAG_LOCK.
WALLPAPER_HOME = 1
WALLPAPER_LOCK = 2
WALLPAPER_BOTH = WALLPAPER_HOME | WALLPAPER_LOCK

# Folder under the app's cache directory that the FileProvider exposes.  It
# must match <cache-path path="..."> in the provider's paths file.
SHARED_CACHE_DIR = "originals"

_J = {}          # classes resolved on the main thread by prepare()


def prepare():
    """Resolve the APK's own classes while on the main thread."""
    if not IS_ANDROID or _J:
        return
    from jnius import autoclass
    for name in ("BackupService", "BackupSchedule", "Editors",
                 "VideoPlayerActivity"):
        _J[name] = autoclass(_JAVA + name)
    _J["PythonActivity"] = autoclass("org.kivy.android.PythonActivity")
    try:
        _J["FileProvider"] = autoclass("androidx.core.content.FileProvider")
    except Exception:                                  # noqa: BLE001
        _J["FileProvider"] = None


def prepare_service():
    """The backup process's prepare(): no activity there.  Returns the
    Java side it works for."""
    from jnius import autoclass
    for name in ("BackupHost", "BackupSchedule"):
        _J[name] = autoclass(_JAVA + name)
    return _J["BackupHost"]


def set_service_context(context):
    _J["context"] = context


def _autoclass(name):
    from jnius import autoclass
    return autoclass(name)


def _activity():
    if not _J:
        prepare()
    return _J["PythonActivity"].mActivity


def _context():
    if "context" in _J:
        return _J["context"]             # the backup process
    from jnius import cast
    return cast("android.content.Context", _activity())


def sdk_int():
    if not IS_ANDROID:
        return 0
    return int(_autoclass("android.os.Build$VERSION").SDK_INT)


def cache_dir():
    """The app's cache directory on Android, else None."""
    if not IS_ANDROID:
        return None
    try:
        return _context().getCacheDir().getAbsolutePath()
    except Exception:                                  # noqa: BLE001
        return None


# ------------------------------------------------------------------ intents
def _content_uri(path):
    provider = _J.get("FileProvider")
    if provider is None:
        raise RuntimeError("This build has no file provider.")
    context = _context()
    file_cls = _autoclass("java.io.File")
    return provider.getUriForFile(
        context, context.getPackageName() + ".fileprovider", file_cls(path))


def _chooser(intent, title):
    from jnius import cast
    intent_cls = _autoclass("android.content.Intent")
    string_cls = _autoclass("java.lang.String")
    return intent_cls.createChooser(
        intent, cast("java.lang.CharSequence", string_cls(title)))


def _start(intent):
    _activity().startActivity(intent)


def share_file(path, mime, title="Share picture"):
    """Offer a local file to any app that accepts ACTION_SEND."""
    if not IS_ANDROID:
        return False
    try:
        from jnius import cast
        intent_cls = _autoclass("android.content.Intent")
        clip_cls = _autoclass("android.content.ClipData")
        uri = _content_uri(path)
        intent = intent_cls(intent_cls.ACTION_SEND)
        intent.setType(mime)
        intent.putExtra(intent_cls.EXTRA_STREAM,
                        cast("android.os.Parcelable", uri))
        # The grant travels with the ClipData, which is what lets the app
        # picked in the chooser read the file.
        intent.setClipData(clip_cls.newRawUri("", uri))
        intent.addFlags(intent_cls.FLAG_GRANT_READ_URI_PERMISSION)
        _start(_chooser(intent, title))
        return True
    except Exception:                                  # noqa: BLE001
        return False


def open_file(path, mime):
    """Open a local file in another app that can show it."""
    if not IS_ANDROID:
        return _desktop_open(path)
    try:
        intent_cls = _autoclass("android.content.Intent")
        uri = _content_uri(path)
        intent = intent_cls(intent_cls.ACTION_VIEW)
        intent.setDataAndType(uri, mime)
        intent.addFlags(intent_cls.FLAG_GRANT_READ_URI_PERMISSION)
        _start(_chooser(intent, "Open with"))
        return True
    except Exception:                                  # noqa: BLE001
        return False


def editors(path, mime, exact=False):
    """(component, label) of each app that supports editing this file.

    ``exact`` leaves out apps that only claim "any image"; see Editors.java.
    """
    if not IS_ANDROID:
        return []
    try:
        found = _J["Editors"].find(_context(), _content_uri(path), mime,
                                   bool(exact))
        pairs = [tuple(line.split("\t", 1)) for line in found or []]
    except Exception:                                  # noqa: BLE001
        return []
    return sorted(pairs, key=lambda pair: pair[1].casefold())


def edit_file(path, mime, component):
    """Open the file in the editor picked from :func:`editors`."""
    if not IS_ANDROID:
        return _desktop_open(path)
    try:
        _J["Editors"].edit(_context(), _content_uri(path), mime, component)
        return True
    except Exception:                                  # noqa: BLE001
        return False


def play_video(source, title):
    """Play an https address or a local file in the app's own player."""
    if not IS_ANDROID:
        return _desktop_open(source)
    try:
        _J["VideoPlayerActivity"].start(_context(), source, title)
        return True
    except Exception:                                  # noqa: BLE001
        return False


def set_as(path, mime):
    """The system "Set as" chooser: wallpaper croppers, contact photo..."""
    if not IS_ANDROID:
        return False
    try:
        intent_cls = _autoclass("android.content.Intent")
        uri = _content_uri(path)
        intent = intent_cls(intent_cls.ACTION_ATTACH_DATA)
        intent.setDataAndType(uri, mime)
        intent.putExtra("mimeType", mime)
        intent.addFlags(intent_cls.FLAG_GRANT_READ_URI_PERMISSION)
        _start(_chooser(intent, "Set as"))
        return True
    except Exception:                                  # noqa: BLE001
        return False


def _desktop_open(path):
    try:
        import subprocess
        import sys
        if sys.platform.startswith("win"):
            os.startfile(path)                         # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception:                                  # noqa: BLE001
        return False


def set_wallpaper(path, which=WALLPAPER_BOTH):
    """Set the wallpaper straight from a file.  Blocking; call off-thread.

    WallpaperManager centre-crops the picture to the screen, the same as
    Samsung's own "Set as wallpaper" does before the user adjusts anything.
    Needs only the install-time SET_WALLPAPER permission.
    """
    if not IS_ANDROID:
        return False
    manager_cls = _autoclass("android.app.WallpaperManager")
    stream_cls = _autoclass("java.io.FileInputStream")
    manager = manager_cls.getInstance(_context())
    stream = stream_cls(path)
    try:
        manager.setStream(stream, None, True, int(which))
    finally:
        stream.close()
    return True


# ------------------------------------------------------------- permissions
def _permission_module():
    from android import permissions                    # p4a's android recipe
    return permissions


def media_permissions():
    """Runtime permissions needed to read pictures and videos on the phone."""
    if sdk_int() >= 33:
        return ["android.permission.READ_MEDIA_IMAGES",
                "android.permission.READ_MEDIA_VIDEO"]
    return ["android.permission.READ_EXTERNAL_STORAGE"]


def has_media_permission():
    if not IS_ANDROID:
        return True
    # Images are what matters; videos are backed up when allowed too.
    # Asked of the context, not p4a's helper: that needs an activity.
    return _context().checkSelfPermission(media_permissions()[0]) == 0


def needs_write_permission():
    """Saving into shared storage needs a runtime grant up to Android 9."""
    return IS_ANDROID and sdk_int() <= 28


def has_write_permission():
    if not needs_write_permission():
        return True
    return _permission_module().check_permission(
        "android.permission.WRITE_EXTERNAL_STORAGE")


def request_permissions(names, callback):
    """Ask for ``names``; ``callback(granted)`` runs on the Kivy thread."""
    from kivy.clock import Clock
    if not IS_ANDROID:
        Clock.schedule_once(lambda _dt: callback(True))
        return

    def done(_permissions, results):
        granted = bool(results) and bool(results[0])
        Clock.schedule_once(lambda _dt: callback(granted))

    _permission_module().request_permissions(list(names), done)


def has_video_permission():
    """Videos have a grant of their own from Android 13."""
    return (not IS_ANDROID or sdk_int() < 33 or _context().checkSelfPermission(
        "android.permission.READ_MEDIA_VIDEO") == 0)


def has_notification_permission():
    """Showing notifications needs a grant from Android 13."""
    return (not IS_ANDROID or sdk_int() < 33 or _context().checkSelfPermission(
        "android.permission.POST_NOTIFICATIONS") == 0)


def is_metered():
    """True on mobile data or a hotspot; False on Wi-Fi and the desktop."""
    if not IS_ANDROID:
        return False
    try:
        from jnius import cast
        context = _context()
        service = context.getSystemService(
            _autoclass("android.content.Context").CONNECTIVITY_SERVICE)
        manager = cast("android.net.ConnectivityManager", service)
        return bool(manager.isActiveNetworkMetered())
    except Exception:                                  # noqa: BLE001
        return False


# ------------------------------------------------------ background backup
def start_backup(modes):
    """Run ``modes`` (background.py) in the backup process; any thread."""
    _J["BackupService"].start(_context(), int(modes))


def schedule_backups(automatic, wifi_only):
    _J["BackupSchedule"].apply(_context(), bool(automatic), bool(wifi_only))


def forget_backups():
    _J["BackupSchedule"].forget(_context())


# ---------------------------------------------------- saving to the gallery
def save_to_gallery(src_path, name, mime, album="OnePhoto"):
    """Copy a file into the phone's Pictures/<album>, or a video into
    Movies/<album>.  Blocking.

    Returns the folder it landed in, as the user would see it.  Android 10
    and later go through MediaStore, which needs no permission; earlier
    versions write the file directly (WRITE_EXTERNAL_STORAGE) and ask the
    media scanner to index it so the gallery shows it at once.
    """
    if sdk_int() >= 29:
        return _save_mediastore(src_path, name, mime, album)
    return _save_legacy(src_path, name, mime, album)


def _save_mediastore(src_path, name, mime, album):
    values_cls = _autoclass("android.content.ContentValues")
    columns = _autoclass("android.provider.MediaStore$MediaColumns")
    integer = _autoclass("java.lang.Integer")
    resolver = _context().getContentResolver()

    if mime.startswith("video/"):
        first = (_autoclass("android.provider.MediaStore$Video$Media"),
                 "Movies/" + album)
    else:
        first = (_autoclass("android.provider.MediaStore$Images$Media"),
                 "Pictures/" + album)
    targets = [
        first,
        # MediaStore refuses MIME types it does not know in the image table
        # (camera RAW files, mostly); Downloads takes anything.
        (_autoclass("android.provider.MediaStore$Downloads"),
         "Download/" + album),
    ]
    last_error = None
    for table, relative in targets:
        values = values_cls()
        values.put(columns.DISPLAY_NAME, name)
        values.put(columns.MIME_TYPE, mime)
        values.put(columns.RELATIVE_PATH, relative)
        values.put(columns.IS_PENDING, integer(1))
        try:
            uri = resolver.insert(table.getContentUri("external_primary"),
                                  values)
        except Exception as exc:                       # noqa: BLE001
            last_error = exc
            continue
        if uri is None:
            continue
        try:
            pfd = resolver.openFileDescriptor(uri, "w")
            with os.fdopen(pfd.detachFd(), "wb") as out, \
                    open(src_path, "rb") as src:
                _copy(src, out)
            done = values_cls()
            done.put(columns.IS_PENDING, integer(0))
            resolver.update(uri, done, None, None)
            return relative
        except Exception as exc:                       # noqa: BLE001
            last_error = exc
            try:
                resolver.delete(uri, None, None)
            except Exception:                          # noqa: BLE001
                pass
    raise RuntimeError("Could not save to the gallery: %s" % last_error)


def _save_legacy(src_path, name, mime, album):
    env = _autoclass("android.os.Environment")
    scanner = _autoclass("android.media.MediaScannerConnection")
    video = mime.startswith("video/")
    base = env.getExternalStoragePublicDirectory(
        env.DIRECTORY_MOVIES if video
        else env.DIRECTORY_PICTURES).getAbsolutePath()
    folder = os.path.join(base, album)
    os.makedirs(folder, exist_ok=True)
    target = unique_path(folder, name)
    with open(src_path, "rb") as src, open(target, "wb") as out:
        _copy(src, out)
    scanner.scanFile(_context(), [target], [mime], None)
    return ("Movies/" if video else "Pictures/") + album


def unique_path(folder, name):
    """``folder/name``, or ``folder/name (2).ext`` and so on if taken."""
    stem, ext = os.path.splitext(name)
    candidate = os.path.join(folder, name)
    counter = 2
    while os.path.exists(candidate):
        candidate = os.path.join(folder, "%s (%d)%s" % (stem, counter, ext))
        counter += 1
    return candidate


def _copy(src, out, chunk=1024 * 1024):
    while True:
        block = src.read(chunk)
        if not block:
            break
        out.write(block)


# ------------------------------------------------------ incoming shares
def launch_intent():
    if not IS_ANDROID:
        return None
    try:
        return _activity().getIntent()
    except Exception:                                  # noqa: BLE001
        return None


_back_callback = []     # keeps the registered callback alive


def bind_back(handler):
    """Have Android's back gesture call ``handler()`` on the Kivy thread.

    On Android 13 and later, back swipes go to an OnBackInvokedCallback
    rather than arriving as a back key -- and on recent versions not as a
    key at all -- so without one the system ends the activity itself, which
    leaves python-for-android's window black until the app is force-closed.
    Registering a callback means every back gesture comes to the app, which
    then decides: go back a step, or move itself to the background
    (:func:`move_to_back`).  Needs ``enableOnBackInvokedCallback`` in the
    manifest (tools/android/p4a_hook.py).  Earlier versions keep sending
    the back key, which the app already handles.  Returns True if a
    callback was registered.
    """
    if not IS_ANDROID or sdk_int() < 33 or _back_callback:
        return False
    from android.runnable import run_on_ui_thread
    from jnius import PythonJavaClass, java_method
    from kivy.clock import Clock

    class BackCallback(PythonJavaClass):
        __javainterfaces__ = ["android/window/OnBackInvokedCallback"]
        __javacontext__ = "app"

        @java_method("()V")
        def onBackInvoked(self):
            # Android's UI thread: hand it to Kivy's.
            Clock.schedule_once(lambda _dt: handler(), 0)

    callback = BackCallback()
    _back_callback.append(callback)

    @run_on_ui_thread
    def register():
        try:
            dispatcher = _activity().getOnBackInvokedDispatcher()
            dispatcher.registerOnBackInvokedCallback(0, callback)
        except Exception:                              # noqa: BLE001
            _back_callback.clear()   # fall back to the back key

    register()
    return True


def move_to_back():
    """Put the app in the background, as Home would, without ending it."""
    if not IS_ANDROID:
        return False
    try:
        _activity().moveTaskToBack(True)
        return True
    except Exception:                                  # noqa: BLE001
        return False


def bind_new_intent(callback):
    """``callback(intent)`` for every intent delivered while running."""
    if not IS_ANDROID:
        return
    from android import activity                       # p4a's android recipe
    activity.bind(on_new_intent=callback)


def shared_uris(intent):
    """content:// URIs, as strings, from ACTION_SEND / ACTION_SEND_MULTIPLE.

    Strings rather than Uri objects so they can cross into worker threads
    freely.  An intent re-delivered because the user reopened the app from
    Recents is ignored: its files were handled the first time.
    """
    if not IS_ANDROID or intent is None:
        return []
    from jnius import cast
    intent_cls = _autoclass("android.content.Intent")
    action = intent.getAction()
    if action not in (intent_cls.ACTION_SEND, intent_cls.ACTION_SEND_MULTIPLE):
        return []
    if intent.getFlags() & intent_cls.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY:
        return []
    uris = []
    clip = intent.getClipData()
    if clip is not None:
        for index in range(clip.getItemCount()):
            uri = clip.getItemAt(index).getUri()
            if uri is not None:
                uris.append(uri)
    if not uris:
        if action == intent_cls.ACTION_SEND:
            extra = intent.getParcelableExtra(intent_cls.EXTRA_STREAM)
            if extra is not None:
                uris.append(cast("android.net.Uri", extra))
        else:
            extras = intent.getParcelableArrayListExtra(
                intent_cls.EXTRA_STREAM)
            if extras is not None:
                for index in range(extras.size()):
                    uris.append(cast("android.net.Uri", extras.get(index)))
    return [uri.toString() for uri in uris]


def mark_handled(intent):
    """Strip the action so a recreated activity does not act on it again."""
    if IS_ANDROID and intent is not None:
        try:
            intent.setAction("")
        except Exception:                              # noqa: BLE001
            pass


def describe_uri(uri_string):
    """What we can learn about a shared item without reading it."""
    uri = _autoclass("android.net.Uri").parse(uri_string)
    info = {"uri": uri_string, "name": "", "size": 0, "mime": "",
            "album": "", "modified": 0}
    resolver = _context().getContentResolver()
    try:
        info["mime"] = resolver.getType(uri) or ""
    except Exception:                                  # noqa: BLE001
        pass
    cursor = None
    try:
        cursor = resolver.query(uri, None, None, None, None)
        if cursor is not None and cursor.moveToFirst():
            info["name"] = _cursor_str(cursor, "_display_name")
            info["size"] = _cursor_int(cursor, "_size")
            # Present when the item came from the gallery's MediaStore; it
            # is what lets a backup keep the phone's album structure.
            info["album"] = _cursor_str(cursor, "bucket_display_name")
            info["modified"] = _cursor_int(cursor, "date_modified")
    except Exception:                                  # noqa: BLE001
        pass
    finally:
        if cursor is not None:
            cursor.close()
    if not info["name"]:
        info["name"] = (uri.getLastPathSegment() or "shared")
    return info


def open_uri(uri_string):
    """A Python binary file object reading a content:// URI."""
    uri_cls = _autoclass("android.net.Uri")
    resolver = _context().getContentResolver()
    pfd = resolver.openFileDescriptor(uri_cls.parse(uri_string), "r")
    if pfd is None:
        raise OSError("Could not open %s" % uri_string)
    return os.fdopen(pfd.detachFd(), "rb")


def _cursor_str(cursor, column):
    index = cursor.getColumnIndex(column)
    if index < 0 or cursor.isNull(index):
        return ""
    return cursor.getString(index) or ""


def _cursor_int(cursor, column):
    index = cursor.getColumnIndex(column)
    if index < 0 or cursor.isNull(index):
        return 0
    try:
        return int(cursor.getLong(index))
    except Exception:                                  # noqa: BLE001
        return 0


# ---------------------------------------------------- the phone's folders
def _media_tables():
    return [
        ("image", _autoclass("android.provider.MediaStore$Images$Media")),
        ("video", _autoclass("android.provider.MediaStore$Video$Media")),
    ]


def _relative_dir(cursor, use_relative):
    """'DCIM/Camera' for an item, from RELATIVE_PATH or the old DATA path."""
    if use_relative:
        return _cursor_str(cursor, "relative_path").strip("/")
    data = _cursor_str(cursor, "_data")
    folder = os.path.dirname(data)
    for prefix in ("/storage/emulated/0/", "/sdcard/"):
        if folder.startswith(prefix):
            return folder[len(prefix):]
    return folder.strip("/")


def query_media_folders():
    """Every folder on the phone holding pictures or videos.

    Returns dicts with ``id`` (MediaStore's bucket id, a hash of the
    folder's path, so it stays put across reboots), ``name``, ``path`` and
    ``count``.  Blocking; call off-thread.
    """
    use_relative = sdk_int() >= 29
    path_column = "relative_path" if use_relative else "_data"
    resolver = _context().getContentResolver()
    folders = {}
    for _kind, table in _media_tables():
        cursor = resolver.query(
            table.EXTERNAL_CONTENT_URI,
            ["bucket_id", "bucket_display_name", path_column],
            None, None, None)
        if cursor is None:
            continue
        try:
            while cursor.moveToNext():
                bucket = cursor.getString(0)
                if not bucket:
                    continue
                entry = folders.get(bucket)
                if entry is None:
                    entry = folders[bucket] = {
                        "id": bucket, "name": cursor.getString(1) or "",
                        "path": _relative_dir(cursor, use_relative),
                        "count": 0}
                entry["count"] += 1
        finally:
            cursor.close()
    return list(folders.values())


def query_media(bucket_ids):
    """Every picture and video in the given folders.  Blocking."""
    if not bucket_ids:
        return []
    use_relative = sdk_int() >= 29
    path_column = "relative_path" if use_relative else "_data"
    resolver = _context().getContentResolver()
    marks = ",".join("?" * len(bucket_ids))
    selection = "bucket_id IN (%s)" % marks
    args = [str(b) for b in bucket_ids]
    entries = []
    for kind, table in _media_tables():
        base = table.EXTERNAL_CONTENT_URI.toString()
        cursor = resolver.query(
            table.EXTERNAL_CONTENT_URI,
            ["_id", "_display_name", "_size", "date_modified", "mime_type",
             "bucket_id", "bucket_display_name", path_column],
            selection, args, None)
        if cursor is None:
            continue
        try:
            while cursor.moveToNext():
                entries.append({
                    "uri": "%s/%s" % (base, cursor.getString(0)),
                    "name": cursor.getString(1) or "",
                    "size": int(cursor.getLong(2)),
                    "modified": int(cursor.getLong(3)),
                    "mime": cursor.getString(4) or "",
                    "folder_id": cursor.getString(5) or "",
                    "folder": cursor.getString(6) or "",
                    "path": _relative_dir(cursor, use_relative),
                    "kind": kind,
                })
        finally:
            cursor.close()
    return entries


__all__ = ["editors", "edit_file", "play_video", "has_video_permission",
           "IS_ANDROID", "WALLPAPER_HOME", "WALLPAPER_LOCK", "WALLPAPER_BOTH",
           "prepare", "sdk_int", "cache_dir", "share_file", "open_file",
           "set_as", "set_wallpaper", "media_permissions",
           "has_media_permission", "needs_write_permission",
           "has_write_permission", "request_permissions", "is_metered",
           "save_to_gallery", "unique_path", "launch_intent",
           "bind_new_intent", "bind_back", "move_to_back",
           "shared_uris",
           "mark_handled", "describe_uri", "open_uri", "query_media_folders",
           "query_media"]
