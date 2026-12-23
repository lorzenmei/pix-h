"""Unit tests for workspace repo-shelf HTTP routes using real temporary Git repositories."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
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
import workspace_routes


def _run_git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=True,
    )
    return res.stdout.strip()


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _run_git(repo_dir, "init")
    _run_git(repo_dir, "config", "user.email", "test@pix.local")
    _run_git(repo_dir, "config", "user.name", "Pix Test")
    (repo_dir / "README.md").write_text("# Pix Repo\n", encoding="utf-8")
    _run_git(repo_dir, "add", "README.md")
    _run_git(repo_dir, "commit", "-m", "initial commit")
    _run_git(repo_dir, "remote", "add", "origin", "https://github.com/pix-org/pix-sample.git")
    return _run_git(repo_dir, "symbolic-ref", "--short", "HEAD")


class WorkspaceShelfRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pix_dir = self.root / "pix_home"
        self.pix_dir.mkdir(parents=True, exist_ok=True)
        self.projectless_dir = self.root / "projectless_home"
        self.projectless_dir.mkdir(parents=True, exist_ok=True)

        for key, value in {
            "PIX_DIR": self.pix_dir,
            "PIX_CONFIG_FILE": self.pix_dir / "config.json",
            "DEFAULT_PROJECTLESS_DIR": self.projectless_dir,
            "_PIX_CFG_CACHE": None,
        }.items():
            p = patch.object(config_store, key, value)
            p.start()
            self.addCleanup(p.stop)

        self.repo_dir = self.root / "demo_repo"
        self.default_branch = _init_git_repo(self.repo_dir)
        self.plain_dir = self.root / "plain_folder"
        self.plain_dir.mkdir(parents=True, exist_ok=True)
        self.extra_dir = self.root / "extra_folder"
        self.extra_dir.mkdir(parents=True, exist_ok=True)
        self.outside_dir = self.root / "outside_secret"
        self.outside_dir.mkdir(parents=True, exist_ok=True)

        config_store.add_project(str(self.repo_dir), "DemoRepo")
        config_store.add_project(str(self.plain_dir), "PlainProj")

    async def _make_client(self, busy_check=None) -> TestClient:
        app = web.Application()
        workspace_routes.register_workspace_routes(app)
        if busy_check is not None:
            workspace_routes.bind_workspace_busy_check(app, busy_check)
        return await self.enterAsyncContext(TestClient(TestServer(app)))

    async def test_get_shelf_git_and_non_git_and_projectless(self):
        client = await self._make_client()

        # Real Git repo
        res_git = await client.get("/api/workspace/shelf", params={"project": str(self.repo_dir)})
        self.assertEqual(res_git.status, 200)
        self.assertEqual(res_git.headers.get("Cache-Control"), "no-store")
        data = await res_git.json()
        self.assertEqual(data["name"], "DemoRepo")
        self.assertFalse(data["is_projectless"])
        self.assertTrue(data["is_git"])
        self.assertEqual(Path(data["main_folder"]).resolve(), self.repo_dir.resolve())
        self.assertEqual(len(data["folders"]), 1)
        repo = data["repo"]
        self.assertIsNotNone(repo)
        self.assertEqual(Path(repo["root"]).resolve(), self.repo_dir.resolve())
        self.assertEqual(repo["branch"], self.default_branch)
        self.assertTrue(len(repo["head"]) >= 7)
        self.assertEqual(repo["github"], "pix-org/pix-sample")
        self.assertEqual(repo["github_url"], "https://github.com/pix-org/pix-sample")
        self.assertIn(self.default_branch, repo["branches"])
        self.assertGreaterEqual(len(repo["worktrees"]), 1)
        self.assertIn("path", repo["worktrees"][0])
        self.assertIn("bare", repo["worktrees"][0])
        self.assertIn("prunable", repo["worktrees"][0])

        # Non-Git folder
        res_plain = await client.get("/api/workspace/shelf", params={"project": str(self.plain_dir)})
        self.assertEqual(res_plain.status, 200)
        plain = await res_plain.json()
        self.assertEqual(plain["name"], "PlainProj")
        self.assertFalse(plain["is_projectless"])
        self.assertFalse(plain["is_git"])
        self.assertIsNone(plain["repo"])

        # Projectless
        res_pl = await client.get("/api/workspace/shelf", params={"project": config_store.PROJECTLESS_KEY})
        self.assertEqual(res_pl.status, 200)
        pl = await res_pl.json()
        self.assertTrue(pl["is_projectless"])
        self.assertEqual(Path(pl["main_folder"]).resolve(), self.projectless_dir.resolve())
        self.assertEqual(len(pl["folders"]), 1)

    async def test_folders_add_set_main_remove_and_reject_last(self):
        client = await self._make_client()

        # Add secondary folder
        r_add = await client.post("/api/workspace/folders", json={
            "project": str(self.repo_dir),
            "action": "add",
            "folder": str(self.extra_dir),
        })
        self.assertEqual(r_add.status, 200)
        shelf = await r_add.json()
        self.assertEqual(len(shelf["folders"]), 2)
        self.assertEqual(Path(shelf["main_folder"]).resolve(), self.repo_dir.resolve())

        # Set secondary as main (non-git folder => is_git becomes False)
        r_main = await client.post("/api/workspace/folders", json={
            "project": str(self.repo_dir),
            "action": "set_main",
            "folder": str(self.extra_dir),
        })
        self.assertEqual(r_main.status, 200)
        shelf_main = await r_main.json()
        self.assertEqual(Path(shelf_main["main_folder"]).resolve(), self.extra_dir.resolve())
        self.assertFalse(shelf_main["is_git"])

        # Remove secondary folder -> main falls back to remaining repo_dir
        r_rm = await client.post("/api/workspace/folders", json={
            "project": str(self.repo_dir),
            "action": "remove",
            "folder": str(self.extra_dir),
        })
        self.assertEqual(r_rm.status, 200)
        shelf_rm = await r_rm.json()
        self.assertEqual(len(shelf_rm["folders"]), 1)
        self.assertEqual(Path(shelf_rm["main_folder"]).resolve(), self.repo_dir.resolve())
        self.assertTrue(shelf_rm["is_git"])

        # Reject removing the last remaining folder
        r_last = await client.post("/api/workspace/folders", json={
            "project": str(self.repo_dir),
            "action": "remove",
            "folder": str(self.repo_dir),
        })
        self.assertEqual(r_last.status, 400)
        self.assertIn("error", await r_last.json())

        # Reject projectless folder mutation
        r_pl = await client.post("/api/workspace/folders", json={
            "project": config_store.PROJECTLESS_KEY,
            "action": "add",
            "folder": str(self.extra_dir),
        })
        self.assertEqual(r_pl.status, 400)

    async def test_git_create_switch_dirty_stash_worktree_and_busy(self):
        client = await self._make_client()

        # Create a new branch
        r_create = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "create_branch",
            "branch": "feature/shelf-test",
        })
        self.assertEqual(r_create.status, 200)
        created = await r_create.json()
        self.assertTrue(created["ok"])
        self.assertEqual(created["branch"], "feature/shelf-test")
        self.assertIn("feature/shelf-test", created["shelf"]["repo"]["branches"])

        # Switch on clean repo
        r_sw = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "switch",
            "branch": "feature/shelf-test",
        })
        self.assertEqual(r_sw.status, 200)
        sw = await r_sw.json()
        self.assertTrue(sw["ok"])
        self.assertEqual(sw["stash_id"], "")
        self.assertEqual(sw["shelf"]["repo"]["branch"], "feature/shelf-test")

        # Create uncommitted modification -> switch back returns 409 dirty_worktree
        (self.repo_dir / "README.md").write_text("# Modified dirty content\n", encoding="utf-8")
        r_dirty = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "switch",
            "branch": self.default_branch,
        })
        self.assertEqual(r_dirty.status, 409)
        dirty_payload = await r_dirty.json()
        self.assertEqual(dirty_payload.get("code"), "dirty_worktree")
        self.assertIn("error", dirty_payload)

        # Switch with dirty_action='stash' creates a real git stash
        r_stash = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "switch",
            "branch": self.default_branch,
            "dirty_action": "stash",
        })
        self.assertEqual(r_stash.status, 200)
        stashed = await r_stash.json()
        self.assertTrue(stashed["ok"])
        self.assertTrue(len(stashed["stash_id"]) >= 7)
        self.assertEqual(stashed["shelf"]["repo"]["branch"], self.default_branch)
        stash_list = _run_git(self.repo_dir, "stash", "list")
        self.assertIn("pix:", stash_list)

        # Create worktree -> adds destination to folders and sets as main_folder
        wt_dest = self.root / "wt_linked"
        r_wt = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "create_worktree",
            "branch": "feature/wt-branch",
            "destination": str(wt_dest),
        })
        self.assertEqual(r_wt.status, 200)
        wt_data = await r_wt.json()
        self.assertTrue(wt_data["ok"])
        self.assertEqual(Path(wt_data["path"]).resolve(), wt_dest.resolve())
        self.assertEqual(Path(wt_data["shelf"]["main_folder"]).resolve(), wt_dest.resolve())
        self.assertEqual(wt_data["shelf"]["repo"]["branch"], "feature/wt-branch")
        self.assertGreaterEqual(len(wt_data["shelf"]["repo"]["worktrees"]), 2)

        # Select primary worktree back
        r_sel = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "select_worktree",
            "destination": str(self.repo_dir),
        })
        self.assertEqual(r_sel.status, 200)
        sel_data = await r_sel.json()
        self.assertTrue(sel_data["ok"])
        self.assertEqual(Path(sel_data["shelf"]["main_folder"]).resolve(), self.repo_dir.resolve())

    async def test_git_busy_check_blocks_with_409(self):
        client = await self._make_client(busy_check=lambda _root: "当前仓库有任务正在运行，请先停止任务")

        r_busy = await client.post("/api/workspace/git", json={
            "project": str(self.repo_dir),
            "action": "create_branch",
            "branch": "blocked-branch",
        })
        self.assertEqual(r_busy.status, 409)
        body = await r_busy.json()
        self.assertIn("正在运行", body["error"])
        # Confirm branch was NOT created
        branches = _run_git(self.repo_dir, "branch", "--list", "blocked-branch")
        self.assertEqual(branches, "")

    async def test_open_folder_allowlist_and_rejection(self):
        client = await self._make_client()

        with patch.object(workspace_routes, "_open_in_file_explorer") as mock_open:
            # Reject outside arbitrary path with 403
            r_outside = await client.post("/api/workspace/open", json={
                "project": str(self.repo_dir),
                "path": str(self.outside_dir),
            })
            self.assertEqual(r_outside.status, 403)
            mock_open.assert_not_called()

            # Reject missing directory with 400
            r_missing = await client.post("/api/workspace/open", json={
                "project": str(self.repo_dir),
                "path": str(self.root / "does_not_exist"),
            })
            self.assertEqual(r_missing.status, 400)
            mock_open.assert_not_called()

            # Allow registered project folder
            r_ok = await client.post("/api/workspace/open", json={
                "project": str(self.repo_dir),
                "path": str(self.repo_dir),
            })
            self.assertEqual(r_ok.status, 200)
            self.assertTrue((await r_ok.json())["ok"])
            mock_open.assert_called_once()
            self.assertEqual(Path(mock_open.call_args[0][0]).resolve(), self.repo_dir.resolve())

            # Allow projectless directory for projectless project
            mock_open.reset_mock()
            r_pl = await client.post("/api/workspace/open", json={
                "project": config_store.PROJECTLESS_KEY,
                "path": str(self.projectless_dir),
            })
            self.assertEqual(r_pl.status, 200)
            mock_open.assert_called_once()


if __name__ == "__main__":
    unittest.main()
