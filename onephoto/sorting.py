# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""Sort orders shared by every listing in the app.

Folders have one order (A to Z unless changed) and pictures and videos
another (newest first), in the same folder too.

Names sort the way people read them rather than the way computers compare
strings: case and accents are ignored, and runs of digits compare as
numbers, so ``IMG_9`` comes before ``IMG_10`` and ``Été`` sits among the
E's instead of after Z.
"""

import re
import unicodedata
from functools import lru_cache

SORT_NAME = "name"
SORT_NAME_DESC = "name_desc"
SORT_NEWEST = "newest"
SORT_OLDEST = "oldest"

# (value, label) in the order the sort menu shows them.
SORT_ORDERS = [
    (SORT_NAME, "Name (A to Z)"),
    (SORT_NAME_DESC, "Name (Z to A)"),
    (SORT_NEWEST, "Newest first"),
    (SORT_OLDEST, "Oldest first"),
]
SORT_LABELS = dict(SORT_ORDERS)

_DIGITS = re.compile(r"(\d+)")


def fold(text):
    """Lower-case ``text`` and strip accents, for comparison only."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed
                   if not unicodedata.combining(ch)).casefold()


@lru_cache(maxsize=65536)
def natural_key(name):
    """Key that orders names alphabetically, with numbers by value.

    ``re.split`` with a capturing group always alternates text and digits,
    starting with text, so position ``i`` holds the same kind of value in
    every key and the lists compare element by element without mixing
    strings and ints.  The raw name breaks ties so the order is total.

    Remembered per name: folding and splitting is most of the cost of
    sorting a big folder, and the same names are sorted again and again.
    Callers must not change the list in the returned key.
    """
    parts = _DIGITS.split(fold(name))
    key = [int(part) if index % 2 else part
           for index, part in enumerate(parts)]
    return key, name or ""


# Cameras with no clock set, and files with no real date, say 1904 or 1970.
EARLIEST_DATE = "1971"
EARLIEST_STAMP = 31536000            # the same, in seconds since 1970


def item_date(item):
    """When a picture was taken, else when the file itself last changed."""
    taken = getattr(item, "taken", "") or ""
    if taken >= EARLIEST_DATE:
        return taken
    return getattr(item, "modified", "") or ""


def pick_cover(items, is_image, date, name):
    """The newest picture, else the newest video; None if there are none.

    Takes accessors, so that listings and the drive index choose alike.
    """
    items = list(items)
    pool = [item for item in items if is_image(item)] or items
    if not pool:
        return None
    dates = [date(item) for item in pool]
    newest = max(dates)
    # Only ties need their names compared, which is the slow part.
    return min((item for item, when in zip(pool, dates) if when == newest),
               key=lambda item: natural_key(name(item)))


def sort_items(items, order=SORT_NAME):
    """Return ``items`` (anything with ``.name``) sorted by ``order``."""
    items = list(items)
    if order == SORT_NAME_DESC:
        return sorted(items, key=lambda it: natural_key(it.name), reverse=True)
    if order in (SORT_NEWEST, SORT_OLDEST):
        # Sort by name first so equal dates keep a stable A-to-Z order; the
        # date sort is stable and only reorders what actually differs.
        by_name = sorted(items, key=lambda it: natural_key(it.name))
        return sorted(by_name, key=item_date, reverse=order == SORT_NEWEST)
    return sorted(items, key=lambda it: natural_key(it.name))


def normalise_order(order, default=SORT_NAME):
    return order if order in SORT_LABELS else default


def sort_files(files, media_order, other_order=SORT_NAME):
    """Pictures and videos in their order, then every other file."""
    files = list(files)
    return (sort_items([f for f in files if f.is_media], media_order) +
            sort_items([f for f in files if not f.is_media], other_order))


__all__ = ["SORT_NAME", "SORT_NAME_DESC", "SORT_NEWEST", "SORT_OLDEST",
           "SORT_ORDERS", "SORT_LABELS", "fold", "natural_key", "sort_items",
           "item_date", "pick_cover", "sort_files", "normalise_order"]
