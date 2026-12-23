"""Portable local-data package: both data roots, exclusions, safe restore."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import migration  # noqa: E402
import sessions_store  # noqa: E402


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.agent = self.base / "agent"
        self.pix = self.base / "pix"
        self.agent.mkdir()
        self.pix.mkdir()
        self.enterContext(patch.multiple(
            config_store, PI_AGENT_DIR=self.agent, PIX_DIR=self.pix,
            SESSIONS_DIR=self.agent / "sessions", _PIX_CFG_CACHE=None,
        ))
        (self.agent / "sessions").mkdir()
        (self.agent / "sessions" / "chat.jsonl").write_text(
            '\n'.join(json.dumps(item, ensure_ascii=False) for item in [
                {"type": "message", "id": "u1", "parentId": None, "timestamp": 1,
                 "message": {"role": "user", "content": "迁移后的历史"}},
                {"type": "message", "id": "a1", "parentId": "u1", "timestamp": 2,
                 "message": {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "可以打开"}]}},
            ]) + "\n", encoding="utf-8")
        (self.agent / "skills").mkdir()
        (self.agent / "skills" / "my.md").write_text("skill", encoding="utf-8")
        (self.agent / "auth.json").write_text('{"secret":"must not ship"}', encoding="utf-8")
        (self.agent / "settings.json").write_text('{"env":{"TOKEN":"secret"}}', encoding="utf-8")
        (self.pix / "config.json").write_text(json.dumps({
            "projects": [], "phone_bridge_token": "must-not-ship",
            "feishu": {"app_id": "ok", "app_secret": "must-not-ship"},
        }), encoding="utf-8")
        (self.pix / "memory.db").write_bytes(b"memory-db")
        (self.pix / "knowledge").mkdir()
        (self.pix / "knowledge" / "note.md").write_text("knowledge", encoding="utf-8")
        (self.pix / "ssh_hosts.json").write_text('{"host":"secret"}', encoding="utf-8")

    def test_export_covers_both_roots_and_excludes_credentials(self):
        info = migration.inspect()
        self.assertGreaterEqual(info["files"], 5)
        package = migration.export_zip()
        with zipfile.ZipFile(package) as zf:
            names = set(zf.namelist())
            manifest = json.loads(zf.read("manifest.json"))
            config = json.loads(zf.read("data/pix/config.json"))
        self.assertIn("data/agent/sessions/chat.jsonl", names)
        self.assertIn("data/agent/skills/my.md", names)
        self.assertIn("data/pix/config.json", names)
        self.assertIn("data/pix/knowledge/note.md", names)
        self.assertNotIn("data/agent/auth.json", names)
        self.assertNotIn("data/agent/settings.json", names)
        self.assertNotIn("data/pix/ssh_hosts.json", names)
        self.assertEqual(config["projects"], [])
        self.assertNotIn("phone_bridge_token", config)
        self.assertNotIn("app_secret", config.get("feishu", {}))
        self.assertEqual(config["feishu"]["app_id"], "ok")
        self.assertEqual(manifest["format"], migration.FORMAT)
        self.assertTrue(any("auth.json" in item for item in manifest["excluded"]))

    def test_merge_into_blank_second_machine_and_skip_conflicts(self):
        package = migration.export_zip()
        second_agent, second_pix = self.base / "agent-b", self.base / "pix-b"
        second_agent.mkdir(); second_pix.mkdir()
        with patch.multiple(config_store, PI_AGENT_DIR=second_agent, PIX_DIR=second_pix,
                            SESSIONS_DIR=second_agent / "sessions"):
            result = migration.import_zip(package, "merge")
            self.assertEqual(result["imported"], 5)
            imported_history = sessions_store.load_full_session_messages(str(second_agent / "sessions" / "chat.jsonl"))
            self.assertEqual([m.get("role") for m in imported_history], ["user", "assistant"])
            self.assertIn("迁移后的历史", imported_history[0].get("content"))
            self.assertEqual(json.loads((second_pix / "config.json").read_text(encoding="utf-8"))["projects"], [])
            self.assertEqual((second_pix / "knowledge" / "note.md").read_text(encoding="utf-8"), "knowledge")
            self.assertFalse((second_agent / "auth.json").exists())
            # A second merge must not overwrite the existing conversation.
            (second_agent / "sessions" / "chat.jsonl").write_text("existing", encoding="utf-8")
            result = migration.import_zip(package, "merge")
            self.assertGreaterEqual(result["skipped"], 1)
            self.assertEqual((second_agent / "sessions" / "chat.jsonl").read_text(encoding="utf-8"), "existing")
            self.assertTrue(Path(result["backupDir"]).is_dir())

    def test_replace_backs_up_and_removes_existing_data(self):
        package = migration.export_zip()
        (self.agent / "sessions" / "old-only.jsonl").write_text("old", encoding="utf-8")
        result = migration.import_zip(package, "replace")
        self.assertEqual(result["mode"], "replace")
        self.assertFalse((self.agent / "sessions" / "old-only.jsonl").exists())
        self.assertTrue((self.agent / "sessions" / "chat.jsonl").exists())
        backup = Path(result["backupDir"])
        self.assertTrue((backup / "agent" / "sessions" / "old-only.jsonl").is_file())

    def test_replace_only_touches_categories_present_in_the_package(self):
        (self.pix / "knowledge" / "note.md").unlink()
        (self.pix / "knowledge").rmdir()
        package = migration.export_zip()
        second_agent, second_pix = self.base / "agent-c", self.base / "pix-c"
        second_agent.mkdir(); second_pix.mkdir()
        (second_pix / "knowledge").mkdir()
        (second_pix / "knowledge" / "keep-me.md").write_text("B knowledge", encoding="utf-8")
        with patch.multiple(config_store, PI_AGENT_DIR=second_agent, PIX_DIR=second_pix,
                            SESSIONS_DIR=second_agent / "sessions"):
            result = migration.import_zip(package, "replace")
        self.assertEqual(result["mode"], "replace")
        self.assertEqual((second_pix / "knowledge" / "keep-me.md").read_text(encoding="utf-8"), "B knowledge")

    def test_checkpoint_directory_is_not_scanned_or_exported(self):
        snapshots = self.pix / "turn_changes" / "blobs"
        snapshots.mkdir(parents=True)
        snapshot = snapshots / "fixture"
        snapshot.write_bytes(b"snapshot")
        with patch.object(migration, "_walk_files", wraps=migration._walk_files) as walk:
            info = migration.inspect()
            package = migration.export_zip()
            self.assertNotIn(snapshots.parent, [call.args[0] for call in walk.call_args_list])
        self.assertNotIn(migration.CHECKPOINT_PREFIX, {item["prefix"] for item in info["items"]})
        with zipfile.ZipFile(package) as zf:
            self.assertFalse(any(name.startswith("data/pix/turn_changes/") for name in zf.namelist()))
            self.assertIn("data/agent/sessions/chat.jsonl", zf.namelist())
        self.assertEqual(snapshot.read_bytes(), b"snapshot")
        self.assertEqual(migration._target_for("data/pix/turn_changes/blobs/fixture"), snapshot)

    def test_large_non_checkpoint_files_still_use_zip64(self):
        (self.agent / "skills" / "large.md").write_bytes(b"x" * 2400)
        with patch.object(zipfile, "ZIP64_LIMIT", 2000):
            with zipfile.ZipFile(migration.export_zip()) as zf:
                item = zf.getinfo("data/agent/skills/large.md")
                self.assertEqual(item.extract_version, 45)
                self.assertEqual(zf.read(item), b"x" * 2400)

    def test_failed_export_is_atomic_and_respects_import_limits(self):
        dest = self.base / "migration.zip"
        dest.write_bytes(b"previous package")
        with patch.object(migration, "MAX_UNCOMPRESSED", 1):
            with self.assertRaises(migration.ExportLimitError):
                migration.export_zip(dest)
        with patch.object(migration, "MAX_UPLOAD", 1):
            with self.assertRaises(migration.ExportLimitError):
                migration.export_zip(dest)
        with patch.object(zipfile.ZipFile, "writestr", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                migration.export_zip(dest)
        self.assertEqual(dest.read_bytes(), b"previous package")
        self.assertEqual(list(dest.parent.glob("*.part")), [])

    def test_rejects_traversal_and_bad_checksum(self):
        package = migration.export_zip()
        bad = self.base / "bad.zip"
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(bad, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == "manifest.json":
                    manifest = json.loads(data)
                    manifest["files"][0]["path"] = "data/../escape.txt"
                    data = json.dumps(manifest).encode()
                dst.writestr(name, data)
        with self.assertRaises(ValueError):
            migration.import_zip(bad, "merge")

        tampered = self.base / "tampered.zip"
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(tampered, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name.endswith("chat.jsonl"):
                    data = b"tampered"
                dst.writestr(name, data)
        with self.assertRaises(ValueError):
            migration.import_zip(tampered, "merge")


if __name__ == "__main__":
    unittest.main()


class MigrationRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.agent = self.base / "agent"
        self.pix = self.base / "pix"
        self.agent.mkdir(); self.pix.mkdir()
        self.enterContext(patch.multiple(
            config_store, PI_AGENT_DIR=self.agent, PIX_DIR=self.pix,
            SESSIONS_DIR=self.agent / "sessions", _PIX_CFG_CACHE=None,
        ))
        (self.agent / "sessions").mkdir()
        (self.agent / "sessions" / "route.jsonl").write_text('{"type":"message"}\n', encoding="utf-8")
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from migration_routes import register_migration_routes
        app = web.Application()
        register_migration_routes(app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def test_info_export_and_import_routes(self):
        info = await (await self.client.get("/api/migration/info")).json()
        self.assertGreaterEqual(info["files"], 1)
        response = await self.client.get("/api/migration/export")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Content-Type"], "application/zip")
        package = await response.read()
        self.assertIn(b"manifest.json", package)

        second_agent, second_pix = self.base / "agent-route-b", self.base / "pix-route-b"
        second_agent.mkdir(); second_pix.mkdir()
        with patch.multiple(config_store, PI_AGENT_DIR=second_agent, PIX_DIR=second_pix,
                            SESSIONS_DIR=second_agent / "sessions"):
            result = await (await self.client.post(
                "/api/migration/import?mode=merge", data=package,
                headers={"Content-Type": "application/zip"},
            )).json()
        self.assertTrue(result["ok"])
        self.assertTrue((second_agent / "sessions" / "route.jsonl").is_file())

    async def test_legacy_opt_in_cannot_include_checkpoints(self):
        from io import BytesIO

        checkpoints = self.pix / "turn_changes"
        checkpoints.mkdir()
        (checkpoints / "snapshot").write_bytes(b"x" * 5000)
        with patch.object(migration, "MAX_UNCOMPRESSED", 4000):
            async with self.client.get("/api/migration/export?checkpoints=1") as response:
                self.assertEqual(response.status, 200)
                with zipfile.ZipFile(BytesIO(await response.read())) as archive:
                    self.assertFalse(any(name.startswith("data/pix/turn_changes/") for name in archive.namelist()))
        with patch.object(migration, "MAX_UNCOMPRESSED", 1):
            async with self.client.get("/api/migration/export") as response:
                self.assertEqual(response.status, 413)
                self.assertIn("超过导入上限", (await response.json())["error"])

    async def test_production_app_accepts_zip_only_for_migration_import(self):
        from aiohttp.test_utils import TestClient, TestServer
        from pix_web_server import create_web_app

        package = migration.export_zip().read_bytes()
        app = create_web_app(plugins_root=self.base / "plugins")
        headers = {"Content-Type": "application/zip"}
        async with TestClient(TestServer(app)) as client:
            async with client.post("/api/migration/import", data=package, headers=headers) as response:
                self.assertEqual(response.status, 200, await response.text())
                self.assertTrue((await response.json())["ok"])
            async with client.post("/api/settings", data=package, headers=headers) as response:
                self.assertEqual(response.status, 415)
            async with client.post("/api/migration/import", data=package,
                                   headers={**headers, "Origin": "https://example.invalid"}) as response:
                self.assertEqual(response.status, 403)
