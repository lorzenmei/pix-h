"""The desktop build and update station agree on the portable package name."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import update_station
from version import __version__, ELECTRON_EXE_NAME


class PortableNamingTests(unittest.TestCase):
    def test_build_name_is_discoverable_by_update_station(self):
        self.assertEqual(ELECTRON_EXE_NAME, f"Pix-H_V{__version__}.exe")
        with tempfile.TemporaryDirectory() as tmp, patch.object(update_station, "updates_dir", return_value=Path(tmp)):
            (Path(tmp) / ELECTRON_EXE_NAME).write_bytes(b"portable test package")
            manifest = update_station.write_manifest()
            self.assertEqual(manifest["file"], ELECTRON_EXE_NAME)
            self.assertEqual(manifest["version"], __version__)
            self.assertEqual(update_station.read_manifest(), manifest)

    def test_update_station_still_accepts_legacy_names(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(update_station, "updates_dir", return_value=Path(tmp)):
            for name in ("Pix-E_V0.9.80.exe", "pix_V0.9.79.exe"):
                with self.subTest(name=name):
                    package = Path(tmp) / name
                    package.write_bytes(b"old portable test package")
                    try:
                        self.assertEqual(update_station.make_manifest()["file"], name)
                    finally:
                        package.unlink()
