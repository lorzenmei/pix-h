"""Tests for turn_changes_routes: launch helper, inspect, and revert/restore toggle."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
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
import turn_changes
import turn_changes_routes as routes


def _write_blob(data: bytes) -> dict:
    digest = hashlib.sha256(data).hexdigest()
    blobs = turn_changes.store_dir() / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    (blobs / digest).write_bytes(data)
    return {"blob": digest, "kind": "file", "mode": 0o644}


def _write_round(files: list[dict], *, errors: list[str] | None = None, complete: bool = True) -> str:
    change_id = str(uuid4())
    rounds = turn_changes.store_dir() / "rounds"
    rounds.mkdir(parents=True, exist_ok=True)
    record = {
        "version": 1,
        "id": change_id,
        "files": files,
        "errors": list(errors or []),
        "coverage": {"complete": complete},
    }
    (rounds / f"{change_id}.json").write_text(json.dumps(record), encoding="utf-8")
    return change_id


class TurnChangesRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project_a = self.base / "proj_a"
        self.project_b = self.base / "proj_b"
        self.unregistered = self.base / "loose"
        for folder in (self.project_a, self.project_b, self.unregistered):
            folder.mkdir()
        self.profile = self.base / "pix"
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.profile, PIX_CONFIG_FILE=self.profile / "config.json"))
        self.project_key = str(self.base / "stable_key")
        config_store.save_pix_config({
            "projects": [{
                "path": self.project_key,
                "folders": [str(self.project_a), str(self.project_b)],
                "main_folder": str(self.project_a),
            }],
        })
        self.app = web.Application()
        routes.register_turn_changes_routes(self.app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(self.app)))

    async def test_prepare_launch_idempotent_and_env_setup(self):
        args = ["--mode", "rpc"]
        env: dict[str, str] = {}
        for _ in range(2):
            routes.prepare_turn_changes_launch(args, env, project=self.project_key, cwd=str(self.project_a))
        self.assertEqual(args.count("--extension"), 1)
        self.assertEqual(Path(args[-1]).name, "turn_changes.mjs")
        self.assertEqual(env["PIX_TURN_CHANGES_DIR"], str(self.profile / "turn_changes"))
        self.assertEqual(json.loads(env["PIX_WORKSPACE_FOLDERS"]), [str(self.project_a), str(self.project_b)])

        # Projectless and unregistered fall back to [cwd]
        env_pl: dict[str, str] = {}
        routes.prepare_turn_changes_launch([], env_pl, project=config_store.PROJECTLESS_KEY, cwd=str(self.unregistered))
        self.assertEqual(json.loads(env_pl["PIX_WORKSPACE_FOLDERS"]), [str(self.unregistered)])

        env_unreg: dict[str, str] = {}
        routes.prepare_turn_changes_launch([], env_unreg, project=str(self.unregistered), cwd=str(self.unregistered))
        self.assertEqual(json.loads(env_unreg["PIX_WORKSPACE_FOLDERS"]), [str(self.unregistered)])

        # Missing extension file leaves args intact and clears inherited env vars
        env_missing = {"PIX_TURN_CHANGES_DIR": "stale", "PIX_WORKSPACE_FOLDERS": "stale"}
        args_missing = ["--mode", "rpc"]
        with patch.object(config_store, "asset_path", return_value=str(self.base / "missing.mjs")):
            routes.prepare_turn_changes_launch(args_missing, env_missing, project=self.project_key, cwd=str(self.project_a))
        self.assertEqual(args_missing, ["--mode", "rpc"])
        self.assertEqual(env_missing, {})

    async def test_inspect_validation_and_diffs(self):
        # Reject invalid requests with 400
        for payload in (
            {},
            {"ids": []},
            {"ids": ["not-a-uuid"]},
            {"ids": [str(uuid4()) for _ in range(65)]},
            {"ids": [str(uuid4())], "include_diffs": "yes"},
            {"ids": "not-a-list"},
        ):
            resp = await self.client.post("/api/turn-changes/inspect", json=payload)
            self.assertEqual(resp.status, 400, payload)
            self.assertIn("error", await resp.json())

        # Create real round record
        target = self.project_a / "hello.txt"
        before = _write_blob(b"line1\nline2\n")
        after = _write_blob(b"line1\nline2_edited\nline3\n")
        cid = _write_round([{"path": str(target), "before": before, "after": after}])

        # Without diffs
        resp = await self.client.post("/api/turn-changes/inspect", json={"ids": [cid], "include_diffs": False})
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        data = await resp.json()
        self.assertEqual(data["ids"], [cid])
        self.assertEqual(data["reverted"], False)
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["additions"], 2)
        self.assertEqual(data["deletions"], 1)
        self.assertEqual(len(data["files"]), 1)
        entry = data["files"][0]
        self.assertEqual(entry["path"], str(target))
        self.assertEqual(entry["name"], "hello.txt")
        self.assertEqual(entry["status"], "modified")
        self.assertFalse(entry["binary"])
        self.assertNotIn("diff", entry)

        # With diffs
        resp_diff = await self.client.post("/api/turn-changes/inspect", json={"ids": [cid], "include_diffs": True})
        self.assertEqual(resp_diff.status, 200)
        data_diff = await resp_diff.json()
        diff_entry = data_diff["files"][0]
        self.assertIn("-line2", diff_entry["diff"])
        self.assertIn("+line2_edited", diff_entry["diff"])
        self.assertIn("+line3", diff_entry["diff"])
        self.assertFalse(diff_entry.get("diff_truncated", False))

        # Huge diff truncation cap (~400KB)
        big_after = _write_blob(("x" * 100 + "\n").encode() * 6000)
        big_cid = _write_round([{"path": str(self.project_a / "big.txt"), "before": None, "after": big_after}])
        resp_big = await self.client.post("/api/turn-changes/inspect", json={"ids": [big_cid], "include_diffs": True})
        self.assertEqual(resp_big.status, 200)
        big_entry = (await resp_big.json())["files"][0]
        self.assertTrue(big_entry.get("diff_truncated"))
        self.assertLessEqual(len(big_entry["diff"].encode("utf-8")), routes._MAX_DIFF_BYTES)

    async def test_toggle_revert_restore_conflict_and_busy_check(self):
        target = self.project_a / "app.py"
        original_bytes = b"def greet():\n    return 'hello'\n"
        edited_bytes = b"def greet():\n    return 'hi pix'\n"
        target.write_bytes(edited_bytes)

        cid = _write_round([{
            "path": str(target),
            "before": _write_blob(original_bytes),
            "after": _write_blob(edited_bytes),
        }])

        # Busy check blocks toggle with 409 without modifying the file
        seen_paths: list[list[str]] = []
        busy_message = "该文件夹中有任务正在运行，请在任务结束后撤销或恢复更改。"

        def busy_check(paths: list[str]) -> str:
            seen_paths.append(list(paths))
            return busy_message

        routes.bind_turn_changes_busy_check(self.app, busy_check)
        blocked_resp = await self.client.post("/api/turn-changes/toggle", json={"ids": [cid], "expected_reverted": False})
        self.assertEqual(blocked_resp.status, 409)
        self.assertEqual((await blocked_resp.json())["error"], busy_message)
        self.assertEqual(seen_paths, [[str(target)]])
        self.assertEqual(target.read_bytes(), edited_bytes)

        # Clear busy check -> revert restores original content
        routes.bind_turn_changes_busy_check(self.app, lambda _paths: "")
        rev_resp = await self.client.post("/api/turn-changes/toggle", json={"ids": [cid], "expected_reverted": False})
        self.assertEqual(rev_resp.status, 200)
        self.assertEqual(rev_resp.headers.get("Cache-Control"), "no-store")
        rev_data = await rev_resp.json()
        self.assertTrue(rev_data["reverted"])
        self.assertNotIn("diff", rev_data["files"][0])
        self.assertEqual(target.read_bytes(), original_bytes)

        # Restore re-applies edited content
        res_resp = await self.client.post("/api/turn-changes/toggle", json={"ids": [cid], "expected_reverted": True})
        self.assertEqual(res_resp.status, 200)
        res_data = await res_resp.json()
        self.assertFalse(res_data["reverted"])
        self.assertEqual(target.read_bytes(), edited_bytes)

        # Conflicting overlapping edit on disk returns 409 without corrupting file
        conflicting_bytes = b"def greet():\n    return 'manual user edit'\n"
        target.write_bytes(conflicting_bytes)
        conflict_resp = await self.client.post("/api/turn-changes/toggle", json={"ids": [cid], "expected_reverted": False})
        self.assertEqual(conflict_resp.status, 409)
        self.assertIn("error", await conflict_resp.json())
        self.assertEqual(target.read_bytes(), conflicting_bytes)


if __name__ == "__main__":
    unittest.main()
