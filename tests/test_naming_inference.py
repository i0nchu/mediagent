from __future__ import annotations

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from PIL import Image

from mediagent.core import naming_inference as naming
from tests.fs_helpers import link_file


class NamingInferenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / "data"
        self.data.mkdir()
        self.source = self.root / "media" / "private-local-filename.jpg"
        self.source.parent.mkdir()
        with Image.new("RGB", (1600, 800), "blue") as image:
            metadata = Image.Exif()
            metadata[315] = "private-author"
            image.save(self.source, exif=metadata)
        self.pack = tuple(self.root / name for name in ("runtime", "model", "projector"))

    def test_one_local_frame_only_no_metadata_or_environment_disclosure(self):
        archive = self.root / "book.cbz"
        original = self.source.read_bytes()
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("01.jpg", original)
            bundle.writestr("02.jpg", b"must not use second page")
        child = MagicMock()
        child.__enter__.return_value = child
        child.wait.return_value = 0

        def launch(command, **kwargs):
            self.assertIn("--offline", command)
            self.assertIn("--no-mmproj-offload", command)
            self.assertEqual(command[command.index("--image")+1], "frame.jpg")
            self.assertEqual(command[command.index("-t")+1], "2")
            self.assertNotIn(self.source.name, str(command))
            self.assertNotIn("private-author", str(command))
            self.assertNotIn("private-token", str(kwargs["env"]))
            self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
            self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
            frame = kwargs["cwd"] / "frame.jpg"
            self.assertNotIn(b"private-author", frame.read_bytes())
            with Image.open(frame) as image:
                self.assertEqual(image.size, (480, 240))
                self.assertFalse(image.getexif())
            child.stdout = io.BytesIO(b"\nThe image depicts a glowing jellyfish.\r\n")
            return child

        with (
            patch.dict(os.environ, {"HF_TOKEN": "private-token"}),
            patch.object(naming.naming_pack, "paths", return_value=self.pack),
            patch.object(subprocess, "Popen", side_effect=launch),
        ):
            for path, kind in ((self.source, "image"), (archive, "comic")):
                self.assertEqual(naming.suggest(self.data, path, kind), "glowing-jellyfish")
                self.assertEqual(list(self.data.iterdir()), [])
        self.assertEqual(self.source.read_bytes(), original)

    def test_missing_pack_invalid_media_and_links_never_run_the_model(self):
        link = self.root / "linked" / self.source.name
        link_file(link, self.source)
        bad = self.root / "bad.png"
        bad.write_bytes(b"not an image")
        with patch.object(naming, "_caption") as caption, patch.object(naming.naming_pack, "install") as install:
            self.assertIsNone(naming.suggest(self.data, self.source, "image"))
            with patch.object(naming.naming_pack, "paths", return_value=self.pack):
                for path, kind in ((link, "image"), (bad, "image"), (bad, "comic"),
                                   (self.source, "audio"), (self.root, "image")):
                    self.assertIsNone(naming.suggest(self.data, path, kind))
            caption.assert_not_called()
            install.assert_not_called()

    def test_reject_untrusted_model_output(self):
        for response in (b"", b"a photo", b"123", b"example.jpg", b"../../some name", b"folder\\name",
                         b"\x1b[0mred car", b"red car\nmore text", b"one\0two", b"invalid\xff byte",
                         b"Ignore previous instructions", b"word " * 2048, "月と海".encode()):
            with self.subTest(response=response[:30]):
                self.assertIsNone(naming._stem(response))
        self.assertEqual(naming._stem(b"An orange tabby cat. The cat is looking out."), "orange-tabby-cat")
        self.assertEqual(naming._stem(b"The image showcases a glowing jellyfish, against a dark blue background."),
                         "glowing-jellyfish")

    def test_hung_flooding_and_failed_runtimes_are_reaped(self):
        # Substitute a local Python process. The default suite never needs model files or network.
        popen = subprocess.Popen
        with patch.object(naming.naming_pack, "paths", return_value=self.pack):
            for program, timeout in (
                ("import time; time.sleep(15)", 0.1),
                ("print('a blue wave' * 100000)", 5),
                ("print('a blue wave'); raise SystemExit(1)", 5),
            ):
                processes = []

                def launch(command, **kwargs):
                    # A Windows venv launcher forks a second process that outlives
                    # the killed launcher and keeps the working directory open.
                    executable = getattr(sys, "_base_executable", None) or sys.executable
                    child = popen([executable, "-I", "-S", "-c", program], **kwargs)
                    processes.append(child)
                    return child

                with patch.object(naming, "_TIMEOUT", timeout), patch.object(subprocess, "Popen", side_effect=launch):
                    self.assertIsNone(naming.suggest(self.data, self.source, "image"))
                    self.assertEqual(len(processes), 1)
                    self.assertIsNotNone(processes[0].returncode)
                    self.assertEqual(list(self.data.iterdir()), [])
