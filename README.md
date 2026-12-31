# OnePhoto

A Kivy app for Android that signs in to OneDrive and streams the pictures
stored there. It gives you your whole drive, lets you pin any folder as the
one the app opens on, and offers two ways to look at it. Pictures can be
shared, opened in other apps, downloaded or set as the wallpaper, and
pictures on the phone can be backed up into OneDrive -- from chosen folders,
or straight from Samsung Gallery's share sheet.

![folder grid](docs/photos-grid.png)

## The two view modes

**Folders** — the classic layout. Subfolders and files of the current folder
as a list; tap a folder to open it, tap a picture to view it full screen.

**Photos** — the same folder as a vertically scrolling, three-per-row grid
of rounded squares. Its subfolders come first, A to Z, each tile covered by
the newest picture from inside it with the folder's name underneath and how
many pictures and videos it holds -- its own and those in all of its
subfolders, at any depth. Opening it shows that same number above the grid.
Counts climb ("40+ photos") while a large folder is still being counted.
**Settings → Empty folders last** puts folders with nothing to show at the
end instead. Its own pictures and videos follow straight after, newest
first, starting on a fresh row; videos carry a play badge. Tap a picture to
view it, or a subfolder to go into it, exactly as in Folders.

Switch between the modes with the toggle under the title bar: it only
changes how the folder you are in looks, not where you are. The choice is
remembered.

## Sorting

Folders and pictures are ordered separately, in both views and in folders
that hold both: **folders A to Z**, **pictures and videos newest first**,
folders always ahead. The sort button at the right of the view toggle (also
in the ⋮ menu and in Settings) changes either to **Name (A to Z)**, **Name
(Z to A)**, **Newest first** or **Oldest first**. Names sort the way people
read them: case and accents are ignored and numbers compare by value, so
`IMG_9` comes before `IMG_10`. Dates are when a picture was taken if
OneDrive knows that, and otherwise the file's own date, not the day it was
uploaded. The viewer pages through pictures and videos in the same order as
the grid. Files that are neither follow them in Folders view.

## Hiding albums

Long-press an album in Photos view and choose **Hide album**. It disappears
from the grid; the count next to the view toggle says how many are hidden
there. **Settings → Hidden albums** lists them and brings any one back.
Folders view still shows everything, the way a phone's file manager still
shows folders its gallery hides. The same long press in Folders view offers
*Hide from Photos view* too.

## Managing files and folders

Long-press anything, in either view, for **Rename**, **Move to**, **Copy
to**, **Details** and **Delete**; in the viewer they are on the bar and
under **More**. **Select** picks several to move, copy, download or delete
together. **New folder** is in the ⋮ menu and, as a **+**, in the screen
that chooses where to move or copy to.

* **Delete always asks**, and only moves things to OneDrive's recycle bin.
  A folder takes what is inside it along.
* **Nothing is replaced.** A move or rename onto a name that is taken is
  refused; a copy gets a number after its name.
* **Settings follow a folder** that is moved or renamed in the app: the
  startup folder, hidden albums and where backups go.
* A sign-in that can only read is asked to approve changes first.

**Details** shows name, type, size, location, dates, and for pictures and
videos the resolution, length, camera and exposure where OneDrive has them.

## Videos

Videos are backed up, listed, counted and ordered with the pictures. Tap
one, then its play button: it streams in the app's own player, with
controls and in any orientation, or plays from the phone if it was already
downloaded. What can be played is what the phone has decoders for; *Open in
another app* is there for the rest.

## Zooming

Two fingers zoom a picture up to eight times, about where they are; one
finger then moves it about, and a double tap zooms in and out. Back zooms
out first. A sharper render is fetched once zoomed in.

## Doing things with a picture

The bar along the bottom of the viewer (with **More**), and the long-press
menu on any file, offer:

* **Share** -- Android's share sheet, with the original file.
* **Open in** -- any app that views pictures: Samsung Gallery, Google Photos
  and so on.
