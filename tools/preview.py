# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Run OnePhoto against a fake OneDrive, offline, and save screenshots.

A development harness -- it never talks to Microsoft.

    python tools/preview.py [outdir]
"""

import os
import sys
import time

os.environ.setdefault("KIVY_NO_ARGS", "1")
os.environ.setdefault("SDL_VIDEODRIVER", os.environ.get("PREVIEW_SDL",
                                                        "offscreen"))

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kivy.config import Config                                    # noqa: E402
Config.set("graphics", "width", "412")
Config.set("graphics", "height", "880")
Config.set("graphics", "resizable", "0")
Config.set("kivy", "exit_on_escape", "0")

from kivy.base import EventLoop                                   # noqa: E402
from kivy.clock import Clock                                      # noqa: E402
from kivy.core.window import Window                               # noqa: E402

import main as app_main                                           # noqa: E402
from onephoto import app_id                                       # noqa: E402
from tools import fakedrive                                       # noqa: E402

# Preview the screens as a shipped build shows them: with a client id baked
# in, first run is a single sign-in button.
app_id.DEFAULT_CLIENT_ID = "00000000-1111-2222-3333-444444444444"


OUT = sys.argv[1] if len(sys.argv) > 1 else "preview"
CHILDREN, SOURCES = fakedrive.build_sample()
# A video among the pictures, newest so that it shows first.
CHILDREN["Pictures"].append({
    "id": "clip1", "name": "VID_20241214_101500.mp4", "size": 48_300_000,
    "file": {"mimeType": "video/mp4"},
    "video": {"width": 1920, "height": 1080, "duration": 83000},
    "photo": {"takenDateTime": "2024-12-14T10:15:00Z"},
    "parentReference": {"path": "/drive/root:/Pictures"}})
if "img001" in SOURCES:
    SOURCES["clip1"] = SOURCES["img001"]


class PreviewApp(app_main.OnePhotoApp):
    @property
    def user_data_dir(self):
        path = os.path.join(fakedrive.WORK, "data")
        os.makedirs(path, exist_ok=True)
        return path

    def build(self):
        root = super().build()
        self.auth = fakedrive.FakeAuth()
        self.graph = fakedrive.FakeGraph(CHILDREN, listings=self.listings,
                                         sources=SOURCES)
        self.images = fakedrive.FakeCache(
            os.path.join(fakedrive.WORK, "thumbs"), SOURCES)
        self.full_images = fakedrive.FakeCache(
            os.path.join(fakedrive.WORK, "full"), SOURCES)
        self.index.graph = self.graph
        self.graph.index = self.index
        self.account = {"name": "Sample Account",
                        "email": "sample@example.com"}
        from onephoto.localmedia import DesktopLibrary
        self.library = DesktopLibrary(_sample_phone())
        self.backup.library = self.library
        return root


def _sample_phone():
    """A few phone-style folders for the backup screens."""
    root = os.path.join(fakedrive.WORK, "phone")
    for folder, count in (("DCIM/Camera", 4), ("Pictures/Screenshots", 2),
                          ("Pictures/WhatsApp Images", 3),
                          ("Download", 1)):
        path = os.path.join(root, *folder.split("/"))
        os.makedirs(path, exist_ok=True)
        for index in range(count):
            source = SOURCES.get("img%03d" % (index + 1))
            if source:
                with open(source, "rb") as src, open(
                        os.path.join(path, "IMG_%04d.jpg" % index),
                        "wb") as out:
                    out.write(src.read())
    return root


def close_sheets():
    from onephoto.ui.base import BottomSheet
    for child in list(Window.children):
        if isinstance(child, BottomSheet):
            child.dismiss(animation=False)
    pump(0.2)


def pump(seconds=0.6):
    """Run real frames -- tick, dispatch input, draw, flip."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        EventLoop.idle()
        time.sleep(1 / 120.0)


def shot(name):
    pump(0.45)
    path = os.path.join(OUT, "%s.png" % name)
    print("  %-24s -> %s" % (name, Window.screenshot(name=path) or path))


