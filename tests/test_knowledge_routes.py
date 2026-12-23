"""Offline knowledge library acceptance: capture, confirm, find, reopen, and isolate."""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import knowledge_routes
from knowledge_store import PLUGIN_ID

NOTES = "/api/knowledge/notes"


class KnowledgeRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for key, value in {"PIX_DIR": self.root, "PIX_CONFIG_FILE": self.root / "config.json",
                           "SESSIONS_DIR": self.root / "sessions"}.items():
            self.enterContext(patch.object(config_store, key, value))
        self.project = str(self.root / "Sensor A")
        self.other = str(self.root / "Sensor B")
        config_store.add_project(self.project)
        config_store.add_project(self.other)
        self.session = self.root / "sessions" / "demo" / "conversation.jsonl"
        self.session.parent.mkdir(parents=True)
        self.session.write_text(json.dumps({"type": "session", "cwd": self.project}) + "\n", encoding="utf-8")
        self.project_scope = {"project": self.project, "scope": "project"}
        self.other_scope = {"project": self.other, "scope": "project"}
        self.personal_scope = {"scope": "personal"}
        self.note = {"title": "RS-485：切换速率后首帧丢失", "category": "硬件排障", "tags": "uart, 硬件",
                     "body": "适用 Rev.B / 固件 1.2；排除接线问题；重复切换 20 次首帧无丢失；错误码 E-047"}
        self.client = await self._client()

    async def _client(self):
        app = web.Application()
        knowledge_routes.register_knowledge_routes(app)
        return await self.enterAsyncContext(TestClient(TestServer(app)))

    async def _save(self, scope, **extra):
        return await self.client.post(NOTES, json={**self.note, **scope, **extra})

    async def _search(self, scope, query="", client=None):
        response = await (client or self.client).get(NOTES, params={**scope, "q": query})
        self.assertEqual(response.status, 200)
        return (await response.json())["items"]

    async def test_explicit_save_search_read_and_source_after_restart(self):
        import dsh_compat
        import model_capabilities
        model = {"provider": "fixture", "id": "text"}
        private_text = "fixture-private-text"
        with (patch.object(dsh_compat, "list_dsh_adaptation_models", return_value=[model]),
              patch.object(config_store, "load_known_local_secrets", return_value=[private_text]),
              patch.object(config_store, "get_sensitive_filter_enabled", return_value=True),
              patch.object(model_capabilities, "_call_analyzer_endpoint", return_value=json.dumps(self.note)) as call):
            draft = await self.client.post("/api/knowledge/draft", json={"provider": "fixture", "model": "text",
                "question": private_text + " RS-485 丢帧？", "reply": "检查固件与首帧。"})
        self.assertEqual(draft.status, 200)
        self.assertEqual((await draft.json())["draft"], self.note)
        self.assertNotIn(private_text, call.call_args.args[1])
        self.assertIn("[REDACTED_SECRET]", call.call_args.args[1])
        self.assertFalse((self.root / "knowledge" / "library.db").exists(), "draft must not touch storage")

        saved = await self._save(self.project_scope, source={"file": str(self.session), "title": "故障现场", "turn": "hist-user-1", "at": 1})
        self.assertEqual(saved.status, 201, await saved.text())
        item = (await saved.json())["item"]
        self.assertFalse((self.root / "memory.db").exists())
        fresh = await self._client()
        hits = await self._search(self.project_scope, "丢失 e-047", fresh)
        self.assertEqual([hit["id"] for hit in hits], [item["id"]])
        url = NOTES + "/" + item["id"]
        response = await fresh.get(url, params=self.project_scope)
        self.assertEqual((await response.json())["item"]["body"], self.note["body"])
        source = await fresh.get(url + "/source", params=self.project_scope)
        self.assertEqual((await source.json())["source"], {
            "file": str(self.session.resolve()), "project": self.project, "turn": "hist-user-1", "at": 1,
        })
        self.assertEqual(await self._search(self.other_scope), [])
        self.assertEqual((await fresh.get(url, params=self.other_scope)).status, 404)
        self.assertEqual(await self._search(self.personal_scope), [])
        self.assertEqual((await self._save(self.personal_scope)).status, 201)
        self.assertEqual(len(await self._search(self.personal_scope, "E-047")), 1)

    async def test_duplicates_stale_update_delete_and_disable(self):
        created = (await (await self._save(self.project_scope)).json())["item"]
        self.assertEqual((await self._save(self.project_scope, title=self.note["title"].lower())).status, 409)
        url = NOTES + "/" + created["id"]
        update = {**self.project_scope, **self.note, "revision": 1, "body": "改为 Rev.C；检查错误码 E-052"}
        result = await self.client.put(url, json=update)
        self.assertEqual(result.status, 200)
        self.assertEqual((await result.json())["item"]["revision"], 2)
        self.assertEqual((await self.client.put(url, json=update)).status, 409)
        self.assertEqual(await self._search(self.project_scope, "E-047"), [])
        self.assertEqual(len(await self._search(self.project_scope, "ＲＥＶ.Ｃ e-052")), 1)
        self.assertEqual((await self.client.delete(url, params={**self.project_scope, "revision": "1"})).status, 409)
        config_store.set_market_native_enabled(PLUGIN_ID, False)
        self.assertEqual((await self.client.get(url, params=self.project_scope)).status, 403)
        self.assertEqual((await self._save(self.project_scope)).status, 403)
        config_store.set_market_native_enabled(PLUGIN_ID, True)
        self.assertEqual((await self.client.get(url, params=self.project_scope)).status, 200)
        self.assertEqual((await self.client.delete(url, params={**self.project_scope, "revision": "2"})).status, 200)
        self.assertEqual(await self._search(self.project_scope), [])

    async def test_invalid_source_input_and_missing_source_do_not_damage_note(self):
        outside = self.root / "external.jsonl"
        outside.write_bytes(self.session.read_bytes())
        self.assertEqual((await self._save(self.project_scope, source={"file": str(outside)})).status, 400)
        self.assertEqual((await self._save(self.other_scope, source={"file": str(self.session)})).status, 400)
        self.assertEqual((await self._save(self.project_scope, body="x" * 12001)).status, 400)
        self.assertEqual((await self.client.post(NOTES, json=["invalid"])).status, 400)
        self.assertEqual(await self._search(self.project_scope), [])
        item = (await (await self._save(self.project_scope, source={"file": str(self.session)})).json())["item"]
        self.session.unlink()
        url = NOTES + "/" + item["id"]
        self.assertEqual((await self.client.get(url + "/source", params=self.project_scope)).status, 400)
        self.assertEqual((await self.client.get(url, params=self.project_scope)).status, 200)

    async def test_typed_sections_filter_and_atomic_sample_pair(self):
        a = dict(title="83 · 协议", kind="serial", model="0x83", evidence="source", applicable="Rev.C",
                 sections={"frame": "长度 242 + 16R", "sources": "SerialLink.cs#DecodeFrame0x83"})
        b = dict(title="81 · 协议", kind="serial", model="0x81", evidence="source", sections={"frame": "189 字节"})
        pair = {**self.project_scope, "notes": [a, b]}
        self.assertEqual((await self._save(self.project_scope, **{**b, "sections": {"formula": "wrong"}})).status, 400)
        self.assertEqual((await self.client.post(NOTES + "/pair", json={**pair, **self.personal_scope})).status, 400)
        # The conflicting title is the second item: first insert must roll back too.
        existed = (await (await self._save(self.project_scope, **b)).json())["item"]
        self.assertEqual((await self.client.post(NOTES + "/pair", json=pair)).status, 409)
        self.assertEqual([n["id"] for n in await self._search(self.project_scope)], [existed["id"]])
        self.assertEqual((await self.client.delete(NOTES + "/" + existed["id"], params={**self.project_scope, "revision": "1"})).status, 200)
        created = await self.client.post(NOTES + "/pair", json=pair)
        self.assertEqual(created.status, 201, await created.text())
        first, second = (await created.json())["items"]
        self.assertEqual(first["sections"], a["sections"])
        self.assertEqual(second["body"], "")
        self.assertEqual(first["evidence"], "source")
        response = await self.client.get(NOTES, params={**self.project_scope, "kind": "serial", "model": " 0X83 ", "q": "16r rev.c"})
        self.assertEqual([n["id"] for n in (await response.json())["items"]], [first["id"]])
        response = await self.client.get(NOTES, params={**self.project_scope, "kind": "pose"})
        self.assertEqual((await response.json())["items"], [])
        self.assertEqual(await self._search(self.other_scope, "0x83"), [])
        url = NOTES + "/" + first["id"]
        update = await self.client.put(url, json={**self.project_scope, **self.note, "revision": 1})
        self.assertEqual((await update.json())["item"]["sections"], a["sections"], "legacy clients keep structured content")

    async def test_legacy_schema_migrates_in_place(self):
        library = self.root / "knowledge"
        library.mkdir()
        with closing(sqlite3.connect(library / "library.db")) as conn, conn:
            conn.execute("""CREATE TABLE notes (id TEXT PRIMARY KEY, project TEXT, title TEXT, title_key TEXT,
                category TEXT, tags TEXT, body TEXT, search_text TEXT, source_file TEXT, source_project TEXT,
                source_title TEXT, source_turn TEXT, source_at INTEGER, created_at INTEGER, updated_at INTEGER,
                revision INTEGER, UNIQUE (project, title_key))""")
            conn.execute("INSERT INTO notes VALUES (?, ?, '旧笔记', '旧笔记', '', '', '正文', '旧笔记 正文', '', '', '', '', 0, 1, 1, 1)",
                         ('a' * 32, config_store._path_key(self.project)))
        response = await self.client.get(NOTES + '/' + 'a' * 32, params=self.project_scope)
        self.assertEqual(response.status, 200)
        item = (await response.json())["item"]
        self.assertEqual((item["kind"], item["sections"], item["body"], item["revision"]), ("note", {}, "正文", 1))
        self.assertEqual((await self._save(self.project_scope, kind="pose", sections={"formula": "$q_{rel}$"}, body="")).status, 201)