* **Edit** -- only the apps that say they can edit this kind of file,
  going by its real format: apps that merely accept any file are left out,
  and for GIF, TIFF and RAW so are editors that do not name that format
  (Samsung's photo editor, Snapseed... for an ordinary photo). Android has
  only each app's word for what it supports. The editor saves its result itself; nothing is written back to
  OneDrive.
* **Download** -- saves the original into the phone's *Pictures/OnePhoto*,
  where the gallery shows it. Long-press an album for *Download N photos*,
  which saves into *Pictures/OnePhoto/<album>*.
* **Wallpaper** -- home screen, lock screen or both, set directly; or *Crop
  or use another app…* for the system's "Set as" menu with its cropper.

All of these need the full-size file, so the first use downloads the
original into the app's cache (the most recent 400 MB are kept, so doing two
things with the same picture downloads it once). Camera RAW files are set as
wallpaper through a JPEG that OneDrive renders, because Android cannot
decode RAW.

## Backing up the phone

Two ways in, both landing in **/Pictures/OnePhoto Backup** (changeable in
Settings), with one subfolder per phone album -- *Camera*, *Screenshots*,
*WhatsApp Images* stay apart in OneDrive too.

**From Samsung Gallery** (or any app): select pictures, tap **Share** and
choose **Back up to OneDrive**. OnePhoto copies them into a private outbox
straight away -- the permission to read shared files only lasts while the
app is open -- and uploads from there. If the upload is interrupted, what is
left goes up on a later backup, which on Android does not need the app open.

**Chosen folders**: **Settings → Folders on this phone** lists every folder
on the phone that holds pictures or videos; tick the ones to back up. Then
**Back up now**, or leave **Back up automatically** on and new pictures go
up by themselves, by default only on Wi-Fi. The first visit to that screen
asks for Android's *Photos and videos* permission: allow **all** of them, as
Android takes access to only some away when the app closes.

**With the app closed** (Android; on the desktop the setting reads *Back up
when OnePhoto opens* and that is all it does):

* a backup started in the app -- **Back up now**, the automatic one as it
  opens, or a share -- carries on when the app is left or swiped away, with
  a notification that shows its progress and has a **Stop**;
* Android starts automatic backups itself: within a few minutes of a new
  picture, and about every hour, also after the phone restarts. It picks
  the exact moment, and waits for Wi-Fi if *Only on Wi-Fi* is on;
* those runs get about ten minutes each. What is left is taken up again a
  minute or so later, big videos from the last 10 MiB piece that arrived;
* when a backup needs you -- to sign in again, or to allow photos -- a
  notification says so.

**Stop** ends the current backup, not automatic backups: switch those off in
Settings. Android runs nothing for an app that was force-stopped until it
is opened again, and gives apps it has put to sleep little or no time: on a
Samsung phone, if backups are late or missing, set OnePhoto's **Battery** to
**Unrestricted** and keep it out of **Sleeping apps**.

Ticking a folder asks where in OneDrive it should go: the usual backup
folder (*/Pictures/OnePhoto Backup/Camera*), or a OneDrive folder of your
own choosing -- say */Photos/Phone camera*, which the files then go straight
into. Until you answer, that folder is not backed up at all, neither by
**Back up now** nor automatically. Each ticked folder shows where it goes
("Goes to …"); tap the pencil beside it to change that. Changing a folder's destination uploads its
files to the new place on the next backup.

Nothing is uploaded twice. The app remembers what it uploaded, and before
each upload it checks whether OneDrive already holds a file of that name and
size -- so reinstalling the app, or sharing the same picture twice, does not
produce duplicates. Once the app's copy of the drive is ready (see below),
that check is made against the copy instead of a request per file. A
*different* file with the same name is uploaded alongside the existing one
under a new name, never over it. Files keep their
own timestamps.

**The Backup screen** -- the upload button at the top of the main screen,
or **Settings → Backup progress** -- shows the run as it happens: an overall
progress bar, files and megabytes done, the upload speed and the time left,
a row with its own progress bar and speed for each file going up, how many
are still waiting, and the files finished lately with how long each took.
Its button starts or stops a backup, and **Folders** chooses what is backed
up. The upload button on the main screen turns blue while a backup runs.

