"""Advanced preferences and RPC diagnostics without real model or Pi processes."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import advanced_routes
import config_store
import engine_routes
import request_coordinator
import sessions_store


class AdvancedOptionsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.tmp)
        self.agent = self.root / "agent"
        self.pix = self.root / "pix"
        self.sessions = self.agent / "sessions"
        self.enterContext(patch.multiple(config_store, PI_AGENT_DIR=self.agent, PIX_DIR=self.pix,
                                         SESSIONS_DIR=self.sessions, PIX_CONFIG_FILE=self.pix / "config.json",
                                         SETTINGS_FILE=self.agent / "settings.json", AUTH_FILE=self.agent / "auth.json",
                                         MODELS_FILE=self.agent / "models.json"))
        self.enterContext(patch.object(sessions_store, "_META_CACHE_FILE", self.pix / "sessions-meta.json"))
        self.enterContext(patch.object(sessions_store, "_MEM_CACHE", None))
        self.addCleanup(advanced_routes._REPORTS.clear)
        self.worker_limit_changes = []
        self.app = web.Application()
        engine_routes.register_engine_routes(self.app)
        advanced_routes.bind_worker_limit(self.app, self.worker_limit_changes.append)

    async def call(self, method, suffix="", *, body=None, query=None):
        path = "/api/settings/advanced" + suffix
        handler = next(route.handler for route in self.app.router.routes()
                       if route.method == method and route.resource.canonical == path)
        request = SimpleNamespace(json=AsyncMock(return_value=body), query=query or {}, app=self.app)
        return json.loads((await handler(request)).text)

    def session(self, name):
        path = self.sessions / "--fixture--" / (name + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"type": "session", "id": name, "cwd": str(self.root)}) + "\n", encoding="utf-8")
        return str(path)

    async def test_only_original_advanced_preferences_are_accepted(self):
        self.assertFalse((await self.call("GET"))["title_local_only"])
        self.assertFalse((self.pix / "config.json").exists())
        cases = {"title_local_only": True, "lite_system_prompt": True, "mcp_enabled": False, "codemode": "only",
                 "sensitive_filter_enabled": False, "superagent_enabled": False, "subagents_enabled": False,
                 "subagent_max_agents": 12, "subagent_max_depth": 3, "subagent_max_turns": 0,
                 "subagent_idle_ttl_minutes": 0}
        for key, value in cases.items():
            self.assertEqual((await self.call("POST", body={key: value}))[key], value)
        self.assertFalse(config_store.get_title_llm_enabled())
        self.assertEqual(await self.call("GET"), cases)
        for body in ({"skills_mode": "off"}, {"transport": "auto"}, {"neural_flow_enabled": True},
                     {"subagent_max_depth": True}, {"subagent_max_agents": 3}, {"mcp_enabled": 1},
                     {"codemode": []}, {"lite_system_prompt": True, "mcp_enabled": False}, {}, []):
            with self.assertRaises(web.HTTPBadRequest):
                await self.call("POST", body=body)
        self.assertEqual(await self.call("GET"), cases)

    async def test_resource_save_updates_future_worker_slots_and_preserves_pi_retries(self):
        config_store.save_json(config_store.SETTINGS_FILE, {"retry": {"enabled": True, "maxRetries": 3, "extension": "unchanged"}})
        before = config_store.SETTINGS_FILE.read_bytes()
        with patch.object(advanced_routes, "request_coordinator_snapshot", wraps=request_coordinator.request_coordinator_snapshot), \
             patch.object(advanced_routes, "refresh_request_coordinator_settings") as refresh:
            get = await self.call("GET", "/resources")
            self.assertFalse(get["coordinator"]["broker_running"])
            self.assertEqual(get["settings"]["retry_max_attempts"], 4)
            result = await self.call("POST", "/resources", body={"global_concurrency": 3, "account_concurrency": 6,
                                                                  "background_concurrency": 5, "superagent_max_workers": 7})
            self.assertEqual(result["settings"]["account_concurrency"], 3)
            self.assertEqual(result["settings"]["background_concurrency"], 3)
            self.assertEqual(self.worker_limit_changes, [7])
            refresh.assert_not_called()
        self.assertEqual(config_store.SETTINGS_FILE.read_bytes(), before)
        for body in ({"superagent_max_workers": 0}, {"rpm": -1}, {"rpm": False}, {"tpm": 2.5},
                     {"retry_base_seconds": float("inf")}, {"credential": "not-an-option"}):
            with self.assertRaises(web.HTTPBadRequest):
                await self.call("POST", "/resources", body=body)
        live = {"initialized": True, "broker_running": True, "active": 8, "queued": 2, "background_active": 1}
        with patch.object(advanced_routes, "request_coordinator_snapshot", return_value=live), \
             patch.object(advanced_routes, "refresh_request_coordinator_settings") as refresh:
            result = await self.call("POST", "/resources", body={"retry_base_seconds": 0.125})
            self.assertEqual(result["settings"]["retry_base_seconds"], 0.125)
            refresh.assert_called_once_with(config_store.get_execution_resource_settings())
        self.assertEqual(config_store.read_settings()["retry"]["extension"], "unchanged")

    async def test_task_timings_are_scoped_bounded_and_not_prompt_logs(self):
        sid = self.session("one")
        other = self.session("two")
        observer = advanced_routes.AdvancedSession()
        observer.reset(existing=True)
        secret = "PRIVATE sample that must never leave the performance route"
        observer.before_send({"type": "prompt", "id": "web-1", "message": secret}, session_file=sid)
        observer.queue_delay(0.4)
        observer.observe_stderr_chunk(b'x' * 1024 + b'[pix-request] {"event":"admitted","wait_ms":99,"purpose":"foreground"}\n[pix-')
        observer.observe_stderr_chunk(b'request] {"event":"admitted","wait_ms":7,"purpose":"foreground","credential":"secret"}\n')
        for event in ({"type": "agent_start"},
                      {"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                          "errorMessage": "UND_ERR_CONNECT_TIMEOUT: " + secret}},
                      {"type": "auto_retry_start", "delayMs": 2000, "errorMessage": secret},
                      {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": secret}},
                      {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": secret}},
                      {"type": "message_update", "assistantMessageEvent": {"type": "toolcall_end", "toolCall": {"id": "call", "arguments": {"x": secret}}}},
                      {"type": "tool_execution_start", "toolCallId": "call", "toolName": "read", "args": secret},
                      {"type": "tool_execution_end", "toolCallId": "call", "result": secret},
                      {"type": "agent_settled", "outcome": "success"},
                      {"type": "response", "command": "get_session_stats", "success": True,
                       "data": {"contextUsage": {"tokens": 8, "contextWindow": 20}, "other": secret}}):
            observer.observe(event, session_file=sid)
        result = await self.call("GET", "/performance", query={"sessionFile": sid})
        self.assertTrue(result["available"])
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn("credential", json.dumps(result))
        self.assertEqual(result["current"]["tool_count"], 1)
        self.assertEqual(result["current"]["request_wait_ms"], {"foreground": 7})
        self.assertEqual(result["current"]["queue_total_ms"], 400)
        self.assertEqual(result["current"]["status"], "settled")
        report = result["current"]
        self.assertEqual(report["retry_events"], 1)
        self.assertEqual(report["connect_timeouts"], 1)
        self.assertEqual(report["retry_backoff_ms"], 2000)
        self.assertLessEqual(report["marks_ms"]["first_content_received"], report["marks_ms"]["first_text_received"])
        self.assertEqual(result["context_stats"], {"tokens": 8, "context_window": 20})
        self.assertFalse((await self.call("GET", "/performance", query={"sessionFile": other}))["available"])
        observer.reset(existing=True)
        observer.observe({"type": "response", "command": "get_state"}, session_file=sid)
        self.assertEqual(await self.call("GET", "/performance", query={"sessionFile": sid}), result)
        for idx in range(20):
            observer.before_send({"type": "prompt", "id": str(idx), "message": secret}, session_file=sid)
            observer.observe({"type": "agent_settled"}, session_file=sid)
        self.assertEqual(len((await self.call("GET", "/performance", query={"sessionFile": sid}))["history"]), 10)

    async def test_local_title_uses_no_model_and_explicit_new_session_does_not_rename_history(self):
        old, new = self.session("older"), self.session("newer")
        config_store.set_title_llm_enabled(False)
        observer = advanced_routes.AdvancedSession()
        observer.reset(existing=True)
        config_store.set_session_name(old, "Keep this name")
        with patch.object(sessions_store, "generate_llm_title") as model:
            observer.before_send({"type": "prompt", "id": "first", "message": "Do not rename history"}, session_file=old)
            observer.observe({"type": "agent_settled"}, session_file=old)
            self.assertFalse(advanced_routes._TITLES)
            observer.before_send({"type": "new_session", "id": "new"}, session_file=old)
            observer.observe({"type": "response", "command": "new_session", "id": "new", "success": True}, session_file=old)
            observer.before_send({"type": "prompt", "id": "task", "message": "update local title"}, session_file=old)
            observer.observe({"type": "agent_settled"}, session_file=old)
            self.assertFalse(advanced_routes._TITLES)
            observer.observe({"type": "response", "command": "get_state"}, session_file=new)
            await asyncio.gather(*advanced_routes._TITLES)
            model.assert_not_called()
        self.assertEqual(config_store.get_session_name(old), "Keep this name")
        self.assertEqual(config_store.get_session_name(new), "Update local title")

    async def test_model_title_is_optional_and_cannot_overwrite_manual_or_native_names(self):
        sid = self.session("title")
        def model_title(prompt, **_):
            self.assertEqual(config_store.get_session_name(sid), "Local fallback")
            config_store.set_session_name(sid, "User edited during model request")
            return "Inferred Title"
        with patch.object(sessions_store, "generate_llm_title", side_effect=model_title) as model:
            await advanced_routes._title_from_prompt(sid, "local fallback", None)
            model.assert_called_once()
        self.assertEqual(config_store.get_session_name(sid), "User edited during model request")
        with patch.object(sessions_store, "get_session_file_name", return_value="Pi Native Name"), \
             patch.object(sessions_store, "generate_llm_title") as model:
            await advanced_routes._title_from_prompt(self.session("native"), "local fallback", None)
            model.assert_not_called()

    async def test_subagent_inspector_only_returns_selected_exact_parent(self):
        sid, other = self.session("a"), self.session("b")
        root = self.pix / "subagent"
        # Unindexed records are still observed. Foreign/legacy defaults never match by cwd.
        def save(aid, **kwargs):
            config_store.save_json(root / "agents" / (aid + ".json"), {"id": aid, "name": "Review", "role": "reviewer", **kwargs})
        save("sub_visible", parentSessionFile=sid, status="completed", cwd="hidden cwd", lastOutput="some result",
             turns=3, transcript=[{"role": "assistant", "thinking": "private thinking", "text": "safe output"},
                                  {"role": "toolResult", "text": "fixture-credential-value", "arguments": "hidden input"}])
        save("sub_other", parentSessionFile=other, transcript=[{"text": "private foreign"}])
        save("sub_unscoped", parentSessionKey="default", cwd=str(self.root))
        listed = await self.call("GET", "/subagents", query={"sessionFile": sid})
        self.assertEqual([agent["id"] for agent in listed["agents"]], ["sub_visible"])
        with patch.object(config_store, "load_known_local_secrets", return_value=["fixture-credential-value"]):
            detail = (await self.call("GET", "/subagents", query={"sessionFile": sid, "agentId": "sub_visible"}))["agent"]
        self.assertEqual(detail["output"], "some result")
        self.assertEqual(detail["transcript"][1]["text"], "[REDACTED_SECRET]")
        for secret in ("hidden cwd", "private thinking", "hidden input", "fixture-credential-value", sid):
            self.assertNotIn(secret, json.dumps(detail))
        for query in ({"sessionFile": other, "agentId": "sub_visible"}, {"sessionFile": str(self.root / "outside.jsonl"), "agentId": "sub_visible"}):
            with self.assertRaises(web.HTTPNotFound):
                await self.call("GET", "/subagents", query=query)
        with self.assertRaises(web.HTTPBadRequest):
            await self.call("GET", "/subagents", query={"sessionFile": sid, "agentId": "../index"})

    async def test_subagent_archive_keeps_active_and_preserves_exact_history_links(self):
        sid, other = self.session('archive'), self.session('foreign')
        folder = self.pix / 'subagent' / 'agents'
        now = int(time.time() * 1000)
        def save(aid, status, at, **extra):
            file = folder / f'{aid}.json'
            config_store.save_json(file, {'id': aid, 'status': status, 'parentSessionFile': sid, 'updatedAt': at, **extra})
            return file
        older = save('sub_old', 'completed', now - 25 * 60 * 60 * 1000)
        save('sub_running', 'running', now - 26 * 60 * 60 * 1000,
             turns=2, retry={'attempt': 1, 'maxRetries': 2, 'nextAt': now + 1000, 'secret': 'never returned'})
        for i in range(12):
            save(f'sub_recent{i}', 'completed', now - i)
        query = {'sessionFile': sid, 'archived': '1'}
        listing = await self.call('GET', '/subagents', query=query)
        self.assertEqual(len(listing['agents']), 11)
        self.assertEqual(listing['agents'][0]['id'], 'sub_running')
        self.assertEqual(listing['agents'][0]['retry'], {'attempt': 1, 'maxRetries': 2, 'nextAt': now + 1000})
        self.assertEqual(listing['archivedCount'], 3)
        self.assertEqual((await self.call('GET', '/subagents', query={'sessionFile': sid}))['archived'], [])
        before = older.read_bytes()
        async def visibility(aid, hidden, parent=sid):
            return await self.call('POST', '/subagents', body={'agentId': aid, 'hidden': hidden, 'sessionFile': parent})
        await visibility('sub_recent0', True)
        self.assertNotIn('sub_recent0', [a['id'] for a in (await self.call('GET', '/subagents', query=query))['agents']])
        await visibility('sub_old', False)
        self.assertIn('sub_old', [a['id'] for a in (await self.call('GET', '/subagents', query=query))['agents']])
        await visibility('sub_old', True)
        self.assertTrue((await self.call('GET', '/subagents', query={**query, 'agentId': 'sub_old'}))['agent']['hidden'])
        self.assertEqual(older.read_bytes(), before)
        with self.assertRaises(web.HTTPConflict):
            await visibility('sub_running', True)
        with self.assertRaises(web.HTTPNotFound):
            await visibility('sub_old', False, other)

    async def test_foreground_hooks_are_idempotent_and_use_the_live_config(self):
        def names(args):
            return [Path(args[i + 1]).stem for i, arg in enumerate(args) if arg == "--extension"]
        connection = {"url": "http://127.0.0.1:9", "token": "fixture-only", "settings_file": "fixture-policy.json"}
        with patch.object(request_coordinator, "ensure_request_coordinator", return_value=connection):
            args, env = [], {"PIX_REQUEST_COORDINATOR_TOKEN": "stale"}
            for _ in range(2):
                engine_routes.prepare_engine_launch(args, env, skills_mode="ask", foreground=True)
            self.assertEqual(names(args), ["skills_gate", "privacy_filter", "task_plan", "advisor", "subagents", "request_coordinator"])
            self.assertEqual(Path(env["PIX_CONFIG_FILE"]), config_store.PIX_CONFIG_FILE)
            self.assertEqual(Path(env["PI_AUTH_FILE"]), self.agent / "auth.json")
            self.assertEqual(env["PIX_REQUEST_COORDINATOR_TOKEN"], connection["token"])
            config_store.set_subagents_enabled(False)
            config_store.set_sensitive_filter_enabled(False)
            args = ['--tools', '+codemode']
            engine_routes.prepare_engine_launch(args, {}, skills_mode="auto", foreground=True)
            self.assertEqual(names(args), ["privacy_filter", "task_plan", "advisor", "request_coordinator"])
            self.assertEqual(args[1], '+codemode,+pix_update_plan')
            args = []
            engine_routes.prepare_engine_launch(args, {}, skills_mode="off", advanced=True)
            self.assertEqual(names(args), ["privacy_filter", "request_coordinator"])


@unittest.skipUnless(shutil.which("node"), "Node is required for extension smoke tests")
class AdvancedExtensionTest(unittest.TestCase):
    def test_privacy_is_live_and_tool_parameters_cannot_raise_the_subagent_turn_limit(self):
        script = r"""
