"""Offline pack installation, integrity, and recovery checks."""

import hashlib
import io
import stat
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from mediagent.core import naming_pack as pack


def artifact(name, payload):
    return pack._File(name, len(payload), hashlib.sha256(payload).hexdigest())


class Response(io.BytesIO):
    status = 200


class TestNamingPack(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = pack._root(self.data)
        self.files = {"ggml.dll": b"library", "llama-mtmd-cli.exe": b"cli"}
        archive = io.BytesIO()
        manifest = hashlib.sha256()
        with zipfile.ZipFile(archive, "w") as bundle:
            for name, data in self.files.items():
                bundle.writestr(name, data)
                manifest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
            bundle.writestr("llama-server.exe", b"unused")
            bundle.writestr("../libomp.dll", b"outside")
            link = zipfile.ZipInfo("mtmd.dll")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            bundle.writestr(link, b"../bad")
        self.zip = archive.getvalue()
        runtime = pack._Runtime(artifact("fake.zip", self.zip), manifest.hexdigest())
        self.enterContext(patch.object(pack, "_runtime", return_value=runtime))
        self.enterContext(patch.object(pack, "_MODEL", artifact("text.gguf", b"text")))
        self.enterContext(patch.object(pack, "_PROJECTOR", artifact("vision.gguf", b"vision")))
        self.enterContext(patch.object(pack, "validate_url_safety"))
        self.fetch = self.enterContext(patch.object(pack, "build_opener")).return_value.open
        self.responses()

    def responses(self):
        self.fetch.side_effect = [Response(data) for data in (self.zip, b"text", b"vision")]

    def test_explicit_installation_and_subsequent_offline_use(self):
        self.assertFalse(pack.installed(self.data))
        with self.assertRaises(ValueError):
            pack.paths(self.data)
        self.fetch.assert_not_called()
        pack.install(self.data)
        self.assertTrue(pack.installed(self.data))
        cli, model, projector = pack.paths(self.data)
        self.assertEqual({p.name for p in cli.parent.iterdir()}, set(self.files))
        self.assertEqual([p.read_bytes() for p in (cli, model, projector)], [b"cli", b"text", b"vision"])
        self.assertFalse((self.root / "libomp.dll").exists())
        pack.install(self.data)
        self.assertEqual(self.fetch.call_count, 3)

    def test_corruption_detection_and_explicit_repair(self):
        pack.install(self.data)
        for file in pack.paths(self.data):
            with self.subTest(file=file.name):
                file.write_bytes(b"x" * file.stat().st_size)
                with self.assertRaisesRegex(RuntimeError, "integrity"):
                    pack.paths(self.data)
                self.responses()
                pack.install(self.data)
                self.assertIn(file, pack.paths(self.data))

    def test_extra_backend_refused_and_unrelated_files_preserved(self):
        pack.install(self.data)
        extra = self.root / "bin" / "ggml-cpu-new.dll"
        extra.write_bytes(b"unknown")
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            pack.paths(self.data)
        self.responses()
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            pack.install(self.data)
        self.assertEqual(extra.read_bytes(), b"unknown")

    def test_failed_publish_rolls_back_and_releases_lock(self):
        pack.install(self.data)
        cli, model, _ = pack.paths(self.data)
        model.unlink()
        original = Path.rename

        def rename(source, target):
            if source.name == "pack":
                raise PermissionError
            return original(source, target)

        self.responses()
        with patch.object(Path, "rename", rename), self.assertRaises(PermissionError):
            pack.install(self.data)
        self.assertEqual(cli.read_bytes(), b"cli")
        self.responses()
        pack.install(self.data)
        self.assertEqual(model.read_bytes(), b"text")

    def test_concurrent_installer_is_bounded(self):
        with pack._INSTALLING, self.assertRaisesRegex(RuntimeError, "busy"):
            pack.install(self.data)
        self.fetch.assert_not_called()

    def test_cancel_before_install_or_between_artifacts(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            pack.install(self.data, cancel=cancel)
        self.fetch.assert_not_called()
        cancel.clear()
        with patch.object(pack, "_extract", side_effect=lambda *_: cancel.set()):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                pack.install(self.data, cancel=cancel)
        self.fetch.assert_called_once()
        self.assertEqual(list(self.root.parent.iterdir()), [])

    def test_cancel_in_flight_closes_stream_and_releases_slot(self):
        cancel = threading.Event()

        class SlowResponse(Response):
            def read1(self, size):
                if cancel.is_set():
                    raise AssertionError("Read after cancellation")
                cancel.set()
                return super().read1(1)

        stream = SlowResponse(b"text")
        self.fetch.side_effect = [Response(self.zip), stream]
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            pack.install(self.data, cancel=cancel)
        self.assertTrue(stream.closed)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(list(self.root.parent.iterdir()), [])
        self.responses()
        pack.install(self.data)
        self.assertTrue(pack.installed(self.data))

    def test_cancel_during_verification_prevents_publication(self):
        cancel = threading.Event()
        with patch.object(pack, "_verify", side_effect=lambda *_: cancel.set()):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                pack.install(self.data, cancel=cancel)
        self.assertEqual(list(self.root.parent.iterdir()), [])

    def test_wrong_size_or_hash_never_published(self):
        for data in (b"tex", b"text!", b"evil"):
            with self.subTest(data=data):
                self.fetch.side_effect = [Response(self.zip), Response(data)]
                with self.assertRaises(RuntimeError):
                    pack.install(self.data)
                self.assertFalse(pack.installed(self.data))
                self.assertEqual(list(self.root.parent.iterdir()), [])

    def test_redirect_destinations_checked_before_fetching(self):
        for url in ("http://github.com/a", "https://localhost/a", "https://user@github.com/a",
                    "https://huggingface.co:9000/b", "https://github.com.example.org/token"):
            with self.subTest(url=url):
                self.fetch.reset_mock()
                self.fetch.side_effect = HTTPError("url", 302, "", {"Location": url}, io.BytesIO())
                with self.assertRaisesRegex(RuntimeError, "blocked"):
                    pack.install(self.data)
                self.fetch.assert_called_once()

    def test_transient_failure_is_bounded_and_private(self):
        self.fetch.side_effect = OSError("signed-url")
        with self.assertRaisesRegex(RuntimeError, "^naming_download_failed$"):
            pack.install(self.data)
        self.assertEqual(self.fetch.call_count, 2)

    def test_storage_link_refused(self):
        self.root.parent.mkdir()
        # Simulate a Windows junction even when the host cannot create links.
        junction = self.root.parent
        with patch.object(Path, "is_junction", lambda path: path == junction):
            with self.assertRaises(ValueError):
                pack.install(self.data)
            self.assertFalse(pack.installed(self.data))
        self.fetch.assert_not_called()
        self.assertEqual(list(junction.iterdir()), [])

    def test_interrupted_repair_can_resume(self):
        pack.install(self.data)
        model = pack.paths(self.data)[1]
        model.unlink()
        self.root.rename(self.root.with_name(self.root.name + ".previous"))
        self.responses()
        pack.install(self.data)
        self.assertEqual(pack.paths(self.data)[1].read_bytes(), b"text")

    def test_tar_uses_regular_files_instead_of_following_archive_links(self):
        archive = self.data / "runtime.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            for name in ("libllama.so.1.3.0", "libmtmd.1.3.0.dylib", "../llama-mtmd-cli"):
                entry = tarfile.TarInfo(f"llama-{pack._RELEASE}/{name}")
                entry.size = 1
                bundle.addfile(entry, io.BytesIO(b"x"))
            link = tarfile.TarInfo("llama-mtmd-cli")
            link.type, link.linkname = tarfile.SYMTYPE, "../bad"
            bundle.addfile(link)
        directory = self.data / "bin"
        pack._extract(archive, directory)
        self.assertEqual({p.name for p in directory.iterdir()}, {"libllama.so.1", "libmtmd.1.dylib"})
        self.assertFalse((self.data / "llama-mtmd-cli").exists())