Up to three files upload at once, in pieces of 10 MiB: a large photo mostly
spends its time sending data, but every file also waits on round trips to
OneDrive, and a small one (a screenshot, a messaging app's picture) does
little else -- while one waits, another sends.

Backup needs permission to add files to OneDrive, which sign-ins made before
it existed were never asked for. Those keep working read-only; the first
backup takes the user through sign-in once more to approve the extra
permission (with a *Not now*), then carries on.

## Choosing the folder that opens on startup

Three ways, all writing the same setting:

* the pin button in the title bar pins whatever you are looking at now,
* **Settings → Startup folder** opens a folder picker,
* the ⋮ menu offers *Set as startup folder* and *Go to startup folder*.

## Setting up sign-in

People who install the app just tap **Sign in with Microsoft**, approve it in
their browser, and land on their OneDrive. That first screen shows nothing
else — no IDs, no configuration — as long as you build with a client ID of
your own. You register one free app, once:

1. Go to the [Azure portal → App registrations](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade)
   and choose **New registration**.
2. Name it anything. For **Supported account types** pick *Accounts in any
   organizational directory and personal Microsoft accounts*.
3. Leave the Redirect URI empty on this form and register.
4. Open **Authentication → + Add a platform → Mobile and desktop
   applications** and tick
   `https://login.microsoftonline.com/common/oauth2/nativeclient`, then
   **Configure**. The device code flow never uses a redirect URI, but the
   endpoint that serves *personal* Microsoft accounts refuses to complete
   sign-in unless the registration has one on file — without it the browser
   step dies with `invalid_request: The provided request must include a
   'redirect_uri' input parameter`.
5. On that same **Authentication** page, scroll to **Advanced settings** and
   set **Allow public client flows** to **Yes**. Save.
6. Under **API permissions** add Microsoft Graph *delegated* permissions
   `Files.Read.All`, `Files.ReadWrite` and `User.Read`. `Files.ReadWrite` is
   what backup uses to add files; it only reaches the user's own drive.
7. Copy the **Application (client) ID** from the overview page into
   `onephoto/app_id.py`:

   ```python
   DEFAULT_CLIENT_ID = "your-application-client-id"
   ```

Then build. That ID is an identifier, not a credential — public client apps
have no secret, so it is meant to ship inside the package. Everyone who
installs the app signs in with their own account, consents for themselves,
and their refresh token stays in private storage on their own device. You
never see their files.

On the desktop you can skip the edit and set `ONEPHOTO_CLIENT_ID` in the
environment instead. If a build has neither, the sign-in screen falls back to
asking for an ID — useful while developing, not something to ship.

### Who can sign in

* **Personal Microsoft accounts** — works as-is. One consent screen on first
  sign-in and they are through.
* **Work or school accounts** — usually works, but three things outside the
  app can stop it: tenants using the default risk-based step-up consent will
  want an admin to approve, because `Files.Read.All` and `Files.ReadWrite`
  are beyond the basic sign-in permissions and your registration is an
  unverified publisher; some
  tenants disable user consent entirely; and some Conditional Access policies
  block the device code flow specifically. Completing publisher verification
  on the registration addresses the first.

### What signing in looks like

The app uses the OAuth 2.0 device code flow, so there is no redirect URI, no
embedded web view and no client secret to leak. Tapping the button shows a
short code and opens Microsoft's device page in the system browser; the user
types the code, picks their account, and the app drops straight onto the main
screen. It is a few taps rather than a silent redirect, and it is the same
handshake the Azure CLI and smart TVs use. The token is refreshed
automatically afterwards, so this happens once per install.

One sharp edge worth knowing about, because it is invisible until it bites:
**personal and work accounts complete on different pages.** The `common`
authority sends everyone to `login.microsoft.com/device`, which is the Entra
page — a personal account that signs in there ends on *"You have reached the
wrong page"* and the app polls forever. The `consumers` authority returns
`microsoft.com/link` instead, which is where personal accounts actually
finish. So the app defaults to `consumers`, and the sign-in screen carries a
**Use a work or school account instead** button that switches to
`organizations` for the other case. Set `ONEPHOTO_TENANT` to override either
default when testing.

## Running it

On a desktop, for development:

```sh
uv sync
ONEPHOTO_CLIENT_ID=your-application-client-id uv run main.py
```

[uv](https://docs.astral.sh/uv/) downloads Python 3.12 and puts everything in
`.venv`; `uv run` uses it without activating anything. The project stays on
3.12 whatever the system's `python3` is: Kivy 2.3.1 and the Cython 0.29 that
python-for-android's recipes need are what it is built and tested with, and
both predate 3.14. The OS never upgrades uv's Python, so an OS update cannot
break the environment.

Building the Android package:

```sh
tools/build-apk.sh                         # APK lands in bin/
tools/build-apk.sh debug deploy run        # build, install and start on a device
```

The first build on a new machine downloads the Android SDK, then stops because
the build tools are missing. Install them, then build again (`buildozer.spec`
explains why, next to `android.skip_update`):

```sh
SDK=~/.buildozer/android/platform/android-sdk
$SDK/tools/bin/sdkmanager --sdk_root=$SDK "build-tools;34.0.0" "platforms;android-34"
```

The Android pieces live in `tools/android/` and are wired up from
`buildozer.spec`: `intent_filters.xml` puts the app in the share sheet as
*Back up to OneDrive*; `java/` is the Java half of backing up with the app
closed, plus the video player, the list of editors and the filter that
keeps a back swipe's first touches from the app; `p4a_hook.py` declares
those services and the player, routes touches through the filter, has the activity
unpack the Python code under a lock it shares with them, and adds a
FileProvider to the manifest (python-for-android's template has no option
for a `<provider>`), which is how Share, Open in, Edit and "Set as" hand
files to other apps; and the spec pulls in `androidx.core` for that
provider. The spec also explains each permission the app asks for.

Use the script rather than calling buildozer directly. p4a re-runs
`python -m venv venv` over its build venv at the start of every build, once for
each architecture, which every time after the first re-seeds ensurepip's pip
over whatever was installed. The two releases are shaped differently — pip 25.3 ships
`build_env.py` as a module, pip 26.x ships `build_env/` as a package — so the
leftover package directory shadows the module and pip imports half of each,
dying with `ImportError: cannot import name 'BuildDependencyInstallError'`.
The script deletes that
venv, and additionally pins pip to the version `ensurepip` bundles so p4a's
`pip install -U pip` becomes a no-op and the two releases can never mix. A
first build has no `ensurepip` to ask yet, so if it fails the script pins pip
and tries once more.

The script starts buildozer with `uv run`, which also puts `cython` on PATH
and sets `VIRTUAL_ENV`. Buildozer decides whether it is inside a virtualenv
purely by looking for that variable; without it, it installs p4a's build
dependencies with `pip install --user`, which pip refuses inside a venv.

`charset-normalizer` is capped at `<3.4` in the requirements for a related
reason: p4a resolves dependencies against Android platform tags, so it picks
PyPI's Android wheel for it, then installs without those tags and pip refuses
the wheel it just chose. Versions below 3.4 predate those wheels and resolve
to the universal build. The cap must use `<` and not `==`, because p4a splits
requirements on `==` and strips the version away before the resolver runs.

The build needs a few system packages:

```sh
sudo apt install -y git zip unzip openjdk-17-jdk autoconf libtool libtool-bin \
    libltdl-dev pkg-config zlib1g-dev libncurses-dev cmake libffi-dev \
    libssl-dev ccache
```

## Testing on the Android emulator

```sh
tools/emulator/setup_emulator.sh              # once: installs a Pixel 9 emulator, no Android Studio needed
tools/emulator/install_desktop_launchers.sh   # once: adds an "OnePhoto (Emulator)" desktop icon
tools/emulator/run_on_emulator.sh             # boots it, installs the newest APK in bin/ and shows the logs
```

`--build` builds the APK first and `--fresh` uninstalls the app first, wiping
its data. Ctrl+C stops the logs and leaves the emulator running. Closing the
emulator also closes the terminal the desktop icon opened. The emulator lives
in `~/Android/Sdk`, where Android Studio would put it.

## Development harnesses

Both run headless against a fake OneDrive and never touch the network:

```sh
uv run tools/selftest.py          # 372 functional checks
uv run tools/preview.py preview/  # screenshots of every screen
uv run tools/make_assets.py       # regenerate icon + presplash
```

## How it is put together

```
main.py                 app shell, screen manager, Android back key,
                        incoming shares, automatic backup
backupservice.py        entry point of Android's backup process
onephoto/
  auth.py               OAuth device code flow, token cache and refresh,
                        granted scopes (read-only vs. write)
  graph.py              Microsoft Graph client; folder listings and covers;
                        downloads and chunked uploads
  cache.py              disk thumbnail cache + download threads; the folder
                        listing cache
  driveindex.py         the drive's tree kept on the device through Graph's
                        change feed: listings and picture counts from memory
  sorting.py            the sort orders and natural name order
  media.py              what counts as a picture or a video; real formats
  transfers.py          full-size originals on demand; saving to the phone
  backup.py             the backup worker: outbox, chosen folders, dedupe
  background.py         backup with the app closed: the app's side of it
  worker.py             ...and the backup process's side
  locks.py              locks and files the two processes share
  localmedia.py         the phone's own folders (MediaStore / a directory)
  droid.py              everything pyjnius: intents, FileProvider URIs,
                        wallpaper, MediaStore, permissions
  app_id.py             the client id baked in at build time
  config.py             JSON settings (startup folder, view mode, sort,
                        hidden albums, backup choices, client id)
  device.py             opening links, clipboard, formatting helpers
  theme.py              the dark palette and metrics
  ui/
    browser.py          the main screen: both view modes
    viewer.py           full-screen pager with zoom, video and actions
    actions.py          share / open / edit / play / download / wallpaper
    manage.py           move / copy / rename / delete / new folder
    dialogs.py          confirmation, name entry, details
    scrolling.py        scrolling that survives time away from the app
    touches.py          telling a touch Android took away
    settings.py         settings and the folder picker
    devicefolders.py    choosing phone folders to back up
    login.py            device-code sign-in (and approving write access)
    tiles.py            RecycleView cells: folder tiles, photo tiles, rows
    widgets.py          icons, rounded images, bars, buttons, toasts
    base.py             screen base class and the bottom sheet
tools/                  offline preview, self-test, asset generation
  android/              share-sheet intent filters, the Java (backup, video
                        player, touch filter, editors), the build hook
```

Some details worth knowing:

* **Streaming, not syncing.** Nothing is downloaded whole until you ask for
  it (share, download, wallpaper). Grids ask Graph for 400 px server-rendered
  thumbnails and the viewer for 1600 px ones, so flicking through a folder
  costs kilobytes rather than megabytes. Everything fetched is cached in the
  app's cache folder, which Android can reclaim: 300 MB for thumbnails and a
  separate 200 MB for full-screen pictures, so flicking through photos never
  pushes the grid out. Least-recently-used files go first, whenever a cache
  passes its cap; Settings clears both. Downloads reuse their connections,
  and thumbnails OneDrive cannot make are remembered rather than asked for
  on every launch.
* **One size stands in for another.** The list reuses a grid thumbnail that
  is already here rather than download a smaller one, a grid tile shows the
  list's small thumbnail until its own arrives, and the viewer starts from
  whichever thumbnail it has.
* **Smooth scrolling.** Tiles check an in-memory record of what is on disk
  rather than the disk itself, and moving a tile shifts its drawing instead
  of rebuilding it. Decoded thumbnails are kept for ten minutes; only the
  last few full-screen pictures stay decoded, which keeps memory in check.
* **Paint first, check second.** Every folder listing is kept on the device.
  Opening a folder paints what was there last time at once and the fresh
  listing replaces it when it arrives; offline, the saved copy simply stays
  up. Going back returns to where you had scrolled.
* **The picture on screen loads first.** The thumbnail cache serves the
  newest request first, so the viewer asks for the neighbours before the
  picture on screen, and asks for two pictures further on before either, so
  the next swipes are usually already on disk. Kivy's image loader is also
  allowed to decode and upload more pictures per frame than its default
  two, so a grid fills in at once instead of in stripes.
* **The drive on the device.** In the background the app keeps a copy of
  the drive's tree -- names, sizes, dates, which items are pictures, but no
  picture data -- using OneDrive's change feed. The first sync pages through
  every item once, up to 999 at a time (resuming where it stopped if
  interrupted); after that a sync asks only for what changed, usually one
  small request. Once it is ready, a folder opens straight from the copy -- it is loaded as the app
  starts, so the first screen uses it too -- while a check for changes
  (at most every 15 seconds) runs behind it; if that check changes
  anything in the folder on screen, the folder redraws itself. Picture
  counts for a whole subtree are worked out in memory with no requests at
  all, and remembered until something below the folder changes. The copy is kept in memory and
  stored in SQLite, one compact row per item, so every sync that finds
  changes saves them straight away by writing just those rows. The file is
  compacted when deletions have left much of it empty. A hundred thousand
  items take about 10 MB on disk and 30 MB of memory. Until the first sync finishes,
  or if OneDrive stops accepting the saved change link (then the copy is
  rebuilt), folders are listed the ordinary way described below. Signing
  out or clearing the cache in Settings deletes the copy.
* **Counts without blocking.** Without the drive copy, each subfolder's
  whole tree is listed in the background, breadth-first and one level of
  every tree at a time, with each folder listed exactly once, for its picture count and
  cover. Tiles appear with the folder's own listing and their counts climb
  as levels come in. Finished counts are saved, so a folder seen before
  shows its counts at once, and a folder listed in the last three minutes
  is not listed again -- going one folder deeper reuses what the parent's
  count just listed. **Reload** in the ⋮ menu counts everything afresh. At
  most 2000 folders are listed per screen, after which a count stays at
  "N+ photos". New counts update their tiles in place; the pictures are
  sorted once per listing, not at every update.
* **Icons are drawn, not fonts.** Every glyph is canvas geometry, so nothing
  depends on which fonts a device happens to ship.

## Measuring performance

**Settings → Diagnostics → Performance log** records how long things take on
the device: startup, every folder load (and whether it came from the drive
copy or the network, and how many requests it made), subfolder counts, view
switches, drive copy syncs, backup runs, and -- summed every ten seconds --
network requests, thumbnail downloads, decoding, full-screen pictures and
frames (how many ran slow, and the worst). It holds timings and counts only:
no names of files, folders or accounts, and no addresses. **Send
performance log** hands the file to any app that shares text; it trims
itself at 2 MB. Lines look like:

```
    4.735 folder.loaded depth=2 files=2 folders=2 mode=photos ms=22.8 requests=1 source=index
    9.699 frames n=964 slow=10 worst_ms=1017.4 screen=browser
    9.699 summary request.children.ms n=13 avg=22.3 max=27.5
```

## Limits

* Backup only ever adds files, and the app never changes or deletes files
  on the phone. What you delete or move in OneDrive is not uploaded again by
  backup, unless the app has been reinstalled since.
* Android decides when backups in the background run, so "about hourly"
  can be several hours for an app that is rarely opened or on a low battery.
  On the desktop, backup runs only while the app is open.
* Moving and copying work within your own OneDrive.
* The self-test and preview run the Android-only code (`droid.py`) through
  its desktop fallbacks; sharing, MediaStore, the wallpaper, incoming
  shares, the video player, the editor list and back swipes are only
  exercised on a device.

## License

Copyright (C) 2026 renchelm.

OnePhoto is free software: you can redistribute it and modify it under the
terms of the **GNU General Public License**, either version 3 or (at your
option) any later version. The full text is in [LICENSE](LICENSE).

In short: read it, fork it, build it for yourself, send patches. If you
distribute a modified version — including shipping one to an app store — the
GPL requires you to release your source under the same license.

The copyright holder is not bound by these terms and reserves the right to
distribute OnePhoto under other terms, including commercially. Contributions
are welcome, but a contributor licence agreement may be requested before a
pull request is merged.
