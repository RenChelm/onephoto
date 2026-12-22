# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Scrolling that survives the app being put away in the middle of it.

Kivy's scroll effect moves by velocity times the time since the last
frame.  Leaving the app -- often with the very swipe that just flung the
list -- stops the frames, so the first one back used to multiply the fling
by every second spent away and leave the view screens outside its content:
Photos showing nothing at all, and remembered that way.  Every scrolling
view in the app uses SafeEffect.
"""

import math

from kivy.effects.dampedscroll import DampedScrollEffect
from kivy.uix.scrollview import ScrollView

# A gap this long is not a frame, it is time away: the fling is over.
AWAY_SECONDS = 0.5
# The longest step the effect's arithmetic takes in one frame.
LONGEST_STEP = 0.05


class SafeEffect(DampedScrollEffect):
    def update_velocity(self, dt):
        if not math.isfinite(self.velocity) or not math.isfinite(self.value):
            self.settle()
        elif dt > AWAY_SECONDS and not self.is_manual:
            self.settle()
        else:
            super().update_velocity(min(dt, LONGEST_STEP))

    def settle(self):
        """Stop where it is, inside the content."""
        self.velocity = 0
        low, high = sorted((self.min, self.max))
        value = self.value if math.isfinite(self.value) else self.max
        self.value = max(low, min(high, value))
        self.overscroll = 0


def scroll_view(**kwargs):
    """A vertical ScrollView that uses SafeEffect."""
    kwargs.setdefault("do_scroll_x", False)
    kwargs.setdefault("effect_cls", SafeEffect)
    return ScrollView(**kwargs)


def safe_position(scroll_y):
    """A scroll position fit to remember or restore."""
    if not math.isfinite(scroll_y):
        return 1.0
    return max(0.0, min(1.0, scroll_y))
