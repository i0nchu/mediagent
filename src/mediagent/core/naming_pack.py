"""Opt-in, content-pinned local English naming pack. Only install() uses the network."""

from __future__ import annotations

import hashlib
import platform
import re
import stat
import tarfile
import threading
import time
import zipfile
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO, NamedTuple
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import build_opener

from mediagent.core.filesystem import lexical_path, require_safe_path
from mediagent.core.http import _NoRedirectHandler
from mediagent.core.links import validate_url_safety


_RELEASE = "b13865"  # llama.cpp v1.3.0
_REPO = "https://github.com/ggml-org/llama.cpp/releases/download/" + _RELEASE
_MODELS = ("https://huggingface.co/ggml-org/SmolVLM-256M-Instruct-GGUF/resolve/"
           "b9e4379657e1450d04d02eec8e345667265b0a00")
_HOSTS = {
    "github.com", "release-assets.githubusercontent.com", "huggingface.co",
    "cdn-lfs.huggingface.co", "cdn-lfs.hf.co", "cdn-lfs-us-1.hf.co",
    "cas-bridge.xethub.hf.co", "us.aws.cdn.hf.co", "eu.aws.cdn.hf.co",
}
_MAX_RUNTIME = 64 * 1024 * 1024


class _File(NamedTuple):
    name: str
    size: int
    sha256: str


_MODEL = _File("SmolVLM-256M-Instruct-Q8_0.gguf", 175054528,
               "2a31195d3769c0b0fd0a4906201666108834848db768af11de1d2cef7cd35e65")
_PROJECTOR = _File("mmproj-SmolVLM-256M-Instruct-Q8_0.gguf", 103769856,
                   "7e943f7c53f0382a6fc41b6ee0c2def63ba4fded9ab8ed039cc9e2ab905e0edd")


class _Runtime(NamedTuple):
    archive: _File
    manifest: str  # Digest of installed filenames and bytes, independent of the archive.


_RUNTIMES = {
    ("Windows", "x86_64"): _Runtime(
        _File("win-cpu-x64.zip", 27842406, "0cb0d604dac80efab250e732999db5bae76eb84c82a18565495156c93eb76949"),
        "717b5134a9be633555cf5282258e5ea481095c3d760b10d03faae944df8f6cf9"),
    ("Linux", "x86_64"): _Runtime(
        _File("ubuntu-x64.tar.gz", 24927653, "ddd9c07014aaf3c89a2875bd7c1bf7049552616146c5fcf6900aa45b988e8ba3"),
        "1c5f8f89321374ca347b3b1644a738bd54fd95cdf355badd7901c6a26c180354"),
    ("Linux", "arm64"): _Runtime(
        _File("ubuntu-arm64.tar.gz", 20358666, "c1f1f775a5068b63501403f010005776331a9384a2ac13b06eb983092ed96b13"),
        "4a920eea645876a0bb8207c9c2ed05b572741a797d832d1b7ebc181d5632b6f8"),
    ("Darwin", "arm64"): _Runtime(
        _File("macos-arm64.tar.gz", 17997488, "3c66f81d553a1727965b95798ad859924db0d38866ffb41ff2f146b4b2aee408"),
        "cbc86a27ff7ec0b1a4759a8d67a3bb7592b818ff2dddad35c0ddd1a2273e0f4f"),
}


def _runtime() -> _Runtime:
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    runtime = _RUNTIMES.get((platform.system(), machine))
    if platform.system() == "Linux":
        libc, version = platform.libc_ver()
        minimum = (2, 38) if machine == "arm64" else (2, 34)
        if libc != "glibc" or tuple(int(n) for n in re.findall(r"\d+", version)[:2]) < minimum:
            raise RuntimeError("unsupported_naming_platform")
    if runtime is None:
        raise RuntimeError("unsupported_naming_platform")
    return runtime


def supported() -> bool:
    try:
        _runtime()
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise RuntimeError("naming_install_cancelled")


