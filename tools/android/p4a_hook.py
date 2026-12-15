# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""python-for-android build hook: declare OnePhoto's FileProvider.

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

    res_xml = os.path.join("src", "main", "res", "xml")
    os.makedirs(res_xml, exist_ok=True)
    with open(os.path.join(res_xml, PATHS_RESOURCE + ".xml"), "w",
              encoding="utf-8") as fh:
        fh.write(PATHS_XML)
