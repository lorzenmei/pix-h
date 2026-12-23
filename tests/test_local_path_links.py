"""Chat file links must resolve to the file's CURRENT location and never run an .exe."""
from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import ide_opener  # noqa: E402


class LocalPathLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name) / "Glove_Web"
        (self.project / "dist").mkdir(parents=True)
        (self.project / "docs").mkdir()
        self.exe = self.project / "dist" / "Glove-Plus_V2.0.2.exe"
        self.exe.write_bytes(b"MZ")
        self.doc = self.project / "docs" / "read me.md"
        self.doc.write_text("hi", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def reveal(self, raw: str):
        return ide_opener.reveal_local_path(raw, project_root=str(self.project), dry_run=True)

    def test_absolute_link_kept_as_is(self):
        res = self.reveal(str(self.exe))
        self.assertTrue(res["ok"])
        self.assertEqual(res["kind"], "executable")
        self.assertEqual(Path(res["path"]), self.exe.resolve())

    def test_relative_link_resolves_against_project(self):
        res = self.reveal("dist/Glove-Plus_V2.0.2.exe")
        self.assertEqual(Path(res["path"]), self.exe.resolve())

    def test_stale_absolute_link_finds_the_built_copy_in_dist(self):
        stale = str(self.project / "Glove-Plus_V2.0.2.exe")  # old location, file moved to dist/
        self.assertFalse(Path(stale).exists())
        res = self.reveal(stale)
        self.assertEqual(Path(res["path"]), self.exe.resolve())
        self.assertFalse(res["fallback"])

    def test_bare_filename_finds_the_rebuilt_version(self):
        res = self.reveal("Glove-Plus_V9.9.9.exe")
        self.assertEqual(Path(res["path"]), self.exe.resolve())
        self.assertEqual(res["kind"], "executable")

    def test_file_url_and_line_suffix(self):
        url = self.exe.as_uri() + "#L12"
        res = self.reveal(url)
        self.assertEqual(Path(res["path"]), self.exe.resolve())
        self.assertEqual(res["line"], 12)

    def test_folder_link_opens_the_folder(self):
        res = self.reveal("dist")
        self.assertEqual(res["kind"], "folder")
        self.assertEqual(Path(res["path"]), (self.project / "dist").resolve())

    def test_missing_path_falls_back_to_nearest_existing_folder(self):
        res = self.reveal("nope/deeper/missing.txt")
        self.assertTrue(res["ok"])
        self.assertTrue(res["fallback"])
        self.assertEqual(res["kind"], "folder")
        self.assertEqual(Path(res["path"]), self.project.resolve())

    def test_url_encoded_space_is_decoded(self):
        res = self.reveal(self.doc.as_uri().replace(" ", "%20"))
        self.assertEqual(Path(res["path"]), self.doc.resolve())

    def test_model_citations_use_real_file_and_keep_position(self):
        links = ["docs/read%20me.md:42-54", self.doc.as_uri() + "#L42C8",
                 "pix-file:///docs/read%20me.md:42:8", "docs/read%20me.md#L42-L54"]
        if os.name == "nt":
            links.append("/" + self.doc.as_posix() + ":42:8")
        for link in links:
            with self.subTest(link=link), patch.object(ide_opener, "_open_resolved_file", return_value={"ok": True}) as opened:
                res = ide_opener.reveal_local_path(link, project_root=str(self.project))
                self.assertTrue(res["ok"])
                opened.assert_called_once_with(self.doc.resolve(), 42, 8 if link.endswith(("C8", ":8")) else None)

    def test_project_group_uses_chat_main_folder(self):
        with patch.object(ide_opener.config_store, "get_project_main_folder", return_value=str(self.project)):
            res = ide_opener.reveal_local_path("docs/read%20me.md", project_root="project-group", dry_run=True)
        self.assertEqual(Path(res["path"]), self.doc.resolve())

    def test_projectless_missing_link_does_not_open_default_folder(self):
        with patch.object(ide_opener.config_store, "get_projectless_dir", return_value=self.project):
            res = ide_opener.reveal_local_path("missing.pdf", project_root="__projectless__", dry_run=True)
            self.assertFalse(res["ok"])
            res = ide_opener.reveal_local_path("docs/read%20me.md", project_root="__projectless__", dry_run=True)
        self.assertEqual(Path(res["path"]), self.doc.resolve())

    def test_gpt_sandbox_link_requires_a_matching_local_artifact(self):
        self.assertFalse(self.reveal("sandbox:/mnt/data/missing.pdf")["ok"])
        self.assertFalse(self.reveal("sandbox:/mnt/data/../docs/read%20me.md")["ok"])
        res = self.reveal("sandbox:/mnt/data/docs/read%20me.md")
        self.assertEqual(Path(res["path"]), self.doc.resolve())

    @unittest.skipUnless(os.name == "nt", "Windows Explorer quoting")
    def test_reveal_only_quotes_the_filename_not_the_explorer_switch(self):
        with patch.object(ide_opener.subprocess, "Popen") as popen, patch.object(ide_opener, "_open_resolved_file") as opener:
            result = ide_opener.reveal_local_path(self.doc.as_uri(), project_root=str(self.project), open_document=False)
        self.assertTrue(result["revealed"])
        self.assertTrue(popen.call_args.args[0].endswith(f' /select,"{self.doc.resolve()}"'))
        opener.assert_not_called()

    def test_never_launch_executable_from_a_reply(self):
        with patch.object(ide_opener, "_reveal_in_file_manager", return_value=True) as reveal, patch.object(ide_opener, "_open_resolved_file") as opener:
            res = ide_opener.reveal_local_path(str(self.exe), project_root=str(self.project))
        self.assertEqual(res["kind"], "executable")
        self.assertTrue(res["revealed"])
        reveal.assert_called_once_with(self.exe.resolve())
        opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
