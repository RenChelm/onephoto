// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.job.JobParameters;
import android.app.job.JobService;
import android.content.Context;
import android.os.PowerManager;
import android.util.Log;
import android.util.SparseArray;

import java.io.File;

import org.kivy.android.PythonService;
import org.kivy.android.PythonUtil;

/**
 * The :backup process's one Python interpreter, and what keeps it alive.
 *
 * The foreground service and the jobs only ask for work and hold the
 * process up; backupservice.py takes the work with awaitWork(), a run at a
 * time, and reports with finished().  Python cannot be started twice in a
 * process, so it never returns: between runs it waits in awaitWork().
 */
public final class BackupHost {
    static final String TAG = "OnePhotoBackup";

    // The same values as in onephoto/background.py.
    public static final int SHARED = 1;
    public static final int FOLDERS = 2;
    public static final int MANUAL = 4;

    public static final int CONTINUE = 0;
    public static final int STOPPED_BY_USER = 1;
    public static final int STOPPED_BY_SYSTEM = 2;

    private static final int SOON_SECONDS = 60;
    // If the whole process is killed, this job picks the run up.
    private static final int GUARD_SECONDS = 15 * 60;
    private static final long WAKE_MS = 10 * 60 * 1000L;

    private static final class Job {
        final JobService service;
        final JobParameters params;

        Job(JobService service, JobParameters params) {
            this.service = service;
            this.params = params;
        }
    }

    private static final SparseArray<Job> jobs = new SparseArray<>();
    private static BackupService service;
    private static Context app;
    private static Thread python;
    private static PowerManager.WakeLock wake;
    private static int requested;
    private static int current;
    private static int stop = CONTINUE;

    private BackupHost() {}

    // -- from the components (main thread) --

    static synchronized void jobStarted(JobService from, JobParameters params) {
        jobs.put(params.getJobId(), new Job(from, params));
        int modes = params.getExtras().getInt(BackupSchedule.MODES, 0);
        if (modes == 0) {
            modes = SHARED | FOLDERS;
        }
        // The end of a run cancels RESUME, so the run takes that work on.
        request(from, modes | BackupSchedule.waiting(from));
    }

    static synchronized void jobStopped(JobService from, JobParameters params) {
        int id = params.getJobId();
        Job held = jobs.get(id);
        if (held == null) {
            return; // Ended by us.
        }
        jobs.remove(id);
        Context context = from.getApplicationContext();
        if (jobs.size() == 0 && service == null) {
            int left = current | requested;
            requested = 0;
            if (current != 0 && stop == CONTINUE) {
                stop = STOPPED_BY_SYSTEM;
            }
            if (left != 0 && stop != STOPPED_BY_USER) {
                BackupSchedule.resume(context, left, SOON_SECONDS);
            }
        }
        if (id == BackupSchedule.NEW_MEDIA) {
            BackupSchedule.cancelNewMedia(context);
            BackupSchedule.rearm(context);
        }
    }

    static synchronized void serviceStarted(BackupService from, int modes) {
        service = from;
        holdAwake(from);
        modes |= BackupSchedule.waiting(from);
        BackupSchedule.resume(from, modes, GUARD_SECONDS);
        request(from, modes);
    }

    static synchronized boolean holdsService(BackupService from) {
        return service == from;
    }

    static synchronized void serviceDestroyed(BackupService from) {
        if (service != from) {
            return;
        }
        service = null;
        releaseWake();
        if (jobs.size() == 0 && current != 0 && stop == CONTINUE) {
            stop = STOPPED_BY_SYSTEM;
        }
    }

    public static synchronized void userStop(Context context) {
        requested = 0;
        if (current != 0) {
            stop = STOPPED_BY_USER;
            BackupSchedule.cancelResume(context);
        } else if (service != null || jobs.size() > 0) {
            // Pressed before Python took the work.
            release(context.getApplicationContext(), 0, 0);
        }
    }

    private static void request(Context context, int modes) {
        app = context.getApplicationContext();
        requested |= modes;
        BackupHost.class.notifyAll();
        if (python == null) {
            python = new Thread(BackupHost::runPython, "backup-python");
            python.start();
        }
    }

    private static void runPython() {
        try {
            Unpack.ensure(app);
            String root = new File(app.getFilesDir(), "app").getAbsolutePath();
            PythonUtil.loadLibraries(
                    new File(root), new File(app.getApplicationInfo().nativeLibraryDir));
            // Declared on PythonService, whose class loader is then the one
            // Python's main thread finds this APK's classes with.
            PythonService.nativeStart(
                    app.getFilesDir().getAbsolutePath(),
                    root,
                    "backupservice.py",
                    "backup",
                    root,
                    root + ":" + root + "/lib",
                    "");
        } catch (Throwable e) {
            Log.e(TAG, "The backup process could not start", e);
        }
        synchronized (BackupHost.class) {
            // Python cannot start again in this process: try again in a new one.
            release(app, current | requested, GUARD_SECONDS);
        }
        android.os.Process.killProcess(android.os.Process.myPid());
    }

    // -- from Python --

    public static synchronized Context context() {
        return app;
    }

    /** Waits for work; returns what to do. */
    public static synchronized int awaitWork() throws InterruptedException {
        while (requested == 0) {
            BackupHost.class.wait();
        }
        current = requested;
        requested = 0;
        stop = CONTINUE;
        return current;
    }

    public static synchronized int stopReason() {
        return stop;
    }

    public static synchronized void progress(String text, int done, int total) {
        if (service != null) {
            holdAwake(service);
            BackupNotifications.update(service, text, done, total);
        }
    }

    public static synchronized void attention(String text) {
        if (app != null) {
            BackupNotifications.attention(app, text);
        }
    }

    /** The run is over; ``left`` is what still needs doing, after ``delaySeconds``. */
    public static synchronized void finished(int left, int delaySeconds) {
        current = 0;
        if (stop == STOPPED_BY_USER) {
            left = 0;
        }
        stop = CONTINUE;
        if (requested != 0 && (service != null || jobs.size() > 0)) {
            requested |= left; // Straight on to the next run.
            return;
        }
        release(app, left | requested, delaySeconds);
    }

    private static void release(Context context, int left, int delaySeconds) {
        requested = 0;
        // Forgotten first: rescheduling a running job makes Android stop it.
        SparseArray<Job> ended = jobs.clone();
        jobs.clear();
        for (int i = 0; i < ended.size(); i++) {
            Job job = ended.valueAt(i);
            job.service.jobFinished(job.params, false);
        }
        BackupSchedule.cancelResume(context);
        if (left != 0) {
            BackupSchedule.resume(context, left, delaySeconds);
        }
        if (ended.get(BackupSchedule.NEW_MEDIA) != null) {
            BackupSchedule.cancelNewMedia(context);
        }
        BackupSchedule.rearm(context);
        if (service != null) {
            service.end();
            service = null;
        }
        releaseWake();
    }

    private static void holdAwake(Context context) {
        if (wake == null) {
            PowerManager power = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
            wake = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "OnePhoto:backup");
            wake.setReferenceCounted(false);
        }
        wake.acquire(WAKE_MS); // Renewed with the progress.
    }

    private static void releaseWake() {
        if (wake != null && wake.isHeld()) {
            wake.release();
        }
    }
}
