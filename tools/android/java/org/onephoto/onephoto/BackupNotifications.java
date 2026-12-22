// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/** The progress notification, and the one that asks for the user. */
final class BackupNotifications {
    static final int RUNNING = 7101;
    private static final int ATTENTION = 7102;
    private static final String PROGRESS_CHANNEL = "backup_progress";
    private static final String ATTENTION_CHANNEL = "backup_attention";
    private static final int PENDING =
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT;

    private BackupNotifications() {}

    private static NotificationManager manager(Context context) {
        return (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
    }

    @SuppressWarnings("deprecation")
    private static Notification.Builder builder(
            Context context, String channel, String name, int importance) {
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            manager(context).createNotificationChannel(
                    new NotificationChannel(channel, name, importance));
            builder = new Notification.Builder(context, channel);
        } else {
            builder = new Notification.Builder(context);
        }
        Intent open = context.getPackageManager().getLaunchIntentForPackage(
                context.getPackageName());
        if (open != null) {
            builder.setContentIntent(PendingIntent.getActivity(context, 0, open, PENDING));
        }
        return builder;
    }

    @SuppressWarnings("deprecation")
    static Notification running(Context context, String text, int done, int total) {
        Intent stop =
                new Intent(context, BackupService.class).setAction(BackupService.ACTION_STOP);
        return builder(context, PROGRESS_CHANNEL, "Backup progress",
                        NotificationManager.IMPORTANCE_LOW)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle("Backing up to OneDrive")
                .setContentText(text)
                .setProgress(total, done, total == 0)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .addAction(0, "Stop", PendingIntent.getService(context, 1, stop, PENDING))
                .build();
    }

    static void update(Context context, String text, int done, int total) {
        manager(context).notify(RUNNING, running(context, text, done, total));
    }

    /** An empty text takes the notification away. */
    static void attention(Context context, String text) {
        if (text.isEmpty()) {
            manager(context).cancel(ATTENTION);
            return;
        }
        Notification notification =
                builder(context, ATTENTION_CHANNEL, "Backup needs attention",
                                NotificationManager.IMPORTANCE_DEFAULT)
                        .setSmallIcon(android.R.drawable.stat_notify_error)
                        .setContentTitle("Backup needs you")
                        .setContentText(text)
                        .setStyle(new Notification.BigTextStyle().bigText(text))
                        .setAutoCancel(true)
                        .setOnlyAlertOnce(true)
                        .build();
        manager(context).notify(ATTENTION, notification);
    }
}
