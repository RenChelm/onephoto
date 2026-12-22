# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 renchelm
"""What a file is: a picture, a video, or neither.

One rule for listings, the drive index and counts, so that they never
disagree about how many pictures a folder holds.  The MIME type and video
facet come before OneDrive's photo facet, which phone videos have as well.
"""

IMAGE = "image"
VIDEO = "video"

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif",
    ".tif", ".tiff", ".jfif", ".dng", ".cr2", ".nef", ".arw", ".raf",
    ".avif",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".3gp", ".3g2", ".mkv", ".webm", ".avi", ".wmv",
    ".mts", ".m2ts", ".mpg", ".mpeg",
}
# Formats few editors can open, whatever "image/*" in their manifest says:
# only apps that name the format itself are offered for editing these.
RARELY_EDITABLE = {
    "image/gif", "image/tiff", "image/svg+xml", "image/vnd.adobe.photoshop",
    "image/x-adobe-dng", "image/x-canon-cr2", "image/x-canon-cr3",
    "image/x-nikon-nef", "image/x-sony-arw", "image/x-fuji-raf",
    "image/x-panasonic-rw2", "image/x-olympus-orf",
}
# TIFF inside, so only the name tells them apart.
_RAW_TYPES = {
    ".dng": "image/x-adobe-dng", ".cr2": "image/x-canon-cr2",
    ".cr3": "image/x-canon-cr3", ".nef": "image/x-nikon-nef",
    ".arw": "image/x-sony-arw", ".raf": "image/x-fuji-raf",
    ".rw2": "image/x-panasonic-rw2", ".orf": "image/x-olympus-orf",
}


def extension(name):
    dot = (name or "").rfind(".")
    return name[dot:].lower() if dot != -1 else ""


def kind_of(name, mime, image_facet=False, video_facet=False):
    """IMAGE, VIDEO or None for a file (folders are the caller's)."""
    if mime.startswith("video/"):
        return VIDEO
    if mime.startswith("image/"):
        return IMAGE
    if video_facet:
        return VIDEO
    ext = extension(name)
    if ext in IMAGE_EXTENSIONS:
        return IMAGE
    if ext in VIDEO_EXTENSIONS:
        return VIDEO
    return IMAGE if image_facet else None


def real_type(path, name, declared=""):
    """A local file's MIME type, from its first bytes where they tell.

    OneDrive calls some HEIC and RAW files application/octet-stream, for
    which Android offers every app that claims any file at all.
    """
    raw = _RAW_TYPES.get(extension(name))
    if raw:
        return raw
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
    except OSError:
        return declared
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc"):
            return "image/heic"
        if brand in (b"mif1", b"msf1"):
            return "image/heif"
        if brand in (b"avif", b"avis"):
            return "image/avif"
    return declared
