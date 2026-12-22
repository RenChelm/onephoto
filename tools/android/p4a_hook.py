# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""python-for-android build hook: what p4a's templates have no option for.

Sharing a picture, opening it in another app and "Set as" all hand another
app a content:// URI for a file in OnePhoto's cache; Android refuses file://
URIs into private storage.  androidx's FileProvider serves those URIs, but
p4a's manifest template has no way to add a <provider> element, so this
hook adds one after p4a renders the manifest and before gradle builds it.

Wired up by ``p4a.hook`` in buildozer.spec; FileProvider itself comes from
``android.gradle_dependencies``.  The provider exposes exactly one folder,
``originals/`` under the cache directory -- see onephoto/droid.py.

``${applicationId}`` is a gradle manifest placeholder, so the authority
follows the package name without this file having to know it.

The hook also opts the app in to Android's own back handling
(``enableOnBackInvokedCallback``), so a back swipe reaches the callback
onephoto/droid.py registers instead of letting the system end the
activity -- which, with python-for-android, leaves a black screen until the
app is force-closed.

For backups with the app closed it declares the two services in
tools/android/java, both in the :backup process (p4a's own --service can
only declare plain Python services, which jobs cannot start), and has
PythonActivity unpack the Python code through Unpack.java, so that the
activity and a backup never unpack over each other.

It also declares the video player's activity, lets the app see which apps
can edit a file (Android 11 hides other apps otherwise), and has
PythonActivity pass every touch through BackSwipeFilter.java, so that the
first touches of a back swipe never reach the app.
"""

import os

PATHS_RESOURCE = "onephoto_file_paths"

PROVIDER = """
        <provider
            android:name="androidx.core.content.FileProvider"
            android:authorities="${applicationId}.fileprovider"
            android:exported="false"
            android:grantUriPermissions="true">
            <meta-data
                android:name="android.support.FILE_PROVIDER_PATHS"
                android:resource="@xml/%s" />
        </provider>
""" % PATHS_RESOURCE

SERVICES = """
        <service
            android:name="org.onephoto.onephoto.BackupService"
            android:exported="false"
            android:foregroundServiceType="dataSync"
            android:process=":backup" />
        <service
            android:name="org.onephoto.onephoto.BackupJobService"
            android:exported="false"
            android:permission="android.permission.BIND_JOB_SERVICE"
            android:process=":backup" />
"""

PLAYER = """
        <activity
            android:name="org.onephoto.onephoto.VideoPlayerActivity"
            android:exported="false"
            android:configChanges="orientation|screenSize|screenLayout|smallestScreenSize|keyboardHidden|uiMode|density"
            android:screenOrientation="fullSensor"
            android:theme="@android:style/Theme.DeviceDefault.NoActionBar.Fullscreen" />
"""
QUERIES = """    <queries>
        <intent>
            <action android:name="android.intent.action.EDIT" />
            <data android:mimeType="*/*" />
        </intent>
    </queries>
"""

ACTIVITY = os.path.join("src", "main", "java", "org", "kivy", "android",
                        "PythonActivity.java")
P4A_UNPACK = """            PythonUtil.unpackAsset(mActivity, "private", app_root_file, true);
            PythonUtil.unpackPyBundle(
                    mActivity,
                    getApplicationInfo().nativeLibraryDir + "/" + "libpybundle",
                    app_root_file,
                    false);
"""
LOCKED_UNPACK = """            org.onephoto.onephoto.Unpack.ensure(mActivity);
"""

ACTIVITY_FIELD = """    public static PythonActivity mActivity = null;
"""
TOUCH_FILTER = ACTIVITY_FIELD + """
    private org.onephoto.onephoto.BackSwipeFilter mBackSwipeFilter;

    @Override
    public boolean dispatchTouchEvent(android.view.MotionEvent event) {
        if (mBackSwipeFilter == null) {
            mBackSwipeFilter = new org.onephoto.onephoto.BackSwipeFilter(
                    this, touch -> super.dispatchTouchEvent(touch));
        }
        return mBackSwipeFilter.dispatch(event);
    }
"""

PATHS_XML = """<?xml version="1.0" encoding="utf-8"?>
<paths>
    <cache-path name="originals" path="originals/" />
</paths>
"""


def after_apk_build(toolchain):
    """Runs inside the dist directory, after the manifest is rendered."""
    manifest = os.path.join("src", "main", "AndroidManifest.xml")
    with open(manifest, "r", encoding="utf-8") as fh:
        text = fh.read()
    original = text
    if "androidx.core.content.FileProvider" not in text:
        if text.count("</application>") != 1:
            raise RuntimeError("p4a_hook: cannot find </application> in %s"
                               % manifest)
        text = text.replace("</application>",
                            PROVIDER + "    </application>")
    if "org.onephoto.onephoto.BackupJobService" not in text:
        text = text.replace("</application>",
                            SERVICES + "    </application>")
    if "org.onephoto.onephoto.VideoPlayerActivity" not in text:
        text = text.replace("</application>",
                            PLAYER + "    </application>")
    if "<queries>" not in text:
        if text.count("<application") != 1:
            raise RuntimeError("p4a_hook: cannot find <application in %s"
                               % manifest)
        text = text.replace("<application", QUERIES + "    <application")
    if "enableOnBackInvokedCallback" not in text:
        if text.count("<application") != 1:
            raise RuntimeError("p4a_hook: cannot find <application in %s"
                               % manifest)
        text = text.replace(
            "<application",
            '<application android:enableOnBackInvokedCallback="true"')
    if text != original:
        with open(manifest, "w", encoding="utf-8") as fh:
            fh.write(text)

    # The dist keeps this file between builds, so it may be done already.
    with open(ACTIVITY, "r", encoding="utf-8") as fh:
        java = fh.read()
    patched = java
    for what, before, after in (("unpacking", P4A_UNPACK, LOCKED_UNPACK),
                                ("activity", ACTIVITY_FIELD, TOUCH_FILTER)):
        if after in patched:
            continue
        if patched.count(before) != 1:
            raise RuntimeError("p4a_hook: cannot find the %s in %s; "
                               "has python-for-android changed?"
                               % (what, ACTIVITY))
        patched = patched.replace(before, after)
    if patched != java:
        with open(ACTIVITY, "w", encoding="utf-8") as fh:
            fh.write(patched)

    res_xml = os.path.join("src", "main", "res", "xml")
    os.makedirs(res_xml, exist_ok=True)
    with open(os.path.join(res_xml, PATHS_RESOURCE + ".xml"), "w",
              encoding="utf-8") as fh:
        fh.write(PATHS_XML)
