"""Advisor-mode settings, route validation, and pure extension helpers."""
from __future__ import annotations

import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import pi_backend  # noqa: E402
import sessions_store  # noqa: E402
import session_library  # noqa: E402
from advisor_routes import ROUTE, register_advisor_routes  # noqa: E402
from pix_web_server import advisor_launch_env, advisor_project_key  # noqa: E402


ADVISOR_DEFAULTS = {"style": "autonomous", "strategy": "balanced", "maxCalls": 0, "maxTokens": 0, "allowCrossProvider": False}


class AdvisorSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        base = Path(self.tmp)
        self.enterContext(patch.multiple(
            config_store, PIX_DIR=base / "pix", PIX_CONFIG_FILE=base / "pix" / "config.json",
            _PIX_CFG_CACHE=None,
        ))
        (base / "pix").mkdir()

    def test_defaults_and_sanitization(self):
        self.assertEqual(config_store.get_advisor_settings(),
                         {"mode": "off", "provider": "", "model": "", "interval": 10,
                          "scope": "all", "projects": [], **ADVISOR_DEFAULTS})
        config_store.set_advisor_settings({
            "mode": "periodic", "provider": "openai", "model": "gpt-5", "interval": 30,
            "apiKey": "SECRET", "unrelated": True,
        })
        self.assertEqual(config_store.get_advisor_settings(),
                         {"mode": "periodic", "provider": "openai", "model": "gpt-5", "interval": 30,
                          "scope": "all", "projects": [], **ADVISOR_DEFAULTS})
        self.assertNotIn("SECRET", (Path(self.tmp) / "pix" / "config.json").read_text(encoding="utf-8"))
        config_store.set_advisor_settings({"mode": "on_demand", "provider": "", "model": ""})
        self.assertEqual(config_store.get_advisor_settings(),
                         {"mode": "on_demand", "provider": "", "model": "", "interval": 30,
                          "scope": "all", "projects": [], **ADVISOR_DEFAULTS})
        config_store.set_advisor_settings({"scope": "selected", "projects": ["__projectless__", "D:/repo", "D:/repo"]})
        self.assertEqual(config_store.get_advisor_settings()["projects"], ["__projectless__", "D:/repo"])
        with self.assertRaises(ValueError):
            config_store.set_advisor_settings({"scope": "some"})
        with self.assertRaises(ValueError):
            config_store.set_advisor_settings({"projects": ["ok", 3]})

    def test_guided_budget_and_legacy_defaults(self):
        config_store.save_pix_config({"advisor": {"mode": "periodic", "interval": 8}})
        legacy = config_store.get_advisor_settings()
        self.assertEqual(legacy["mode"], "periodic")
        self.assertEqual({k: legacy[k] for k in ADVISOR_DEFAULTS}, ADVISOR_DEFAULTS)
        patch_value = {"mode": "guided", "strategy": "strict", "maxCalls": 50,
                       "maxTokens": 200_000, "allowCrossProvider": True}
        self.assertEqual(config_store.set_advisor_settings(patch_value), {**legacy, **patch_value})
        config_store.set_advisor_settings({"strategy": "economy", "maxCalls": 0, "maxTokens": 0})
        self.assertEqual(config_store.get_advisor_settings()["strategy"], "economy")
        for limit in (1, 1_000_000, 0):
            self.assertEqual(config_store.set_advisor_settings({"maxTokens": limit})["maxTokens"], limit)
        config_store.save_pix_config({"advisor": {"strategy": "other", "maxCalls": True,
                                                  "maxTokens": -1, "allowCrossProvider": "yes"}})
        loaded = config_store.get_advisor_settings()
        self.assertEqual({k: loaded[k] for k in ADVISOR_DEFAULTS}, ADVISOR_DEFAULTS)

    def test_guidance_style_is_separate_from_budget_and_preserves_legacy_guidance(self):
        config_store.save_pix_config({"advisor": {"mode": "guided"}})
        self.assertEqual(config_store.get_advisor_settings()["style"], "supervised")
        config_store.set_advisor_settings({"style": "autonomous"})
        self.assertEqual(config_store.set_advisor_settings({"strategy": "strict"})["style"], "autonomous")
        with self.assertRaises(ValueError):
            config_store.set_advisor_settings({"style": "unchecked"})

    def test_only_permanent_purge_forgets_the_original_override(self):
        root = Path(self.tmp) / "sessions"
        self.enterContext(patch.object(config_store, "SESSIONS_DIR", root))
        self.enterContext(patch.multiple(sessions_store, _MEM_CACHE={}, _META_CACHE_FILE=root / "cache.json"))
        file = root / "Test" / "A.jsonl"
        file.parent.mkdir(parents=True)
        other = file.with_name("B.jsonl")
        for path in (file, other):
            header = {"type": "session", "id": path.stem, "cwd": self.tmp}
            path.write_text(json.dumps(header) + "\n", encoding="utf-8")
            config_store.update_session_advisor(str(path), {"mode": "guided"}, expected=False, override=True)
        for action in ("trash", "restore", "trash", "purge"):
            chat = next(c for c in session_library.scan().values() if c.original == file)
            self.assertEqual(session_library.apply([chat], {"action": action})["files"], [str(file)])
            sessions = config_store.load_pix_config()["advisorSessions"]
            self.assertEqual(len(sessions), 1 if action == "purge" else 2)
            self.assertTrue(config_store.advisor_snapshot(str(other))["overridden"])
        with self.assertRaises(ValueError):
            config_store.update_session_advisor(str(file), {}, expected=False, override=True)

    def test_invalid_values_are_rejected_without_saving(self):
        for patch_value in ({"mode": "always"}, {"interval": 1}, {"interval": "x"}, {"provider": 3},
                            {"strategy": "fast"}, {"maxCalls": True}, {"maxCalls": -1}, {"maxCalls": 51},
                            {"maxTokens": 1.2}, {"maxTokens": -1}, {"maxTokens": 1_000_001}, {"allowCrossProvider": 1}):
            with self.subTest(patch=patch_value):
                with self.assertRaises(ValueError):
                    config_store.set_advisor_settings(patch_value)
        self.assertEqual(config_store.get_advisor_settings()["mode"], "off")


class AdvisorRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        base = Path(self.tmp)
        self.enterContext(patch.multiple(
            config_store, PIX_DIR=base / "pix", PIX_CONFIG_FILE=base / "pix" / "config.json",
            _PIX_CFG_CACHE=None,
        ))
        (base / "pix").mkdir()
        self.enterContext(patch.object(config_store, "SESSIONS_DIR", base / "sessions"))
        self.session_file = config_store.SESSIONS_DIR / "Test Repo" / "A.jsonl"
        self.session_file.parent.mkdir(parents=True)
        self.session_file.write_text('{"type":"session","id":"abc"}\n', encoding="utf-8")
        app = web.Application()
        register_advisor_routes(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def test_session_snapshot_is_private_independent_and_reversible(self):
        file = self.session_file
        other = file.with_name("B.jsonl")
        other.write_bytes(file.read_bytes())
        initial = {"mode": "guided", "scope": "selected", "projects": ["repo"],
                   "strategy": "strict", "maxCalls": 4, "maxTokens": 23000}
        defaults = config_store.set_advisor_settings(initial)
        target = {"sessionFile": file.as_posix(), "expectedOverridden": False}
        response = await self.client.post(ROUTE, json={**target, "override": True})
        data = await response.json()
        self.assertTrue(data["overridden"])
        self.assertEqual((data["scope"], data["projects"]), ("all", []))
        key = str(file).lower() if os.name == "nt" else str(file)
        self.assertEqual(config_store.load_pix_config()["advisorSessions"],
                         {key: dict(defaults, scope="all", projects=[])})
        # The same stale UI must not silently change the other layer.
        response = await self.client.post(ROUTE, json={**target, "mode": "off"})
        self.assertEqual(response.status, 409)
        target.update(sessionFile=str(file), expectedOverridden=True)
        response = await self.client.post(ROUTE, json={**target, "strategy": "economy", "scope": "selected"})
        self.assertEqual((await response.json())["scope"], "all")
        self.assertEqual(config_store.get_advisor_settings(), defaults)
        response = await self.client.post(ROUTE, json={"sessionFile": str(other), "expectedOverridden": False,
                                                       "mode": "periodic", "maxCalls": 2})
        self.assertEqual((await response.json())["mode"], "periodic")
        for path, mode, calls in ((file, "guided", 4), (other, "periodic", 2)):
            data = await (await self.client.get(ROUTE, params={"sessionFile": str(path)})).json()
            self.assertEqual((data["mode"], data["maxCalls"]), (mode, calls))
            self.assertEqual(data["strategy"], "economy" if path == file else "strict")
            self.assertNotIn("advisorSessions", data)
            self.assertNotIn(key, json.dumps(data))
        response = await self.client.post(ROUTE, json={**target, "override": False})
        data = await response.json()
        self.assertFalse(data["overridden"])
        self.assertEqual((data["mode"], data["scope"], data["projects"]), ("periodic", "selected", ["repo"]))
        response = await self.client.post(ROUTE, json={**target, "mode": "off"})
        self.assertEqual(response.status, 409)
        self.assertEqual(config_store.get_advisor_settings()["mode"], "periodic")
        self.assertNotIn("advisorSessions", config_store.load_pix_config())

    async def test_invalid_overrides_do_not_write_any_layer(self):
        outside = Path(self.tmp) / "outside.jsonl"
        outside.write_bytes(self.session_file.read_bytes())
        malformed = self.session_file.with_name("malformed.jsonl")
        malformed.write_text('{"type":"message"}\n', encoding="utf-8")
        missing = self.session_file.with_name("new.jsonl")
        response = await self.client.get(ROUTE, params={"sessionFile": str(missing)})
        self.assertFalse((await response.json())["sessionAvailable"])
        for path in (None, "", 5, "relative.jsonl", str(outside), str(malformed), str(missing)):
            with self.subTest(file=path):
                response = await self.client.post(ROUTE, json={"sessionFile": path, "override": True,
                                                              "mode": "guided", "expectedOverridden": False})
                self.assertEqual(response.status, 400)
        for body in ({"override": True}, {"sessionFile": str(self.session_file)},
                     {"sessionFile": str(self.session_file), "expectedOverridden": False, "override": 1}):
            self.assertEqual((await self.client.post(ROUTE, json=body)).status, 400)
        self.assertFalse(config_store.PIX_CONFIG_FILE.exists())

    async def test_round_trip_and_validation(self):
        response = await self.client.get(ROUTE)
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["mode"], "off")
        response = await self.client.post(ROUTE, json={"mode": "periodic", "interval": 20,
                                                       "provider": "anthropic", "model": "claude-opus-4"})
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual((data["mode"], data["interval"], data["model"]), ("periodic", 20, "claude-opus-4"))
        self.assertNotIn("apiKey", data)
        response = await self.client.post(ROUTE, json={"mode": "sometimes"})
        self.assertEqual(response.status, 400)
        response = await self.client.post(ROUTE, json=["not", "an", "object"])
        self.assertEqual(response.status, 400)


