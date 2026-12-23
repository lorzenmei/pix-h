"""Engine preference routes, launch configuration and the Pix Skill consent hook."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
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
import engine_routes
import pi_backend


class EngineRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.agent = self.root / "agent"
        self.agent.mkdir()
        self.mcp = self.agent / "mcp.json"
        self.settings = self.agent / "settings.json"
        self.patch = patch.multiple(config_store, PI_AGENT_DIR=self.agent, SETTINGS_FILE=self.settings,
                                    PIX_DIR=self.root / "pix", PIX_CONFIG_FILE=self.root / "pix" / "config.json")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        app = web.Application()
        engine_routes.register_engine_routes(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def test_transport_persists_in_real_pi_settings_and_launch_config(self):
        config_store.save_json(self.settings, {"defaultModel": "already-configured"})
        for mode in ("websocket", "sse", "auto"):
            response = await self.client.post("/api/settings/engine", json={"transport": mode})
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["transport"], mode)
            self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")),
                             {"transport": mode, "defaultModel": "already-configured"})
            args, env = [], {"PIX_EXECUTION_TRANSPORT": "stale"}
            engine_routes.prepare_engine_launch(args, env, skills_mode="off")
            self.assertEqual(env["PIX_EXECUTION_TRANSPORT"], mode)
            self.assertEqual(Path(env["PI_CODING_AGENT_DIR"]), self.agent)
            self.assertEqual(args, [])
        for body in ({"transport": "wrong"}, {"transport": []}, ["sse"], {"lite_system_prompt": "false"}):
            response = await self.client.post("/api/settings/engine", json=body)
            self.assertEqual(response.status, 400)
        self.assertEqual(config_store.get_transport_mode(), "auto")
        response = await self.client.post("/api/settings/engine", json={"lite_system_prompt": True})
        self.assertEqual(response.status, 200)
        self.assertTrue(config_store.get_lite_system_prompt())
        response = await self.client.get("/api/settings/engine")
        self.assertTrue((await response.json())["lite_system_prompt"])

    async def test_skill_flags_use_the_effective_launch_mode(self):
        config_store.set_skills_mode("ask")
        for mode in ("auto", "ask", "off"):
            args = pi_backend.build_rpc_args(["pi"], "prompt", [], skills_mode=mode, mcp_enabled=False)
            env = {"PIX_SKILLS_GATE_MODE": "ask"}
            engine_routes.prepare_engine_launch(args, env, skills_mode=mode)
            self.assertEqual(env["PIX_SKILLS_GATE_MODE"], mode)
            self.assertEqual("--extension" in args, mode == "ask")
            self.assertEqual("--no-skills" in args, mode == "off")
            self.assertIn("--no-mcp", args)
        with patch.object(config_store, "asset_path", return_value=str(self.root / "missing.mjs")):
            with self.assertRaises(OSError):
                engine_routes.prepare_engine_launch([], {}, skills_mode="ask")

    async def test_mcp_inventory_is_allowlisted_and_toggles_preserve_config(self):
        ext = {"url": "https://person:password@server.invalid/path?token=query-credential",
               "headers": {"Authorization": "Bearer header-secret"}, "description": "private description"}
        native = {"command": "private-executable", "args": ["arg-secret"], "env": {"key": "env-secret"}}
        original = {"autoEnableCodemode": False, "mcpServers": {
            "test-external": ext, "pix-scheduler": native, "bad-record": {"description": "broken-private"},
            "market-server": {"command": "market-executable"},
        }}
        config_store.save_json(self.mcp, original)
        config_store.save_json(self.agent / ".pix-market-assets" / "market-server.json", {"mcp": "owned"})
        response = await self.client.get("/api/settings/engine")
        text = await response.text()
        for secret in ("person", "password", "query-credential", "header-secret", "description", "private-executable",
                       "arg-secret", "env-secret", "broken-private", "market-executable"):
            self.assertNotIn(secret, text)
        servers = {s["id"]: s for s in (await response.json())["servers"]}
        self.assertEqual(servers["test-external"], {"id": "test-external", "kind": "external", "configured": True,
                                                   "enabled": True, "managed": False, "tools": []})
        self.assertIn("schedule_task_list", servers["pix-scheduler"]["tools"])
        self.assertTrue(servers["pix-scheduler"]["managed"])
        self.assertFalse(servers["cad"]["configured"])
        self.assertTrue(servers["market-server"]["managed"])
        route = "/api/settings/engine/mcp"
        for name, expected in (("pix-scheduler", 409), ("market-server", 409), ("missing", 404), ("../mcp", 400)):
            response = await self.client.post(route, json={"id": name, "enabled": False})
            self.assertEqual(response.status, expected)
        self.assertEqual(config_store.load_json(self.mcp, None), original)
        response = await self.client.post(route, json={"id": "test-external", "enabled": False})
        self.assertEqual(response.status, 200)
        original["mcpServers"]["test-external"]["enabled"] = False
        self.assertEqual(config_store.load_json(self.mcp, None), original)
        response = await self.client.post(route, json={"id": "test-external", "enabled": True})
        self.assertEqual(response.status, 400)
        response = await self.client.post(route, json={"id": "test-external", "enabled": True, "confirm_enable": True})
        self.assertEqual(response.status, 200)
        original["mcpServers"]["test-external"]["enabled"] = True
        self.assertEqual(config_store.load_json(self.mcp, None), original)

    async def test_malformed_mcp_is_not_disclosed_or_replaced(self):
        raw = '{"mcpServers":{"server":{"url":"https://secret.invalid"}},"mcpServers":{}}'
        self.mcp.write_text(raw, encoding="utf-8")
        response = await self.client.get("/api/settings/engine")
        self.assertFalse((await response.json())["mcp_available"])
        self.assertNotIn("secret", await response.text())
        response = await self.client.post("/api/settings/engine/mcp", json={"id": "server", "enabled": False})
        self.assertEqual(response.status, 409)
        self.assertEqual(self.mcp.read_text(encoding="utf-8"), raw)


@unittest.skipUnless(shutil.which("node"), "Node is required to exercise the Pi extension")
class SkillConsentTest(unittest.TestCase):
    def test_ask_requires_explicit_reply_and_covers_native_and_custom_skills(self):
        script = r"""
