"""插件工坊 (创造模式) 数据层测试: 技能创作/安装/编辑/删除/会话沉淀导入。"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store as config
import ext_store


class WorkshopStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # 隔离 pi agent 目录与 pix 配置/工坊目录
        self._orig_agent = config.PI_AGENT_DIR
        self._orig_cfg = config.PIX_CONFIG_FILE
        self._orig_pix = config.PIX_DIR
        agent_dir = Path(self._tmp.name) / "agent"
        config.PI_AGENT_DIR = agent_dir
        config.PIX_CONFIG_FILE = Path(self._tmp.name) / "config.json"
        config.PIX_DIR = Path(self._tmp.name) / "pix"
        self.addCleanup(setattr, config, "PI_AGENT_DIR", self._orig_agent)
        self.addCleanup(setattr, config, "PIX_CONFIG_FILE", self._orig_cfg)
        self.addCleanup(setattr, config, "PIX_DIR", self._orig_pix)
        ext_store._EGO_BROWSER_DEPLOY_CACHE = None

    def test_save_workshop_skill_installs_to_pi_dir(self):
        ok, msg = ext_store.save_workshop_skill(
            "my-flow", "Use when doing X", "# My Flow\nStep 1")
        self.assertTrue(ok, msg)
        md = config.PI_AGENT_DIR / "skills" / "my-flow" / "SKILL.md"
        self.assertTrue(md.is_file())
        text = md.read_text(encoding="utf-8")
        self.assertIn("name: my-flow", text)
        self.assertIn("description: Use when doing X", text)
        # 工坊底稿同步留存
        draft = config.PIX_DIR / "workshop" / "skills" / "my-flow.md"
        self.assertTrue(draft.is_file())

    def test_save_rejects_illegal_name(self):
        ok, _ = ext_store.save_workshop_skill("bad/name", "d", "b")
        self.assertFalse(ok)

    def test_install_skill_force_overwrites(self):
        ext_store.save_workshop_skill("flow", "d1", "v1")
        ok, _ = ext_store.install_skill_force("flow", "---\nname: flow\ndescription: d2\n---\n\nv2")
        self.assertTrue(ok)
        text = (config.PI_AGENT_DIR / "skills" / "flow" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("d2", text)

    def test_workshop_drafts_listing(self):
        ext_store.save_workshop_skill("alpha", "desc a", "body")
        ext_store.save_workshop_skill("beta", "desc b", "body")
        drafts = ext_store.workshop_drafts()
        self.assertEqual([d["name"] for d in drafts], ["alpha", "beta"])

    def test_read_skill_md_roundtrip(self):
        ext_store.save_workshop_skill("readme-skill", "d", "# body")
        ok, md, err = ext_store.read_skill_md("readme-skill")
        self.assertTrue(ok, err)
        self.assertIn("name: readme-skill", md)
        ok, _, err = ext_store.read_skill_md("no-such")
        self.assertFalse(ok)

    def test_import_skill_from_session_suffixes_on_conflict(self):
        ext_store.save_workshop_skill("gen", "old", "old body")
        ok, msg = ext_store.import_skill_from_session("Gen", "---\nname: gen\ndescription: new\n---\n\nnew body")
        self.assertTrue(ok, msg)
        names = {s["name"] for s in ext_store.installed_skills()}
        self.assertIn("gen", names)
        self.assertIn("gen-2", names)

    def test_import_skill_sanitizes_name(self):
        ok, msg = ext_store.import_skill_from_session("My Cool Skill!", "# body\n---\nx")
        self.assertTrue(ok, msg)
        names = {s["name"] for s in ext_store.installed_skills()}
        self.assertIn("my-cool-skill", names)


if __name__ == "__main__":
    unittest.main()
