"""Packaging size guards: no duplicated ffmpeg payload, and no leftover backend folder.

The onedir PyInstaller bundle used to be 255 MB because it shipped *two* copies of ffmpeg
(`bin/ffmpeg.exe` plus the copy that `imageio_ffmpeg` pulls in). It is now ~91 MB:
  * `imageio_ffmpeg` is excluded from the PyInstaller analysis;
  * the remaining ffmpeg is compressed to `bin/ffmpeg.exe.gz` and expanded once at runtime;
  * `build_web.bat` deletes the intermediate `pix_web_V*/` folder (and the unpacked Electron dir)
    after the single portable exe is produced.
"""
from __future__ import annotations

import gzip
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import model_capabilities  # noqa: E402


class PackagingConfigTests(unittest.TestCase):
    def test_imageio_ffmpeg_is_not_bundled_and_ffmpeg_ships_gzipped(self):
        spec = (ROOT / "pix_web.spec").read_text(encoding="utf-8")
        excludes = spec.split("excludes=[", 1)[1].split("]", 1)[0]
        self.assertIn('"imageio_ffmpeg"', excludes, "the 101 MB duplicate ffmpeg payload must stay out")
        self.assertIn("_FFMPEG_GZ", spec, "ffmpeg must be shipped compressed")
        self.assertIn('_DATAS.append((str(_FFMPEG_GZ), "bin"))', spec)
        # The raw binary must not also be attached as a PyInstaller binary.
        self.assertNotIn('_BINARIES.append((str(_FFMPEG), "bin"))', spec)

    def test_build_script_cleans_intermediate_backend_bundle(self):
        bat = (ROOT / "build_web.bat").read_text(encoding="utf-8", errors="replace")
        self.assertIn("removing intermediate backend bundle", bat)
        self.assertIn('rd /s /q "%WEB_PUBLISHED%"', bat)
        self.assertIn("dist_electron\\win-unpacked", bat)
        # Only an explicit `web` build keeps the standalone folder.
        self.assertIn('if /I not "%MODE%"=="web" (', bat)


class FfmpegExpansionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.pix = self.base / ".pi" / "pix"
        self.pix.mkdir(parents=True)
        self._patch = patch.multiple(
            config_store, PIX_DIR=self.pix, IS_TEST_MODE=True, create=True)
        self._patch.start()
        model_capabilities._FFMPEG_BIN_CACHE.clear()

    def tearDown(self):
        model_capabilities._FFMPEG_BIN_CACHE.clear()
        self._patch.stop()
        self.tmp.cleanup()

    def _write_gz(self, folder: Path, payload: bytes) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        gz = folder / "ffmpeg.exe.gz"
        with gzip.open(gz, "wb") as fh:
            fh.write(payload)
        return gz

    def test_expands_compressed_binary_once_into_pix_dir(self):
        bloated = b"F" * (1_200_000)          # > the 1 MB sanity threshold
        gz = self._write_gz(self.base / "bundle" / "bin", bloated)
        out = model_capabilities._expand_bundled_ffmpeg("ffmpeg", [gz.with_suffix("")])
        self.assertIsNotNone(out)
        target = Path(out)
        self.assertEqual(target, self.pix / "bin" / "ffmpeg.exe")
        self.assertEqual(target.stat().st_size, len(bloated))
        # A second call reuses the expanded copy instead of rewriting it.
        mtime = target.stat().st_mtime_ns
        self.assertEqual(model_capabilities._expand_bundled_ffmpeg("ffmpeg", [gz.with_suffix("")]), out)
        self.assertEqual(target.stat().st_mtime_ns, mtime)

    def test_missing_or_tiny_payload_returns_none(self):
        self.assertIsNone(model_capabilities._expand_bundled_ffmpeg("ffmpeg", [self.base / "nope" / "ffmpeg.exe"]))
        gz = self._write_gz(self.base / "tiny" / "bin", b"x" * 1024)
        self.assertIsNone(model_capabilities._expand_bundled_ffmpeg("ffmpeg", [gz.with_suffix("")]))

    def test_corrupt_archive_does_not_raise(self):
        folder = self.base / "broken" / "bin"
        folder.mkdir(parents=True)
        (folder / "ffmpeg.exe.gz").write_bytes(b"not a gzip stream")
        self.assertIsNone(model_capabilities._expand_bundled_ffmpeg("ffmpeg", [folder / "ffmpeg.exe"]))
        self.assertFalse((self.pix / "bin" / "ffmpeg.exe").exists(), "no partial file may be left behind")


if __name__ == "__main__":
    unittest.main()