import assert from 'node:assert/strict';
import gate from './assets/extensions/skills_gate.mjs';
const hooks = new Map();
const pi = { on: (event, cb) => hooks.set(event, cb) };
process.env.PIX_SKILLS_GATE_MODE = 'auto';
gate(pi);
assert.equal(hooks.size, 0);
process.env.PIX_SKILLS_GATE_MODE = 'ask';
gate(pi);
const cwd = process.cwd();
const read = (path, ctx) => hooks.get('tool_call')({toolName:'read', input:{path}}, {cwd, ...ctx});
let replies = 0;
const ui = value => ({ui:{select: async (title, options, opts) => {
    assert.equal(options.length, 2); assert.equal(opts.timeout, 30_000); replies++;
    return value === 'allow' ? options[0] : value === 'deny' ? options[1] : value;
}}});
assert.equal(await read('README.md', ui('allow')), undefined);
assert.equal(replies, 0);
assert.equal(await read('@assets/skills/documents/SKILL.md', ui('allow')), undefined);
assert.equal((await read('assets/skills/documents/SKILL.md', ui('deny'))).block, true);
assert.equal((await read('project/unknown/SKILL.md', ui(undefined))).block, true);
assert.equal((await read('project/unknown/SKILL.md', ui('unexpected'))).block, true);
assert.equal((await read('project/unknown/SKILL.md', {hasUI:false})).block, true);
assert.equal((await read('project/unknown/SKILL.md', {ui:{select(){throw Error()}}})).block, true);
hooks.get('before_agent_start')({systemPromptOptions:{skills:[{name:'custom', filePath:'extra/custom.md'}]}}, {cwd});
assert.equal((await read('extra/custom.md', ui('deny'))).block, true);
assert.equal(await hooks.get('input')({text:'/skill:documents do this'}, ui('allow')), undefined);
assert.deepEqual(await hooks.get('input')({text:'/skill:documents do this'}, ui('deny')), {action:'transform', text:'do this'});
assert.deepEqual(await hooks.get('input')({text:'/skill:documents'}, ui(undefined)), {action:'handled'});
assert.equal(replies, 8);
"""
        result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                                env=dict(os.environ, PIX_SKILLS_GATE_LANG="en"), capture_output=True,
                                encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(os.environ.get("PI_ENGINE_TEST_CLI") and shutil.which("node"),
                     "Set PI_ENGINE_TEST_CLI to a local Pi dist/cli.js for the offline upstream fixture")
class PiEngineIntegrationTest(unittest.IsolatedAsyncioTestCase):
    """Real Pi JSONL and upstream HTTP/WebSocket on loopback only; no real auth."""

    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.agent = self.root / "agent"
        self.project = self.root / "project"
        self.agent.mkdir()
        self.project.mkdir()
        self.requests = []
        self.fail_requests = False
        self.hold_http = False
        self.http_started, self.release_http = asyncio.Event(), asyncio.Event()
        # A real Pi may send a zstd body, which the fixture need not decompress.
        app = web.Application(handler_args={"auto_decompress": False})
        app.router.add_route("*", "/codex/responses", self.upstream)
        server = await self.enterAsyncContext(TestServer(app))
        local = str(server.make_url("/")).rstrip("/")
        claim = {"https://api.openai.com/auth": {"chatgpt_account_id": "fake-local"}}
        token = "x." + base64.urlsafe_b64encode(json.dumps(claim).encode()).decode().strip("=") + ".x"
        model = {"id": "local-engine-test", "name": "Local engine test", "reasoning": False, "input": ["text"],
                 "contextWindow": 32000, "maxTokens": 1024, "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}
        config_store.save_json(self.agent / "models.json", {"providers": {"local-engine": {
            "baseUrl": local, "api": "openai-codex-responses", "apiKey": token, "models": [model]}}})
        self.enterContext(patch.multiple(config_store, PI_AGENT_DIR=self.agent, SETTINGS_FILE=self.agent / "settings.json",
                                         PIX_DIR=self.root / "pix", PIX_CONFIG_FILE=self.root / "pix" / "config.json"))
        config_store.save_json(config_store.SETTINGS_FILE, {
            "defaultProvider": "local-engine", "defaultModel": model["id"], "cacheWarming": "off",
            "retry": {"enabled": False, "provider": {"maxRetries": 0}}})

    async def upstream(self, request):
        item = {"type": "response.completed", "response": {"id": "resp_local", "status": "completed", "output": [],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}
        text = {"type": "output_text", "text": "Local fixture reply", "annotations": []}
        message = {"type": "message", "id": "msg_local", "role": "assistant", "status": "completed", "content": [text]}
        item["response"]["output"] = [message]
        events = [{"type": "response.output_item.added", "output_index": 0, "item": {**message, "content": []}},
                  {"type": "response.content_part.added", "output_index": 0, "content_index": 0, "part": {**text, "text": ""}},
                  {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": text["text"]},
                  {"type": "response.output_item.done", "output_index": 0, "item": message}, item]

        async def hold_if_requested():
            if self.hold_http:
                self.http_started.set()
                await asyncio.wait_for(self.release_http.wait(), 5)

        if request.method == 'GET':
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.receive_json(timeout=5)
            self.requests.append('websocket')
            await hold_if_requested()
            try:
                for event in events:
                    await ws.send_json(event)
                await ws.close()
            except ConnectionResetError:
                pass  # Expected when Pi aborts a blocked summary.
            return ws
        await request.read()
        self.requests.append('sse')
        await hold_if_requested()
        if self.fail_requests:
            return web.json_response({'error': {'message': 'fixture service unavailable', 'code': 'overloaded'}}, status=503)
        return web.Response(text="".join(f"data: {json.dumps(event)}\n\n" for event in events), content_type="text/event-stream")

    async def launch(self, mode, skills="off", *, capped=False, session=None, extension=None):
        config_store.set_transport_mode(mode)
        cli = Path(os.environ["PI_ENGINE_TEST_CLI"]).resolve(strict=True)
        argv = [shutil.which("node"), str(cli)]
        extra = ['--no-extensions'] + (['--session', str(session)] if session else ['--no-session'])
        if extension:
            extra += ['--extension', str(ROOT / 'assets' / 'extensions' / extension)]
        args = pi_backend.build_rpc_args(argv, "offline fixture", extra, mcp_enabled=False, skills_mode=skills)
        env = dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root), NO_PROXY="127.0.0.1,localhost",
                   no_proxy="127.0.0.1,localhost", PI_TELEMETRY_DISABLED="1")
        engine_routes.prepare_engine_launch(args, env, skills_mode=skills)
        if capped:
            pi_backend.apply_foreground_retry_policy(argv, args)
            self.assertEqual(sum("foreground_retry_loader.mjs" in arg for arg in args), 1)
        proc = await asyncio.create_subprocess_exec(argv[0], *args, cwd=self.project, env=env,
                                                   stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                   stderr=asyncio.subprocess.DEVNULL, limit=2 * 1024 * 1024)

        async def close():
            if proc.returncode is None:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
        self.addAsyncCleanup(close)
        return proc

    async def send(self, proc, **body):
        proc.stdin.write((json.dumps(body) + "\n").encode())
        await proc.stdin.drain()

    async def receive(self, proc, predicate):
        async with asyncio.timeout(10):
            while line := await proc.stdout.readline():
                if line.startswith(b"{"):
                    event = json.loads(line)
                    if predicate(event):
                        return event
        self.fail("Pi exited before the expected RPC event")

    async def test_real_pi_uses_the_selected_upstream_transport(self):
        for mode, wire in (("websocket", "websocket"), ("sse", "sse"), ("auto", "websocket")):
            proc = await self.launch(mode)
            await self.send(proc, type="prompt", id=mode, message="Reply locally")
            await self.receive(proc, lambda e: e.get("type") == "agent_settled")
            self.assertEqual(self.requests, [wire])
            self.requests.clear()

    async def test_foreground_retry_cap_applies_to_actual_http_attempts(self):
        settings = config_store.read_settings()
        settings['retry'] = {'enabled': True, 'maxRetries': 6, 'baseDelayMs': 5,
                             'maxAgentDelayMs': 10, 'provider': {'maxRetries': 4}}
        config_store.save_json(config_store.SETTINGS_FILE, settings)
        self.fail_requests = True
        proc = await self.launch('sse', capped=True)
        await self.send(proc, type='prompt', id='failing', message='Reply locally')
        for attempt in (1, 2):
            retry = await self.receive(proc, lambda e: e.get('type') == 'auto_retry_start')
            self.assertEqual((retry['attempt'], retry['maxAttempts']), (attempt, 2))
        terminal = await self.receive(proc, lambda e: e.get('type') == 'auto_retry_end')
        self.assertFalse(terminal['success'])
        await self.receive(proc, lambda e: e.get('type') == 'agent_settled')
        self.assertEqual(self.requests, ['sse'] * 3)
        self.assertEqual(config_store.read_settings()['retry'], settings['retry'])
        self.fail_requests = False
        await self.send(proc, type='prompt', id='second', message='Try again locally')
        response = await self.receive(proc, lambda e: e.get('type') == 'message_end' and e['message']['role'] == 'assistant')
        self.assertEqual(response['message']['stopReason'], 'stop', response['message'].get('errorMessage'))
        self.assertIn('Local fixture reply', json.dumps(response['message']['content']))
        await self.receive(proc, lambda e: e.get('type') == 'agent_settled')
        self.assertEqual(self.requests, ['sse'] * 4)

    async def test_real_pi_aborts_manual_summary_and_compacts_again_on_same_rpc(self):
        settings = config_store.read_settings()
        settings['compaction'] = {'enabled': False, 'keepRecentTokens': 1}
        config_store.save_json(config_store.SETTINGS_FILE, settings)
        path = self.project / 'offline-compact.jsonl'
        now = '2026-01-01T00:00:00.000Z'
        path.write_text(json.dumps({'type': 'session', 'version': 3, 'id': 'offline-compact',
                                    'timestamp': now, 'cwd': str(self.project)}) + '\n', encoding='utf8')
        proc = await self.launch('sse', session=path, extension='request_coordinator.mjs')
        for idx in range(3):
            await self.send(proc, type='prompt', id=f'history-{idx}', message=('Local fixture history. ' * 30) + str(idx))
            await self.receive(proc, lambda e: e.get('type') == 'agent_settled')
        before = path.read_text(encoding='utf8')
        self.assertEqual(self.requests, ['sse'] * 3)
        self.hold_http = True
        await self.send(proc, type='compact', id='cancelled-compact')
        await self.receive(proc, lambda e: e.get('type') == 'compaction_start' and e.get('reason') == 'manual')
        try:
            await asyncio.wait_for(self.http_started.wait(), 3)
        except TimeoutError:
            terminal = await self.receive(proc, lambda e: e.get('id') == 'cancelled-compact')
            self.fail(f'Local compaction request did not reach the fixture: {terminal}')
        await self.send(proc, type='abort', id='cancel-compact')
        try:
            observed = []
            while len(observed) < 2:
                item = await self.receive(proc, lambda e: e.get('type') == 'response' and e.get('id') in
                                          ('cancelled-compact', 'cancel-compact'))
                observed.append((item['command'], item['success']))
            self.assertCountEqual(observed, [('compact', False), ('abort', True)])
            self.assertEqual(path.read_text(encoding='utf8'), before)
        finally:
            self.hold_http = False
            self.release_http.set()
        await self.send(proc, type='compact', id='saved-compact')
        await self.receive(proc, lambda e: e.get('statusKey') == 'pix-manual-compact' and e.get('statusText') == 'saving')
        final = await self.receive(proc, lambda e: e.get('id') == 'saved-compact')
        self.assertTrue(final['success'], final.get('error'))
        self.assertTrue(any(json.loads(line).get('type') == 'compaction' for line in path.read_text('utf8').splitlines()))

    async def test_real_pi_skill_prompt_denial_and_approval(self):
        skill = self.agent / "skills" / "fixture" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: fixture\ndescription: A local consent fixture.\n---\nFixture instructions.\n", encoding="utf-8")
        proc = await self.launch("sse", skills="ask")
        for choice in (1, 0):
            await self.send(proc, type="prompt", id=str(choice), message="/skill:fixture")
            question = await self.receive(proc, lambda e: e.get("type") == "extension_ui_request" and e.get("method") == "select")
            await self.send(proc, type="extension_ui_response", id=question["id"], value=question["options"][choice])
            reply = await self.receive(proc, lambda e: e.get("type") == "response" and e.get("command") == "prompt")
            self.assertTrue(reply["success"])
            self.assertEqual(reply["data"]["disposition"], "handled" if choice == 1 else "started")
            if choice == 1:
                self.assertEqual(self.requests, [])
        await self.receive(proc, lambda e: e.get("type") == "agent_settled")
        self.assertEqual(self.requests, ["sse"])