def main():
    os.makedirs(OUT, exist_ok=True)
    app = PreviewApp()

    def script(_dt):
        app.prefs.set("view_mode", "photos")
        app.prefs.set_start_folder("Pictures", "Pictures", "/Pictures")
        print("capturing screens into %s/" % OUT)

        app.manager.current = "login"
        shot("01-login")

        app.manager.current = "browser"
        app.browser.reset_to_start()
        app.browser.mode = "photos"
        app.browser.segment.value = "photos"
        app.browser.refresh()
        pump(3.0)
        shot("02-photos-folder-grid")

        app.browser.on_tile(0)            # 2023: subfolders and pictures
        pump(2.5)
        shot("03-photos-inside-folder")
        app.browser.go_back()
        pump(1.0)

        app.browser.set_mode("folders")
        pump(2.0)
        shot("04-folder-list")

        app.browser.on_entry(0)
        pump(2.0)
        shot("05-folder-list-nested")

        if app.browser._images:
            app.open_viewer(app.browser._images, 0)
            pump(2.0)
            shot("06-viewer")
            app.actions.wallpaper_menu(app.browser._images[0])
            pump(0.6)
            shot("06b-viewer-wallpaper-note")
            close_sheets()
            app.close_viewer()
            pump(0.4)

        app.open_settings_screen()
        pump(1.2)
        shot("07-settings")
        scroller = app.settings_screen.children[0].children[0]
        scroller.scroll_y = 0
        pump(0.6)
        shot("07b-settings-backup")

        app.open_device_folders()
        pump(1.5)
        if app.device_folders.rows:
            app.device_folders.rows[0].on_release()
            pump(0.6)
            shot("07c-folder-where-to")
            close_sheets()
            pump(0.3)
            shot("07c-folder-undecided")
            app.device_folders.clear_destination(
                app.device_folders.rows[0].folder)
            pump(0.3)
        shot("07c-device-folders")
        if app.device_folders.rows:
            app.device_folders._destination_menu(
                app.device_folders.rows[0].folder)
            pump(0.6)
            shot("07d-folder-destination")
            close_sheets()
        app.close_device_folders()
        pump(0.5)

        # The Backup screen, idle and then mid-run (a sample snapshot).
        app.manager.current = "browser"
        pump(0.3)
        app.open_backup_screen()
        pump(0.6)
        shot("07e-backup-idle")
        from onephoto import backup as B
        mb = 1024 * 1024
        status = B.BackupStatus()
        status.state, status.phase = B.RUNNING, "folders"
        status.total, status.done = 120, 37
        status.uploaded, status.skipped = 31, 6
        status.bytes_total, status.bytes_done = 812 * mb, 268 * mb
        status.speed, status.eta = 1.9 * mb, 286
        status.files = (
            B.FileProgress("a", "20241212_181203.jpg", 9.6 * mb, 7.1 * mb,
                           B.UPLOADING, 1.6 * mb),
            B.FileProgress("b", "20241212_181541.jpg", 11.2 * mb, 2.3 * mb,
                           B.UPLOADING, 1.2 * mb),
            B.FileProgress("c", "Screenshot_20241213-0912.png", 0.4 * mb, 0,
                           B.CHECKING, 0))
        status.recent = (
            B.Finished("d", "20241212_175900.jpg", 8.8 * mb, B.UPLOADED,
                       5.2, 1.7 * mb),
            B.Finished("e", "IMG-20241211-WA0004.jpg", 0.2 * mb, B.SKIPPED,
                       0.1, 0),
            B.Finished("f", "20241212_174410.jpg", 10.1 * mb, B.UPLOADED,
                       6.0, 1.7 * mb),
            B.Finished("g", "VID_20241210.mp4", 64 * mb, B.ERROR, 30, 0))
        app.backup_screen.render(status)
        app.browser.on_backup_status(status)
        pump(0.6)
        shot("07f-backup-running")
        app.close_backup_screen()
        pump(0.5)
        shot("07g-main-backup-button")
        app.browser.on_backup_status(B.BackupStatus())
        app.manager.current = "settings"
        pump(0.3)

        app.open_picker()
        pump(1.5)
        shot("08-picker")

        app.close_picker()
        pump(0.5)
        app.manager.current = "browser"
        app.browser.open_menu()
        pump(0.6)
        shot("09-menu")
        close_sheets()

        app.browser.open_sort_menu()
        pump(0.6)
        shot("10-sort-menu")
        close_sheets()

        app.browser.set_mode("photos")
        app.browser.go_home()
        pump(2.5)
        app.browser.on_tile_long_press(2)
        pump(0.6)
        shot("11-album-menu")
        close_sheets()

        kinds = [d.get("viewclass") for d in app.browser.grid.data]
        app.browser.on_tile_long_press(kinds.index("PhotoTile"))
        pump(0.6)
        shot("12-photo-menu")
        close_sheets()

        files = app.files
        source = dict(app.browser.current)
        media = list(app.browser._images)
        photo = next(i for i in media if i.is_image)
        video = next(i for i in media if i.is_video)
        app.browser.item_menu(photo)
        pump(0.6)
        shot("14-file-menu")
        close_sheets()
        app.browser.start_selection(video)
        app.browser.toggle_selected(photo)
        app.browser.toggle_selected(app.browser._entries_src[0][0])
        pump(0.6)
        shot("15-selection")
        app.browser.cancel_selection()
        dialog = files.details(video)
        pump(0.8)
        shot("16-details")
        dialog.dismiss(animation=False)
        pump(0.3)
        dialog = files.ask_delete([app.browser._entries_src[0][0]], source)
        pump(0.5)
        shot("17-delete")
        dialog.dismiss(animation=False)
        pump(0.3)
        dialog = files.ask_rename(photo, source)
        pump(0.5)
        shot("18-rename")
        dialog.dismiss(animation=False)
        pump(0.3)
        app.open_viewer(media, media.index(video))
        pump(1.5)
        shot("19-video")
        app.viewer.pager.load(media, media.index(photo))
        pump(1.5)
        pane = app.viewer.pager.panes[1]
        pane.zoom_about((pane.center_x + 60, pane.center_y + 40),
                        (pane.center_x + 60, pane.center_y + 40), 2.4)
        pump(0.6)
        shot("20-zoomed")
        app.close_viewer()
        pump(0.4)
        app.browser.set_mode("folders")
        pump(1.0)
        shot("21-list-with-video")
        app.browser.set_mode("photos")
        pump(0.4)
        files.choose_move([photo], source)
        pump(1.2)
        shot("22-move-to")
        app.close_picker()
        pump(0.5)

        app.login.start_upgrade()
        app.manager.current = "login"
        pump(0.6)
        shot("13-approve-backup")

        print("done")
        app.stop()

    Clock.schedule_once(script, 1.0)
    app.run()


if __name__ == "__main__":
    main()
