# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Touches that Android took away.

SDL has no cancelled finger, only a lifted one, so BackSwipeFilter.java
moves a cancelled touch screens away to the left before lifting it.  That
alone keeps it from pressing a button or scrolling a list; whatever
follows a finger sideways has to ask.
"""

# Screen widths: the filter sends -4, and no real touch comes near.
_AWAY = -1.5


def cancelled(touch):
    """True for the last of a touch Android cancelled."""
    return getattr(touch, "sx", 0.0) < _AWAY
