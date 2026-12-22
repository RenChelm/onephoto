// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.content.ClipData;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.net.Uri;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * The apps that can edit one particular kind of file.
 *
 * Android's chooser lists whatever answers ACTION_EDIT, which includes
 * apps that claim every file there is (text editors, file managers), apps
 * this one may not start, and -- for GIF or RAW -- editors that claim
 * every "image/*" and then refuse the picture.  Those are left out.  What
 * cannot be known is an app declaring a format it fails at: Android has
 * only the app's own word for it.
 */
public final class Editors {
    private Editors() {}

    /**
     * "package/class\tlabel" for each.  With ``exact``, only apps naming
     * ``mime`` itself, rather than every image, count.
     */
    public static String[] find(Context context, Uri uri, String mime, boolean exact) {
        List<String> found = new ArrayList<>();
        int slash = mime.indexOf('/');
        if (slash <= 0) {
            return new String[0];
        }
        String major = mime.substring(0, slash);
        if (!major.equals("image") && !major.equals("video")) {
            exact = true;
        }
        PackageManager packages = context.getPackageManager();
        // Who would also take a type nobody has heard of?
        Set<String> anyFile = names(query(packages, uri, "application/x-onephoto-probe"));
        Set<String> anyOfKind = names(query(packages, uri, major + "/x-onephoto-probe"));
        Set<String> listed = new HashSet<>();

        for (ResolveInfo info : query(packages, uri, mime)) {
            ActivityInfo app = info.activityInfo;
            if (app == null || !app.exported || app.packageName.equals(context.getPackageName())) {
                continue;
            }
            if (app.permission != null
                    && context.checkSelfPermission(app.permission)
                            != PackageManager.PERMISSION_GRANTED) {
                continue; // Starting it would be refused.
            }
            String name = name(app);
            boolean supported;
            if (exact) {
                supported = declares(info.filter, mime) || !anyOfKind.contains(name);
            } else {
                supported = declares(info.filter, mime)
                        || declares(info.filter, major)
                        || declares(info.filter, major + "/*")
                        || !anyFile.contains(name);
            }
            if (supported && listed.add(name)) {
                CharSequence label = info.loadLabel(packages);
                found.add(name + "\t" + (label == null ? app.packageName : label.toString()));
            }
        }
        return found.toArray(new String[0]);
    }

    @SuppressWarnings("deprecation")
    private static List<ResolveInfo> query(PackageManager packages, Uri uri, String mime) {
        Intent intent = new Intent(Intent.ACTION_EDIT).setDataAndType(uri, mime);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        return packages.queryIntentActivities(
                intent, PackageManager.MATCH_DEFAULT_ONLY | PackageManager.GET_RESOLVED_FILTER);
    }

    private static Set<String> names(List<ResolveInfo> infos) {
        Set<String> names = new HashSet<>();
        for (ResolveInfo info : infos) {
            if (info.activityInfo != null) {
                names.add(name(info.activityInfo));
            }
        }
        return names;
    }

    private static String name(ActivityInfo app) {
        return app.packageName + "/" + app.name;
    }

    private static boolean declares(IntentFilter filter, String type) {
        if (filter == null) {
            return false;
        }
        // Read directly: hasDataType() would let */* match anything.
        for (int i = 0; i < filter.countDataTypes(); i++) {
            if (type.equalsIgnoreCase(filter.getDataType(i))) {
                return true;
            }
        }
        return false;
    }

    /** Open ``uri`` in the app picked from find(). */
    public static void edit(Context context, Uri uri, String mime, String component) {
        Intent intent = new Intent(Intent.ACTION_EDIT).setDataAndType(uri, mime);
        intent.setComponent(ComponentName.unflattenFromString(component));
        intent.setClipData(ClipData.newRawUri("", uri));
        intent.addFlags(
                Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        context.startActivity(intent);
    }
}
