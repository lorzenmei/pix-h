"""Headless Neural Flow exercises temporary projects and actual checkpoint fixtures only."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import config_store
import neural_flow_routes as routes


class NeuralFlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.base / "工程 & main"
        self.outside = self.base / "other"
        self.project.mkdir()
        self.outside.mkdir()
        self.profile = self.base / "pix"
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.profile, PIX_CONFIG_FILE=self.profile / "config.json"))
        # A project's stable key can differ from its current main folder.
        self.key = str(self.base / "original")
        config_store.save_pix_config({"projects": [{"path": self.key, "folders": [str(self.project)],
                                                    "main_folder": str(self.project)}]})
        app = web.Application()
        routes.register_neural_flow_routes(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def view(self, endpoint="project", project=None):
        response = await self.client.get(f"/api/neural-flow/{endpoint}", params={"project": self.key if project is None else project})
        self.assertEqual(response.status, 200)
        return await response.json()

    async def test_opt_in_launch_does_not_duplicate_and_respects_market_gate(self):
        self.assertFalse((await self.view())["enabled"])
        args = ["--mode", "rpc"]
        env = {"PIX_TURN_CHANGES_DIR": "inherited", "PIX_WORKSPACE_FOLDERS": "wrong"}
        routes.prepare_neural_flow_launch(args, env, project=self.key)
        self.assertEqual(env, {})
        self.assertEqual(args, ["--mode", "rpc"])
        url = "/api/neural-flow/settings"
        self.assertEqual((await self.client.post(url, json={"enabled": 1})).status, 400)
        self.assertEqual((await self.client.post(url, json={"enabled": True, "path": self.key})).status, 400)
        self.assertEqual(await (await self.client.post(url, json={"enabled": True})).json(), {"enabled": True, "available": True})
        for _ in range(2):
            routes.prepare_neural_flow_launch(args, env, project=self.key)
        self.assertEqual(args.count("--extension"), 1)
        self.assertEqual(Path(args[-1]).name, "turn_changes.mjs")
        self.assertEqual(env["PIX_TURN_CHANGES_DIR"], str(self.profile / "turn_changes"))
        self.assertEqual(json.loads(env["PIX_WORKSPACE_FOLDERS"]), [str(self.project)])
        routes.prepare_neural_flow_launch([], env, project=str(self.outside))
        self.assertEqual(env, {})
        config_store.update_pix_config(lambda cfg: cfg.update(market_native_enabled={"pix-project-uml": False}))
        self.assertEqual(await (await self.client.get(url)).json(), {"enabled": False, "available": False})
        self.assertEqual((await self.client.post(url, json={"enabled": True})).status, 409)

    async def test_checkpoint_metadata_filters_paths_and_never_opens_blobs(self):
        rounds = routes.store_dir() / "rounds"
        rounds.mkdir(parents=True)
        change_id = str(uuid4())
        old = {"kind": "file", "mode": 1, "blob": "a" * 64}
        new = {"kind": "file", "mode": 2, "blob": "b" * 64}
        # The viewer exposes only the checkpoint's project-relative metadata.
        files = [
            {"path": str(self.project / "a.py"), "before": old, "after": new},
            {"path": str(self.project / "deleted.py"), "before": old, "after": None},
            {"path": str(self.outside / "private.txt"), "before": None, "after": new},
            {"path": str(self.project / ".." / "private2.txt"), "before": None, "after": new},
            {"path": str(self.project / ".git" / "config"), "before": old, "after": new},
        ]
        record = {"version": 1, "id": change_id, "files": files, "errors": ["private detail"],
                  "coverage": {"complete": False}}
        (rounds / (change_id + ".json")).write_text(json.dumps(record), encoding="utf-8")
        response = await self.view()
        self.assertEqual(len(response["rounds"]), 1)
        checkpoint = response["rounds"][0]
        self.assertEqual(checkpoint["file_count"], 2)
        self.assertFalse(checkpoint["complete"])
        self.assertEqual(checkpoint["files"], [
            {"path": "a.py", "before": "file", "after": "file", "content_changed": True},
            {"path": "deleted.py", "before": "file", "after": None, "content_changed": True},
        ])
        payload = json.dumps(response)
        for private in (str(self.base), old["blob"], "private detail", "private.txt", "private2.txt"):
            self.assertNotIn(private, payload)
        self.assertFalse((await self.view(project=str(self.outside)))["project_available"])
        self.assertFalse((await self.view(project=str(self.project)))["project_available"])

    async def test_structure_is_manual_bounded_and_never_runs_code(self):
        (self.project / "a.py").write_text("import os\nfrom .b import value\nraise Exception('source text')\nclass Example: pass\n", encoding="utf-8")
        (self.project / "broken.py").write_text("# test fixture\nBAD(\n", encoding="utf-8")
        (self.project / "big.py").write_bytes(b"#" * (routes._MAX_SOURCE_BYTES + 1))
        (self.project / ".git").mkdir()
        (self.project / ".git" / "excluded.py").write_text("def excluded(): pass", encoding="utf-8")
        (self.outside / "secret.py").write_text("def secret(): pass", encoding="utf-8")
        try:
            (self.project / "link").symlink_to(self.outside, target_is_directory=True)
        except OSError:
            pass  # Windows privilege varies; no dependency on live symlinks.
        self.assertNotIn("modules", await self.view())
        data = await self.view("structure")
        self.assertEqual(data["modules"], [{"path": "a.py", "symbols": ["Example"], "imports": ["os", ".b"], "limited": False}])
        self.assertEqual(data["skipped"], 2)
        self.assertNotIn("source text", json.dumps(data))
        with patch.object(routes, "_MAX_ENTRIES", 1):
            self.assertTrue((await self.view("structure"))["limited"])
        self.assertFalse((await self.view("structure", str(self.outside)))["project_available"])

    @unittest.skipUnless(shutil.which("node"), "Node.js checkpoint fixture")
    async def test_real_turn_capture_is_visible_after_workspace_changes_again(self):
        url = "/api/neural-flow/settings"
        self.assertEqual((await self.client.post(url, json={"enabled": True})).status, 200)
        args, env = [], {}
        routes.prepare_neural_flow_launch(args, env, project=self.key)
        script = r"""
