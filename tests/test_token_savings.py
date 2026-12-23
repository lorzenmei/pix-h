"""Token 节省开关、PTC(codemode) 三态与 RPC 参数矩阵测试 (零 Qt 依赖)。"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402

setup_paths(ROOT)

import config_store as config  # noqa: E402
from pi_backend import (  # noqa: E402
    PIX_CONSTITUTION,
    PIX_CONSTITUTION_LITE,
    PIX_DESKTOP_PROMPT,
    PIX_DESKTOP_PROMPT_LITE,
    build_rpc_args,
    get_constitution,
)


class TokenSavingSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self._orig_cfg = config.PIX_CONFIG_FILE
        config.PIX_CONFIG_FILE = self.cfg_path
        self.addCleanup(setattr, config, "PIX_CONFIG_FILE", self._orig_cfg)

    def test_lite_system_prompt_toggle(self):
        self.assertFalse(config.get_lite_system_prompt())
        config.set_lite_system_prompt(True)
        self.assertTrue(config.get_lite_system_prompt())

    def test_mcp_and_skills_tri_state(self):
        self.assertTrue(config.get_mcp_enabled())
        config.set_mcp_enabled(False)
        self.assertFalse(config.get_mcp_enabled())
        for mode in ("ask", "off", "auto"):
            config.set_skills_mode(mode)
            self.assertEqual(config.get_skills_mode(), mode)

    def test_codemode_tri_state(self):
        self.assertEqual(config.get_codemode_mode(), "off")
        for mode in ("on", "only", "off"):
            config.set_codemode_mode(mode)
            self.assertEqual(config.get_codemode_mode(), mode)

    def test_skills_mode_migrates_legacy_bool(self):
        self.cfg_path.write_text(json.dumps({"skills_auto_enabled": False}), encoding="utf-8")
        self.assertEqual(config.get_skills_mode(), "off")


class LitePromptAndConstitutionTest(unittest.TestCase):
    def test_constitution_present_in_both_modes(self):
        self.assertIn("sjhp-peace", PIX_CONSTITUTION)
        self.assertIn("sjhp-peace", PIX_CONSTITUTION_LITE)
        self.assertIn("sjhp-peace", PIX_DESKTOP_PROMPT_LITE)
        full = get_constitution(True) + PIX_DESKTOP_PROMPT
        self.assertLess(full.find("Pix 宪法"), full.find("Pix Desktop App Context"))

    def test_build_rpc_args_matrix(self):
        base = build_rpc_args(["pi", "--x"], "P", ["--continue"])
        self.assertIn("--append-system-prompt", base)
        self.assertNotIn("--no-mcp", base)
        off = build_rpc_args(["pi"], "P", [], mcp_enabled=False, skills_mode="off")
        self.assertIn("--no-mcp", off)
        self.assertIn("--no-skills", off)
        on = build_rpc_args(["pi"], "P", [], codemode_mode="on")
        self.assertEqual(on[on.index("--tools") + 1], "+codemode")


if __name__ == "__main__":
    unittest.main()
