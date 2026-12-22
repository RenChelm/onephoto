// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 renchelm
package org.onephoto.onephoto;

import android.app.Activity;
import android.graphics.Insets;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.ViewConfiguration;
import android.view.WindowInsets;

import java.util.ArrayList;
import java.util.List;

/**
 * Keeps the first touches of a back swipe away from the app.
 *
 * Android shows an app every touch, and only once it has decided that one
 * was a back swipe does it take it away with ACTION_CANCEL -- which SDL
 * passes on as a finger lifted, that is, a tap.  So every touch that starts
 * in the back-gesture strips is held here until it is clear what it is:
 *
 * - cancelled: it was a back swipe, and the app never hears of it;
 * - lifted: a tap (or a swipe Android left alone), handed over whole, at once;
 * - moving mostly up or down, or outwards: scrolling, handed over from its start;
 * - resting longer than a back swipe may before it moves, or joined by a
 *   second finger: handed over, so that long presses and pinches work.
 *
 * A touch cancelled after it was handed over -- the swipe home, the
 * notification shade -- is moved far off screen before it is lifted, so it
 * cannot count as a tap on whatever was under it.
 *
 * tools/android/p4a_hook.py has PythonActivity send every touch through here.
 */
public final class BackSwipeFilter {
    /** Where touches go once let through. */
    public interface Target {
        boolean dispatch(MotionEvent event);
    }

    // Android gives up on a back swipe that has not moved after 250 ms.
    static final long REST_MS = 280;
    // Screen widths off to the left; onephoto/ui/touches.py looks for it.
    static final int OFF_SCREEN = 4;
    private static final int MAX_HELD = 256;

    private final Activity activity;
    private final Target target;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable rested = this::release;
    private final List<MotionEvent> held = new ArrayList<>();
    private final float slop;

    private boolean holding;
    private boolean swiping; // inwards from the edge: only Android knows yet
    private boolean fromLeft;
    private float startX;
    private float startY;

    public BackSwipeFilter(Activity activity, Target target) {
        this.activity = activity;
        this.target = target;
        this.slop = ViewConfiguration.get(activity).getScaledTouchSlop();
    }

    public boolean dispatch(MotionEvent event) {
        if ((event.getSource() & InputDevice.SOURCE_MOUSE) == InputDevice.SOURCE_MOUSE) {
            return target.dispatch(event);
        }
        int action = event.getActionMasked();
        if (action == MotionEvent.ACTION_DOWN) {
            forget();
            if (!startsInStrip(event.getX())) {
                return target.dispatch(event);
            }
            holding = true;
            swiping = false;
            startX = event.getX();
            startY = event.getY();
            held.add(MotionEvent.obtain(event));
            handler.postDelayed(rested, REST_MS);
            return true;
        }
        if (!holding) {
            return action == MotionEvent.ACTION_CANCEL ? cancel(event) : target.dispatch(event);
        }
        switch (action) {
            case MotionEvent.ACTION_CANCEL:
                forget(); // The back swipe.
                return true;
            case MotionEvent.ACTION_MOVE:
                held.add(MotionEvent.obtain(event));
                if (held.size() > MAX_HELD) {
                    held.remove(1).recycle(); // Never the first: the finger going down.
                }
                follow(event.getX() - startX, event.getY() - startY);
                return true;
            default: // Lifted, or another finger.
                release();
                return target.dispatch(event);
        }
    }

    private void follow(float dx, float dy) {
        float inwards = fromLeft ? dx : -dx;
        float across = Math.abs(dx);
        float along = Math.abs(dy);
        if (swiping) {
            if (along > across * 2) {
                release();
            }
        } else if (across > slop || along > slop) {
            if (along >= across || inwards <= 0) {
                release();
            } else {
                swiping = true;
                handler.removeCallbacks(rested);
            }
        }
    }

    @SuppressWarnings("deprecation")
    private boolean startsInStrip(float x) {
        if (Build.VERSION.SDK_INT < 29) {
            return false; // No back swipes before Android 10.
        }
        WindowInsets insets = activity.getWindow().getDecorView().getRootWindowInsets();
        if (insets == null) {
            return false;
        }
        Insets strips = insets.getSystemGestureInsets();
        // Both are 0 with three-button navigation.
        if (strips.left > 0 && x < strips.left) {
            fromLeft = true;
            return true;
        }
        if (strips.right > 0 && x >= width() - strips.right) {
            fromLeft = false;
            return true;
        }
        return false;
    }

    private int width() {
        return activity.getWindow().getDecorView().getWidth();
    }

    private void release() {
        if (!holding) {
            return;
        }
        holding = false;
        handler.removeCallbacks(rested);
        List<MotionEvent> waiting = new ArrayList<>(held);
        held.clear();
        for (MotionEvent event : waiting) {
            target.dispatch(event);
            event.recycle();
        }
    }

    private void forget() {
        holding = false;
        handler.removeCallbacks(rested);
        for (MotionEvent event : held) {
            event.recycle();
        }
        held.clear();
    }

    private boolean cancel(MotionEvent event) {
        MotionEvent away = MotionEvent.obtain(event);
        away.setAction(MotionEvent.ACTION_MOVE);
        // Only sideways: lists scroll up and down, and must not jump.
        away.offsetLocation(-OFF_SCREEN * Math.max(1, width()), 0);
        target.dispatch(away); // SDL lifts a finger where it last saw it.
        away.recycle();
        return target.dispatch(event);
    }
}