def _stream(url: str, output: BinaryIO, expected: _File, deadline: float, cancel: threading.Event | None) -> None:
    opener = build_opener(_NoRedirectHandler)
    for _ in range(5):
        _check_cancel(cancel)
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc not in _HOSTS or parsed.fragment
                or time.monotonic() >= deadline):
            raise RuntimeError("naming_download_blocked")
        validate_url_safety(url)
        _check_cancel(cancel)
        try:
            response = opener.open(url, timeout=30)
        except HTTPError as exc:
            with exc:
                if exc.code not in (301, 302, 303, 307, 308) or not exc.headers.get("Location"):
                    raise
                url = urljoin(url, exc.headers["Location"])
            continue
        with response:
            if response.status != 200:
                raise RuntimeError("naming_download_failed")
            digest = hashlib.sha256()
            remaining = expected.size
            while True:
                _check_cancel(cancel)
                data = response.read1(min(1024 * 1024, remaining + 1))
                if not data:
                    break
                remaining -= len(data)
                if remaining < 0 or time.monotonic() >= deadline:
                    raise RuntimeError("naming_download_blocked")
                output.write(data)
                digest.update(data)
            if remaining or digest.hexdigest() != expected.sha256:
                raise RuntimeError("naming_integrity_failed")
            return
    raise RuntimeError("naming_download_blocked")


def _download(url: str, target: Path, expected: _File, cancel: threading.Event | None) -> None:
    _check_cancel(cancel)
    deadline = time.monotonic() + 300
    with target.open("xb") as output:
        for attempt in range(2):
            try:
                _stream(url, output, expected, deadline, cancel)
                _check_cancel(cancel)
                return
            except (HTTPException, OSError, ValueError):
                _check_cancel(cancel)
                # Never surface signed CDN locations, request headers or temporary paths.
                if attempt or time.monotonic() >= deadline:
                    raise RuntimeError("naming_download_failed") from None
                output.seek(0)
                output.truncate()


def _binary_name(name: str) -> str | None:
    # Keep only the multimodal tool, CPU backends, shared libraries and notices.
    # Do not extract archive links. Materialize the versioned library directly
    # at the soname expected by the executable.
    if re.fullmatch(r"llama-mtmd-cli(?:\.exe)?|LICENSE(?:-LLVM-OpenMP)?", name):
        return name
    if re.fullmatch(r"(?:ggml(?:-base|-cpu-[\w.-]+)?|llama(?:-common)?|mtmd|libomp)\.dll", name):
        return name
    if re.fullmatch(r"libggml-cpu-[\w.-]+\.so", name):
        return name
    lib = r"(lib(?:ggml(?:-base|-cpu|-metal|-blas|-rpc)?|llama(?:-common)?|mtmd))"
    if match := re.fullmatch(lib + r"\.so\.1\.\d+\.\d+", name):
        return match[1] + ".so.1"
    if match := re.fullmatch(lib + r"\.1\.\d+\.\d+\.dylib", name):
        return match[1] + ".1.dylib"
    return None


def _extract(archive: Path, directory: Path) -> None:
    directory.mkdir(mode=0o700)
    remaining = _MAX_RUNTIME

    def copy(name: str, source: BinaryIO, size: int) -> None:
        nonlocal remaining
        remaining -= size
        if remaining < 0 or size <= 0:
            raise RuntimeError("naming_runtime_invalid")
        target = directory / name
        with target.open("xb") as output:
            while block := source.read(min(size + 1, 1024 * 1024)):
                size -= len(block)
                if size < 0:
                    raise RuntimeError("naming_runtime_invalid")
                output.write(block)
        if size:
            raise RuntimeError("naming_runtime_invalid")
        target.chmod(0o700 if name.startswith("llama-mtmd-cli") else 0o600)

    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            for entry in bundle.infolist():
                name = _binary_name(entry.filename)
                if name and not stat.S_ISLNK(entry.external_attr >> 16):
                    with bundle.open(entry) as source:
                        copy(name, source, entry.file_size)
    else:
        with tarfile.open(archive, "r|gz") as bundle:
            for entry in bundle:
                name = _binary_name(entry.name.removeprefix(f"llama-{_RELEASE}/"))
                if name and entry.isfile():
                    with bundle.extractfile(entry) as source:
                        copy(name, source, entry.size)


@lru_cache(maxsize=128)
def _cached_digest(path: Path, identity: tuple[int, ...]) -> bytes:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").digest()


