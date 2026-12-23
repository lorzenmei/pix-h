"""Skill importer: adapt a local folder / GitHub repo (e.g. `huashu-design`) into Pix.

DSH "skill bundles" such as `github:alchaincyf/huashu-design` ship only SKILL.md + references +
scripts (their `cordis.patch.yml` merely re-points DSH's own skill-filesystem provider), so the
correct Pix adapter is installing them into `<agentDir>/skills`, which both `pi` and Pix's own
`discover_local_skills()` / `ext_store.installed_skills()` read.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import skill_import  # noqa: E402


def _make_skill(root: Path, name: str = "demo-skill", *, with_refs: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Demo skill for tests\n---\n\n# {name}\n\nBody.\n", encoding="utf-8")
    if with_refs:
        (root / "references").mkdir(exist_ok=True)
        (root / "references" / "guide.md").write_text("guide", encoding="utf-8")
        (root / "scripts").mkdir(exist_ok=True)
        (root / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
        (root / ".git").mkdir(exist_ok=True)
        (root / ".git" / "HEAD").write_text("ref: x\n", encoding="utf-8")
        (root / "node_modules").mkdir(exist_ok=True)
        (root / "node_modules" / "junk.js").write_text("x", encoding="utf-8")
        (root / "cache.pyc").write_bytes(b"\x00")
    return root


def _tarball(files: dict[str, bytes], prefix: str = "repo-main") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(f"{prefix}/{rel}" if prefix else rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        # A malicious traversal member must be ignored, never written outside the target.
        evil = tarfile.TarInfo("../escape.txt")
        payload = b"pwned"
        evil.size = len(payload)
        tf.addfile(evil, io.BytesIO(payload))
    return buf.getvalue()


class SkillRefParsingTests(unittest.TestCase):
    def test_accepts_local_github_and_urls(self):
        self.assertEqual(skill_import.parse_skill_ref("github:alchaincyf/huashu-design").kind, "github")
        ref = skill_import.parse_skill_ref("github:owner/repo@v1.2.3#skills/demo")
        self.assertEqual((ref.owner, ref.repo, ref.revision, ref.subdir), ("owner", "repo", "v1.2.3", "skills/demo"))
        url = skill_import.parse_skill_ref("https://github.com/o/r/tree/main/pack/x")
        self.assertEqual((url.kind, url.revision, url.subdir), ("github", "main", "pack/x"))
        self.assertEqual(skill_import.parse_skill_ref("o/r").repo, "r")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(skill_import.parse_skill_ref(tmp).kind, "local")
        self.assertEqual(skill_import.parse_skill_ref("C:/some/dir").kind, "local")

    def test_rejects_invalid_sources(self):
        for bad in ("", "   ", "github:onlyowner", "https://example.com/x", "github:o/r@bad ref"):
            with self.assertRaises(skill_import.SkillImportError, msg=bad):
                skill_import.parse_skill_ref(bad)


class SkillImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.agent = self.base / ".pi" / "agent"
        self.agent.mkdir(parents=True)
        self._patches = [
            patch.object(config_store, "PI_AGENT_DIR", self.agent),
            patch.object(config_store, "PIX_DIR", self.base / ".pi" / "pix"),
            patch.object(config_store, "PIX_CONFIG_FILE", self.base / ".pi" / "pix" / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    def test_local_folder_installs_whole_tree_without_git_or_node_modules(self):
        src = _make_skill(self.base / "huashu-design", "huashu-design")
        res = skill_import.import_skill(str(src))
        self.assertTrue(res["ok"])
        self.assertEqual(res["name"], "huashu-design")
        target = skill_import.skills_root() / "huashu-design"
        self.assertEqual(target, self.agent / "skills" / "huashu-design")
        self.assertTrue((target / "SKILL.md").is_file())
        self.assertTrue((target / "references" / "guide.md").is_file())
        self.assertTrue((target / "scripts" / "run.py").is_file())
        self.assertFalse((target / ".git").exists())
        self.assertFalse((target / "node_modules").exists())
        self.assertFalse((target / "cache.pyc").exists())
        # Provenance is recorded so the UI can list / remove it.
        records = skill_import.list_imported()
        self.assertEqual(records[0]["name"], "huashu-design")
        self.assertEqual(records[0]["kind"], "local")
        self.assertTrue(records[0]["exists"])

    def test_existing_skill_requires_overwrite_and_overwrite_replaces(self):
        src = _make_skill(self.base / "s1", "demo")
        skill_import.import_skill(str(src))
        with self.assertRaises(skill_import.SkillImportError):
            skill_import.import_skill(str(src))
        (src / "SKILL.md").write_text("---\nname: demo\ndescription: v2\n---\n\nv2\n", encoding="utf-8")
        skill_import.import_skill(str(src), overwrite=True)
        self.assertIn("v2", (skill_import.skills_root() / "demo" / "SKILL.md").read_text(encoding="utf-8"))

    def test_explicit_name_overrides_frontmatter(self):
        src = _make_skill(self.base / "s2", "frontmatter-name")
        res = skill_import.import_skill(str(src), name="renamed-skill")
        self.assertEqual(res["name"], "renamed-skill")
        self.assertTrue((self.agent / "skills" / "renamed-skill" / "SKILL.md").is_file())

    def test_github_archive_install_is_traversal_safe(self):
        archive = _tarball({
            "SKILL.md": b"---\nname: gh-skill\ndescription: from github\n---\n\nhi\n",
            "references/a.md": b"a",
        })
        with patch.object(skill_import, "_jsdelivr_fetch", side_effect=skill_import.SkillImportError("cdn down")), \
             patch.object(skill_import, "_download_archive", return_value=archive), \
             patch.object(skill_import, "_git_clone", side_effect=skill_import.SkillImportError("git down")):
            res = skill_import.import_skill("github:owner/repo")
        self.assertEqual(res["name"], "gh-skill")
        target = self.agent / "skills" / "gh-skill"
        self.assertTrue((target / "references" / "a.md").is_file())
        self.assertFalse((self.base / "escape.txt").exists(), "tar path traversal must not escape the target")
        self.assertFalse((self.agent / "escape.txt").exists())
        self.assertEqual(skill_import.list_imported()[0]["kind"], "github")

    def test_jsdelivr_mirror_is_preferred_and_used_when_archive_hangs(self):
        calls: list[str] = []

        def fake_mirror(ref, dest):
            calls.append("mirror")
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "SKILL.md").write_text("---\nname: mirrored\ndescription: d\n---\n\nx\n", encoding="utf-8")
            return dest

        def boom(ref):
            calls.append("archive")
            raise AssertionError("archive must not be needed when the mirror works")

        with patch.object(skill_import, "_jsdelivr_fetch", side_effect=fake_mirror), \
             patch.object(skill_import, "_download_archive", side_effect=boom):
            res = skill_import.import_skill("github:o/r")
        self.assertEqual(res["name"], "mirrored")
        self.assertEqual(calls, ["mirror"])

    def test_failures_are_bounded_and_reported(self):
        with patch.object(skill_import, "_jsdelivr_fetch", side_effect=skill_import.SkillImportError("mirror timeout")), \
             patch.object(skill_import, "_download_archive", side_effect=skill_import.SkillImportError("archive timeout")), \
             patch.object(skill_import, "_git_clone", side_effect=skill_import.SkillImportError("git timeout")):
            with self.assertRaises(skill_import.SkillImportError) as ctx:
                skill_import.import_skill("github:o/r")
        message = str(ctx.exception)
        self.assertIn("镜像", message)
        self.assertIn("git", message)
        # Nothing half-installed.
        self.assertEqual(list((self.agent / "skills").glob("*")) if (self.agent / "skills").is_dir() else [], [])

    def test_missing_skill_md_is_rejected(self):
        empty = self.base / "not-a-skill"
        empty.mkdir()
        (empty / "README.md").write_text("hi", encoding="utf-8")
        with self.assertRaises(skill_import.SkillImportError):
            skill_import.import_skill(str(empty))

    def test_remove_only_deletes_imported_skills(self):
        src = _make_skill(self.base / "s3", "removable")
        skill_import.import_skill(str(src))
        self.assertTrue(skill_import.remove_imported_skill("removable"))
        self.assertFalse((self.agent / "skills" / "removable").exists())
        self.assertFalse(skill_import.remove_imported_skill("removable"))
        # A skill Pix did not import (e.g. shipped manually) is never touched.
        manual = self.agent / "skills" / "manual"
        manual.mkdir(parents=True)
        (manual / "SKILL.md").write_text("---\nname: manual\n---\n", encoding="utf-8")
        self.assertFalse(skill_import.remove_imported_skill("manual"))
        self.assertTrue(manual.is_dir())

    def test_imported_skill_is_discoverable_by_pi_and_pix(self):
        src = _make_skill(self.base / "s4", "discoverable")
        skill_import.import_skill(str(src))
        import ext_store
        from composer_add_routes import discover_local_skills
        self.assertIn("discoverable", {s["name"] for s in ext_store.installed_skills()})
        self.assertIn("discoverable", {s["name"] for s in discover_local_skills(use_cache=False)})


class SkillCliAndApiTests(unittest.IsolatedAsyncioTestCase):
    """The user-facing entry points: `pix plugin add github:...` and POST /api/skills/import."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.agent = self.base / ".pi" / "agent"
        self.agent.mkdir(parents=True)
        self._patches = [
            patch.object(config_store, "PI_AGENT_DIR", self.agent),
            patch.object(config_store, "PIX_DIR", self.base / ".pi" / "pix"),
            patch.object(config_store, "PIX_CONFIG_FILE", self.base / ".pi" / "pix" / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()

        from aiohttp.test_utils import TestClient, TestServer
        import pix_web_server
        app = pix_web_server.create_web_app(plugins_root=self.base / "web_plugins")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    def test_cli_adds_local_folder_and_github_ref(self):
        import io as _io
        from contextlib import redirect_stdout
        import dsh_plugin_command

        src = _make_skill(self.base / "cli-skill", "cli-skill")
        buf = _io.StringIO()
        with redirect_stdout(buf):
            code = dsh_plugin_command.run_plugin_command(["plugin", "--profile", "desktop", "add", str(src)])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("cli-skill", buf.getvalue())
        self.assertTrue((self.agent / "skills" / "cli-skill" / "SKILL.md").is_file())

        # A github ref goes down the skill path, and --plan never installs.
        buf2 = _io.StringIO()
        with redirect_stdout(buf2):
            code2 = dsh_plugin_command.run_plugin_command(
                ["plugin", "--profile", "desktop", "--plan", "add", "github:alchaincyf/huashu-design"])
        self.assertEqual(code2, 0)
        self.assertIn("ready", buf2.getvalue())
        self.assertFalse((self.agent / "skills" / "huashu-design").exists())

    async def test_api_import_list_and_delete(self):
        src = _make_skill(self.base / "api-skill", "api-skill")
        r = await self.client.post("/api/skills/import", json={"ref": str(src)})
        self.assertEqual(r.status, 200)
        data = await r.json()
        self.assertEqual(data["name"], "api-skill")

        r_dup = await self.client.post("/api/skills/import", json={"ref": str(src)})
        self.assertEqual(r_dup.status, 400, "an existing skill must not be silently replaced")
        r_force = await self.client.post("/api/skills/import", json={"ref": str(src), "overwrite": True})
        self.assertEqual(r_force.status, 200)

        r_list = await self.client.get("/api/skills/imported")
        names = [i["name"] for i in (await r_list.json())["items"]]
        self.assertIn("api-skill", names)

        r_bad = await self.client.post("/api/skills/import", json={"ref": ""})
        self.assertEqual(r_bad.status, 400)

        r_del = await self.client.delete("/api/skills/imported/api-skill")
        self.assertEqual(r_del.status, 200)
        self.assertFalse((self.agent / "skills" / "api-skill").exists())
        r_del2 = await self.client.delete("/api/skills/imported/api-skill")
        self.assertEqual(r_del2.status, 404)


if __name__ == "__main__":
    unittest.main()
