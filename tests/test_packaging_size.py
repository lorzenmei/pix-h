"""Community packaging guards and legacy FFmpeg expansion compatibility."""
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
    def test_optional_media_libraries_stay_out_of_community_package(self):
        spec = (ROOT / "pix_web.spec").read_text(encoding="utf-8")
        excludes = spec.split("excludes=[", 1)[1].split("]", 1)[0]
        for module in ("imageio_ffmpeg", "fitz", "pymupdf"):
            self.assertIn(f'"{module}"', excludes)
        self.assertNotIn('get_ffmpeg_exe()', spec)
        self.assertNotIn('_FFMPEG_GZ', spec)
        self.assertNotIn('_SPEC_ROOT / "assets" / "bin"', spec)
        self.assertIn('THIRD_PARTY_NOTICES.md', spec)
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertNotRegex(requirements, r'(?m)^\s*(?:imageio[-_]ffmpeg|pymupdf)\b')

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
