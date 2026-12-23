"""Offline Extension Center regression tests. No Pi, MCP servers, or editors are launched."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import config_store
import extension_routes as routes
import ext_store


class ExtensionRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="扩展 Test & Spaces ")))
        self.agent = self.root / "agent"
        self.agent.mkdir()
        self.pix = self.root / "pix profile"
        self.mcp = self.agent / "mcp.json"
        self.tools = self.pix / "mcp"
        self.settings = self.agent / "settings.json"
        self.enterContext(patch.multiple(config_store, PI_AGENT_DIR=self.agent, SETTINGS_FILE=self.settings,
                                         PIX_DIR=self.pix, PIX_CONFIG_FILE=self.pix / "config.json"))
        # Fail if inventory or Apply tries to launch even an environment check.
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected process launch")))
        self.enterContext(patch.object(ext_store, "fetch_remote_catalog", side_effect=AssertionError("Unexpected remote catalog")))
        self.blender = self.executable("Blender Foundation", "blender")
        self.unity = self.executable("Unity Hub", "Unity")
        self.ue = self.executable("Epic Games", "UnrealEditor")
        self.ue_cmd = self.executable("Epic Games", "UnrealEditor-Cmd")
        self.cad_detect = self.enterContext(patch.object(config_store, "get_external_tools", return_value={"blender": str(self.blender)}))
        self.unity_detect = self.enterContext(patch.object(routes.gameengines_helper, "detect_unity", return_value={"editors": [{"exe": str(self.unity)}]}))
        self.ue_detect = self.enterContext(patch.object(routes.gameengines_helper, "detect_ue", return_value={"editors": [{"exe": str(self.ue)}]}))
        app = web.Application()
        routes.register_extension_routes(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    def executable(self, directory: str, name: str) -> Path:
        path = self.root / directory / (name + (".exe" if os.name == "nt" else ""))
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"unlaunchable fixture")
        path.chmod(0o755)
        return path

    async def inventory(self):
        resp = await self.client.get("/api/extensions")
        self.assertEqual(resp.status, 200)
        return await resp.json()

    async def apply(self, id_):
        return await self.client.post("/api/extensions/mcp/apply", json={"id": id_, "confirm": True})

    async def test_get_uses_local_inventory_and_does_not_echo_secrets_or_write(self):
        self.settings.write_text(json.dumps({"packages": ["https://jack:private-token@local.invalid/pkg",
                                                         str(ext_store.gitlens_package_dir())]}), encoding="utf-8")
        skill = self.agent / "skills" / "custom-skill" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\ndescription: private-description\n---\nprivate-markdown", encoding="utf-8")
        prompts = self.agent / "prompts"
        prompts.mkdir()
        (prompts / "hello.md").write_text("private-prompt", encoding="utf-8")
        self.mcp.write_text('{"mcpServers":{"remote":{"url":"https://private-mcp.invalid","env":{"AUTH":"private-auth"}}}}', encoding="utf-8")
        before = self.mcp.read_bytes()
        data = await self.inventory()
        self.assertEqual(data["packages_count"], 2)
        self.assertTrue(data["gitlens_installed"])
        self.assertTrue(data["bundled_available"])
        self.assertTrue(any(row["name"] == "custom-skill" and row["installed"] for row in data["skills"]))
        self.assertTrue(any(row["name"] == "commit-helper" and not row["installed"] for row in data["skills"]))
        self.assertTrue(any(row["name"] == "hello" and row["installed"] for row in data["prompts"]))
        for token in ("private-", self.root.name, "md_url", '"command"', '"args"'):
            self.assertNotIn(token, json.dumps(data, ensure_ascii=False))
        self.assertTrue(all(row["can_apply"] and not row["registered"] for row in data["adapters"]))
        self.assertEqual(self.mcp.read_bytes(), before)
        self.assertFalse(self.tools.exists())

    async def test_apply_only_fixed_names_preserves_config_and_has_raw_argv(self):
        original = {"autoEnableCodemode": False, "mcpServers": {"external": {"command": "unchanged", "args": ["secret"]}}}
        config_store.save_json(self.mcp, original)
        config_store.save_json(self.settings, {"transport": "sse", "packages": []})
        original_settings = self.settings.read_bytes()
        config_store.save_json(self.tools / "game_tools.json", {"privateField": "keep", "tools": {"unity_hub": "keep"}})
        for body in ({"id": "cad"}, {"id": "cad", "confirm": "true"}, {"id": "CAD", "confirm": True},
                     {"id": "../cad", "confirm": True}, {"id": "cad", "confirm": True, "command": "evil"}, []):
            resp = await self.client.post("/api/extensions/mcp/apply", json=body)
            self.assertEqual(resp.status, 400)
        self.assertEqual(config_store.load_json(self.mcp, {}), original)
        for id_, script, env in (("cad", "cad_mcp_server.py", "PIX_CAD_TOOLS"),
                                 ("game-engines", "gameengines_mcp_server.py", "PIX_GAME_TOOLS")):
            resp = await self.apply(id_)
            self.assertEqual(resp.status, 200, await resp.text())
            payload = await resp.json()
            self.assertTrue(payload["registered"])
            self.assertTrue(payload["enabled"])
            self.assertFalse(payload["can_apply"])
            persisted = config_store.load_json(self.mcp, {})
            entry = persisted["mcpServers"][id_]
            self.assertEqual(entry["command"], Path(sys.executable).as_posix())
            self.assertEqual(entry["args"], [(self.tools / script).as_posix()])
            self.assertTrue(Path(entry["env"][env]).is_file())
            self.assertEqual((self.tools / script).read_bytes(), (ROOT / "assets" / "mcp" / script).read_bytes())
            self.assertEqual(persisted["mcpServers"]["external"], original["mcpServers"]["external"])
            self.assertIs(persisted["autoEnableCodemode"], False)
            self.assertEqual(self.settings.read_bytes(), original_settings)
            persisted["mcpServers"][id_]["enabled"] = False
            config_store.save_json(self.mcp, persisted)
            saved_bytes = self.mcp.read_bytes()
            resp = await self.apply(id_)
            self.assertEqual(resp.status, 200)
            self.assertFalse((await resp.json())["enabled"])
            self.assertEqual(self.mcp.read_bytes(), saved_bytes)
        expected_game = {"privateField": "keep", "tools": {"unity_hub": "keep", "unity": str(self.unity), "ue_editor": str(self.ue)}}
        if os.name == "nt":
            expected_game["tools"]["ue_cmd"] = str(self.ue_cmd)
        self.assertEqual(config_store.load_json(self.tools / "game_tools.json", {}), expected_game)

    async def test_conflicts_malformed_configs_and_unavailable_dependencies_are_read_only(self):
        for name in ("cad", "CAD", "game_engines"):
            id_ = "game-engines" if name == "game_engines" else "cad"
            original = {"mcpServers": {name: {"url": "https://private.invalid"}}}
            config_store.save_json(self.mcp, original)
            resp = await self.apply(id_)
            self.assertEqual(resp.status, 409)
            self.assertNotIn("private", await resp.text())
            self.assertEqual((await resp.json())["status"], "conflict")
            self.assertEqual(config_store.load_json(self.mcp, {}), original)
        raw = '{"mcpServers":{"cad":"private-value"},"mcpServers":{}}'
        self.mcp.write_text(raw, encoding="utf-8")
        resp = await self.apply("cad")
        self.assertEqual(resp.status, 409)
        self.assertNotIn("private-value", await resp.text())
        self.assertEqual(self.mcp.read_text(encoding="utf-8"), raw)
        self.mcp.unlink()
        with patch.object(routes, "_python_executable", return_value=None):
            resp = await self.apply("cad")
            self.assertEqual(resp.status, 409)
            self.assertEqual((await resp.json())["status"], "missing_python")
        self.cad_detect.return_value = {"blender": "blender"}  # A relative path is never registered.
        resp = await self.apply("cad")
        self.assertEqual(resp.status, 409)
        self.assertEqual((await resp.json())["status"], "no_tools")
        self.assertFalse(self.tools.exists())
        self.assertFalse(self.mcp.exists())

    async def test_existing_script_and_market_ownership_are_not_overwritten(self):
        self.tools.mkdir(parents=True)
        script = self.tools / "cad_mcp_server.py"
        script.write_bytes(b"existing local script")
        self.assertEqual((await self.apply("cad")).status, 409)
        self.assertEqual(script.read_bytes(), b"existing local script")
        script.unlink()
        config_store.save_json(self.agent / ".pix-market-native" / "pix-cad-3d.json", {"disabled_entry": "keep"})
        self.assertEqual((await self.apply("cad")).status, 409)
        self.assertFalse(script.exists())
        self.assertFalse(self.mcp.exists())

    async def test_market_disabled_plugin_cannot_be_opted_in_via_apply(self):
        config_store.set_market_native_enabled("pix-cad-3d", False)
        response = await self.apply("cad")
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["status"], "market_disabled")
        self.assertFalse(self.mcp.exists())
        config_store.set_market_native_enabled("pix-cad-3d", True)
        self.assertEqual((await self.apply("cad")).status, 200)
        config_store.set_market_native_enabled("pix-cad-3d", False)
        self.assertFalse(config_store.load_json(self.mcp, {})["mcpServers"]["cad"]["enabled"])
        response = await self.apply("cad")
        self.assertEqual(response.status, 409)
        self.assertFalse((await response.json())["enabled"])
        config_store.set_market_native_enabled("pix-cad-3d", True)
        self.assertTrue((await self.inventory())["adapters"][0]["enabled"])

    async def test_unavailable_saved_app_is_preserved(self):
        tools = self.tools / "cad_tools.json"
        config_store.save_json(tools, {"tools": {"freecad": "custom-private-path"}})
        before = tools.read_bytes()
        response = await self.apply("cad")
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["status"], "invalid_tools")
        self.assertNotIn("custom-private-path", await response.text())
        self.assertEqual(tools.read_bytes(), before)
        self.assertFalse(self.mcp.exists())

    async def test_apply_rolls_back_files_if_registry_write_fails(self):
        write = ext_store._market_write

        def fail_registry(path, *args):
            if path == self.mcp:
                raise OSError("sensitive detail")
            return write(path, *args)

        with patch.object(ext_store, "_market_write", side_effect=fail_registry):
            result = await self.apply("cad")
        self.assertEqual(result.status, 409)
        self.assertNotIn("sensitive", await result.text())
        self.assertFalse(self.tools.exists())
        self.assertFalse(self.mcp.exists())

    @unittest.skipUnless(os.name == "nt", "Windows frozen launcher")
    async def test_frozen_host_registers_external_python_and_persistent_unicode_path(self):
        adapter = routes._ADAPTERS["cad"]
        fake_meipass = self.root / "_MEI9999"
        shipped = fake_meipass / "assets" / "mcp" / adapter.script
        shipped.parent.mkdir(parents=True)
        shipped.write_bytes((ROOT / "assets" / "mcp" / adapter.script).read_bytes())
        python = self.executable("Installed Python", "python")
        alias = self.executable("WindowsApps", "python")
        host = self.executable("Frozen Host", "pix")
        with (patch.multiple(sys, frozen=True, executable=str(host), _MEIPASS=str(fake_meipass), create=True),
              patch.object(routes, "_registered_pythons", return_value=iter([str(host), str(alias), str(python)]))):
            response = await self.apply("cad")
        self.assertEqual(response.status, 200, await response.text())
        entry = config_store.load_json(self.mcp, {})["mcpServers"]["cad"]
        self.assertEqual(entry["command"], python.as_posix())
        self.assertEqual(entry["args"], [(self.tools / adapter.script).as_posix()])
        self.assertNotIn(str(fake_meipass.name), json.dumps(entry))

        argv = [entry["command"], *entry["args"]]
        command_line = subprocess.list2cmdline(argv)
        parse = ctypes.windll.shell32.CommandLineToArgvW
        parse.argtypes = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int))
        parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes, free.restype = (ctypes.c_void_p,), ctypes.c_void_p
        argc = ctypes.c_int()
        parsed = parse(command_line, ctypes.byref(argc))
        self.assertTrue(parsed)
        try:
            self.assertEqual(parsed[:argc.value], argv)
        finally:
            free(parsed)


if __name__ == "__main__":
    unittest.main()