import {writeFile, unlink} from 'node:fs/promises';
import path from 'node:path';
const {default: install} = await import(process.argv[1]);
const hooks = new Map(), entries = [];
install({on(name, cb){hooks.set(name, cb)}, getAllTools(){return []}, appendEntry(type, data){entries.push({type,data})}});
const cwd = JSON.parse(process.env.PIX_WORKSPACE_FOLDERS)[0];
const changed = path.join(cwd, 'changed.py'), removed = path.join(cwd, 'removed.py');
await writeFile(changed, 'before source');
await writeFile(removed, 'to be removed');
hooks.get('before_agent_start')({}, {cwd});
await hooks.get('tool_call')({toolName: 'write', input: {path: changed}}, {cwd});
await writeFile(changed, 'after source');
await unlink(removed);
await writeFile(path.join(cwd, 'new.py'), 'new source');
await hooks.get('agent_end')();
console.log(entries.find(e => e.type === 'pix-turn-changes')?.data.changeId ?? 'missing');
await unlink(changed);
"""
        launch_env = {**os.environ, **env}
        launch_env.pop("PIX_SUPERAGENT_ISOLATED_SOURCE", None)
        result = await asyncio.to_thread(
            subprocess.run,
            [shutil.which("node"), "--input-type=module", "-e", script, Path(args[-1]).as_uri()],
            env=launch_env, text=True, capture_output=True, timeout=12,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((await self.client.post(url, json={"enabled": False})).status, 200)
        view = await self.view()
        self.assertFalse(view["enabled"])
        checkpoint, = view["rounds"]
        self.assertEqual(checkpoint["id"], result.stdout.strip())
        self.assertTrue(checkpoint["complete"])
        self.assertEqual([(f["path"], f["before"], f["after"]) for f in checkpoint["files"]], [
            ("changed.py", "file", "file"), ("new.py", None, "file"), ("removed.py", "file", None),
        ])
        self.assertFalse((self.project / "changed.py").exists())
