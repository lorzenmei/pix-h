"""Offline Pi event fixtures: no process, credentials, network or model calls."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import superagent_core
from superagent_core import WorkerSpec
from superagent_runtime import SuperAgentRuntime


def assistant(usage, text='TASK_COMPLETE: done', **fields):
    return {'role': 'assistant', 'content': [{'type': 'text', 'text': text}],
            'usage': usage, 'stopReason': 'stop', **fields}


class WorkerMetricsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch('superagent_runtime.ctrl_dir', return_value=self.root))
        stack.enter_context(patch.multiple(
            config_store, get_execution_resource_settings=lambda: {'superagent_max_workers': 4},
            get_superagent_paused=lambda: False, set_superagent_paused=lambda _: None,
            get_superagent_role_models=lambda: {},
        ))
        stack.enter_context(patch('superagent_runtime.resolve_pi_argv', return_value=['fixture']))
        stack.enter_context(patch('superagent_runtime.PiRpcClient', side_effect=AssertionError('no Pi')))
        stack.enter_context(patch.object(SuperAgentRuntime, '_start_worker', autospec=True))
        stack.enter_context(patch.object(SuperAgentRuntime, '_schedule_dispatch', autospec=True))
        self.now = 0.0
        stack.enter_context(patch.object(superagent_core, 'time', SimpleNamespace(
            monotonic=lambda: self.now, time=time.time)))
        self.rt = SuperAgentRuntime()
        self.run_spec = WorkerSpec('w', 'docs', 'task')
        self.rt._workers['w'] = self.run_spec

    def emit(self, kind, **data):
        self.rt._on_worker_event(self.run_spec, dict(type=kind, **data))

    def metrics(self):
        return self.rt.worker_metrics(self.run_spec)

    def restart(self):
        self.rt = SuperAgentRuntime()
        self.run_spec = self.rt._workers['w']

    async def test_unknown_invalid_and_explicit_zero(self):
        self.assertEqual(self.metrics(), {'usage': None, 'elapsedSeconds': None})
        legacy = WorkerSpec.from_dict({'startedAt': 2, 'executionFinishedAt': 9, 'status': 'done'})
        self.assertEqual(self.rt.worker_metrics(legacy), self.metrics())
        for bad in (None, -1, '4', True, float('inf'), float('nan')):
            invalid = WorkerSpec.from_dict({'elapsedSeconds': bad, 'usage': {'input': bad}})
            self.assertEqual(self.rt.worker_metrics(invalid), self.metrics())
        self.emit('message_end', message=assistant(None))
        self.emit('message_end', message=assistant({'input': -1, 'output': 2.3, 'cacheWrite': True, 'cost': 5}))
        self.assertIsNone(self.metrics()['usage'])
        self.emit('agent_start')
        self.emit('message_end', message=assistant({'output': 0, 'cacheRead': 0, 'cost': {'total': 0}}))
        self.emit('agent_settled')
        self.restart()
        self.assertEqual(self.metrics(), {'usage': {'output': 0, 'cacheRead': 0}, 'elapsedSeconds': 0})

    async def test_final_messages_once_and_only_reported_fields(self):
        first = assistant({'input': 11, 'output': 4, 'cacheRead': 2, 'cacheWrite': 0, 'totalTokens': 19},
                          text='', stopReason='toolUse', timestamp=1)
        last = assistant({'input': 5, 'output': 2, 'cacheRead': 0, 'cacheWrite': 1, 'totalTokens': 7},
                         responseId='second')
        self.emit('turn_start')
        self.emit('message_update', message=first)
        self.emit('message_end', message=dict(first, role='toolResult'))
        self.emit('message_end', message=dict(first, role='user'))
        self.assertIsNone(self.metrics()['usage'])
        self.emit('message_end', message=first)
        self.emit('turn_end', message=first)
        self.emit('turn_start')
        self.emit('message_end', message=first.copy())
        self.emit('message_end', message=last)
        self.emit('agent_end', messages=[dict(first, id='persisted-1'), last])
        self.emit('agent_settled', message=last)
        expected = {'input': 16, 'output': 6, 'cacheRead': 2, 'cacheWrite': 1, 'totalTokens': 26}
        self.metrics()['usage']['output'] = 999
        self.assertEqual(self.metrics()['usage'], expected)
        self.restart()
        self.assertEqual(self.metrics()['usage'], expected)

    async def test_anonymous_message_replay_and_distinct_turns(self):
        msg = assistant({'input': 4, 'output': 3})
        for _ in range(2):
            self.emit('turn_start')
            self.emit('message_end', message=msg)
            self.emit('message_end', message=msg.copy())
        self.emit('agent_end', messages=[dict(msg, id='saved-1'), dict(msg, id='saved-2')])
        self.emit('agent_settled', message=msg)
        self.assertEqual(self.metrics()['usage'], {'input': 8, 'output': 6})

    async def test_snapshot_only_usage_is_not_repeated_at_settlement(self):
        messages = [assistant({'input': 8}, id='a'), assistant({'cacheRead': 1}, id='b')]
        self.emit('agent_end', messages=messages)
        self.emit('agent_settled', messages=messages)
        self.assertEqual(self.metrics()['usage'], {'input': 8, 'cacheRead': 1})

    async def test_phase_clock_excludes_local_waits_but_counts_running_turns_during_dispatch_pause(self):
        w = self.run_spec
        self.rt._set_phase(w, 'preparing_workspace')
        self.now = 10
        self.assertIsNone(self.metrics()['elapsedSeconds'])
        self.rt._start_reserved_worker(w)
        self.now = 12
        self.emit('request_admission_wait', request_id='q')
        self.now = 32
        self.emit('request_admission_granted', request_id='q')
        self.now = 35
        self.emit('tool_execution_start', toolCallId='t', toolName='read')
        self.now = 36
        self.emit('approval_request')
        self.now = 46
        self.assertEqual(self.metrics()['elapsedSeconds'], 6)
        self.emit('approval_response')
        self.now = 48
        self.emit('tool_execution_end', toolCallId='t')
        self.rt.set_paused(True)
        self.now = 68
        self.emit('message_update', assistantMessageEvent={'type': 'text_delta'})
        self.assertEqual(self.metrics()['elapsedSeconds'], 28)
        self.rt.set_paused(False)
        self.now = 69
        self.emit('auto_retry_start')
        self.now = 99
        self.emit('auto_retry_end', success=True)
        self.now = 100.5
        self.emit('agent_end', message=assistant({'totalTokens': 10}))
        self.now = 150
        self.emit('agent_settled')
        self.assertEqual(self.metrics(), {'usage': {'totalTokens': 10}, 'elapsedSeconds': 30.5})

    async def test_answer_restart_followup_and_repair_accumulate_without_queue(self):
        self.emit('agent_start')
        self.now = 3
        self.emit('message_end', message=assistant({'input': 1}, 'TASK_NEED_INPUT: which?', id='a'))
        self.emit('agent_settled')
        self.assertEqual(self.run_spec.status, 'awaiting_answer')
        self.now = 50
        self.restart()
        self.rt.set_paused(True)
        self.assertTrue(self.rt.followup_worker('w', 'first')['ok'])
        self.assertEqual(self.run_spec.status, 'queued')
        self.now = 100
        self.assertEqual(self.metrics()['elapsedSeconds'], 3)
        self.rt.set_paused(False)
        self.rt._dispatch_queued()
        self.assertEqual(self.run_spec.status, 'running')
        self.run_spec.plan['acceptance'] = ['pytest']
        self.now = 104
        self.emit('message_end', message=assistant({'input': 2}, id='a'))
        self.rt.set_paused(True)
        self.emit('agent_settled')
        self.assertEqual(self.run_spec.repair_attempts, 1)
        self.assertEqual(self.run_spec.status, 'queued')
        self.now = 200
        self.rt.set_paused(False)
        self.rt._dispatch_queued()
        self.now = 202
        self.emit('message_end', message=assistant({'input': 3}, id='a'))
        self.emit('agent_settled')
        self.restart()
        self.assertEqual(self.metrics(), {'usage': {'input': 6}, 'elapsedSeconds': 9})

    async def test_isolated_merge_does_not_extend_execution(self):
        self.rt._workspaces['w'] = object()
        self.emit('agent_start')
        self.now = 4
        with patch.object(self.rt, '_dispatch_queued'):
            self.emit('agent_settled', message=assistant({'output': 1}))
        self.assertEqual(self.run_spec.phase, 'merge_pending')
        self.now = 30
        self.rt._set_phase(self.run_spec, 'merging')
        self.now = 70
        self.run_spec.status = 'done'
        self.rt._finalize_worker_terminal(self.run_spec, workspace_finalized=True)
        self.assertEqual(self.metrics()['elapsedSeconds'], 4)

    async def test_orphan_retains_only_last_checkpoint_and_reuse_resets(self):
        self.emit('agent_start')
        self.now = 6
        self.emit('message_end', message=assistant({'totalTokens': 5}, text='', stopReason='toolUse'))
        snap = json.loads((self.root / 'worker-w.json').read_text(encoding='utf-8'))
        self.assertEqual(snap['elapsedSeconds'], 6)
        self.assertEqual(snap['usage'], {'totalTokens': 5})
        self.now = 999
        self.restart()
        self.assertEqual(self.run_spec.status, 'aborted')
        self.assertEqual(self.metrics(), {'usage': {'totalTokens': 5}, 'elapsedSeconds': 6})
        self.rt.set_paused(True)
        result = self.rt.spawn_worker('docs', 'new task', str(self.root))
        self.assertTrue(result['reused'])
        self.assertEqual(self.metrics(), {'usage': None, 'elapsedSeconds': None})

    async def test_exit_and_user_abort_stop_live_execution(self):
        self.emit('agent_start')
        self.now = 1
        self.emit('message_end', message=assistant({'cacheWrite': 0}, stopReason='toolUse'))
        self.now = 4
        self.rt._on_worker_exit(self.run_spec, 1, 'fixture exit')
        self.now = 50
        self.assertEqual(self.metrics(), {'usage': {'cacheWrite': 0}, 'elapsedSeconds': 4})
        self.assertTrue(self.rt.followup_worker('w', 'retry')['ok'])
        self.now = 52
        self.rt.abort_worker('w')
        self.now = 100
        self.emit('message_end', message=assistant({'input': 200}))
        self.assertEqual(self.metrics(), {'usage': {'cacheWrite': 0}, 'elapsedSeconds': 6})

    async def test_kill_checkpoints_active_clock_once(self):
        self.emit('agent_start')
        self.now = 2
        self.rt.flush_all_snapshots()
        self.now = 5
        self.assertEqual(self.rt.kill_all(), 1)
        self.now = 300
        self.restart()
        self.assertEqual(self.metrics()['elapsedSeconds'], 5)


if __name__ == '__main__':
    unittest.main()
