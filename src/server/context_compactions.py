"""Manual compaction jobs survive view and socket changes; results have a session identity."""
import asyncio
from dataclasses import dataclass, field
import logging
import os
import time
import uuid

import config_store
from conversation_hub import ConversationHub
from i18n import L

log = logging.getLogger(__name__)

_CANCEL_GRACE_S = 10.0  # starts only on explicit cancellation, never on overall job age
_CANCEL_START_GRACE_S = 0.5  # older Pi may not emit the native start event
_PROCESS_EXIT_TIMEOUT_S = 2.0
_PROGRESS_KEY = 'pix-manual-compact'


def compaction_progress_phase(record):
    if (record.get('type') == 'extension_ui_request' and record.get('method') == 'setStatus'
            and record.get('statusKey') == _PROGRESS_KEY):
        phase = record.get('statusText')
        return phase if isinstance(phase, str) else ''
    return None


@dataclass
class _Job:
    session: object
    proc: object
    payload: dict
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    issued: bool = False
    aborted: bool = False
    phase_at: float = field(default_factory=time.monotonic)
    phase_ms: dict = field(default_factory=dict)


class ContextCompactions:
    def __init__(self, hubs):
        self.hubs = hubs
        self.sinks = set()
        self.active = {}
        self.recent = {}
        self._retiring = {}
        self.tasks = set()
        self.revision = 0
        self._publisher = None
        self._closed = False

    @staticmethod
    def _key(session):
        return os.path.normcase(os.path.normpath(session.session_file or ''))

    def running(self, session):
        return self.blocks_session(session.session_file)

    def blocks_session(self, session_file):
        # A failed job may still own its journal until the old Pi process exits.
        if not session_file:
            return False
        key = os.path.normcase(os.path.normpath(session_file))
        if retired := self._retiring.get(key):
            old_session, proc = retired
            if proc.returncode is None:
                return True
            self._retiring.pop(key)
            old_session.manual_compacting = False
        return key in self.active

    def snapshot(self):
        return {'type': 'context_compactions', 'revision': self.revision,
                'jobs': [*(dict(job.payload) for job in self.active.values()), *self.recent.values()]}

    def _changed(self):
        self.revision += 1
        if not self._closed and (self._publisher is None or self._publisher.done()):
            self._publisher = asyncio.create_task(self._publish())

    async def _publish(self):
        sent = -1
        while sent != self.revision and not self._closed:
            packet = self.snapshot()
            sent = packet['revision']
            # WebSocket delivery must not delay dispatch, cancel or journal release.
            await asyncio.gather(*(asyncio.wait_for(sink(packet), 2) for sink in self.sinks), return_exceptions=True)

    @staticmethod
    def _record_phase_time(job):
        now = time.monotonic()
        phase = job.payload['phase']
        job.phase_ms[phase] = job.phase_ms.get(phase, 0) + round((now - job.phase_at) * 1000)
        job.phase_at = now

    def _set_phase(self, job, phase, **extra):
        if job.payload['phase'] == phase and all(job.payload.get(k) == v for k, v in extra.items()):
            return
        self._record_phase_time(job)
        for key in ('retryAttempt', 'maxRetryAttempts', 'retryDelayMs'):
            job.payload.pop(key, None)
        job.payload.update(phase=phase, **extra)
        self._changed()

    async def start(self, hub, session):
        key = self._key(session)
        if not session.session_file:
            reason = L('当前对话还没有可压缩的历史。')
        elif self.running(session):
            reason = L('这段对话正在压缩上下文。')
        elif not hub.can_compact(session) or any(
            peer is not session and self._key(peer) == key and
            (peer.running or peer in owner.pending or peer in owner.preparing or owner._queue_jobs.get(peer))
            for owner in self.hubs for peer in owner.sessions
        ):
            reason = L('请等当前对话空闲且排期清空后再压缩。')
        else:
            title = config_store.get_session_name(session.session_file)
            job = _Job(session, session._proc, {
                'id': uuid.uuid4().hex, 'project': session.project, 'sessionFile': session.session_file,
                'title': str(title or '')[:160], 'status': 'running', 'phase': 'preparing',
                'startedAt': int(time.time() * 1000),
            })
            self.recent.pop(key, None)
            self.active[key] = job
            # Reserve synchronously, before the websocket loop can select a different conversation.
            session.manual_compacting = True
            self._changed()
            started = False

            async def run():
                nonlocal started
                started = True
                await self._run(key, job)

            def finished(task):
                self.tasks.discard(task)
                if not started:  # shutdown cancelled the task before it could enter its finally block
                    self.active.pop(key, None)
                    session.manual_compacting = False
                    self._changed()

            task = asyncio.create_task(run())
            self.tasks.add(task)
            task.add_done_callback(finished)
            return
        await hub.send_scoped({'type': 'compact_rejected', 'sessionFile': session.session_file, 'error': reason})

    def cancel(self, data):
        file = data.get('sessionFile')
        if not isinstance(file, str) or not 0 < len(file) <= 32768:
            return False
        job = self.active.get(os.path.normcase(os.path.normpath(file)))
        if not job or (data.get('jobId'), data.get('project'), file) != (
            job.payload['id'], job.payload['project'], job.payload['sessionFile']
        ):
            return False
        if not job.cancel.is_set():
            job.cancel.set()
            self._set_phase(job, 'cancelling')
        return True

    def _observe(self, job, record):
        if not job.issued or job.session._proc is not job.proc:
            return
        kind = record.get('type')
        phase = compaction_progress_phase(record)
        manual = record.get('reason') == 'manual'
        if (manual and kind == 'compaction_start') or phase in ('queued', 'summarizing', 'saving'):
            job.started.set()
        if manual and kind == 'compaction_end':
            job.aborted = record.get('aborted') is True
        if job.cancel.is_set() or not job.started.is_set():
            return
        if phase in ('queued', 'summarizing', 'saving'):
            self._set_phase(job, phase)
        elif kind == 'summarization_retry_scheduled':
            names = {'attempt': 'retryAttempt', 'maxAttempts': 'maxRetryAttempts', 'delayMs': 'retryDelayMs'}
            self._set_phase(job, 'retrying', **{target: value for source, target in names.items()
                if type(value := record.get(source)) is int and 0 <= value <= 86_400_000})
        elif kind == 'summarization_retry_attempt_start' and record.get('source') == 'compaction' and manual:
            self._set_phase(job, 'preparing')

    @staticmethod
    async def _cancel_native(job, request):
        # Pi installs its controller just before compaction_start. Avoid sending
        # abort ahead of it; tolerate engines that don't emit this event.
        started = asyncio.create_task(job.started.wait())
        try:
            await asyncio.wait((request, started), timeout=_CANCEL_START_GRACE_S, return_when=asyncio.FIRST_COMPLETED)
        finally:
            started.cancel()
            await asyncio.gather(started, return_exceptions=True)
        if request.done() or job.session._proc is not job.proc or job.proc.returncode is not None:
            return True
        abort = await job.session.abort_compaction()
        # Acknowledging `abort` alone isn't enough: the original compact RPC
        # must also finish before we let another command touch the journal.
        await asyncio.shield(request)
        return isinstance(abort.get('success'), bool)

    @staticmethod
    async def _stop_unanswered(session, proc):
        # The job owns the reserved process across hub adoption, not a replacement process.
        if session._proc is proc:
            session.online = False
            ConversationHub.forget_adoptable(session)
            try:
                await session.stop(graceful=False, force=True)
            except Exception:  # noqa: BLE001 — a broken stop must not reopen the session
                log.exception('Could not stop Pi after an unanswered manual compaction')
        if proc.returncode is None:
            # stop() may return just after sending a kill signal, before the process exits.
            try:
                await asyncio.wait_for(proc.wait(), _PROCESS_EXIT_TIMEOUT_S)
            except asyncio.TimeoutError:
                if proc.returncode is None:
                    log.warning('Pi exit not confirmed after manual compaction teardown')
            except Exception:  # noqa: BLE001 — keep the reservation if exit cannot be confirmed
                log.exception('Could not verify Pi exit after manual compaction teardown')

    async def _run(self, key, job):
        session, proc = job.session, job.proc
        request = cancel = None
        abort_ack = True
        reply = {}
        status, error = 'failed', L('Pi 连接中断，压缩未完成。')

        def observe(record):
            self._observe(job, record)

        session._compaction_listener = observe
        try:
            if not job.cancel.is_set() and proc is not None and session._proc is proc and proc.returncode is None and session.online:
                job.issued = True
                request = asyncio.create_task(session.compact_context())
                cancel = asyncio.create_task(job.cancel.wait())
                await asyncio.wait((request, cancel), return_when=asyncio.FIRST_COMPLETED)
                if not request.done():
                    abort_ack = False
                    try:
                        async with asyncio.timeout(_CANCEL_GRACE_S):
                            abort_ack = await self._cancel_native(job, request)
                    except TimeoutError:
                        log.info('Manual compaction did not acknowledge cancellation within %s seconds', _CANCEL_GRACE_S)
                if request.done():
                    reply = request.result()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — missing final replies leave the engine state uncertain
            log.exception('Manual context compaction failed')
            error = L('压缩上下文失败，请重试。')
        finally:
            uncertain = job.issued and (not abort_ack or not isinstance(reply.get('success'), bool))
            try:
                waits = [wait for wait in (request, cancel) if wait is not None]
                for wait in waits:
                    if not wait.done():
                        wait.cancel()
                if waits:
                    await asyncio.gather(*waits, return_exceptions=True)
            finally:
                try:
                    if uncertain and proc.returncode is None:
                        # Cancelling an RPC future doesn't stop Pi. Retire the exact
                        # process before releasing the journal, even on host shutdown.
                        teardown = asyncio.create_task(self._stop_unanswered(session, proc))
                        try:
                            await asyncio.shield(teardown)
                        except asyncio.CancelledError:
                            await teardown
                            raise
                finally:
                    if session._compaction_listener is observe:
                        session._compaction_listener = None
                    self.active.pop(key, None)
                    if uncertain and proc.returncode is None:
                        self._retiring[key] = (session, proc)
                    else:
                        session.manual_compacting = False
        detail = str(reply.get('error') or '')[:500]
        if reply.get('success') is True:
            status, error = 'done', ''  # The summary won the race with cancellation.
        elif key in self._retiring:
            error = L('Pi 尚未确认退出，请等待后重新打开对话。')
        elif job.cancel.is_set() and (uncertain or not job.issued or job.aborted
                                      or any(word in detail.casefold() for word in ('abort', 'cancel'))):
            status, error = 'cancelled', ''
        elif detail:
            error = detail
        self._record_phase_time(job)
        log.debug('Manual compaction %s: phase durations (ms) %s', status, job.phase_ms)
        self.recent[key] = {**job.payload, 'status': status, 'error': error, 'finishedAt': int(time.time() * 1000)}
        if len(self.recent) > 12:
            self.recent.pop(next(iter(self.recent)))
        self._changed()
        if session.manual_compacting or (session._proc is not None and session._proc is not proc):
            return  # A newer job/process or an unconfirmed teardown still owns the reservation.
        # An adopted session may now belong to a different hub. Only that owner may release it.
        owner = next((h for h in self.hubs if session in h.sessions and h._owns(session)), None)
        if owner is not None:
            if owner._is_releasable(session):
                owner._release_soon(session)
        else:
            await ConversationHub.release_detached_compaction(session)

    async def close(self):
        self._closed = True
        tasks = list(self.tasks)
        if self._publisher is not None:
            tasks.append(self._publisher)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
