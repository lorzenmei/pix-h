"""Offline tests for live AI DSH->TSX adaptation progress routes & callbacks."""
from __future__ import annotations

import asyncio
import base64
from hashlib import sha512
from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile
import threading
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import dsh_adapt_routes  # noqa: E402
import dsh_market_discovery as discovery  # noqa: E402
import dsh_package_source  # noqa: E402
import dsh_web_plugins  # noqa: E402

FAKE_MODEL = {"provider": "fixture", "id": "test-chat", "baseUrl": "http://127.0.0.1", "apiKey": "k"}

BROKEN_REPLY = json.dumps({
    "manifest": {
        "id": "dsh-progress-pomo",
        "name": "进度番茄钟 (DSH)",
        "description": "实时进度与自动修复测试插件",
        "slots": ["sidebar.right.tab"],
    },
    "client_tsx": "export function apply(ctx: any) { const P = () => <div>broken; }",
})

FIXED_REPLY = json.dumps({
    "manifest": {
        "id": "dsh-progress-pomo",
        "name": "进度番茄钟 (DSH)",
        "description": "实时进度与自动修复测试插件",
        "slots": ["sidebar.right.tab"],
    },
    "client_tsx": (
        "export function apply(ctx: any) {"
        "  const P = () => <div className='dsw-surface-card'>25:00</div>;"
        "  ctx.slots.register({name: 'sidebar.right.tab', id: 'main', title: '番茄钟'}, P);"
        "}"
    ),
    "skill_md": "---\nname: dsh-progress-pomo\ndescription: demo\n---\n# Pomo",
})


def _build_fixture_tarball(pkg: str, version: str) -> tuple[dict, bytes, str]:
    manifest = {
        "name": pkg,
        "version": version,
        "title": "Progress Fixture",
        "description": "Offline DSH package fixture",
        "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
    }
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for rel, text in {
            "package.json": json.dumps(manifest),
            "cordis.patch.yml": "plugins: []\n",
            "README.md": "Progress fixture README.",
        }.items():
            raw = text.encode("utf-8")
            info = tarfile.TarInfo("package/" + rel)
            info.size = len(raw)
            tar.addfile(info, BytesIO(raw))
    content = buf.getvalue()
    integrity = "sha512-" + base64.b64encode(sha512(content).digest()).decode("ascii")
    manifest["dist"] = {"integrity": integrity}
    return manifest, content, integrity


async def _poll_until_terminal(client: TestClient, job_id: str, timeout: float = 8.0) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        res = await client.get(f"/api/plugins/dsh/adapt/jobs/{job_id}")
        assert res.status == 200
        assert res.headers.get("Cache-Control") == "no-store"
        data = await res.json()
        if data["status"] != "running":
            return data
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"Job {job_id} did not finish within {timeout}s: {data}")
        await asyncio.sleep(0.03)


class DshAdaptProgressRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_progress_auto_repair_and_done_with_real_esbuild(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("local esbuild binary not available")

        app = web.Application()
        dsh_adapt_routes.register_dsh_adapt_routes(app)
        replies = iter([BROKEN_REPLY, FIXED_REPLY])

        with patch("dsh_web_plugins._pick_model", return_value=FAKE_MODEL), \
             patch("model_capabilities._call_analyzer_endpoint", side_effect=lambda *a, **k: next(replies)):
            async with TestClient(TestServer(app)) as client:
                start_res = await client.post("/api/plugins/dsh/adapt/start", json={
                    "source": "做一个 25/5 番茄钟右侧栏插件",
                    "extra_instructions": "支持统计今日番茄数",
                })
                self.assertEqual(start_res.status, 200)
                self.assertEqual(start_res.headers.get("Cache-Control"), "no-store")
                started = await start_res.json()
                self.assertTrue(started["ok"])
                job_id = started["job_id"]

                final = await _poll_until_terminal(client, job_id)
                self.assertEqual(final["status"], "done")
                self.assertEqual(final["stage"], "done")
                self.assertEqual(final["model"], "fixture/test-chat")
                self.assertIn("用户提供", final["evidence_summary"])
                self.assertGreaterEqual(final["elapsed_ms"], 0)

                stages = [step["stage"] for step in final["steps"]]
                for expected_stage in ("evidence", "model", "generate", "compile", "repair", "done"):
                    self.assertIn(expected_stage, stages, f"Missing {expected_stage} in {stages}")

                repair_steps = [s for s in final["steps"] if s["stage"] == "repair"]
                self.assertTrue(repair_steps)
                self.assertTrue(repair_steps[0].get("detail"), "Expected real compile error detail in repair step")

                result = final["result"]
                self.assertTrue(result["repaired"])
                self.assertTrue(result["audit"]["ok"], result["audit"])
                self.assertEqual(result["manifest"]["id"], "dsh-progress-pomo")
                self.assertIn("SKILL.md" if False else "dsh-progress-pomo", result["skill_md"])

    async def test_four_token_dsh_add_unversioned_resolves_and_verifies_sha512(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("local esbuild binary not available")

        pkg = "@example/dsh-progress-pkg"
        manifest, tarball, integrity = _build_fixture_tarball(pkg, "2.1.0")
        app = web.Application()
        dsh_adapt_routes.register_dsh_adapt_routes(app)

        def fake_fetch(ref):
            self.assertEqual(ref.package_name, pkg)
            self.assertIsNone(ref.version)
            return manifest

        def fake_download(url, _until):
            self.assertEqual(url, "https://registry.npmjs.org/@example/dsh-progress-pkg/-/dsh-progress-pkg-2.1.0.tgz")
            return bytearray(tarball)

        with patch.object(discovery, "fetch_npm_manifest", side_effect=fake_fetch), \
             patch.object(dsh_package_source, "_download_with_deadline", side_effect=fake_download), \
             patch("dsh_web_plugins._pick_model", return_value=FAKE_MODEL), \
             patch("model_capabilities._call_analyzer_endpoint", return_value=FIXED_REPLY):
            async with TestClient(TestServer(app)) as client:
                start_res = await client.post("/api/plugins/dsh/adapt/start", json={
                    "source": f"dsh plugin add {pkg}",
                    "allow_online": True,
                })
                self.assertEqual(start_res.status, 200)
                job_id = (await start_res.json())["job_id"]
                final = await _poll_until_terminal(client, job_id)
                self.assertEqual(final["status"], "done")
                self.assertEqual(
                    final["result"]["manifest"]["adapted_from"],
                    {"npm": pkg, "version": "2.1.0", "integrity": integrity},
                )
                evidence_msgs = " ".join(s["message"] for s in final["steps"] if s["stage"] == "evidence")
                self.assertIn("SHA-512", evidence_msgs)

        # Tampered SHA-512 must fail before reaching the model
        bad_manifest = dict(manifest)
        bad_manifest["dist"] = {
            "integrity": "sha512-" + base64.b64encode(sha512(b"tampered").digest()).decode("ascii")
        }
        with patch.object(discovery, "fetch_npm_manifest", return_value=bad_manifest), \
             patch.object(dsh_package_source, "_download_with_deadline", side_effect=fake_download), \
             patch("dsh_web_plugins._pick_model", side_effect=AssertionError("model must not be called")):
            async with TestClient(TestServer(app)) as client:
                r = await client.post("/api/plugins/dsh/adapt/start", json={"source": f"dsh plugin add {pkg}"})
                self.assertEqual(r.status, 200)
                final_bad = await _poll_until_terminal(client, (await r.json())["job_id"])
                self.assertEqual(final_bad["status"], "error")
                self.assertIn("SHA-512 integrity mismatch", final_bad["error"])

    async def test_cancel_running_job(self):
        entered_model = threading.Event()
        release_model = threading.Event()

        def slow_model(*_a, **_k):
            entered_model.set()
            release_model.wait(timeout=5.0)
            return FIXED_REPLY

        app = web.Application()
        dsh_adapt_routes.register_dsh_adapt_routes(app)

        with patch("dsh_web_plugins._pick_model", return_value=FAKE_MODEL), \
             patch("model_capabilities._call_analyzer_endpoint", side_effect=slow_model):
            async with TestClient(TestServer(app)) as client:
                r = await client.post("/api/plugins/dsh/adapt/start", json={"source": "做一个工程备忘录插件"})
                self.assertEqual(r.status, 200)
                job_id = (await r.json())["job_id"]

                # Wait until worker thread reaches model generation phase
                for _ in range(100):
                    if entered_model.is_set():
                        break
                    await asyncio.sleep(0.02)
                self.assertTrue(entered_model.is_set())

                mid = await (await client.get(f"/api/plugins/dsh/adapt/jobs/{job_id}")).json()
                self.assertEqual(mid["status"], "running")
                self.assertEqual(mid["stage"], "generate")

                cancel_res = await client.post(f"/api/plugins/dsh/adapt/jobs/{job_id}/cancel", json={})
                self.assertEqual(cancel_res.status, 200)
                self.assertEqual(cancel_res.headers.get("Cache-Control"), "no-store")
                cancel_body = await cancel_res.json()
                self.assertTrue(cancel_body["ok"])
                self.assertEqual(cancel_body["status"], "cancelled")

                release_model.set()
                await asyncio.sleep(0.1)

                after = await (await client.get(f"/api/plugins/dsh/adapt/jobs/{job_id}")).json()
                self.assertEqual(after["status"], "cancelled")
                self.assertNotIn("result", after)
                self.assertIn("cancelled", [s["stage"] for s in after["steps"]])

    async def test_error_case_validation_and_bounded_concurrency(self):
        app = web.Application()
        dsh_adapt_routes.register_dsh_adapt_routes(app)

        async with TestClient(TestServer(app)) as client:
            # Validation & 404
            bad_req = await client.post("/api/plugins/dsh/adapt/start", json={"source": "   "})
            self.assertEqual(bad_req.status, 400)
            not_found = await client.get("/api/plugins/dsh/adapt/jobs/deadbeef0000")
            self.assertEqual(not_found.status, 404)
            not_found_cancel = await client.post("/api/plugins/dsh/adapt/jobs/deadbeef0000/cancel", json={})
            self.assertEqual(not_found_cancel.status, 404)

        # Model error propagates cleanly to status == 'error'
        with patch("dsh_web_plugins._pick_model", return_value=FAKE_MODEL), \
             patch("model_capabilities._call_analyzer_endpoint", side_effect=RuntimeError("上游模型配额不足")):
            async with TestClient(TestServer(app)) as client:
                r = await client.post("/api/plugins/dsh/adapt/start", json={"source": "做一个错误测试插件"})
                self.assertEqual(r.status, 200)
                final = await _poll_until_terminal(client, (await r.json())["job_id"])
                self.assertEqual(final["status"], "error")
                self.assertIn("上游模型配额不足", final["error"])
                self.assertIn("error", [s["stage"] for s in final["steps"]])

        # Bounded concurrency (max 3 running jobs -> 4th returns 429)
        gate = threading.Event()
        entered = 0
        entered_lock = threading.Lock()

        def blocking_model(*_a, **_k):
            nonlocal entered
            with entered_lock:
                entered += 1
            gate.wait(timeout=5.0)
            return FIXED_REPLY

        with patch("dsh_web_plugins._pick_model", return_value=FAKE_MODEL), \
             patch("model_capabilities._call_analyzer_endpoint", side_effect=blocking_model):
            async with TestClient(TestServer(app)) as client:
                ids = []
                for idx in range(3):
                    r = await client.post("/api/plugins/dsh/adapt/start", json={"source": f"并发插件 {idx}"})
                    self.assertEqual(r.status, 200)
                    ids.append((await r.json())["job_id"])
                fourth = await client.post("/api/plugins/dsh/adapt/start", json={"source": "并发插件 3"})
                self.assertEqual(fourth.status, 429)
                gate.set()
                for jid in ids:
                    done = await _poll_until_terminal(client, jid)
                    self.assertEqual(done["status"], "done")

    async def test_bounded_history_evicts_oldest_finished_jobs(self):
        manager = dsh_adapt_routes.DshAdaptJobManager(max_history=4, max_concurrent=3)
        with patch("dsh_web_plugins._pick_model", return_value=FAKE_MODEL), \
             patch("model_capabilities._call_analyzer_endpoint", return_value=FIXED_REPLY):
            job_ids = []
            for idx in range(6):
                jid = manager.start_job(source_input=f"历史淘汰测试插件 {idx}")
                job_ids.append(jid)
                for _ in range(100):
                    snap = manager.get_job(jid)
                    if snap and snap["status"] != "running":
                        break
                    await asyncio.sleep(0.02)
            # First 2 should be evicted, last 4 retained
            self.assertIsNone(manager.get_job(job_ids[0]))
            self.assertIsNone(manager.get_job(job_ids[1]))
            for jid in job_ids[2:]:
                self.assertIsNotNone(manager.get_job(jid))
        await manager.shutdown()


if __name__ == "__main__":
    unittest.main()