class AdvisorLaunchScopeTests(unittest.TestCase):
    def test_projectless_and_project_identities_are_explicit(self):
        self.assertEqual(advisor_project_key(None), "__projectless__")
        self.assertEqual(advisor_project_key(""), "__projectless__")
        self.assertEqual(advisor_project_key("__projectless__"), "__projectless__")
        self.assertEqual(advisor_project_key("D:/work/repo"), "D:/work/repo")
        self.assertEqual(advisor_launch_env("__projectless__"), {"PIX_ADVISOR_PROJECT": "__projectless__"})
        self.assertEqual(advisor_launch_env("D:/work/repo"), {"PIX_ADVISOR_PROJECT": "D:/work/repo"})


class AdvisorHistoryTests(unittest.TestCase):
    def test_reviews_survive_history_reload_as_notices(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / "session.jsonl"
            entries = [
                {"type": "message", "id": "u1", "parentId": None, "timestamp": 1,
                 "message": {"role": "user", "content": "fix it"}},
                {"type": "custom", "id": "a1", "parentId": "u1", "timestamp": 2,
                 "customType": "pix-advisor", "data": {"text": "先核对认证边界。", "kind": "initial", "model": "p/strong"}},
                {"type": "custom", "id": "a2", "parentId": "a1", "timestamp": 3,
                 "customType": "pix-advisor-adopted", "data": {"text": "补上空输入边界测试"}},
                {"type": "custom", "id": "a3", "parentId": "a2", "timestamp": 4,
                 "customType": "pix-advisor-usage", "data": {"tokens": 8614, "model": "p/strong"}},
            ]
            session.write_text("\n".join(json.dumps(item) for item in entries), encoding="utf-8")
            messages = sessions_store.load_full_session_messages(str(session))
        advisor = [m for m in messages if m.get("role") == "advisor_intervention"]
        self.assertEqual(len(advisor), 1)
        self.assertEqual((advisor[0]["text"], advisor[0]["kind"], advisor[0]["model"], advisor[0]["timestamp"]),
                         ("先核对认证边界。", "initial", "p/strong", 2))
        adopted = [m for m in messages if m.get("role") == "assistant" and
                   m.get("content", [{}])[0].get("pre_parsed_step", {}).get("title") == "已采纳 · 顾问介入"]
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0]["content"][0]["pre_parsed_step"]["body"], "补上空输入边界测试")
        usage = [m for m in messages if m.get("role") == "advisor_usage"]
        self.assertEqual(len(usage), 1)
        self.assertEqual((usage[0]["tokens"], usage[0]["model"], usage[0]["timestamp"]), (8614, "p/strong", 4))


