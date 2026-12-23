"""Manual compaction uses the same Pi process across views and socket reconnects."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import context_compactions
import pix_web_server
from conversation_hub import ConversationHub


class ContextCompactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_switch_reconnect_failure_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chats = {}
            sent = asyncio.Queue()
            aborts = asyncio.Queue()
            original = pix_web_server.AsyncPiSession

            class Session(original):
                async def start(self, project, session_file, **_):
                    self.project, self.session_file, self.online = project, session_file, True
                    self.stopped = 0
                    self.commands = []
                    chats[session_file] = self

                    def write(line):
                        command = json.loads(line)
                        self.commands.append(command)
                        if command['type'] == 'compact':
                            sent.put_nowait((self, command['id']))
                        elif command['type'] == 'abort':
                            aborts.put_nowait((self, command['id']))

                    async def drain():
                        pass

                    self._proc = SimpleNamespace(returncode=None, stdin=SimpleNamespace(write=write, drain=drain))
                    return True, ''

                async def stop(self, **_):
                    self.online = False
                    self.stopped += 1

            buffered = {}

            async def receive(ws, kind, match=lambda p: True):
                inbox = buffered.setdefault(ws, [])
                for i, pkt in enumerate(inbox):
                    if pkt.get('type') == kind and match(pkt):
                        return inbox.pop(i)
                async with asyncio.timeout(5):
                    while True:
                        pkt = await ws.receive_json()
                        if pkt.get('type') == kind and match(pkt):
                            return pkt
                        inbox.append(pkt)

            async def select(ws, file, view):
                await ws.send_json({'type': 'connect', 'project': '__projectless__', 'sessionFile': file, 'view': view})
                return await receive(ws, 'connected', lambda p: p['view'] == view)

            def job(pkt):
                return next((j for j in pkt['jobs'] if j['sessionFile'] == first), None)

            first, second = (str(root / f'{i}.jsonl') for i in (1, 2))
            with patch.multiple(config_store, PIX_DIR=root, PI_AGENT_DIR=root, PIX_CONFIG_FILE=root / 'config.json',
                                IS_TEST_MODE=True, create=True), patch.object(pix_web_server, 'AsyncPiSession', Session):
                app = pix_web_server.create_web_app(plugins_root=root / 'plugins')
                async with TestClient(TestServer(app)) as client:
                    ws = await client.ws_connect('/ws')
                    await select(ws, first, 1)
                    await ws.send_json({'type': 'compact', 'view': 1})
                    await ws.send_json({'type': 'connect', 'project': '__projectless__', 'sessionFile': second, 'view': 2})
                    session, rid = await asyncio.wait_for(sent.get(), 5)
                    running = await receive(ws, 'context_compactions', lambda p: job(p) and job(p)['status'] == 'running')
                    self.assertTrue((await receive(ws, 'connected', lambda p: p['view'] == 2))['ok'])
                    self.assertFalse(session.running, 'manual compaction is not a chat turn')
                    self.assertEqual(session.stopped, 0)
                    await ws.close()

                    async with client.ws_connect('/ws') as new:
                        await select(new, second, 3)
                        await new.send_json({'type': 'get_compactions', 'view': 3})
                        self.assertEqual(job(await receive(new, 'context_compactions'))['id'], job(running)['id'])
                        await select(new, first, 4)
                        self.assertIs(chats[first], session, 'the original Pi process must be adopted')
                        await new.send_json({'type': 'compact', 'view': 4})
                        await receive(new, 'compact_rejected')
                        await new.send_json({'type': 'prompt', 'text': 'do not send', 'view': 4})
                        self.assertEqual((await receive(new, 'prompt_error'))['code'], 'compact_busy')
                        self.assertTrue(sent.empty())
                        await session._handle_record({'type': 'response', 'command': 'compact', 'id': rid, 'success': False, 'error': 'fixture failure'})
                        failed = job(await receive(new, 'context_compactions', lambda p: job(p)['status'] == 'failed'))
                        self.assertEqual(failed['error'], 'fixture failure')
                        await new.send_json({'type': 'compact', 'view': 4})
                        _, retry = await asyncio.wait_for(sent.get(), 5)
                        await select(new, second, 5)
                        await session._handle_record({'type': 'response', 'command': 'compact', 'id': retry, 'success': True})
                        done = job(await receive(new, 'context_compactions', lambda p: job(p)['status'] == 'done'))
                        self.assertNotEqual(done['id'], failed['id'])
                        self.assertFalse(session.manual_compacting)
                        self.assertTrue(all(cmd['type'] != 'prompt' for cmd in session.commands))
                        async with asyncio.timeout(2):
                            while not session.stopped:
                                await asyncio.sleep(0.01)

                        # Cancel a different session's active job while keeping view 7 on the second chat.
                        await select(new, first, 6)
                        await new.send_json({'type': 'compact', 'view': 6})
                        source, compact_rid = await asyncio.wait_for(sent.get(), 5)
                        await source._handle_record({'type': 'compaction_start', 'reason': 'manual'})
                        active = job(await receive(new, 'context_compactions', lambda p: job(p)
                                                   and job(p)['status'] == 'running' and job(p)['id'] != done['id']))
                        await select(new, second, 7)
                        packet = {'type': 'cancel_compaction', 'jobId': active['id'],
                                  'sessionFile': first, 'project': '__projectless__'}
                        await new.send_json({**packet, 'jobId': done['id']})
                        await receive(new, 'compact_cancel_rejected')
                        self.assertTrue(aborts.empty())
                        await new.send_json(packet)
                        stopped, abort_rid = await asyncio.wait_for(aborts.get(), 5)
                        self.assertIs(stopped, source)
                        await source._handle_record({'type': 'response', 'command': 'abort',
                                                      'id': abort_rid, 'success': True})
                        await source._handle_record({'type': 'compaction_end', 'reason': 'manual', 'aborted': True})
                        await source._handle_record({'type': 'response', 'command': 'compact',
                                                      'id': compact_rid, 'success': False, 'error': 'Aborted'})
                        cancelled = job(await receive(new, 'context_compactions',
                                                      lambda p: job(p) and job(p)['status'] == 'cancelled'))
                        self.assertEqual(cancelled['id'], active['id'])
                        self.assertTrue(chats[second].online)
                self.assertFalse(ConversationHub._adoptable)


class _CompactionProcess:
    def __init__(self):
        self.returncode = None
        self.commands = []
        self.compacts = asyncio.Queue()
        self.aborts = asyncio.Queue()
        self.terminated = asyncio.Event()
        self.exited = asyncio.Event()
        self.stdin = SimpleNamespace(write=self.write, drain=self.drain, close=lambda: None)

    def write(self, line):
        command = json.loads(line)
        self.commands.append(command)
        if command['type'] == 'compact':
            self.compacts.put_nowait(command['id'])
        elif command['type'] == 'abort':
            self.aborts.put_nowait(command['id'])

    async def drain(self):
        pass

    def terminate(self):
        self.terminated.set()

    def finish(self):
        self.returncode = -1
        self.exited.set()

    kill = finish

    async def wait(self):
        await self.exited.wait()
        return self.returncode


class CompactionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = str(Path(tmp.name) / 'chat.jsonl')
        self.other = str(Path(tmp.name) / 'other.jsonl')
        self.hubs = set()
        self.processes = []
        self.packets = []
        self.compactions = context_compactions.ContextCompactions(self.hubs)
        self.addAsyncCleanup(self._cleanup)
        title = patch.object(config_store, 'get_session_name', return_value='Fixture')
        title.start()
        self.addCleanup(title.stop)

    def _new_process(self):
        proc = _CompactionProcess()
        self.processes.append(proc)
        return proc

    def _hub(self):
        new_process = self._new_process

        class Session(pix_web_server.AsyncPiSession):
            async def start(self, project, session_file, **_):
                self.project, self.session_file, self.online = project, session_file, True
                self._proc = new_process()
                return True, ''

        async def send(packet):
            self.packets.append(packet)

        busy = self.compactions.blocks_session
        hub = ConversationHub(send, lambda sender: Session(sender, compaction_busy=busy), compaction_busy=busy)
        self.hubs.add(hub)
        return hub

    async def _cleanup(self):
        for proc in self.processes:
            proc.finish()
        await self.compactions.close()
        for hub in self.hubs:
            await hub.close(keep_running=False)

    async def _select(self, hub, file=None):
        return await hub.select(config_store.PROJECTLESS_KEY, file or self.file, False)

    async def _start(self, hub, session):
        await self.compactions.start(hub, session)
        return next(iter(self.compactions.tasks))

    def _current_job(self):
        job, = self.compactions.snapshot()['jobs']
        return job

    def _cancel_packet(self):
        job = self._current_job()
        return {'jobId': job['id'], 'sessionFile': job['sessionFile'], 'project': job['project']}

    async def _native_start(self, session):
        await session._handle_record({'type': 'compaction_start', 'reason': 'manual'})

    async def test_slow_compaction_survives_a_301_second_queue(self):
        hub = self._hub()
        session = await self._select(hub)
        proc = session._proc
        task = await self._start(hub, session)
        rid = await asyncio.wait_for(proc.compacts.get(), 2)
        await self._native_start(session)

        async def phase(value):
            await session._handle_record({'type': 'extension_ui_request', 'method': 'setStatus',
                                          'statusKey': 'pix-manual-compact', 'statusText': value})
            self.assertEqual(self._current_job()['phase'], value)

        await phase('queued')
        loop = asyncio.get_running_loop()
        clock, debug = loop.time, loop.get_debug()
        loop.set_debug(False)  # asyncio's slow callback check also uses the simulated clock
        try:
            with patch.object(loop, 'time', side_effect=lambda: clock() + 301):
                for _ in range(4):
                    await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertFalse(proc.terminated.is_set())
                self.assertTrue(self.compactions.running(session))
        finally:
            loop.set_debug(debug)
        await phase('summarizing')
        await session._handle_record({'type': 'summarization_retry_scheduled', 'attempt': 1, 'maxAttempts': 2, 'delayMs': 500})
        self.assertEqual((self._current_job()['phase'], self._current_job()['retryDelayMs']), ('retrying', 500))
        await phase('saving')
        self.assertEqual([p for p in self.packets if p.get('event', {}).get('method') == 'setStatus'], [])
        await session._handle_record({'type': 'response', 'command': 'compact', 'id': rid, 'success': True})
        await asyncio.wait_for(task, 2)
        self.assertEqual(self._current_job()['status'], 'done')
        self.assertTrue(session.online)

    async def test_pre_dispatch_cancel_never_calls_pi(self):
        hub = self._hub()
        session = await self._select(hub)
        task = await self._start(hub, session)
        self.assertTrue(self.compactions.cancel(self._cancel_packet()))
        await asyncio.wait_for(task, 2)
        self.assertEqual(self._current_job()['status'], 'cancelled')
        self.assertFalse(session._proc.commands)
        self.assertTrue(session.online)

    async def test_blocked_card_delivery_does_not_delay_rpc(self):
        hub = self._hub()
        session = await self._select(hub)
        blocking = asyncio.Event()

        async def sink(_):
            await blocking.wait()

        self.compactions.sinks.add(sink)
        task = await self._start(hub, session)
        rid = await asyncio.wait_for(session._proc.compacts.get(), .5)
        await session._handle_record({'type': 'response', 'command': 'compact', 'id': rid, 'success': True})
        await asyncio.wait_for(task, .5)
        self.assertEqual(self._current_job()['status'], 'done')
        self.assertFalse(self.compactions.running(session))
        blocking.set()

    async def test_native_cancel_waits_for_both_replies_and_keeps_session_online(self):
        hub = self._hub()
        session = await self._select(hub)
        proc = session._proc
        task = await self._start(hub, session)
        rid = await asyncio.wait_for(proc.compacts.get(), 2)
        args = self._cancel_packet()
        self.assertFalse(self.compactions.cancel({**args, 'jobId': 'stale'}))
        self.assertFalse(self.compactions.cancel({**args, 'project': 'other'}))
        await self._native_start(session)
        self.assertTrue(self.compactions.cancel(args))
        self.assertTrue(self.compactions.cancel(args))
        abort = await asyncio.wait_for(proc.aborts.get(), 2)
        await session._handle_record({'type': 'response', 'command': 'abort', 'id': abort, 'success': True})
        self.assertEqual(self._current_job()['phase'], 'cancelling')
        self.assertTrue(self.compactions.running(session))
        self.assertIsNone(await session.send_cmd({'type': 'prompt', 'message': 'too soon'}))
        await session._handle_record({'type': 'compaction_end', 'reason': 'manual', 'aborted': True})
        await session._handle_record({'type': 'response', 'command': 'compact', 'id': rid,
                                      'success': False, 'error': 'aborted by fixture'})
        await asyncio.wait_for(task, 2)
        self.assertEqual(self._current_job()['status'], 'cancelled')
        self.assertFalse(self.compactions.cancel(args))
        self.assertFalse(proc.terminated.is_set())
        self.assertIsNotNone(await session.send_cmd({'type': 'prompt', 'message': 'still online'}))

    async def test_compaction_cannot_start_while_a_peer_is_writing_the_same_session(self):
        owner = self._hub()
        session = await self._select(owner)
        other = self._hub()
        peer = await other.select(config_store.PROJECTLESS_KEY, self.file, False, allow_adopt=False)
        other.pending.add(peer)  # e.g. a scheduled prompt dispatched but not yet echoed by Pi
        await self.compactions.start(owner, session)
        self.assertEqual(self.packets[-1]['type'], 'compact_rejected')
        self.assertFalse(self.compactions.tasks)
        self.assertFalse(session.manual_compacting)

    async def test_unanswered_cancel_terminates_adopted_engine_before_unlocking(self):
        first_hub = self._hub()
        session = await self._select(first_hub)
        proc = session._proc
        other = await self._select(self._hub(), self.other)
        with patch.object(context_compactions, '_CANCEL_GRACE_S', 0.15):
            job = await self._start(first_hub, session)
            rid = await asyncio.wait_for(proc.compacts.get(), 2)
            await first_hub.close()
            self.hubs.remove(first_hub)
            owner = self._hub()
            self.assertIs(await self._select(owner), session)
            await self._native_start(session)
            self.assertTrue(self.compactions.cancel(self._cancel_packet()))
            await asyncio.wait_for(proc.aborts.get(), 2)
            await asyncio.wait_for(proc.terminated.wait(), 2)
            self.assertTrue(self.compactions.running(session))
            self.assertTrue(session.manual_compacting)
            self.assertIsNone(await session.send_cmd({'type': 'prompt', 'message': 'blocked'}))
            await self.compactions.start(owner, session)
            self.assertEqual(self.packets[-1]['type'], 'compact_rejected')
            self.assertNotIn(rid, session._replies)
            await session._handle_record({'type': 'response', 'command': 'compact', 'id': rid, 'success': True})
            self.assertTrue(self.compactions.running(session), 'a late reply cannot undo the forced teardown')
            proc.finish()
            await asyncio.wait_for(job, 2)

        self.assertFalse(self.compactions.running(session))
        self.assertFalse(session.manual_compacting)
        result, = self.compactions.snapshot()['jobs']
        self.assertEqual(result['status'], 'cancelled')
        self.assertTrue(other.online)
        self.assertFalse(other._proc.terminated.is_set())

        replacement = await self._select(owner)
        self.assertIsNot(replacement, session)
        retry = await self._start(owner, replacement)
        rid = await asyncio.wait_for(replacement._proc.compacts.get(), 2)
        await replacement._handle_record({'type': 'response', 'command': 'compact', 'id': rid, 'success': True})
        await asyncio.wait_for(retry, 2)
        result, = self.compactions.snapshot()['jobs']
        self.assertEqual(result['status'], 'done')

    async def test_cancel_does_not_stop_replacement_process(self):
        hub = self._hub()
        session = await self._select(hub)
        original = session._proc
        with patch.object(context_compactions, '_CANCEL_GRACE_S', 0.1):
            job = await self._start(hub, session)
            await asyncio.wait_for(original.compacts.get(), 2)
            await self._native_start(session)
            self.assertTrue(self.compactions.cancel(self._cancel_packet()))
            replacement = session._proc = self._new_process()
            original.finish()
            await self._select(hub, self.other)
            await asyncio.wait_for(job, 2)
        self.assertTrue(session.online)
        self.assertIs(session._proc, replacement)
        self.assertFalse(replacement.terminated.is_set())
        self.assertTrue(replacement.aborts.empty())
        self.assertIsNotNone(await session.send_cmd({'type': 'prompt', 'message': 'replacement'}))

    async def test_shutdown_stops_unanswered_rpc_and_unreserves_never_started_job(self):
        hub = self._hub()
        session = await self._select(hub)
        proc = session._proc
        await self._start(hub, session)
        rid = await asyncio.wait_for(proc.compacts.get(), 2)

        other_hub = self._hub()
        other = await self._select(other_hub, self.other)
        # Create and cancel the next job before its coroutine gets a chance to run.
        async def shutdown():
            await self.compactions.start(other_hub, other)
            await self.compactions.close()

        closing = asyncio.create_task(shutdown())
        await asyncio.wait_for(proc.terminated.wait(), 2)
        self.assertFalse(closing.done())
        self.assertTrue(session.manual_compacting)
        self.assertNotIn(rid, session._replies)
        proc.finish()
        await asyncio.wait_for(closing, 2)
        self.assertFalse(session.manual_compacting)
        self.assertFalse(other.manual_compacting)
        self.assertTrue(other._proc.compacts.empty())
        self.assertFalse(self.compactions.snapshot()['jobs'])

    async def test_shutdown_during_forced_cancel_does_not_interrupt_stop(self):
        hub = self._hub()
        session = await self._select(hub)
        proc = session._proc
        with patch.object(context_compactions, '_CANCEL_GRACE_S', 0.05):
            await self._start(hub, session)
            await asyncio.wait_for(proc.compacts.get(), 2)
            await self._native_start(session)
            self.assertTrue(self.compactions.cancel(self._cancel_packet()))
            await asyncio.wait_for(proc.terminated.wait(), 2)
            closing = asyncio.create_task(self.compactions.close())
            await asyncio.sleep(0)
            self.assertFalse(closing.done())
            self.assertTrue(self.compactions.running(session))
            proc.finish()
            await asyncio.wait_for(closing, 2)
        self.assertIsNone(session._proc)
        self.assertFalse(session.manual_compacting)
        self.assertFalse(self.compactions.running(session))

    async def test_unconfirmed_exit_fails_closed_until_process_exits(self):
        hub = self._hub()
        session = await self._select(hub)
        proc = session._proc
        existing_hub = self._hub()
        existing = await existing_hub.select(config_store.PROJECTLESS_KEY, self.file, False, allow_adopt=False)

        async def stop(**_):
            # Simulate stop() returning after sending a kill signal but before observing exit.
            session._proc = None

        with patch.object(session, 'stop', stop), patch.multiple(
                context_compactions, _CANCEL_GRACE_S=0.05, _PROCESS_EXIT_TIMEOUT_S=0.05):
            job = await self._start(hub, session)
            await asyncio.wait_for(proc.compacts.get(), 2)
            await self._native_start(session)
            self.assertTrue(self.compactions.cancel(self._cancel_packet()))
            await asyncio.wait_for(job, 2)
        result, = self.compactions.snapshot()['jobs']
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(session.online)
        self.assertTrue(session.manual_compacting)
        count = len(self.processes)
        fresh_hub = self._hub()
        await fresh_hub.select(config_store.PROJECTLESS_KEY, self.file, False, allow_adopt=False)
        self.assertEqual((self.packets[-1]['type'], self.packets[-1]['ok']), ('connected', False))
        self.assertEqual(len(self.processes), count, 'must not open the journal in a new Pi yet')
        self.assertIsNone(await existing.send_cmd({'type': 'prompt', 'message': 'also blocked'}))
        self.assertFalse(existing._proc.commands)
        proc.finish()
        replacement = await fresh_hub.select(config_store.PROJECTLESS_KEY, self.file, False, allow_adopt=False)
        self.assertTrue(replacement.online)
        self.assertFalse(self.compactions.running(replacement))
        self.assertFalse(session.manual_compacting)
