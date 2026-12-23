"""Own one socket's independent Pi sessions, queues and foreground read state."""
import asyncio
from collections import Counter
import logging
import os
import uuid
from pathlib import Path

import config_store
from i18n import L

log = logging.getLogger(__name__)


def _same_path(left: str, right: str) -> bool:
    return bool(left and right and (left == right or
                os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))))


SESSION_MISMATCH = 'Pi 会话与所选对话不一致，操作未执行。请重新打开该对话后重试。'


class SessionIdentity:
    """Pin the selected journal across state refreshes, detachment and adoption.

    Older Pi versions may omit identity fields. A new chat also has no file until
    Pi allocates one. Learn each field once; never follow a different journal.
    """
    def __init__(self, project, file):
        self.project = project
        self.file = file
        self.session_id = ''
        self.mismatch = False

    def observe(self, data):
        file = data.get('sessionFile')
        if isinstance(file, str) and file:
            self.file = self.file or file
            if not _same_path(self.file, file):
                self.mismatch = True
        sid = data.get('sessionId')
        if isinstance(sid, str) and sid:
            self.session_id = self.session_id or sid
            if self.session_id != sid:
                self.mismatch = True

    def matches(self, s):
        return (not self.mismatch and _same_path(self.project, s.project)
                and (not self.file or _same_path(self.file, s.session_file)))


def identity_matches(s):
    expected = getattr(s, 'expected_session', None)
    return not isinstance(expected, SessionIdentity) or expected.matches(s)


def _normalize_queue_entry(item):
    if isinstance(item, dict):
        return {
            'text': str(item.get('text') or ''),
            'attachments': list(item.get('attachments') or []),
            'images': list(item.get('images') or []),
        }
    return {'text': str(item or ''), 'attachments': [], 'images': []}


def _public_queue_items(q):
    out = []
    for raw in q:
        entry = _normalize_queue_entry(raw)
        out.append({
            'text': entry['text'],
            'attachments': entry['attachments'],
            'imageCount': len(entry['images']),
        })
    return out