def _check(path: Path, expected_size: int | None = None) -> bytes:
    info = path.lstat()
    wrong_size = info.st_size > _MAX_RUNTIME if expected_size is None else info.st_size != expected_size
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or wrong_size:
        raise RuntimeError("naming_integrity_failed")
    return _cached_digest(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def _verify(root: Path, runtime: _Runtime) -> tuple[Path, Path, Path]:
    executable = root / "bin" / _executable(runtime)
    # ggml discovers CPU variants dynamically. Authenticate the entire loader
    # directory, including its exact set of names. An extra DLL is a failure.
    digest = hashlib.sha256()
    for file in sorted(executable.parent.iterdir(), key=lambda p: p.name):
        digest.update(file.name.encode() + b"\0" + _check(file))
    if digest.hexdigest() != runtime.manifest or not executable.is_file():
        raise RuntimeError("naming_integrity_failed")
    for artifact in (_MODEL, _PROJECTOR):
        if _check(root / artifact.name, artifact.size).hex() != artifact.sha256:
            raise RuntimeError("naming_integrity_failed")
    return executable, root / _MODEL.name, root / _PROJECTOR.name


def _root(data_dir: Path) -> Path:
    return lexical_path(data_dir) / "naming" / ("smolvlm-256m-" + _RELEASE)


def paths(data_dir: Path) -> tuple[Path, Path, Path]:
    """Return verified local paths only. Never install implicitly."""
    root = _root(data_dir)
    require_safe_path(root / "bin", data_dir, allow_missing=False)
    return _verify(root, _runtime())


def _executable(runtime: _Runtime) -> str:
    return "llama-mtmd-cli.exe" if runtime.archive.name.endswith(".zip") else "llama-mtmd-cli"


def installed(data_dir: Path) -> bool:
    """Cheap presence check. Call paths() immediately before inference."""
    try:
        root = _root(data_dir)
        binary = root / "bin" / _executable(_runtime())
        require_safe_path(binary, data_dir, allow_missing=False)
        for file in (_MODEL, _PROJECTOR):
            info = (root / file.name).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != file.size:
                return False
        return stat.S_ISREG(binary.lstat().st_mode)
    except (OSError, ValueError, RuntimeError):
        return False


def _known_files(root: Path, reference: Path) -> list[Path]:
    # Only replace a prior installation of this exact release. Never recursively
    # remove an existing directory or touch paths the installer did not own.
    files = []
    for folder in (root, root / "bin"):
        require_safe_path(folder, root, allow_missing=True)
        if not folder.exists():
            continue
        for path in folder.iterdir():
            if path == root / "bin":
                continue
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not (reference / path.relative_to(root)).is_file()):
                raise RuntimeError("naming_unexpected_files")
            files.append(path)
    return files


def _publish(staging: Path, root: Path) -> None:
    previous = root.with_name(root.name + ".previous")
    require_safe_path(previous, root.parent, allow_missing=True)
    if previous.exists():
        if root.exists():
            raise RuntimeError("naming_previous_installation")
        # A process may have stopped in the narrow gap before publication.
        _known_files(previous, staging)
        previous.rename(root)
    if not root.exists():
        staging.rename(root)
        return
    _known_files(root, staging)
    root.rename(previous)
    try:
        staging.rename(root)
    except OSError:
        previous.rename(root)
        raise
    for file in _known_files(previous, root):
        file.unlink()
    if (previous / "bin").exists():
        (previous / "bin").rmdir()
    previous.rmdir()


_INSTALLING = threading.Lock()


def install(data_dir: Path, *, cancel: threading.Event | None = None) -> None:
    """Install or repair a verified release. Never start parallel downloads."""
    _check_cancel(cancel)
    if not _INSTALLING.acquire(blocking=False):
        raise RuntimeError("naming_install_busy")
    try:
        _install(data_dir, cancel)
    finally:
        _INSTALLING.release()


def _install(data_dir: Path, cancel: threading.Event | None) -> None:
    runtime = _runtime()
    root = _root(data_dir)
    require_safe_path(root / "bin", data_dir, allow_missing=True)
    if root.exists():
        try:
            paths(data_dir)
        except (RuntimeError, FileNotFoundError, ValueError):
            pass
        else:
            _check_cancel(cancel)
            return
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as temp:
        staging = Path(temp) / "pack"
        staging.mkdir(mode=0o700)
        archive = Path(temp) / runtime.archive.name
        _download(f"{_REPO}/llama-{_RELEASE}-bin-{archive.name}", archive, runtime.archive, cancel)
        _extract(archive, staging / "bin")
        for file in (_MODEL, _PROJECTOR):
            _download(f"{_MODELS}/{file.name}", staging / file.name, file, cancel)
        _verify(staging, runtime)
        require_safe_path(root, data_dir, allow_missing=True)
        # Once the swap starts, always finish it or roll it back atomically.
        _check_cancel(cancel)
        _publish(staging, root)
