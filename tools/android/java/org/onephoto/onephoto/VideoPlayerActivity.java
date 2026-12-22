// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.MediaController;
import android.widget.ProgressBar;
import android.widget.VideoView;

import java.io.File;

/**
 * Plays a video inside the app: streamed from OneDrive, or from the cache
 * when the file is already on the phone.  Kivy has no video decoder on
 * Android, hence an activity of its own around Android's player.
 */
public class VideoPlayerActivity extends Activity {
    private static final String SOURCE = "source";
    private static final String TITLE = "title";
    private static final String POSITION = "position";

    private VideoView video;
    private int position;
    private boolean paused;
    private boolean failed;

    /** ``source`` is an https address or a path in this app's storage. */
    public static void start(Context context, String source, String title) {
        context.startActivity(
                new Intent(context, VideoPlayerActivity.class)
                        .putExtra(SOURCE, source)
                        .putExtra(TITLE, title));
    }

    @Override
    @SuppressWarnings("deprecation")
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        String source = getIntent().getStringExtra(SOURCE);
        if (source == null) {
            finish();
            return;
        }
        if (saved != null) {
            position = saved.getInt(POSITION);
        }
        setTitle(getIntent().getStringExtra(TITLE));
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        FrameLayout frame = new FrameLayout(this);
        frame.setBackgroundColor(Color.BLACK);
        video = new VideoView(this);
        // Centred, so the video keeps its shape.
        frame.addView(video, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
                Gravity.CENTER));
        ProgressBar waiting = new ProgressBar(this);
        frame.addView(waiting, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.CENTER));
        setContentView(frame);

        MediaController controls = new MediaController(this);
        controls.setAnchorView(video);
        video.setMediaController(controls);
        video.setOnPreparedListener(player -> {
            waiting.setVisibility(View.GONE);
            if (position > 0) {
                video.seekTo(position);
            }
            if (!paused) {
                video.start();
                controls.show();
            }
        });
        video.setOnCompletionListener(player -> {
            position = 0;
            controls.show(0);
        });
        video.setOnErrorListener((player, what, extra) -> {
            waiting.setVisibility(View.GONE);
            showFailure();
            return true;
        });
        if (source.startsWith("/")) {
            video.setVideoURI(Uri.fromFile(new File(source)));
        } else {
            video.setVideoURI(Uri.parse(source));
        }
    }

    private void showFailure() {
        if (failed || isFinishing()) {
            return;
        }
        failed = true;
        new AlertDialog.Builder(this)
                .setMessage("This video could not be played. The connection may have dropped, "
                        + "or this phone has no decoder for its format: "
                        + "\"Open in another app\" in its menu may still work.")
                .setPositiveButton(android.R.string.ok, (dialog, which) -> finish())
                .setOnCancelListener(dialog -> finish())
                .show();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (video != null) {
            paused = true;
            int now = video.getCurrentPosition();
            if (now > 0) {
                position = now;
            }
            video.pause();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (video != null && paused && !failed) {
            paused = false;
            video.seekTo(position);
            video.start();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putInt(POSITION, position);
    }

    @Override
    protected void onDestroy() {
        if (video != null) {
            video.stopPlayback();
        }
        super.onDestroy();
    }
}
