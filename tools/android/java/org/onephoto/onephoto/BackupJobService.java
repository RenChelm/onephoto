// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.job.JobParameters;
import android.app.job.JobService;

/**
 * A backup Android started, app open or not.  It may be stopped at any
 * moment -- after about ten minutes, or when the network it asked for goes
 * -- and the rest then becomes a RESUME job.
 */
public class BackupJobService extends JobService {
    @Override
    public boolean onStartJob(JobParameters params) {
        BackupHost.jobStarted(this, params);
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        BackupHost.jobStopped(this, params);
        // BackupHost schedules whatever is left itself.
        return false;
    }
}
