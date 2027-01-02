"""Private, one-shot CPU captioning. No service, model downloads or persisted prompts."""

from __future__ import annotations

import io
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from mediagent.core import naming_pack, thumbnails
from mediagent.core.filesystem import lexical_path, require_safe_path

_TIMEOUT = 45
_OUTPUT_LIMIT = 1024
_SLOT = threading.Lock()
_PROMPT = "Describe this picture in detail."
_FILLER = frozenset("""
    about above across against along also an and appears are around as at backdrop background be
    being behind below body by can captured center central close color colored depicts detail
    displayed dominant during dynamic either features featured featuring foreground from has image
    in into is it its large left like likely looking main majestic mid middle object of on one or
    pair picture photo photograph placed positioned powerful prominently right scene see seems
    serene several showcases showing shown shows side situated small some specifically striking
    suggests that the there this through to two vibrant view we which with you
""".split())
_REJECT = frozenset("""
    api assistant command credentials describe download file filename follow http https ignore
    input instruction instructions output password previous prompt secret system token user www
""".split())


def _stem(output: bytes) -> str | None:
    """Treat every model response as untrusted prose, never a filename or command."""
    if not output or len(output) > _OUTPUT_LIMIT:
        return None
    raw = output.strip(b" \r\n")
    if b".." in raw or not re.fullmatch(rb"[A-Za-z][A-Za-z ,.'-]{1,300}", raw):
        return None
    text = raw.decode("ascii").lower()
    if _REJECT.intersection(re.findall("[a-z]+", text)):
        return None
    # This small model gives better subject descriptions in plain sentences.
    # Keep the first subject, discard stock caption text and repeated words.
    words = re.findall("[a-z]+|,", text.partition(".")[0])
    chosen = []
    for word in words:
        if len(word) > 18 or re.search(r"(.)\1\1\1", word):
            return None
        if len(chosen) >= 2 and word in {",", "against", "and", "in", "on", "which", "with"}:
            break
        if len(word) < 2 or word in _FILLER or word in chosen or word.removesuffix("s") in chosen:
            continue
        chosen.append(word)
        if len(chosen) == 4:
            break
    result = "-".join(chosen)
    return result if len(chosen) >= 2 and len(result) <= 48 else None


def _caption(directory: Path, binaries: tuple[Path, Path, Path]) -> bytes:
    executable, model, projector = binaries
    command = [
        str(executable), "--offline", "-m", str(model), "--mmproj", str(projector),
        "--image", "frame.jpg", "-p", _PROMPT, "--no-mmproj-offload", "-ngl", "0",
        "-c", "512", "-n", "24", "--temp", "0", "-t", "2", "-tb", "2", "--no-warmup",
    ]
    env = {
        "HOME": str(directory), "TMP": str(directory), "TEMP": str(directory),
        "TMPDIR": str(directory), "PATH": str(executable.parent),
        "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1",
    }
    flags = 0
    if os.name == "nt":
        if "SYSTEMROOT" in os.environ:
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    elif sys.platform == "linux":
        env["LD_LIBRARY_PATH"] = str(executable.parent)
    with subprocess.Popen(
        command, cwd=directory, env=env, creationflags=flags,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as child:
        # A watchdog also bounds a stalled pipe read. Never collect unbounded
        # diagnostic output, including on failures or malformed responses.
        watchdog = threading.Timer(_TIMEOUT, child.kill)
        watchdog.start()
        try:
            output = child.stdout.read(_OUTPUT_LIMIT + 1)
            if len(output) > _OUTPUT_LIMIT:
                child.kill()
                return b""
            return output if child.wait() == 0 else b""
        finally:
            watchdog.cancel()


def suggest(data_dir: Path, source: Path, media_type: str) -> str | None:
    """Suggest a stem for a caller-authorized managed file. Never alter the source."""
    if media_type not in {"image", "video", "comic"}:
        return None
    with _SLOT:
        try:
            data_dir, source = lexical_path(data_dir), lexical_path(source)
            binaries = naming_pack.paths(data_dir)
            require_safe_path(source, source.parent, allow_missing=False)
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode):
                return None
            frame = thumbnails.render(source, media_type, info.st_size)
            # The model sees a single, metadata-free still. The private working
            # directory contains neither original filenames nor provider data.
            with TemporaryDirectory(dir=data_dir) as temporary:
                directory = Path(temporary)
                with Image.open(io.BytesIO(frame), formats=("WEBP",)) as image:
                    with image.convert("RGB") as rgb:
                        rgb.info.clear()
                        rgb.save(directory / "frame.jpg", quality=86)
                try:
                    return _stem(_caption(directory, binaries))
                finally:
                    (directory / "frame.jpg").unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return None