class AdvisorPiTransportTests(unittest.TestCase):
    @unittest.skipUnless(pi_backend.resolve_pi_argv(), "Pi CLI is needed for the RPC transport regression")
    def test_pi_pushes_advisor_usage_entry_to_rpc_without_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            extension = Path(tmp) / "usage_probe.mjs"
            extension.write_text("""export default function (pi) {
  pi.on('session_start', () => {
    pi.appendEntry('pix-advisor-usage', { model: 'p/strong', tokens: 8614, kind: 'periodic', at: 1 });
  });
}
""", encoding="utf-8")
            argv = pi_backend.resolve_pi_argv()
            command = [*argv, "--mode", "rpc", "--no-session", "--no-extensions", "--no-tools",
                       "--offline", "--agent-dir", str(Path(tmp) / "agent"), "--extension", str(extension)]
            result = subprocess.run(command, input='{"id":"1","type":"get_state"}\n', capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=30,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        lines = [json.loads(line) for line in result.stdout.splitlines() if line.strip().startswith("{")]
        appended = [line for line in lines if line.get("type") == "entry_appended" and
                    line.get("entry", {}).get("customType") == "pix-advisor-usage"]
        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0]["entry"]["data"], {"model": "p/strong", "tokens": 8614, "kind": "periodic", "at": 1})


class AdvisorExtensionHelperTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is needed to execute the bundled extension")
    def test_extension_state_machine(self):
        result = subprocess.run([shutil.which("node"), "--test", "tests/advisor_extension.test.mjs"],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    @unittest.skipUnless(shutil.which("node"), "Node is needed to execute the bundled extension helper")
    def test_model_choice_transcript_trimming_and_advice_normalization(self):
        script = r'''
            import assert from "node:assert/strict";
            import {
              advisorScopeAllows, compactTranscript, effectiveAdvisorMode, normalizeAdvice, normalizeAdvisorConfig, pickAdvisorModel,
            } from "./assets/extensions/advisor_core.mjs";
            const cfg = normalizeAdvisorConfig({ mode: "periodic", provider: "p", model: "strong", interval: 99 });
            assert.deepEqual(cfg, { mode: "periodic", provider: "p", model: "strong", interval: 50, scope: "all", projects: [] });
            const scoped = normalizeAdvisorConfig({ mode: "periodic", provider: "p", model: "strong", scope: "selected", projects: ["A", "A", "B"] });
            assert.deepEqual(scoped.projects, ["A", "B"]);
            assert.equal(advisorScopeAllows(scoped, "A"), true);
            assert.equal(advisorScopeAllows(scoped, "C"), false);
            assert.equal(advisorScopeAllows(scoped, ""), false, "missing project identity must not assume projectless");
            assert.equal(effectiveAdvisorMode(scoped, "C"), "off");
            assert.equal(effectiveAdvisorMode(scoped, "__projectless__"), "off");
            const models = [
              { provider: "p", id: "main", input: ["text"], contextWindow: 200000 },
              { provider: "p", id: "flash-mini", input: ["text"], contextWindow: 200000 },
              { provider: "p", id: "gpt-5.2", input: ["text"], contextWindow: 200000, reasoning: true },
              { provider: "p", id: "embed", input: ["text"], contextWindow: 200000 },
            ];
            const auto = pickAdvisorModel(models, models[0], normalizeAdvisorConfig(null));
            assert.equal(auto.reason, "auto");
            assert.equal(auto.model.id, "gpt-5.2");
            const configured = pickAdvisorModel(models, models[0], cfg);
            assert.equal(configured.reason, "configured_model_unavailable");
            const short = compactTranscript("a".repeat(100), 100);
            assert.equal(short.length, 100);
            const long = compactTranscript("H".repeat(2000) + "T".repeat(8000), 4000);
            assert.ok(long.includes("[older transcript omitted]"));
            assert.ok(long.startsWith("HHHH"));
            assert.ok(long.endsWith("TTTT"));
            assert.equal(normalizeAdvice("```markdown\nNO_CONCERNS\n```"), "NO_CONCERNS");
            assert.equal(normalizeAdvice("顾问介入：先核对约束。"), "先核对约束。");
            assert.equal(normalizeAdvice("  x  ".repeat(2000)).length, 2400);
        '''
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
