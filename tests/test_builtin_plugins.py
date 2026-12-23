"""Built-in plugins for the Web host: task-log, memory-extract, skill-saver, and the MCP bridges."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import builtin_plugins  # noqa: E402
import builtin_plugins_bridges as bridges  # noqa: E402
import config_store  # noqa: E402
import pix_web_server as server  # noqa: E402


def _settle(host: builtin_plugins.WebPluginHost, *, project: str, session_file: str, task: str,
            stop_reason: str = "stop", suppress: bool = False) -> dict:
    """Drive the same payload `_settle` emits (synchronously, no event loop needed)."""
    seen = []
    host.bus.on("agent_settled", lambda p: seen.append(p))
    payload = {"rt": None, "session_file": session_file, "project": project,
               "project_key": config_store._path_key(project) if project else "",
               "task": task, "stop_reason": stop_reason, "suppress_learning": suppress}
    host.bus.emit("agent_settled", payload)
    return seen[-1]


class TaskLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.base / "pix", PIX_CONFIG_FILE=self.base / "pix" / "config.json"))
        self.enterContext(patch.object(config_store, "get_market_native_enabled", return_value=True))
        self.host = builtin_plugins.WebPluginHost()
        builtin_plugins.setup_task_log(self.host)

    def test_appends_markdown_row_with_status_and_creates_header(self):
        proj = self.base / "repo"; proj.mkdir()
        (self.base / "pix").mkdir()
        _settle(self.host, project=str(proj), session_file="x.jsonl", task="  fix   the\nlogin bug  ")
        rows = (proj / "TASK_LOG.md").read_text(encoding="utf-8")
        self.assertTrue(rows.startswith("# 任务日志\n\n| 日期 | 任务 | 状态 |\n| --- | --- | --- |\n"))
        self.assertIn("| fix the login bug | ✓ 完成 |", rows)
        _settle(self.host, project=str(proj), session_file="x.jsonl", task="t2", stop_reason="aborted")
        _settle(self.host, project=str(proj), session_file="x.jsonl", task="t3", stop_reason="error")
        rows = (proj / "TASK_LOG.md").read_text(encoding="utf-8")
        self.assertIn("| t2 | ⏹ 停止 |", rows)
        self.assertIn("| t3 | ✗ 出错 |", rows)

    def test_skips_projectless_blank_task_and_disabled_plugin(self):
        _settle(self.host, project="__projectless__", session_file="x.jsonl", task="t")
        proj = self.base / "repo2"; proj.mkdir()
        _settle(self.host, project=str(proj), session_file="x.jsonl", task="   ")
        self.assertFalse((proj / "TASK_LOG.md").exists())
        self.assertFalse((self.base / "TASK_LOG.md").exists())
        with patch.object(config_store, "get_market_native_enabled", return_value=False):
            _settle(self.host, project=str(proj), session_file="x.jsonl", task="t")
        self.assertFalse((proj / "TASK_LOG.md").exists())


class MemoryExtractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(self.tmp)
        self.enterContext(patch.multiple(config_store, PIX_DIR=self.base / "pix", PIX_CONFIG_FILE=self.base / "pix" / "config.json"))
        (self.base / "pix").mkdir()
        self.host = builtin_plugins.WebPluginHost()
        builtin_plugins.setup_memory_extract(self.host)

    def test_gates_and_defers_one_job_per_session(self):
        sf = self.base / "s.jsonl"; sf.write_text("{}\n", encoding="utf-8")
        with patch.object(builtin_plugins, "MEM_EXTRACT_DELAY_S", 0.01), \
             patch.object(builtin_plugins.IncrementalMemoryExtractor, "run", return_value=(2, "提炼 2 条")) as run:
            # aborted / suppressed turns never learn
            _settle(self.host, project=str(self.base), session_file=str(sf), task="t", stop_reason="aborted")
            _settle(self.host, project=str(self.base), session_file=str(sf), task="t", suppress=True)
            self.assertEqual(self.host._memory_jobs, {})
            _settle(self.host, project=str(self.base), session_file=str(sf), task="t")
            job1 = self.host._memory_jobs[str(sf)]
            _settle(self.host, project=str(self.base), session_file=str(sf), task="t")
            job2 = self.host._memory_jobs[str(sf)]
            self.assertIsNot(job1[1], job2[1], "second settle replaces the pending job")
            self.assertTrue(job1[1].is_set(), "old job's token is cancelled")
            job2[0].join(2)
            self.assertEqual(run.call_count, 1)
        # The completed job deregistered itself; a disabled memory gate schedules nothing new.
        self.assertNotIn(str(sf), self.host._memory_jobs)
        config_store.set_project_memory_enabled(False)
        _settle(self.host, project=str(self.base), session_file=str(sf), task="t")
        self.assertNotIn(str(sf), self.host._memory_jobs)

    def test_extraction_off_does_not_schedule_or_run_pending_jobs(self):
        sf = self.base / "s.jsonl"
        sf.write_text("{}\n", encoding="utf-8")
        with patch.object(builtin_plugins, "MEM_EXTRACT_DELAY_S", 0), \
             patch.object(builtin_plugins.threading, "Thread") as thread, \
             patch.object(builtin_plugins.IncrementalMemoryExtractor, "run") as run:
            _settle(self.host, project=str(self.base), session_file=str(sf), task="t")
            launch = thread.call_args.kwargs["target"]
            config_store.set_memory_auto_extract(False)
            launch()
            run.assert_not_called()
            self.assertEqual(self.host._memory_jobs, {})
            thread.reset_mock()
            _settle(self.host, project=str(self.base), session_file=str(sf), task="t")
            thread.assert_not_called()
            self.assertTrue(config_store.get_project_memory_enabled())

    def test_extractor_does_not_commit_after_preference_is_disabled(self):
        import memory_store
        sf = self.base / "s.jsonl"
        msg = {"type": "message", "id": "e1", "message": {"role": "user", "content": "必须运行测试后才能发布"}}
        sf.write_text(json.dumps(msg) + "\n", encoding="utf-8")
        ex = builtin_plugins.IncrementalMemoryExtractor()

        def disable_during_analysis(*_args, **kwargs):
            self.assertTrue(kwargs["commit_guard"]())
            config_store.set_memory_auto_extract(False)
            self.assertFalse(kwargs["commit_guard"]())
            return 0, "记忆提炼失败: 来源已变化或已取消"

        with patch.object(memory_store, "extract_observations_from_messages", side_effect=disable_during_analysis) as extract:
            self.assertEqual(ex.run(str(sf), "proj", None)[0], 0)
            extract.assert_called_once()
            self.assertEqual(ex.watermarks, {})

    def test_extractor_reads_only_new_window_and_calls_memory_store(self):
        import memory_store
        sf = self.base / "s.jsonl"
        msgs = [{"type": "message", "id": f"e{i}", "message": {"role": "user", "content": f"msg {i}"} } for i in range(3)]
        sf.write_text("\n".join(json.dumps(m) for m in msgs) + "\n", encoding="utf-8")
        ex = builtin_plugins.IncrementalMemoryExtractor()
        with patch.object(memory_store, "extract_observations_from_messages", return_value=(1, "提炼 1 条")) as extract, \
             patch.object(builtin_plugins.sessions_store, "_FULL_MSGS_CACHE", {}):
            added, detail = ex.run(str(sf), "proj", None)
            self.assertEqual((added, detail), (1, "提炼 1 条"))
            self.assertEqual(extract.call_count, 1)
            # Unchanged snapshot → no second analysis.
            added2, detail2 = ex.run(str(sf), "proj", None)
            self.assertEqual((added2, detail2), (0, ""))
            self.assertEqual(extract.call_count, 1)
        # Empty project key must never become a global rule.
        self.assertEqual(ex.run(str(sf), "", None), (0, ""))


class SkillSaverTests(unittest.TestCase):
    def test_extract_skill_doc_from_fenced_or_bare_markdown(self):
        fenced = "```markdown\n---\nname: my-skill\ndescription: Does things\n---\n\n# Body\n```"
        self.assertEqual(builtin_plugins._extract_skill_doc(fenced), ("my-skill", "Does things", "# Body"))
        bare = "---\nname: bare\ndescription: d\n---\nbody"
        self.assertEqual(builtin_plugins._extract_skill_doc(bare), ("bare", "d", "body"))
        self.assertIsNone(builtin_plugins._extract_skill_doc("no front matter here"))


class BridgeProtocolTests(unittest.TestCase):
    def test_journal_is_at_most_once_and_fingerprint_matches_mcp(self):
        sys.path.insert(0, str(ROOT / "assets" / "mcp"))
        ctrl = Path(self.enterContext(tempfile.TemporaryDirectory()))
        journal = bridges._SuperAgentRequestJournal(ctrl)
        req = {"id": "r-1", "kind": "spawn", "name": "w", "task": "t", "taskKey": "k", "tasks": None}
        calls = []
        ack1 = journal.dispatch(req, "r-1", lambda: calls.append(1) or {"accepted": True, "workerId": "w1"})
        ack2 = journal.dispatch(req, "r-1", lambda: calls.append(2) or {"accepted": True})
        self.assertEqual(calls, [1], "execute runs once; replay returns the saved ack")
        self.assertEqual(ack1, ack2)
        conflict = journal.dispatch({**req, "task": "different"}, "r-1", lambda: {"accepted": True})
        self.assertEqual(conflict["errorCode"], "request_id_conflict")
        # Same fingerprint function as the MCP server so a receipt written by one side validates on the other.
        import importlib.util
        spec = importlib.util.spec_from_file_location("sa_mcp", ROOT / "assets" / "mcp" / "superagent_mcp_server.py")
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        self.assertEqual(mod._fingerprint(req), journal._dispatch.__code__ and json.loads(
            (journal.directory / f"{bridges.hashlib.sha256(b'r-1').hexdigest()}.claim.json").read_text())["fingerprint"])

    def test_crop_and_geometry_helpers_are_shared_with_pix(self):
        self.assertEqual(bridges.SUBAGENT_MAX_CONCURRENT, 4)
        self.assertEqual(bridges.POLL_INTERVAL_S, 2.5)


class SessionSettleEmitsToBusTests(unittest.IsolatedAsyncioTestCase):
    async def test_settle_feeds_plugins_only_for_genuine_user_turns(self):
        with tempfile.TemporaryDirectory() as td, patch.object(server.config_store, "get_lite_system_prompt", return_value=True), \
             patch.object(server.config_store, "get_subagents_enabled", return_value=False), \
             patch.object(server.memory_store, "memory_context_block", return_value=""), \
             patch.object(server.AsyncPiSession, "refresh_model_defaults", new=AsyncMock()):
            root = Path(td)
            seen = []
            host = builtin_plugins.WebPluginHost()
            host.bus.on("agent_settled", lambda p: seen.append(p))
            with patch.object(server, "_PLUGIN_HOST", host):
                s = server.AsyncPiSession(AsyncMock())
                s.project, s.session_file, s.cwd, s.online, s.no_session = "p", str(root / "s.jsonl"), td, True, False
                s._reader_task = asyncio.create_task(asyncio.sleep(3600))
                s._stderr_task = asyncio.create_task(asyncio.sleep(3600))
                async with s._event_lock:
                    await s._handle_record({"type": "agent_start"})
                    s.cur_task = "write the report"
                    await s._handle_record({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                                                "content": [{"type": "text", "text": "done"}]}})
                    await s._handle_record({"type": "agent_settled"})
                await asyncio.sleep(0.05)
                self.assertEqual(len(seen), 1)
                p = seen[0]
                self.assertEqual(p["task"], "write the report")
                self.assertEqual(p["stop_reason"], "stop")
                self.assertEqual(p["session_file"], str(root / "s.jsonl"))
                self.assertEqual(p["project_key"], config_store._path_key("p"))
                # A side (no-session) chat and a recovered settle never reach the plugins.
                s.no_session = True
                async with s._event_lock:
                    await s._handle_record({"type": "agent_start"})
                    await s._handle_record({"type": "agent_settled"})
                await asyncio.sleep(0.05)
                self.assertEqual(len(seen), 1)
                await s.stop()


class BridgeLifecycleTests(unittest.TestCase):
    def test_install_bridges_defers_task_until_event_loop_starts(self):
        import builtin_plugins_bridges as bridges

        host = builtin_plugins.WebPluginHost()
        # Synchronous call outside any running event loop (mirrors run_web_server -> create_web_app).
        bridges.install_bridges(host)
        self.assertIsNone(host.bridge_task)

        async def _run_on_loop():
            bridges.start_bridges(host)
            self.assertIsNotNone(host.bridge_task)
            first = host.bridge_task
            bridges.start_bridges(host)  # idempotent
            self.assertIs(host.bridge_task, first)
            host.closing = True
            first.cancel()
            try:
                await first
            except asyncio.CancelledError:
                pass

        asyncio.run(_run_on_loop())


if __name__ == "__main__":
    unittest.main()
