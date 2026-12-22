// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

/**
 * A backup started with the app in front.  A foreground service, with a
 * notification, so leaving or closing the app does not end it.  Android 12
 * and later only let one start while the app is visible; otherwise the
 * work goes to a job.
 */
public class BackupService extends Service {
    static final String ACTION_STOP = "org.onephoto.onephoto.STOP_BACKUP";

    private int lastStartId;

    /** From the app: run ``modes``, as a service if Android allows it. */
    public static void start(Context context, int modes) {
        Intent intent =
                new Intent(context, BackupService.class).putExtra(BackupSchedule.MODES, modes);
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (RuntimeException e) {
            Log.i(BackupHost.TAG, "Not visible: backing up as a job instead", e);
            BackupSchedule.resume(context, modes, 0);
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        synchronized (BackupHost.class) {
            lastStartId = startId;
            if (intent != null && ACTION_STOP.equals(intent.getAction())) {
                BackupHost.userStop(this);
                // With nothing running there is nothing else to end this.
                if (!BackupHost.holdsService(this)) {
                    stopSelfResult(startId);
                }
                return START_NOT_STICKY;
            }
            int modes = intent == null ? 0 : intent.getIntExtra(BackupSchedule.MODES, 0);
            try {
                // Must happen within seconds, every time startForegroundService
                // was used, whatever follows.
                if (Build.VERSION.SDK_INT >= 29) {
                    startForeground(
                            BackupNotifications.RUNNING,
                            BackupNotifications.running(this, "Getting ready...", 0, 0),
                            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
                } else {
                    startForeground(
                            BackupNotifications.RUNNING,
                            BackupNotifications.running(this, "Getting ready...", 0, 0));
                }
            } catch (RuntimeException e) {
                Log.w(BackupHost.TAG, "No foreground service", e);
                BackupSchedule.resume(this, modes, 0);
                stopSelf(startId);
                return START_NOT_STICKY;
            }
            if (modes == 0) {
                end();
            } else {
                BackupHost.serviceStarted(this, modes);
            }
        }
        return START_NOT_STICKY;
    }

    @SuppressWarnings("deprecation")
    void end() {
        stopForeground(true);
        stopSelfResult(lastStartId);
    }

    @Override
    public void onDestroy() {
        BackupHost.serviceDestroyed(this);
        super.onDestroy();
    }
}
