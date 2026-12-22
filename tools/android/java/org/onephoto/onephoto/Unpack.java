// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.content.Context;
import android.util.Log;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.channels.FileLock;

import org.kivy.android.PythonUtil;

/**
 * Unpacks the Python code, one process at a time.
 *
 * p4a unpacks it when the activity starts, deleting the old copy first.  A
 * backup can now be the first thing to run after an update, and can be
 * starting just as the app is opened, so both go through here: whoever is
 * second waits, then finds the versions current and does nothing.
 * tools/android/p4a_hook.py points PythonActivity at this.
 */
public final class Unpack {
    private Unpack() {}

    public static synchronized void ensure(Context context) {
        // Outside app/, which unpacking deletes.
        File lockFile = new File(context.getFilesDir(), "unpack.lock");
        try (RandomAccessFile file = new RandomAccessFile(lockFile, "rw");
                FileLock lock = file.getChannel().lock()) {
            unpack(context);
        } catch (IOException e) {
            Log.w("OnePhotoBackup", "No unpack lock", e);
            unpack(context);
        }
    }

    private static void unpack(Context context) {
        File root = new File(context.getFilesDir(), "app");
        PythonUtil.unpackAsset(context, "private", root, true);
        PythonUtil.unpackPyBundle(
                context,
                context.getApplicationInfo().nativeLibraryDir + "/libpybundle",
                root,
                false);
    }
}
