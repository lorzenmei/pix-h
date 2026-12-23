"""游戏引擎 MCP + 技能移植验证 (自 pix main_devmerge b692c2a)。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import gameengines_helper  # noqa: E402


class GameHelperTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patcher = patch.dict(os.environ, {"PIX_GAME_TOOLS": str(Path(self._tmp.name) / "game_tools.json")})
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_save_and_load_tools(self):
        gameengines_helper.save_tools({"unity": r"C:\Fake\Unity.exe"})
        self.assertEqual(gameengines_helper.load_tools(), {"unity": r"C:\Fake\Unity.exe"})

    def test_detect_unity_configured_custom_path(self):
        fake = Path(self._tmp.name) / "Unity.exe"
        fake.write_bytes(b"")
        gameengines_helper.save_tools({"unity": str(fake)})
        info = gameengines_helper.detect_unity()
        self.assertEqual(info["configured"], str(fake))
        self.assertTrue(any(e["exe"] == str(fake) for e in info["editors"]))

    def test_detect_ue_configured_custom_path(self):
        fake = Path(self._tmp.name) / "UnrealEditor.exe"
        fake.write_bytes(b"")
        gameengines_helper.save_tools({"ue_editor": str(fake)})
        info = gameengines_helper.detect_ue()
        self.assertEqual(info["configured"], str(fake))


class GameMcpServerTest(unittest.TestCase):
    SERVER = ROOT / "assets" / "mcp" / "gameengines_mcp_server.py"

    def test_tools_registered(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gserver", self.SERVER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        names = set(mod.TOOLS)
        self.assertLessEqual({"game_check_env", "unity_batch", "unity_projects",
                              "ue_python", "ue_cmdlet", "game_scaffold"}, names)

    def test_stdio_roundtrip(self):
        reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]) + "\n"
        p = subprocess.run([sys.executable, str(self.SERVER)], input=reqs,
                           capture_output=True, text=True, timeout=60, encoding="utf-8",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = [json.loads(x) for x in p.stdout.strip().splitlines() if x.strip()]
        init = next(o for o in lines if o.get("id") == 1)
        self.assertEqual(init["result"]["serverInfo"]["name"], "pix-game-engines")
        tools = next(o for o in lines if o.get("id") == 2)
        self.assertEqual(len(tools["result"]["tools"]), 6)

    def test_scaffold_unity_script(self):
        req = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "game_scaffold",
                                     "arguments": {"kind": "unity_script", "dest": self.SERVER.parent.parent.name}}})
        # 用临时目录避免写仓库
        with tempfile.TemporaryDirectory() as td:
            req = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "game_scaffold",
                                         "arguments": {"kind": "unity_script", "dest": td}}})
            p = subprocess.run([sys.executable, str(self.SERVER)], input=req + "\n",
                               capture_output=True, text=True, timeout=60, encoding="utf-8",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            obj = json.loads(p.stdout.strip())
            self.assertIn("PixBatch.cs", obj["result"]["content"][0]["text"])
            self.assertTrue((Path(td) / "PixBatch.cs").is_file())

    def test_unity_batch_rejects_non_project(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gserver2", self.SERVER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        code, out = mod.unity_batch("C:/fake/Unity.exe", str(self.SERVER.parent), "X.Y")
        self.assertEqual(code, 1)
        self.assertIn("不是 Unity 工程", out)


class GameSkillAssetsTest(unittest.TestCase):
    def test_skill_md_exists_with_frontmatter(self):
        md = ROOT / "assets" / "skills" / "game-engines" / "SKILL.md"
        self.assertTrue(md.is_file())
        text = md.read_text(encoding="utf-8")
        self.assertIn("name: game-engines", text)
        self.assertIn("unity_batch", text)
        self.assertIn("ue_python", text)


if __name__ == "__main__":
    unittest.main()