class ConversationHub:
    """Own one socket's independent Pi sessions, queues and foreground read state.

    Sessions that are *still running* when their socket goes away (reconnect, sleep/wake, page
    reload) are adopted by the next hub for the same project+session instead of being killed and
    re-spawned. Killing a running turn loses the in-flight tool result and is what made multi-chat
    tasks on a shared model look "interrupted" with no error.
    """
    # (project_norm, session_file_norm) -> AsyncPiSession; process-wide, pruned on stop().
    _adoptable: dict = {}

    def __init__(self, send, factory, *, compaction_busy=None):
        self.send, self.factory = send, factory
        self.compaction_busy = compaction_busy
        # Exclusive ownership token: a session may be adopted by a newer hub, but the older
        # hub must never rebind or stop it afterwards (half-open sockets stay alive for up to
        # the server heartbeat). Without this, a late close() killed the new hub's live turn
        # and pi persisted the abort as "Request cancelled".
        self.uid = uuid.uuid4().hex
        self.sessions = []
        self.current = None
        self.selecting = False
        self.observe = lambda s, packet: None
        self.stop_workers = lambda: None
        self.visible = True
        self.view: int | None = None
        self.queues = {}
        self.queue_editing = set()
        self.queue_dispatch_pending = set()
        self._queue_jobs: dict[object, asyncio.Task] = {}
        self.pending_unread = set()
        self.pending = set()
        # A prior turn's settle can clear pending while a new attachment is still being prepared.
        self.preparing = Counter()
        self._pending_completions = {}
        self._mismatch_notified = set()

    @staticmethod
    def _adopt_key(project: str, file: str) -> tuple[str, str]:
        return (os.path.normcase(os.path.normpath(project or '')), os.path.normcase(os.path.normpath(file or '')))

    def _take_adoptable(self, project: str, file: str):
        """Return a still-alive session from a previous hub for this project+session, or None."""
        key = self._adopt_key(project, file)
        s = ConversationHub._adoptable.get(key)
        if s is None:
            return None
        if (not getattr(s, 'online', False) or s._proc is None or s._proc.returncode is not None
                or not identity_matches(s) or not _same_path(s.session_file, file) or not _same_path(s.project, project)):
            ConversationHub._adoptable.pop(key, None)
            return None
        return s

    def _owns(self, s) -> bool:
        """True when this hub still holds the session's ownership token.

        An unclaimed session (token None) belongs to whichever hub holds it, which keeps
        freshly-built hubs and test doubles working. Once a newer hub adopts it the token
        changes, so the stale hub can never rebind or stop it again.
        """
        return getattr(s, 'owner_token', None) in (None, self.uid)

    def matches_current(self, s, data=None):
        return (not self.selecting and s is self.current
                and (data is None or self.view is None or data.get('view') == self.view)
                and self.matches_bound(s, data))

    def matches_bound(self, s, data=None):
        """An accepted prompt may finish in the background, but never on an adopted or replaced Pi."""
        if (s is None or (s is not self.current and s not in self.sessions)
                or not self._owns(s) or not identity_matches(s)):
            return False
        if data:
            # Optional renderer assertions supplement (never replace) the server pin.
            for field, actual in (('expectedSessionFile', s.session_file), ('sessionFile', s.session_file),
                                  ('expectedProject', s.project), ('project', s.project)):
                value = data.get(field)
                if value is not None and value != '' and (not isinstance(value, str) or not _same_path(actual, value)):
                    return False
        return True

    def _claim(self, s) -> None:
        """Take exclusive ownership (new or adopted session)."""
        try:
            s.owner_token = self.uid
        except AttributeError:  # a test double without the attribute is still usable
            pass

    def _forget_local(self, s) -> None:
        """Drop bookkeeping for a session another hub now owns; never touches its process."""
        if s in self.sessions:
            self.sessions.remove(s)
        self.queues.pop(s, None)
        self.queue_editing.discard(s)
        self.queue_dispatch_pending.discard(s)
        self.pending.discard(s)
        self.pending_unread.discard(s)
        self._pending_completions.pop(s, None)
        self._mismatch_notified.discard(s)

    def _remember_adoptable(self, s) -> None:
        if self._owns(s) and identity_matches(s) and getattr(s, 'session_file', '') and getattr(s, 'online', False):
            ConversationHub._adoptable[self._adopt_key(s.project, s.session_file)] = s

    @classmethod
    def forget_adoptable(cls, s):
        key = cls._adopt_key(s.project, s.session_file)
        if cls._adoptable.get(key) is s:
            cls._adoptable.pop(key)

    def rebind(self, s, send) -> None:
        """Point a live session's event sink at this hub (used when adopting an orphaned session)."""
        s.rebind_send(send)
        self._remember_adoptable(s)

    async def send_scoped(self, packet):
        sink = self.send
        if sink is None:
            return
        try:
            await sink({**packet, 'view': self.view} if self.view is not None else packet)
        except Exception:  # noqa: BLE001 — a closed socket must never break session bookkeeping
            self.send = None

    async def send_current(self, s, packet):
        if s is self.current:
            await self.send_scoped(packet)
    async def catalog(self):
        await self.send_scoped({'type':'catalog_changed','runningFiles':[s.session_file for s in self.sessions if s.running and s.session_file]})

    async def select(self, project, file, empty, *, view=None, allow_adopt=True):
        prev = self.current
        self.current = None
        self.selecting = True
        self.view = view
        project = project or config_store.PROJECTLESS_KEY
        file = '' if empty else file
        s = next((s for s in self.sessions if file and getattr(s, 'online', True) and identity_matches(s)
                  and _same_path(s.session_file, file) and _same_path(s.project, project)), None)
        if prev and prev is not s:
            # Leaving the view closes any queue editor; it must not pause a background run.
            self.queue_editing.discard(prev)
            if prev in self.queue_dispatch_pending:
                self.queue_dispatch_pending.discard(prev)
                self._schedule_queued_head(prev)
            if self._is_releasable(prev):
                # Never block the socket loop on a graceful pi shutdown; ping/pong must stay live.
                self._release_soon(prev)
        if s is None:
            # A previous socket may still own a live process for this exact session (reconnect,
            # sleep/wake). Adopt it instead of spawning a twin and killing the running turn.
            # The scheduler's headless hub must never adopt a live session: rebinding its sink would
            # silently move the user's event stream (and the running turn) away from the chat they watch.
            adopted = self._take_adoptable(project, file) if (allow_adopt and not empty and file) else None
            async def receive(packet): await self.event(s, packet)
            s = adopted if adopted is not None else self.factory(receive)
            self._claim(s)
            if adopted is not None:
                self.rebind(s, receive)
            self.sessions.append(s)
            self.queues[s] = []
            fresh = adopted is None
        else:
            fresh = False
        state = None
        if not self._owns(s):
            # A half-open socket must not reclaim a local reference already adopted elsewhere.
            ok, err = False, L(SESSION_MISMATCH)
        else:
            self.current = s
            if fresh:
                if file and self.compaction_busy and self.compaction_busy(file):
                    ok, err = False, L('这段对话正在压缩上下文或等待引擎退出，请稍后重新打开。')
                else:
                    ok, err = await s.start(project, file, start_empty=empty)
            else:
                ok, err = True, ''
                # Reuse the normal selection refresh. Wait for its state on real Pi connections,
                # never on each subsequent action or on send-only adapters.
                if getattr(s, '_reader_task', None) is not None and callable(getattr(s, '_rpc_reply', None)):
                    try:
                        state = await asyncio.wait_for(s._rpc_reply({'type': 'get_state'}), 4.5)
                    except TimeoutError:
                        # Missing state is not a verified change. Keep the prior pin; late
                        # replies still pass through AsyncPiSession's identity check.
                        log.warning('Pi selection state refresh timed out')
                else:
                    await s.send_cmd({'type': 'get_state'})
                await s.send_cmd({'type': 'get_available_thinking_levels'})
                await s.send_cmd({'type': 'get_session_stats'})
        self.selecting = False
        if ok:
            expected = getattr(s, 'expected_session', None)
            if not isinstance(expected, SessionIdentity):
                expected = SessionIdentity(project, file)
                try:
                    s.expected_session = expected
                except AttributeError:  # slotted adapter
                    pass
            if isinstance(state, dict):
                expected.observe(state)
            expected.observe({'sessionFile': s.session_file})
            if (not self.matches_current(s) or not expected.matches(s) or not _same_path(project, s.project)
                    or (file and not _same_path(file, s.session_file))):
                ok, err = False, L(SESSION_MISMATCH)
        if not ok:
            await self.release(s)
        else:
            self._remember_adoptable(s)
        await self.send_scoped({'type': 'connected', 'ok': ok, 'error': err if not ok else '', 'project': project,
                                'sessionFile': s.session_file if ok else file, 'running': s.running,
                                'finishing': getattr(s, 'finishing', False),
                                'queue': _public_queue_items(self.queues.get(s, []))})
        if ok:
            snapshot = getattr(s, 'partial_snapshot', None)
            if callable(snapshot) and (event := snapshot()):
                await self.send_current(s, {'type': 'pi_event', 'event': event})
            await self.mark_read()
        return s

    def can_compact(self, s):
        return (self.matches_current(s) and s.online and not s.running
                and not getattr(s, 'manual_compacting', False) and not self.queues.get(s)
                and s not in self.pending and s not in self.preparing and s not in self._queue_jobs)

    @classmethod
    async def release_detached_compaction(cls, s):
        key = cls._adopt_key(s.project, s.session_file)
        if cls._adoptable.get(key) is s and s._send is None and not s.running:
            cls._adoptable.pop(key, None)
            await s.stop()

    async def release(self, s):
        if self.current is s: self.current = None
        if not self._owns(s):
            # A newer hub adopted this session. Only drop our stale bookkeeping.
            self._forget_local(s)
            return
        if getattr(s, 'running', False) or getattr(s, 'manual_compacting', False):
            # Work started between the releasability check and now: detach, never kill it.
            rebind = getattr(s, 'rebind_send', None)
            if callable(rebind):
                rebind(None)
            self._remember_adoptable(s)
            self._forget_local(s)
            return
        self._forget_local(s)
        self.forget_adoptable(s)
        await s.stop()

    def _release_soon(self, s) -> None:
        """Release an idle session in the background so a switch never blocks websocket input."""
        async def run():
            try:
                if self._is_releasable(s):
                    await self.release(s)
            except Exception:  # noqa: BLE001 — cleanup must never surface into the chat
                log.warning('Idle session release failed', exc_info=True)
        try:
            asyncio.create_task(run())
        except RuntimeError:  # no running loop (tests / shutdown edge)
            pass

    async def mark_read(self):
        s = self.current
        if not self.matches_current(s):
            return
        if self.visible and s: self.pending_unread.discard(s)
        if self.visible and s and s.session_file and config_store.is_session_unread(s.session_file):
            config_store.set_session_unread(s.session_file, False)
            await self.catalog()

    async def queue(self, text, *, attachments=None, images=None):
        s = self.current
        if not self.matches_current(s):
            await self.send_scoped({'type': 'queue_error', 'code': 'session_mismatch', 'text': L(SESSION_MISMATCH)})
            return
        q = self.queues.get(s)
        clean_text = str(text or '').strip()
        atts = list(attachments or [])
        imgs = list(images or [])
        if q is None or not s.running or len(q) >= 6 or (not clean_text and not atts and not imgs) or len(clean_text) > 64000:
            await self.send_scoped({'type': 'queue_error', 'text': '仅运行中的对话可排期，最多 6 项。'})
            return
        entry = {'text': clean_text, 'attachments': atts, 'images': imgs}
        q.append(entry)
        await self.send_scoped({'type': 'queue', 'items': _public_queue_items(q), 'accepted': text})

    async def edit_queue(self, index, text):
        s = self.current
        q = self.queues.get(s) if self.matches_current(s) else None
        if q is None or type(index) is not int or not (0 <= index < len(q)):
            return
        entry = _normalize_queue_entry(q[index])
        clean_text = str(text or '').strip()
        if len(clean_text) > 64000 or (not clean_text and not entry['attachments'] and not entry['images']):
            return
        entry['text'] = clean_text
        q[index] = entry
        await self.send_scoped({'type': 'queue', 'items': _public_queue_items(q)})

    async def remove_queued(self, index):
        q = self.queues.get(self.current) if self.matches_current(self.current) else None
        if q is not None and type(index) is int and 0 <= index < len(q):
            q.pop(index)
            await self.send_scoped({'type': 'queue', 'items': _public_queue_items(q)})

    async def recall_queue(self, index):
        s = self.current
        q = self.queues.get(s) if self.matches_current(s) else None
        if q is None or type(index) is not int or not (0 <= index < len(q)):
            return
        entry = _normalize_queue_entry(q.pop(index))
        await self.send_scoped({'type': 'queue', 'items': _public_queue_items(q), 'recalled': entry})

    async def set_queue_editing(self, active: bool):
        s = self.current
        if not self.matches_current(s):
            return
        if active:
            self.queue_editing.add(s)
            return
        self.queue_editing.discard(s)
        if s in self.queue_dispatch_pending:
            self.queue_dispatch_pending.discard(s)
            self._schedule_queued_head(s)

    async def send_queued_now(self, index):
        s = self.current
        q = self.queues.get(s) if self.matches_current(s) else None
        if q is None or type(index) is not int or not (0 <= index < len(q)):
            return
        entry = _normalize_queue_entry(q.pop(index))
        steer = s.running
        if not await self._send_entry(s, entry, steer=steer, can_dispatch=lambda: self.matches_current(s)):
            q.insert(index, entry)
            return
        await self.send_current(s, {'type': 'queue', 'items': _public_queue_items(q), 'started': entry['text'],
                                    'startedAttachments': entry['attachments'], 'startedImages': entry['images'],
                                    'steering': steer})

    async def _send_entry(self, s, entry, *, steer: bool = False, can_dispatch=None) -> bool:
        from composer_add_routes import prepare_prompt_directives, prepare_prompt_screenshots, split_mode_prefix
        text = entry['text']
        images = list(entry['images'])
        atts = list(entry['attachments'])
        file_paths = [path for raw in atts if (path := str((raw.get('path') if isinstance(raw, dict) else raw) or '').strip())]
        _, prompt_query = split_mode_prefix(text)
        all_sections = []
        if images:
            images, shot_sections, shot_notices = await asyncio.to_thread(
                prepare_prompt_screenshots, images, model=getattr(s, '_model', None), user_query=prompt_query,
            )
            for note in shot_notices:
                await self.send_current(s, {'type': 'system_notice', 'text': f'⚠ {note}'})
            all_sections.extend(shot_sections)
        if file_paths:
            from attachment_routes import prepare_prompt_file_attachments
            try:
                att_media, prompt_sections, notices = await asyncio.to_thread(
                    prepare_prompt_file_attachments, file_paths, model=getattr(s, '_model', None), user_query=prompt_query,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning('Queued prepare_prompt_file_attachments failed: %s', exc)
                att_media, prompt_sections, notices = [], [f'- `{p}`' for p in file_paths], [f'部分附件预处理异常，已改为附带文件路径继续执行：{exc}']
            for note in notices:
                await self.send_current(s, {'type': 'system_notice', 'text': f'⚠ {note}'})
            if att_media:
                images = [*images, *att_media]
            all_sections.extend(prompt_sections)
        prepared = prepare_prompt_directives(text, has_attachments=bool(images or file_paths or all_sections))
        if all_sections:
            prepared = (prepared or '（见附件）') + '\n\n附件文件:\n' + '\n\n'.join(all_sections)
        cmd = {'type': 'prompt', 'message': prepared}
        if images:
            cmd['images'] = images
        if not self._owns(s) or not identity_matches(s):
            await self.send_scoped({'type': 'queue_error', 'code': 'session_mismatch', 'text': L(SESSION_MISMATCH)})
            return False
        if can_dispatch is not None and not can_dispatch():
            return False
        if steer:
            cmd['streamingBehavior'] = 'steer'
        self.pending.add(s)
        ok = bool(await s.send_cmd(cmd))
        if not ok:
            self.pending.discard(s)
        return ok

    def _schedule_queued_head(self, s):
        if (s in self._queue_jobs or not self.queues.get(s) or s.running or s in self.pending
                or s in self.preparing or not getattr(s, 'online', True)):
            return
        if s in self.queue_editing:
            self.queue_dispatch_pending.add(s)
            return
        job = asyncio.create_task(self._dispatch_queued_head(s))
        self._queue_jobs[s] = job

        def done(task):
            self._queue_jobs.pop(s, None)
            if not task.cancelled() and task.exception() is not None:
                log.warning('Queued prompt preparation failed', exc_info=task.exception())
            if self._is_releasable(s):
                asyncio.create_task(self._release_idle(s))

        job.add_done_callback(done)

    async def _dispatch_queued_head(self, s):
        q = self.queues.get(s)
        if not q:
            return
        while q:
            head = q[0]
            entry = _normalize_queue_entry(head)

            def can_dispatch():
                return (self.queues.get(s) is q and q and q[0] is head and not s.running
                        and s not in self.pending and s not in self.preparing
                        and s not in self.queue_editing and getattr(s, 'online', True))

            if can_dispatch() and await self._send_entry(s, entry, can_dispatch=can_dispatch):
                # An edit/recall can race attachment prep or pipe drain. Never pop another entry.
                for index, item in enumerate(q):
                    if item is head:
                        q.pop(index)
                        break
                await self.send_current(s, {
                    'type': 'queue', 'items': _public_queue_items(q), 'started': entry['text'],
                    'startedAttachments': entry['attachments'], 'startedImages': entry['images'], 'automatic': True,
                })
                return
            if s in self.queue_editing:
                self.queue_dispatch_pending.add(s)
                return
            if not q or q[0] is head or s.running:
                return

    async def _publish_completion(self, s, *, offline=False):
        if s not in self._pending_completions or not (s.session_file or offline):
            return
        result, background = self._pending_completions.pop(s)
        file = s.session_file
        project = config_store.get_project(s.project) or {}
        name = project.get('name') or (L('通用对话') if config_store.is_projectless(s.project)
                                       else Path(s.cwd).name or L('对话任务'))
        title = config_store.get_session_name(file) if file else ''
        await self.send_scoped({'type': 'task_finished', 'id': result.id, 'project': s.project,
                         'projectName': str(name)[:160], 'title': str(title or L('对话任务'))[:160],
                         'sessionFile': file, 'elapsedMs': result.elapsed_ms, 'background': background})

    async def event(self, s, packet):
        if s not in self.sessions or not self._owns(s):
            return
        if not identity_matches(s):
            # Never publish another session's events, advance this queue or mark it read.
            self.forget_adoptable(s)
            if s not in self._mismatch_notified:
                self._mismatch_notified.add(s)
                notice = {'type': 'rpc_offline', 'code': 'session_mismatch', 'text': L(SESSION_MISMATCH)}
                self.observe(s, notice)
                await self.send_scoped(notice if s is self.current else {**notice, 'type': 'system_notice'})
            return
        rec = packet.get('event', {})
        et = rec.get('type')
        if (et == 'response' and rec.get('command') in ('get_state', 'get_session_stats')
                and rec.get('success') and not self.selecting):
            # A new chat may only have learned its file on the first turn.
            self._remember_adoptable(s)
        offline = packet.get('type') == 'rpc_offline'
        prompt_response = et == 'response' and rec.get('command') == 'prompt'
        payload = rec.get('data')
        handled = isinstance(payload, dict) and payload.get('disposition') == 'handled'
        if et in ('agent_start', 'agent_settled') or (prompt_response and (not rec.get('success') or handled)):
            self.pending.discard(s)
        if et == 'agent_settled':
            background = s is not self.current or not self.visible
            if background:
                self.pending_unread.add(s)
            result = getattr(s, 'last_completion', None)
            if result and result.status == 'success':
                self._pending_completions[s] = (result, background)
        if s in self.pending_unread and s.session_file:
            config_store.set_session_unread(s.session_file, True)
            self.pending_unread.discard(s)
        try:
            self.observe(s, packet)
        except Exception:  # noqa: BLE001 – a failed notification must not interrupt the chat.
            log.warning('Failed to forward conversation state', exc_info=True)
        if s is self.current:
            await self.send_scoped(packet)
        elif et == 'extension_ui_request' and rec.get('method') in ('select', 'confirm', 'input', 'editor'):
            # A background task must not wait forever or obtain approval implicitly.
            await s.send_cmd({'type': 'extension_ui_response', 'id': rec.get('id'), 'cancelled': True})
        await self._publish_completion(s, offline=offline)
        if offline:
            if job := self._queue_jobs.get(s):
                job.cancel()
            self.pending.discard(s)
            self.queues.get(s, []).clear()
            self.queue_editing.discard(s)
            self.queue_dispatch_pending.discard(s)
            self.pending_unread.discard(s)
        if et in ('agent_start', 'agent_settled') or rec.get('command') == 'get_state' or offline:
            await self.catalog()
        if et == 'agent_settled':
            self._schedule_queued_head(s)
        if self._is_releasable(s):
            asyncio.get_running_loop().call_soon(lambda: asyncio.create_task(self._release_idle(s)))

    def _is_releasable(self, s):
        return (s in self.sessions and s is not self.current and s not in self.preparing and not s.running and not self.queues.get(s)
                and not getattr(s, 'manual_compacting', False) and s not in self.pending and s not in self.pending_unread and s not in self._queue_jobs
                and s not in self._pending_completions)

    async def _release_idle(self, s):
        if self._is_releasable(s):
            await self.release(s)

    async def halt(self):
        self.stop_workers()
        for s in list(self.sessions):
            if not self._owns(s) or not identity_matches(s):
                continue
            self.queues[s].clear()
            s._user_abort_sent = True
            await s.send_cmd({'type':'abort'})

    async def close(self, *, keep_running: bool = True):
        """Tear down this socket's hub.

        keep_running: sessions with a turn in flight are detached (kept alive in the adoptable
        registry so a reconnecting client can pick them up) instead of being killed. Only idle
        sessions are stopped; an explicit app shutdown passes keep_running=False.
        """
        sessions, self.sessions = self.sessions, []
        self.current = None
        jobs = list(self._queue_jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._queue_jobs.clear()
        orphans: list = []
        for s in sessions:
            self.queues.pop(s, None)
            self.queue_editing.discard(s)
            self.queue_dispatch_pending.discard(s)
            self.pending.discard(s)
            self.pending_unread.discard(s)
            self._pending_completions.pop(s, None)
            if not self._owns(s):
                # Adopted by a newer socket; it owns the process now — never stop or rebind it.
                continue
            alive = getattr(s, "_pi_alive", None)
            busy = s.running or getattr(s, 'manual_compacting', False)
            if keep_running and busy and (alive() if callable(alive) else getattr(s, "online", False)):
                # Detach: the process keeps working; the next hub for this session adopts it.
                rebind = getattr(s, "rebind_send", None)
                if callable(rebind):
                    rebind(None)
                self._remember_adoptable(s)
                orphans.append(s)
            else:
                self.forget_adoptable(s)
                await s.stop(force=not keep_running)
        self.orphans = orphans
