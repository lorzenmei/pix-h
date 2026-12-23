"""Skill enable/disable checkboxes + persisted memory preferences.

Three user-reported items:
  1. installed skills need a checkbox to enable/disable them (Pi honours `-<path>` entries in
     `settings.json` `skills`, so toggling writes exactly that);
  2. no more "..." / "…" in UI button and label text;
  3. "全局生效" in the memory page must survive a restart, and the composer's memory icon turns
     green while project memory is enabled.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import ext_store  # noqa: E402
import pix_web_server  # noqa: E402


def _skill(root: Path, name: str) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: demo\n---\n\nbody\n", encoding="utf-8")
    return d


class SkillToggleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.agent = self.base / ".pi" / "agent"
        self.agent.mkdir(parents=True)
        self._patches = [
            patch.object(config_store, "PI_AGENT_DIR", self.agent),
            patch.object(config_store, "PIX_DIR", self.base / ".pi" / "pix"),
            patch.object(config_store, "PIX_CONFIG_FILE", self.base / ".pi" / "pix" / "config.json"),
            patch.object(config_store, "SETTINGS_FILE", self.agent / "settings.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()
        self.skills = self.agent / "skills"
        self.skills.mkdir()
        _skill(self.skills, "alpha")
        _skill(self.skills, "beta")
        app = pix_web_server.create_web_app(plugins_root=self.base / "web_plugins")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    def _settings(self) -> dict:
        p = config_store.settings_path()
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}

    async def test_disable_writes_dash_entry_and_enable_removes_it(self):
        self.assertTrue(ext_store.is_skill_enabled("alpha"))
        await self.client.post("/api/skills/toggle", json={"name": "alpha", "enabled": False})
        entries = self._settings().get("skills")
        self.assertTrue(any(str(e).startswith("-") and "alpha" in str(e) for e in entries))
        self.assertFalse(ext_store.is_skill_enabled("alpha"))
        # Pi + Pix both stop offering it.
        from composer_add_routes import discover_local_skills
        self.assertNotIn("alpha", {s["name"] for s in discover_local_skills(use_cache=False)})
        self.assertNotIn("alpha", {s["name"] for s in ext_store.installed_skills() if s["enabled"]})

        await self.client.post("/api/skills/toggle", json={"name": "alpha", "enabled": True})
        entries = self._settings().get("skills") or []
        self.assertFalse(any("alpha" in str(e) for e in entries), "the disable marker must be gone")
        self.assertTrue(ext_store.is_skill_enabled("alpha"))
        self.assertIn("alpha", {s["name"] for s in discover_local_skills(use_cache=False)})

    async def test_inventory_exposes_enabled_flag(self):
        await self.client.post("/api/skills/toggle", json={"name": "beta", "enabled": False})
        data = await (await self.client.get("/api/extensions")).json()
        rows = {row["name"]: row for row in data["skills"]}
        self.assertTrue(rows["alpha"]["enabled"])
        self.assertFalse(rows["beta"]["enabled"])
        self.assertTrue(rows["beta"]["installed"])

    async def test_toggle_rejects_unknown_or_unsafe_names(self):
        for bad in ("nope", "../escape", "", "a/b"):
            r = await self.client.post("/api/skills/toggle", json={"name": bad, "enabled": False})
            self.assertEqual(r.status, 400, bad)


class MemoryPreferenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        agent = self.base / ".pi" / "agent"
        agent.mkdir(parents=True)
        self._patches = [
            patch.object(config_store, "PI_AGENT_DIR", agent),
            patch.object(config_store, "PIX_DIR", self.base / ".pi" / "pix"),
            patch.object(config_store, "PIX_CONFIG_FILE", self.base / ".pi" / "pix" / "config.json"),
            patch.object(config_store, "SETTINGS_FILE", agent / "settings.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()
        app = pix_web_server.create_web_app(plugins_root=self.base / "web_plugins")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    async def test_global_default_persists_across_restart(self):
        boot = await (await self.client.get("/api/bootstrap")).json()
        self.assertIs(boot["memory_default_global"], False)
        r = await self.client.post("/api/settings", json={"memory_default_global": True})
        self.assertIs((await r.json())["memory_default_global"], True)
        # Survives a reload (a fresh bootstrap reads the same config file).
        boot2 = await (await self.client.get("/api/bootstrap")).json()
        self.assertIs(boot2["memory_default_global"], True)
        self.assertIs(config_store.get_memory_global_default(), True)
        # Only a real bool is accepted; junk never flips the persisted value.
        await self.client.post("/api/settings", json={"memory_default_global": "yes"})
        self.assertIs(config_store.get_memory_global_default(), True)
        await self.client.post("/api/settings", json={"memory_default_global": False})
        self.assertIs(config_store.get_memory_global_default(), False)

    async def test_project_memory_switch_is_exposed_for_the_green_icon(self):
        boot = await (await self.client.get("/api/bootstrap")).json()
        self.assertIs(boot["project_memory_enabled"], True)
        r = await self.client.post("/api/settings", json={"project_memory_enabled": False})
        self.assertIs((await r.json())["project_memory_enabled"], False)
        self.assertIs((await (await self.client.get("/api/bootstrap")).json())["project_memory_enabled"], False)
        await self.client.post("/api/settings", json={"project_memory_enabled": True})
        self.assertIs(config_store.get_project_memory_enabled(), True)

    async def test_auto_extract_defaults_on_when_legacy_config_has_no_key(self):
        config_store.save_json(config_store.PIX_CONFIG_FILE, {"project_memory_enabled": False})
        response = await self.client.get("/api/settings/memory")
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {
            "project_memory_enabled": False, "memory_auto_extract": True, "memory_default_global": False,
        })
        self.assertNotIn("memory_auto_extract", config_store.load_pix_config())
        boot = await (await self.client.get("/api/bootstrap")).json()
        self.assertIs(boot["project_memory_enabled"], False)
        self.assertIs(boot["memory_auto_extract"], True)

    async def test_auto_extract_persists_without_changing_other_memory_preferences(self):
        config_store.set_memory_global_default(True)
        response = await self.client.post("/api/settings", json={"memory_auto_extract": False})
        self.assertEqual(response.status, 200)
        saved = await response.json()
        self.assertIs(saved["project_memory_enabled"], True)
        self.assertIs(saved["memory_auto_extract"], False)
        self.assertIs(saved["memory_default_global"], True)
        for enabled in (False, True):
            response = await self.client.post("/api/settings", json={"project_memory_enabled": enabled})
            state = await response.json()
            self.assertIs(state["project_memory_enabled"], enabled)
            self.assertIs(state["memory_auto_extract"], False)
        for invalid in ("false", 1, None):
            await self.client.post("/api/settings", json={"memory_auto_extract": invalid})
        with patch.object(config_store, "_PIX_CFG_CACHE", None):
            boot = await (await self.client.get("/api/bootstrap")).json()
            self.assertIs(boot["memory_auto_extract"], False)
        await self.client.post("/api/settings", json={"project_memory_enabled": False})
        response = await self.client.post("/api/settings", json={"memory_auto_extract": True})
        state = await response.json()
        self.assertIs(state["project_memory_enabled"], False)
        self.assertIs(state["memory_auto_extract"], True)

    async def test_failed_extraction_save_does_not_report_or_cache_a_change(self):
        config_store.set_memory_auto_extract(True)
        with patch.object(config_store, "save_json", side_effect=PermissionError("blocked")):
            response = await self.client.post("/api/settings", json={"memory_auto_extract": False})
        self.assertEqual(response.status, 500)
        self.assertIs((await response.json())["ok"], False)
        self.assertIs(config_store.get_memory_auto_extract(), True)
        self.assertIs(json.loads(config_store.PIX_CONFIG_FILE.read_text(encoding="utf-8"))["memory_auto_extract"], True)


class NoEllipsisInUiTextTests(unittest.TestCase):
    """UI labels/buttons must not carry the trailing "..." / "…" habit.

    Exceptions: programmatic truncation helpers (they really do truncate) and mid-sentence prose.
    """

    ALLOWED = {
        "turnRailData.ts", "workerBoardData.ts",   # `slice(...) + '…'` truncation
        "WorkSteps.tsx",                            # 俏皮话正文里的口语省略号
        "workerBoardData.ts", "NeuralFlowPanel.tsx",  # 截断标记
        "md_render", "markdown.ts",
    }

    def test_no_trailing_ellipsis_in_labels(self):
        offenders = []
        # Quoted/template strings that END with the ellipsis right before the closing quote.
        tail = re.compile(r"""(?:\.\.\.|…)\s*(?=['"`])""")
        for path in sorted((ROOT / "web-ui" / "src").rglob("*.ts*")):
            if ".test." in path.name or path.name in self.ALLOWED:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith(("//", "*", "/*")):
                    continue
                if tail.search(line):
                    # A bare placeholder such as `' …'` is a truncation marker, not a label.
                    if re.search(r"""(['"`])\s*(?:\.\.\.|…)\1""", line):
                        continue
                    offenders.append(f"{path.relative_to(ROOT).as_posix()}:{i} {stripped[:80]}")
        self.assertEqual(offenders, [], "UI text still ends with an ellipsis")

    def test_jsx_text_nodes_have_no_trailing_ellipsis(self):
        offenders = []
        node = re.compile(r">\s*([^<>{}]*?)(?:\.\.\.|…)\s*<")
        for path in sorted((ROOT / "web-ui" / "src").rglob("*.tsx")):
            if ".test." in path.name or path.name in self.ALLOWED:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for m in node.finditer(line):
                    if m.group(1).strip():
                        offenders.append(f"{path.relative_to(ROOT).as_posix()}:{i} {m.group(0)[:60]}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
