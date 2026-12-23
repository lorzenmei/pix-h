"""Git window API: status/diff/commit/push/undo/revert against a real local repository."""
from __future__ import annotations

import asyncio
import json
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
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import workspace_routes  # noqa: E402


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    ).stdout.strip()


class GitWindowApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.repo = base / "repo"
        self.repo.mkdir()
        self.origin = base / "origin.git"
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "pix@example.test")
        git(self.repo, "config", "user.name", "Pix Test")
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-m", "initial")
        subprocess.run(["git", "init", "--bare", str(self.origin)], check=True, capture_output=True)
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-u", "origin", "main")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _app(self) -> web.Application:
        app = web.Application()
        workspace_routes.register_workspace_routes(app)
        return app

    async def _client(self, client: TestClient):
        return client

    def test_checked_commit_preserves_unchecked_index_and_untracked_packages(self):
        import git_operations as ops
        root = str(self.repo)
        (self.repo / 'a.txt').write_text('two\n', encoding='utf-8')
        (self.repo / 'other.txt').write_text('staged\n', encoding='utf-8')
        (self.repo / 'bundle.zip').write_bytes(b'PK\x00binary')
        git(self.repo, 'add', 'other.txt', 'a.txt')
        changes = {item['path']: item for item in ops.working_tree_changes(root)}
        self.assertFalse(changes['other.txt']['untracked'])
        self.assertTrue(changes['bundle.zip']['untracked'])
        self.assertIn('-one\n+two', ops.read_diff(root, 'a.txt'))  # staged-only changes
        self.assertNotIn('\x00', ops.read_diff(root, 'bundle.zip'))
        with self.assertRaises(ops.GitError):
            ops.commit_changes(root, 'nothing selected', files=[])
        with self.assertRaises(ops.GitError):
            ops.commit_changes(root, 'file became untracked', files=['bundle.zip'], untracked=[])
        result = ops.commit_changes(root, 'tracked only', files=['a.txt'], untracked=[])
        self.assertEqual(result['files'], ['a.txt'])
        self.assertEqual(git(self.repo, 'diff', '--cached', '--name-only'), 'other.txt')
        self.assertEqual(git(self.repo, 'ls-files', '--others', '--exclude-standard'), 'bundle.zip')
        self.assertTrue(ops.push_branch(root)['ok'])
        self.assertEqual(git(self.origin, 'ls-tree', '-r', '--name-only', 'main'), 'a.txt')
        # A tracked rename is one selection and includes both sides. The unrelated index stays intact.
        git(self.repo, 'mv', 'a.txt', 'renamed.txt')
        ops.commit_changes(root, 'rename', files=['renamed.txt'], untracked=[])
        self.assertEqual(git(self.repo, 'ls-tree', '-r', '--name-only', 'HEAD'), 'renamed.txt')
        self.assertEqual(git(self.repo, 'diff', '--cached', '--name-only'), 'other.txt')

    def test_literal_paths_and_large_explicit_selection(self):
        import git_operations as ops
        root = str(self.repo)
        names = ['source[1].txt', 'source1.txt', ' 新文件.txt']
        for name in names:
            (self.repo / name).write_text('new\n', encoding='utf-8')
        self.assertIn('@@ -0,0 +1 @@', ops.read_diff(root, names[0]))
        ops.stage_paths(root, [names[0]])
        self.assertEqual(git(self.repo, 'diff', '--cached', '--name-only'), names[0])
        ops.stage_paths(root, [names[0]], stage=False)
        batch = [f'src-{i}.txt' for i in range(201)] + [names[0], names[2]]
        for name in batch:
            (self.repo / name).write_text('new\n', encoding='utf-8')
        async def run():
            resolver = lambda raw: (root, 'demo', False, root, [root], True)
            with patch.object(workspace_routes, '_resolve_project_context', resolver):
                async with TestClient(TestServer(self._app())) as client:
                    r = await client.post('/api/git/commit', json={'project': root, 'message': 'batch',
                                          'paths': batch, 'untracked': batch})
                    self.assertEqual(r.status, 200, await r.text())
                    self.assertCountEqual((await r.json())['commit']['files'], batch)
        asyncio.run(run())
        self.assertEqual(git(self.repo, 'ls-files', '--others', '--exclude-standard'), names[1])

    def test_status_commit_push_undo_and_revert(self):
        async def _run():
            app = self._app()
            resolver = lambda raw: (str(self.repo), "demo", False, str(self.repo), [str(self.repo)], True)
            with patch.object(workspace_routes, "_resolve_project_context", resolver):
                async with TestClient(TestServer(app)) as client:
                    r = await client.get("/api/git/status", params={"project": str(self.repo)})
                    self.assertEqual(r.status, 200, await r.text())
                    status = await r.json()
                    self.assertTrue(status["ok"])
                    self.assertEqual(status["branch"], "main")
                    self.assertEqual(status["upstream"], "origin/main")
                    self.assertEqual(status["changes"], [])

                    (self.repo / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
                    (self.repo / "b.txt").write_text("new file\n", encoding="utf-8")

                    r = await client.get("/api/git/status", params={"project": str(self.repo)})
                    status = await r.json()
                    self.assertEqual({c["path"] for c in status["changes"]}, {"a.txt", "b.txt"})

                    r = await client.get("/api/git/diff", params={"project": str(self.repo), "path": "b.txt"})
                    diff = (await r.json())["diff"]
                    self.assertIn("+++ b/b.txt", diff)
                    self.assertIn("+new file", diff)

                    r = await client.post("/api/git/commit", json={
                        "project": str(self.repo), "message": "add b",
                        "paths": ["a.txt", "b.txt"],
                    })
                    body = await r.json()
                    self.assertEqual(r.status, 200, body)
                    self.assertTrue(body["ok"])
                    self.assertEqual(body["status"]["changes"], [])
                    self.assertEqual(body["status"]["ahead"], 1)

                    # Unpublished last commit can be undone; changes stay staged.
                    r = await client.post("/api/git/undo-commit", json={"project": str(self.repo)})
                    body = await r.json()
                    self.assertEqual(r.status, 200, body)
                    self.assertTrue(body["ok"])
                    self.assertTrue(body["status"]["changes"])

                    # Re-commit and push.
                    r = await client.post("/api/git/commit", json={
                        "project": str(self.repo), "message": "add b again",
                        "paths": ["a.txt", "b.txt"],
                    })
                    self.assertEqual(r.status, 200, await r.text())
                    r = await client.post("/api/git/push", json={"project": str(self.repo)})
                    body = await r.json()
                    self.assertEqual(r.status, 200, body)
                    self.assertTrue(body["ok"], body)
                    self.assertEqual(body["status"]["ahead"], 0)

                    # Published history cannot be rewritten by undo.
                    r = await client.post("/api/git/undo-commit", json={"project": str(self.repo)})
                    self.assertEqual(r.status, 400)
                    self.assertIn("回滚", (await r.json())["error"])

                    # Revert creates a new commit instead.
                    head = git(self.repo, "rev-parse", "HEAD")
                    r = await client.post("/api/git/revert", json={"project": str(self.repo), "rev": head})
                    body = await r.json()
                    self.assertEqual(r.status, 200, body)
                    self.assertTrue(body["ok"])
                    self.assertTrue(git(self.repo, "log", "-1", "--pretty=%s").startswith("Revert"))

                    r = await client.get("/api/git/log", params={"project": str(self.repo), "limit": "5"})
                    commits = (await r.json())["commits"]
                    self.assertGreaterEqual(len(commits), 3)
                    self.assertIn("subject", commits[0])

                    # A brand-new branch has no upstream: the window must still preview and push it.
                    git(self.repo, "switch", "-c", "feature")
                    (self.repo / "c.txt").write_text("feature\n", encoding="utf-8")
                    git(self.repo, "add", "c.txt")
                    git(self.repo, "commit", "-m", "feature work")
                    r = await client.get("/api/git/status", params={"project": str(self.repo)})
                    status = await r.json()
                    self.assertEqual(status["upstream"], "")
                    self.assertTrue(status["pending_commits"])
                    r = await client.post("/api/git/push", json={
                        "project": str(self.repo), "branch": "feature", "setUpstream": True,
                    })
                    body = await r.json()
                    self.assertTrue(body["ok"], body)
                    self.assertEqual(body["status"]["upstream"], "origin/feature")
        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()


class GitAgentWsTests(unittest.TestCase):
    """The AI-push socket is local-only, validates the project, and never spawns pi for a bad path."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pix_dir = self.root / ".pi" / "pix"
        self.agent_dir = self.root / ".pi" / "agent"
        for d in (self.pix_dir, self.agent_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._patches = [
            patch("config_store.PIX_DIR", self.pix_dir),
            patch("config_store.PI_AGENT_DIR", self.agent_dir),
            patch("config_store.PIX_CONFIG_FILE", self.pix_dir / "config.json"),
            patch("config_store.IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_git_agent_ws_is_wired_and_rejects_an_unregistered_project(self):
        async def _run():
            import pix_web_server
            app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
            async with TestClient(TestServer(app)) as client:
                async with client.ws_connect("/ws/git") as ws:
                    hello = await ws.receive_json(timeout=5)
                    self.assertEqual(hello["type"], "hello")
                    await ws.send_json({"type": "start", "project": "C:/definitely/not/a/pix-project"})
                    pkt = await ws.receive_json(timeout=10)
                    self.assertEqual(pkt["type"], "error")
                    self.assertTrue(pkt["error"])
        asyncio.run(_run())
