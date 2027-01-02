"""Backward-compatible exports for the shared, bounded preview decoder."""

from mediagent.core.thumbnails import (
    MAX_ARCHIVE_ENTRIES, MAX_ARCHIVE_INDEX, MAX_COVER_BYTES, MAX_EDGE, MAX_IMAGE_BYTES,
    MAX_PIXELS, MAX_THUMBNAIL_BYTES, IMAGE_EXTENSIONS, IMAGE_FORMATS, ThumbnailUnavailable, render, valid,
)

__all__ = [
    "MAX_ARCHIVE_ENTRIES", "MAX_ARCHIVE_INDEX", "MAX_COVER_BYTES", "MAX_EDGE", "MAX_IMAGE_BYTES",
    "MAX_PIXELS", "MAX_THUMBNAIL_BYTES", "IMAGE_EXTENSIONS", "IMAGE_FORMATS", "ThumbnailUnavailable", "render", "valid",
]