import assert from 'node:assert/strict';
import { utimesSync, writeFileSync } from 'node:fs';
import privacy from './assets/extensions/privacy_filter.mjs';
import { boundedSubagentTurns, loadSubagentSettings, persistSubagentSnapshot } from './assets/extensions/subagents.mjs';
const hooks = new Map(); privacy({ on: (event, callback) => hooks.set(event, callback) });
const key = 'sk-abcdefghijklmnop12345678';
assert.equal(hooks.get('tool_result')({content:[{type:'text',text:key}]}).content[0].text, '[REDACTED_API_KEY]');
assert.equal(hooks.get('before_provider_request')({payload:{messages:[{role:'user',text:key}]}}).messages[0].text, '[REDACTED_API_KEY]');
// Reproduce back-to-back config saves within one filesystem timestamp tick.
const tick = 1700000000;
writeFileSync(process.env.PIX_CONFIG_FILE, '{"sensitive_filter_enabled":false,"subagent_max_turns":30}');
utimesSync(process.env.PIX_CONFIG_FILE, tick, tick);
assert.equal(hooks.get('tool_result')({content:[{type:'text',text:key}]}), undefined);
assert.equal(boundedSubagentTurns(1000, loadSubagentSettings()), 30);
assert.equal(boundedSubagentTurns(0, loadSubagentSettings()), 30);
assert.equal(boundedSubagentTurns(12, loadSubagentSettings()), 12);
writeFileSync(process.env.PIX_CONFIG_FILE, '{"sensitive_filter_enabled":true,"subagent_max_turns":0}');
utimesSync(process.env.PIX_CONFIG_FILE, tick, tick);
assert.equal(boundedSubagentTurns(0, loadSubagentSettings()), 500);
persistSubagentSnapshot({id:'sub_test', task:key, lastOutput:key, parentSessionFile:`/${key}.jsonl`, messages:[]}, 'completed');
const { readFileSync } = await import('node:fs');
const snap = JSON.parse(readFileSync(process.env.PIX_SUBAGENT_UI_DIR + '/agents/sub_test.json', 'utf8'));
assert.equal(snap.task, '[REDACTED_API_KEY]');
assert.equal(snap.lastOutput, '[REDACTED_API_KEY]');
assert.equal(snap.parentSessionFile, `/${key}.jsonl`);
"""
        with TemporaryDirectory() as folder:
            root = Path(folder)
            result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True,
                                    env=dict(os.environ, PIX_CONFIG_FILE=str(root / "config.json"),
                                             PIX_SUBAGENT_UI_DIR=str(root / "subagent"), PI_AUTH_FILE=str(root / "auth.json"),
                                             PI_MODELS_FILE=str(root / "models.json"), CODEX_AUTH_FILE=str(root / "codex.json")),
                                    text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
