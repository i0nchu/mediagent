"""Bounded thumbnail decoders. Only a single re-encoded frame leaves this module."""

from __future__ import annotations

import io
import os
import shutil
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps


MAX_EDGE = 480
MAX_PIXELS = 32_000_000
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_COVER_BYTES = 25 * 1024 * 1024
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_INDEX = 4 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 8192
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"})
IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "BMP", "AVIF", "TIFF")


class ThumbnailUnavailable(ValueError):
    """Unsupported, invalid or over-budget input."""


_DECODE_ERRORS = (
    OSError, RuntimeError, ValueError, SyntaxError, struct.error, zlib.error,
    zipfile.BadZipFile, subprocess.TimeoutExpired, Image.DecompressionBombError,
)


def valid(data: bytes) -> bool:
    """Accept only a complete, bounded still image without source metadata."""
    if not 16 <= len(data) <= MAX_THUMBNAIL_BYTES:
        return False
    if data[:4] != b"RIFF" or int.from_bytes(data[4:8], "little") + 8 != len(data):
        return False
    try:
        with Image.open(io.BytesIO(data), formats=("WEBP",)) as image:
            return (
                max(image.size) <= MAX_EDGE
                and not image.is_animated
                and not {"exif", "icc_profile", "xmp"}.intersection(image.info)
            )
    except _DECODE_ERRORS:
        return False


def _encode(source: BinaryIO) -> bytes:
    with Image.open(source, formats=IMAGE_FORMATS) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ThumbnailUnavailable
        # Pillow can ask a JPEG decoder for a reduced image before decoding.
        image.thumbnail((MAX_EDGE, MAX_EDGE))
        ImageOps.exif_transpose(image, in_place=True)
        with image.convert("RGBA" if image.has_transparency_data else "RGB") as frame:
            frame.info.clear()
            output = io.BytesIO()
            frame.save(output, format="WEBP", quality=80, method=2)
    return output.getvalue()


class _ArchiveReader:
    """Cap central directory reads before ZipFile allocates the member table."""

    def __init__(self, stream: BinaryIO):
        self.remaining = MAX_ARCHIVE_INDEX
        self._stream = stream
        self.seek = stream.seek
        self.tell = stream.tell
        self.seekable = stream.seekable

    def read(self, size: int = -1) -> bytes:
        if size > self.remaining:
            raise ThumbnailUnavailable
        chunk = self._stream.read(size if size >= 0 else self.remaining + 1)
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise ThumbnailUnavailable
        return chunk


def _comic_cover(path: Path) -> bytes:
    with path.open("rb") as stream:
        reader = _ArchiveReader(stream)
        with zipfile.ZipFile(reader) as archive:
            if len(archive.filelist) > MAX_ARCHIVE_ENTRIES:
                raise ThumbnailUnavailable
            cover = min(
                (
                    item for item in archive.filelist
                    if not item.is_dir()
                    and not Path(item.filename).name.startswith(".")
                    and Path(item.filename).suffix.lower() in IMAGE_EXTENSIONS
                    and 0 < item.file_size <= MAX_COVER_BYTES
                    and item.compress_size <= MAX_COVER_BYTES
                    and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    and not item.flag_bits & 1
                ),
                key=lambda item: item.filename.casefold(),
                default=None,
            )
            if cover is None:
                raise ThumbnailUnavailable
            reader.remaining = MAX_COVER_BYTES + 128 * 1024
            with archive.open(cover) as page:
                return _encode(io.BytesIO(page.read(MAX_COVER_BYTES + 1)))


def _video_frame(path: Path) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ThumbnailUnavailable
    for seek in ("1", "0"):
        proc = subprocess.run(
            [
                ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-protocol_whitelist", "file",
                "-format_whitelist", "mov,matroska,webm,avi,mpeg,mpegts,flv,ogg",
                "-threads", "1", "-filter_threads", "1", "-max_pixels", str(MAX_PIXELS),
                "-probesize", "2M", "-analyzeduration", "1000000",
                "-ss", seek, "-i", str(path), "-frames:v", "1",
                "-map_metadata", "-1", "-an", "-sn", "-dn",
                "-vf", f"scale={MAX_EDGE}:{MAX_EDGE}:force_original_aspect_ratio=decrease",
                "-c:v", "mjpeg", "-threads", "1", "-f", "image2pipe", "pipe:1",
            ],
            env={k: os.environ[k] for k in ("SYSTEMROOT", "PATH") if k in os.environ},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
        if proc.returncode == 0 and 0 < len(proc.stdout) <= MAX_THUMBNAIL_BYTES:
            return _encode(io.BytesIO(proc.stdout))
    raise ThumbnailUnavailable


def render(path: Path, media_type: str, size_bytes: int) -> bytes:
    """Render a small WebP or fail closed. Never substitute the original file."""
    try:
        if media_type == "comic":
            return _comic_cover(path)
        if media_type == "video":
            return _video_frame(path)
        if media_type == "image" and size_bytes <= MAX_IMAGE_BYTES:
            with path.open("rb") as source:
                return _encode(source)
    except _DECODE_ERRORS:
        raise ThumbnailUnavailable from None
    raise ThumbnailUnavailable
