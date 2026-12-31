[app]

title = OnePhoto
package.name = onephoto
package.domain = org.onephoto

source.dir = .
source.include_exts = py,png,jpg,jpeg,kv,atlas,json
source.include_patterns = assets/*
# Keep the desktop virtualenv, dev harnesses and build output out of the APK.
source.exclude_dirs = tools, tests, bin, preview, .buildozer, kivyenv, __pycache__
source.exclude_patterns = *.pyc, *.log, preview/*

version = 0.2.0

# openssl + certifi give requests a working TLS stack on device; the android
# recipe provides the activity bindings used to open the sign-in page.
# sqlite3 is not part of p4a's Python unless asked for: the drive index
# (onephoto/driveindex.py) stores the drive's tree in it.
# charset-normalizer is capped deliberately, and with "<" rather than "==".
# p4a resolves dependencies by running `pip --dry-run --platform=android_24_
# ...`, so for requests it picks PyPI's official Android wheel and writes
# that URL into its generated requirements.txt -- then installs that file
# *without* the platform flags, and pip rejects the wheel it just chose
# ("is not a supported wheel on this platform").  Versions below 3.4 predate
# those Android wheels and resolve to the universal py3-none-any build.
# The cap has to be "<": p4a splits requirements on "==" and strips the
# version into an environment variable before the resolver ever sees it, so
# an "==" pin silently has no effect on what gets resolved.
requirements = python3,kivy==2.3.1,openssl,sqlite3,certifi,requests,urllib3,idna,charset-normalizer<3.4,android

presplash.filename = %(source.dir)s/assets/presplash.png
icon.filename = %(source.dir)s/assets/icon.png

orientation = portrait
fullscreen = 0

#
# Android specific
#
android.presplash_color = #101014

# INTERNET / ACCESS_NETWORK_STATE: OneDrive, and "Only on Wi-Fi" backups.
# SET_WALLPAPER: "Set as wallpaper" (granted at install, no prompt).
# READ_MEDIA_IMAGES / READ_MEDIA_VIDEO (Android 13+) and READ_EXTERNAL_STORAGE
# (Android 12 and older): reading the phone folders chosen for backup; asked
# for only when the user opens that screen.
# WRITE_EXTERNAL_STORAGE: saving downloads on Android 9 and older; Android 10+
# saves through MediaStore, which needs no permission.
# Backups with the app closed (tools/android/java):
# * FOREGROUND_SERVICE, FOREGROUND_SERVICE_DATA_SYNC (Android 14+): a backup
#   started in the app carries on when it is left or closed;
# * RECEIVE_BOOT_COMPLETED: the scheduled backups outlive a restart;
# * WAKE_LOCK: such a backup carries on with the screen off;
# * POST_NOTIFICATIONS (Android 13+): its progress, and when it needs the
#   user.  Asked for at "Back up now"; backups work without it.
android.permissions = INTERNET, ACCESS_NETWORK_STATE, SET_WALLPAPER, READ_MEDIA_IMAGES, READ_MEDIA_VIDEO, (name=android.permission.READ_EXTERNAL_STORAGE;maxSdkVersion=32), (name=android.permission.WRITE_EXTERNAL_STORAGE;maxSdkVersion=28), FOREGROUND_SERVICE, FOREGROUND_SERVICE_DATA_SYNC, RECEIVE_BOOT_COMPLETED, WAKE_LOCK, POST_NOTIFICATIONS

# The Java half of backing up with the app closed; see onephoto/background.py.
# tools/android/p4a_hook.py declares its services.
android.add_src = tools/android/java

# Appear in the share sheet as "Back up to OneDrive" for pictures and videos,
# which is how Samsung Gallery hands its pictures over.
android.manifest.intent_filters = tools/android/intent_filters.xml

# Share / Open in / Set as give other apps content:// URIs through androidx's
# FileProvider.  1.13.1 is the newest androidx.core that builds against
# android.api = 34.  The hook adds the <provider> element to the manifest,
# which p4a's template has no option for.
android.gradle_dependencies = androidx.core:core:1.13.1
android.enable_androidx = True
p4a.hook = tools/android/p4a_hook.py

android.api = 34

# Buildozer 1.6.0 otherwise tries to install the newest build tools, and fails
# when that is a preview (it looks for "38.0.0rc2" instead of "38.0.0-rc2").
# With this on, the SDK packages are installed by hand, and again if
# android.api changes:
#   SDK=~/.buildozer/android/platform/android-sdk
#   $SDK/tools/bin/sdkmanager --sdk_root=$SDK "build-tools;34.0.0" "platforms;android-34"
android.skip_update = True
android.minapi = 24
android.ndk_api = 24
android.archs = arm64-v8a, armeabi-v7a

# The OneDrive refresh token lives in app-private storage -- keep it out of
# device backups.
android.allow_backup = False

android.logcat_filters = *:S python:D
p4a.bootstrap = sdl2


[buildozer]

log_level = 2
warn_on_root = 1
build_dir = ./.buildozer
bin_dir = ./bin
