"""Per-batch admission with the real scheduler and snapshots, but no Pi process."""
import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
from superagent_core import SuperAgentBatch
from superagent_runtime import SuperAgentRuntime


class BatchConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"PIX_SUPERAGENT_DIR": self.root}))
        self.enterContext(patch.object(config_store, "get_execution_resource_settings",
                                       return_value={"superagent_max_workers": 3}))
        self.enterContext(patch.object(config_store, "get_superagent_paused", return_value=False))
        self.enterContext(patch.object(config_store, "get_superagent_role_models", return_value={}))
        self.enterContext(patch("superagent_runtime.resolve_pi_argv", return_value=["fixture"]))
        self.start = self.enterContext(patch.object(SuperAgentRuntime, "_start_worker"))
        self.rt = SuperAgentRuntime()

    def submit(self, count, limit=None):
        batch = self.rt.begin_batch("goal", self.root, planning=True, max_parallel=limit)
        tasks = [dict(name="test-worker", task=f"check {i}", taskKey=f"t{i}", writePaths=[])
                 for i in range(count)]
        result = self.rt.submit_plan(batch.batch_id, tasks)
        self.assertTrue(result["ok"], result)
        return self.rt._batch_workers[batch.batch_id]

    async def drain(self):
        # Dispatch yields after each launch. A full batch must not cause a busy loop.
        for _ in range(len(self.rt._workers) + 1):
            if not self.rt._dispatch_scheduled:
                break
            await asyncio.sleep(0)
        self.assertFalse(self.rt._dispatch_scheduled)

    async def test_capped_batch_does_not_block_later_batch_and_refills_on_release(self):
        a, b, c = self.submit(3, limit=2)
        x, y = self.submit(2)
        await self.drain()
        self.assertEqual([w.status for w in (a, b, c, x, y)],
                         ["running", "running", "queued", "running", "queued"])
        self.assertTrue(self.rt.batch_at_limit(a.batch_id))
        self.assertFalse(self.rt.batch_at_limit(x.batch_id))
        self.assertFalse(self.rt.batch_at_limit("unknown"))
        self.assertEqual(self.rt.worker_capacity(), (3, 3))
        self.rt.set_worker_limit(4)
        await self.drain()
        self.assertEqual((c.status, y.status), ("queued", "running"))
        self.rt.abort_worker(a.worker_id)
        await self.drain()
        self.assertEqual(c.status, "running")
        self.assertEqual(self.rt.worker_capacity(), (4, 4))

    async def test_human_extra_slot_still_requires_batch_capacity(self):
        self.rt.set_worker_limit(1)
        active, answer = self.submit(2, limit=1)
        other, = self.submit(1)
        answer.status = other.status = "awaiting_answer"
        await self.drain()
        self.assertEqual(active.status, "running")
        for run in (answer, other):
            self.assertTrue(self.rt.followup_worker(run.worker_id, "continue")["ok"])
        await self.drain()
        self.assertEqual((answer.status, other.status), ("queued", "running"))
        self.assertEqual(self.rt.worker_capacity(), (2, 1))
        self.rt.abort_worker(active.worker_id)
        await self.drain()
        self.assertEqual(answer.status, "queued")  # Other batch still holds the human slot.
        self.rt.abort_worker(other.worker_id)
        await self.drain()
        self.assertEqual(answer.status, "running")

    async def test_preparation_and_retirement_count_but_merges_do_not(self):
        active, waiting = self.submit(2, limit=1)
        await self.drain()
        active.phase = "preparing_workspace"
        self.assertTrue(self.rt.batch_at_limit(active.batch_id))
        active.phase = "merge_pending"
        self.rt._retiring_workers[active.worker_id] = active
        self.rt._dispatch_queued()
        self.assertEqual(waiting.status, "queued")
        self.rt._retiring_workers.clear()
        self.assertFalse(self.rt.batch_at_limit(active.batch_id))
        active.phase = "merging"
        self.rt._dispatch_queued()
        self.assertEqual(waiting.status, "running")
        self.assertEqual(self.rt.worker_capacity(), (1, 3))

    async def test_snapshot_restores_cap_for_followups_without_replaying_workers(self):
        first, second = self.submit(2, limit=1)
        legacy = self.rt.begin_batch("no limit")
        await self.drain()
        self.rt.flush_all_snapshots()
        self.rt = SuperAgentRuntime()
        self.assertIsNone(self.rt._batches[legacy.batch_id].max_parallel)
        self.assertEqual(self.rt._batches[first.batch_id].max_parallel, 1)
        self.assertEqual(self.rt.worker_capacity(), (0, 3))
        for run in (first, second):
            self.assertTrue(self.rt.followup_worker(run.worker_id, "resume")["ok"])
        await self.drain()
        self.assertEqual([self.rt._workers[w.worker_id].status for w in (first, second)], ["running", "queued"])

    async def test_large_cap_does_not_expand_global_limit(self):
        runs = self.submit(4, limit=16)
        await self.drain()
        self.assertEqual(self.start.call_count, 3)
        self.assertEqual(runs[-1].status, "queued")
        self.assertFalse(self.rt.batch_at_limit(runs[0].batch_id))

    def test_invalid_limits_rejected_but_legacy_or_bad_snapshots_still_load(self):
        self.assertIsNone(SuperAgentBatch.from_dict({"batchId": "legacy"}).max_parallel)
        for value in (True, False, 0, -1, 17, 1.0, "2"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.rt.begin_batch("bad", self.root, max_parallel=value)
                self.assertIsNone(SuperAgentBatch.from_dict({"maxParallel": value}).max_parallel)
        self.assertFalse(self.rt._batches)
