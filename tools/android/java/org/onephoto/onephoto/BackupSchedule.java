// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.os.Build;
import android.os.PersistableBundle;
import android.provider.MediaStore;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;

/**
 * When Android starts a backup by itself.  Three jobs:
 *
 * PERIODIC, about hourly, outlives reboots and app updates.
 * NEW_MEDIA runs soon after a picture or video is added.  Android cannot
 * keep such a job over a reboot and it fires once, so it is armed again
 * after every run.
 * RESUME carries on a run that was cut short.
 *
 * Scheduling a job that is already pending restarts its wait, and stops it
 * if it is running, so jobs are left alone unless something changed.
 */
public final class BackupSchedule {
    static final int PERIODIC = 7101;
    static final int NEW_MEDIA = 7102;
    static final int RESUME = 7103;

    static final String MODES = "modes";
    private static final long MINUTE = 60 * 1000L;
    private static final String STATE = "backup_schedule";

    private BackupSchedule() {}

    private static JobScheduler scheduler(Context context) {
        return (JobScheduler) context.getSystemService(Context.JOB_SCHEDULER_SERVICE);
    }

    private static JobInfo.Builder job(Context context, int id, boolean wifiOnly) {
        return new JobInfo.Builder(id, new ComponentName(context, BackupJobService.class))
                .setRequiredNetworkType(
                        wifiOnly ? JobInfo.NETWORK_TYPE_UNMETERED : JobInfo.NETWORK_TYPE_ANY);
    }

    /** Make the automatic jobs match the settings.  Either process may call this. */
    public static void apply(Context context, boolean automatic, boolean wifiOnly) {
        // Kept in a file: shared preferences do not work across processes.
        byte[] state = {(byte) (automatic ? 1 : 0), (byte) (wifiOnly ? 1 : 0)};
        try (FileOutputStream out =
                new FileOutputStream(new File(context.getFilesDir(), STATE))) {
            out.write(state);
        } catch (IOException e) {
            Log.w(BackupHost.TAG, "Could not save the schedule", e);
        }
        arm(context, automatic, wifiOnly);
    }

    private static boolean[] saved(Context context) {
        byte[] state = new byte[2];
        try (FileInputStream in = new FileInputStream(new File(context.getFilesDir(), STATE))) {
            if (in.read(state) == 2) {
                return new boolean[] {state[0] == 1, state[1] == 1};
            }
        } catch (IOException e) {
            // Never scheduled.
        }
        return new boolean[] {false, true};
    }

    static void rearm(Context context) {
        boolean[] state = saved(context);
        arm(context, state[0], state[1]);
    }

    private static void arm(Context context, boolean automatic, boolean wifiOnly) {
        JobScheduler jobs = scheduler(context);
        if (!automatic) {
            jobs.cancel(PERIODIC);
            jobs.cancel(NEW_MEDIA);
            return;
        }
        int network = wifiOnly ? JobInfo.NETWORK_TYPE_UNMETERED : JobInfo.NETWORK_TYPE_ANY;
        try {
            JobInfo periodic = jobs.getPendingJob(PERIODIC);
            if (periodic == null || periodic.getNetworkType() != network) {
                JobInfo.Builder builder =
                        job(context, PERIODIC, wifiOnly).setPeriodic(60 * MINUTE).setPersisted(true);
                if (Build.VERSION.SDK_INT >= 26) {
                    builder.setRequiresBatteryNotLow(true);
                }
                jobs.schedule(builder.build());
            }
            // A running job is still "pending", but has used up its trigger:
            // BackupHost cancels it before it gets here.
            JobInfo media = jobs.getPendingJob(NEW_MEDIA);
            if (media == null || media.getNetworkType() != network) {
                int flags = JobInfo.TriggerContentUri.FLAG_NOTIFY_FOR_DESCENDANTS;
                jobs.schedule(
                        job(context, NEW_MEDIA, wifiOnly)
                                .addTriggerContentUri(new JobInfo.TriggerContentUri(
                                        MediaStore.Images.Media.EXTERNAL_CONTENT_URI, flags))
                                .addTriggerContentUri(new JobInfo.TriggerContentUri(
                                        MediaStore.Video.Media.EXTERNAL_CONTENT_URI, flags))
                                // A burst of shots goes up as one run.
                                .setTriggerContentUpdateDelay(MINUTE / 2)
                                .setTriggerContentMaxDelay(5 * MINUTE)
                                .build());
            }
        } catch (RuntimeException e) {
            Log.w(BackupHost.TAG, "Could not schedule backups", e);
        }
    }

    /** Carry on with ``modes`` once there is a network, after ``delaySeconds``. */
    public static void resume(Context context, int modes, int delaySeconds) {
        try {
            JobScheduler jobs = scheduler(context);
            JobInfo pending = jobs.getPendingJob(RESUME);
            if (pending != null) {
                modes |= pending.getExtras().getInt(MODES, 0);
            }
            // Back up now and shared items use any connection.  Every automatic
            // run has SHARED set, so that alone says nothing is waiting to share.
            boolean shared =
                    (modes & BackupHost.SHARED) != 0
                            && ((modes & BackupHost.FOLDERS) == 0 || hasShared(context));
            boolean anyNetwork = shared || (modes & BackupHost.MANUAL) != 0;
            PersistableBundle extras = new PersistableBundle();
            extras.putInt(MODES, modes);
            jobs.schedule(
                    job(context, RESUME, !anyNetwork && saved(context)[1])
                            .setMinimumLatency(delaySeconds * 1000L)
                            .setPersisted(true)
                            .setExtras(extras)
                            .build());
        } catch (RuntimeException e) {
            Log.w(BackupHost.TAG, "Could not schedule the rest of the backup", e);
        }
    }

    private static boolean hasShared(Context context) {
        String[] waiting = new File(context.getFilesDir(), "outbox").list();
        return waiting != null && waiting.length > 0;
    }

    /** What a RESUME job is waiting to do. */
    static int waiting(Context context) {
        JobInfo pending = scheduler(context).getPendingJob(RESUME);
        return pending == null ? 0 : pending.getExtras().getInt(MODES, 0);
    }

    static void cancelResume(Context context) {
        scheduler(context).cancel(RESUME);
    }

    static void cancelNewMedia(Context context) {
        scheduler(context).cancel(NEW_MEDIA);
    }

    /** Signed out: nothing is left to do. */
    public static void forget(Context context) {
        apply(context, false, true);
        cancelResume(context);
    }
}
