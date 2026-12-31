"""File-system regression tests with synthetic data and no installed software required."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import workstation as ws


def quiet(*args):
    pass


class WorkstationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.tmp / "项目 A"
        self.src.mkdir()
        self.enterContext(patch.object(ws, "inventory", side_effect=lambda: {"environments": []}))

    def kit(self, fast=False):
        return Path(ws.pack([self.src], self.tmp, fast, False, quiet)["path"])

    def test_lean_roundtrip_and_no_overwrite(self):
        for name in (".git/HEAD", "unsaved.py", "node_modules/pkg/test", ".env.local", ".ssh/id_rsa",
                     ".venv/Lib/site-packages/demo-2.1.dist-info/METADATA", ".venv/pyvenv.cfg"):
            path = self.src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"version = 3.11.9")
        (self.src / "empty").mkdir()
        kit = self.kit(True)
        info = ws.verify(kit, quiet, self.tmp)
        restored = Path(info["path"])
        data = restored / "data/01-项目 A"
        self.assertTrue((data / ".git/HEAD").is_file())
        self.assertTrue((data / "empty").is_dir())
        self.assertEqual(info["skipped"], 4)
        self.assertEqual(info["files"], 2)
        self.assertFalse((data / ".env.local").exists())
        env = json.loads((restored / "recipe.json").read_bytes())["environments"][0]
        self.assertEqual((env["python"], env["packages"]), ("3.11.9", ["demo==2.1"]))
        self.assertTrue((restored / "Rebuild.ps1").is_file())
        (data / "unsaved.py").write_bytes(b"edited")
        self.assertNotEqual(ws.verify(kit, quiet, self.tmp)["path"], str(restored))
        self.assertEqual((data / "unsaved.py").read_bytes(), b"edited")
        self.assertEqual(ws.verify(self.kit(), quiet)["files"], 5)

    def test_tampering_blocks_restore(self):
        kit = self.kit()
        with (kit / ws.ARCHIVE).open("ab") as stream:
            stream.write(b"damage")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ws.verify(kit, quiet, self.tmp)
        self.assertFalse(list(self.tmp.glob("Pix-Restored*")))

    def test_reject_escape_even_with_replaced_checksum(self):
        kit = self.kit()
        archive = kit / ws.ARCHIVE
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr("data/../../outside", b"bad")
        (kit / "SHA256.txt").write_text(hashlib.sha256(archive.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError, "Invalid name"):
            ws.verify(kit, quiet, self.tmp)
        for name in ("data/a:b", "data/NUL.txt", "data/a. ", "data/..\\evil", "/tmp", "data//evil"):
            with self.assertRaises(ValueError):
                ws.portable(name)

    def test_cancel_and_recursive_output(self):
        (self.src / "data").write_bytes(b"x" * (ws.CHUNK + 1))
        with self.assertRaises(ValueError):
            ws.pack([self.src], self.src, False, False, quiet)
        def stop(stage, size, *_):
            if size:
                raise InterruptedError()
        with self.assertRaises(InterruptedError):
            ws.pack([self.src], self.tmp, False, False, stop)
        self.assertEqual(list(self.tmp.iterdir()), [self.src])
