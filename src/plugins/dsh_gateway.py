"""Capability grants and private Sidecar → Pix calls. Never mounted on the Web UI."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import secrets

from aiohttp import web

import config_store
import sessions_store
from dsh_agent import run_agent

OPTIONAL = frozenset({'sessionQuery', 'tools', 'agents', 'agents.run'})


def revision(row: dict) -> str:
    # A reinstall, upgrade, or change to a bundle's composition needs fresh consent.
    identity = [row.get(k) for k in ('id', 'npm_name', 'version', 'installed_at', 'host_entry', 'bundle_entries')]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def validate(grants) -> list[str]:
    if (not isinstance(grants, list) or not all(isinstance(g, str) and g in OPTIONAL for g in grants)
            or ('agents.run' in grants and 'agents' not in grants)):
        raise ValueError('无效的能力授权，请确认 AI 调用包含 agents 权限')
    return sorted(set(grants))


def session_id(file: str) -> str:
    return hashlib.sha256(file.encode()).hexdigest() if file else ''


def recent(file: str, limit: int) -> list[dict]:
    # Use the same active branch as the UI; never return tool records, thinking or attachments.
    page = sessions_store.load_session_messages_page(file, limit=limit)
    result = []
    for msg in page['messages']:
        if msg.get('role') not in ('user', 'assistant'):
            continue
        content = msg.get('content')
        if isinstance(content, list):
            content = '\n'.join(b['text'] for b in content if isinstance(b, dict)
                                and b.get('type') == 'text' and isinstance(b.get('text'), str))
        if isinstance(content, str) and content:
            result.append({'role': msg['role'], 'text': content[:2048]})
    return result[-limit:]


# `sessionQuery.readSession` (DSH host contract): the complete replay-validated log as DSH events.
# Upstream consumers (e.g. dsh-session-copy) read `events[].type` + `data`; bounded so a huge chat
# cannot be used to pull unbounded text out of the host.
SESSION_LOG_MAX_EVENTS = 4000
SESSION_LOG_MAX_TEXT = 64000


def session_log(file: str, title: str = '') -> dict:
    path = Path(file)
    if not path.is_file():
        return {'events': [], 'truncated': False}
    # Same active-branch walk the UI uses, so a forked or compacted chat yields exactly what the
    # user sees, never a discarded sibling branch.
    with path.open('rb') as stream:
        header, entries = sessions_store._read_journal(stream)
        chain, _state = sessions_store._walk_journal_chain(entries)
    cwd = (header or {}).get('cwd') if isinstance(header, dict) else ''
    events = [{'type': 'session/title', 'data': {'title': title}}] if title else []
    turn = 0
    skipped = 0
    for raw in chain:
        if len(events) >= SESSION_LOG_MAX_EVENTS:
            skipped += 1
            continue
        kind = raw.get('type')
        if kind == 'compaction':
            summary = raw.get('summary')
            if isinstance(summary, str) and summary.strip():
                events.append({'type': 'compaction/summary', 'data': {'summary': summary[:SESSION_LOG_MAX_TEXT]}})
            continue
        if kind != 'message':
            continue
        msg = raw.get('message') or {}
        role = msg.get('role')
        if role not in ('user', 'assistant'):
            continue
        blocks = msg.get('content') if isinstance(msg.get('content'), list) else [{'type': 'text', 'text': msg.get('content')}]
        blocks = [b for b in blocks if isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str) and b['text'].strip()]
        if not blocks:
            continue
        budget = SESSION_LOG_MAX_TEXT
        kept = []
        for b in blocks:
            if budget <= 0:
                break
            text = b['text'][:budget]
            budget -= len(text)
            if text.strip():
                kept.append({**b, 'text': text})
        blocks = kept
        if role == 'user':
            turn += 1
            events.append({'type': 'turn/start', 'data': {'turn': turn}})
        # DSH consumers read user text from data.content and assistant text from data.message.content.
        payload = {'content': blocks, 'source': {'kind': 'user'}} if role == 'user' else {'message': {'role': 'assistant', 'content': blocks}}
        events.append({'type': f'{role}/message', 'id': raw.get('id'), 'timestamp': raw.get('timestamp'),
                       'turn': turn, 'data': payload})
        if role == 'assistant':
            events.append({'type': 'turn/end', 'data': {'turn': turn}})
    return {'session': {'id': session_id(file), 'title': title or None, 'cwd': cwd or None},
            'events': events, 'truncated': skipped > 0}


class CapabilityGateway:
    def __init__(self, root: Path):
        self.path = root / 'capabilities.json'
        self.hubs = set()
        self.running = {}
        self.plan = {}
        self.runner = None
        self.url = ''
        self.token = ''
        self.tools_token = ''

    def _read(self):
        value = config_store.load_json(self.path, {})
        return value if isinstance(value, dict) else {}

    def authorize(self, row, expected, grants):
        if not row.get('enabled') or not row.get('has_host') or expected != revision(row):
            raise ValueError('插件未启用或安装记录已变化，请刷新后重试')
        grants = validate(grants)
        records = self._read()
        if grants:
            records[row['id']] = {'revision': expected, 'grants': grants}
        else:
            records.pop(row['id'], None)
        config_store.save_json(self.path, records)

    def prepare(self, rows):
        records = self._read()
        for row in rows:
            row.pop('gateway', None)
            if not row.get('enabled') or not row.get('has_host'):
                continue
            rev = revision(row)
            saved = records.get(row['id'])
            grants = []
            if isinstance(saved, dict) and saved.get('revision') == rev:
                try:
                    grants = validate(saved.get('grants'))
                except ValueError:
                    pass  # malformed grants fail closed
            row['gateway'] = {'revision': rev, 'grants': grants}

    def publish(self, plan):
        self.plan = {pid: row['gateway'] for pid, row in plan.items() if 'gateway' in row}
        for pid, (grant, task) in list(self.running.items()):
            if self.plan.get(pid) != grant:
                task.cancel()

    async def start(self):
        await self.close()
        self.token, self.tools_token = secrets.token_hex(32), secrets.token_hex(32)
        app = web.Application(client_max_size=128 * 1024)
        app.router.add_post('/invoke', self.invoke)
        self.runner = web.AppRunner(app, access_log=None, handle_signals=False, handler_cancellation=True)
        await self.runner.setup()
        await web.TCPSite(self.runner, '127.0.0.1', 0).start()
        self.url = f'http://127.0.0.1:{self.runner.addresses[0][1]}/invoke'

    async def close(self):
        self.publish({})
        self.url = self.token = self.tools_token = ''
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    def _selected(self):
        # Never guess which desktop owns a request, nor use a caller-supplied file path.
        if len(self.hubs) != 1:
            return None
        hub = next(iter(self.hubs))
        if hub.current and hub.current.session_file:
            return hub, hub.current, hub.current.session_file
        return None

    async def invoke(self, req):
        if (not self.token or req.headers.get('Origin') or not secrets.compare_digest(
                req.headers.get('Authorization', '').encode(), f'Bearer {self.token}'.encode())):
            raise web.HTTPForbidden()
        try:
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError
            pid, op = body.get('id'), body.get('op')
            grant = self.plan.get(pid)
            if not grant or body.get('revision') != grant['revision'] or op not in grant['grants']:
                raise web.HTTPForbidden()
            value = await self._dispatch(pid, grant, op, body)
            if self.plan.get(pid) != grant:
                raise web.HTTPForbidden()
            return web.json_response(value)
        except (ValueError, TypeError, KeyError):
            raise web.HTTPBadRequest(reason='Invalid capability request') from None
        except (OSError, RuntimeError, TimeoutError):
            raise web.HTTPBadGateway(reason='Capability unavailable') from None

    async def _dispatch(self, pid, grant, op, body):
        action = body.get('action')
        if op == 'agents.run' and action == 'run':
            prompt = body.get('prompt')
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 16000:
                raise ValueError
            if pid in self.running or len(self.running) >= 2:
                raise web.HTTPTooManyRequests()
            task = asyncio.create_task(run_agent(prompt))
            self.running[pid] = (grant, task)
            try:
                return {'text': await task}
            finally:
                self.running.pop(pid, None)
        if op not in ('agents', 'sessionQuery'):
            raise web.HTTPForbidden()
        selected = self._selected()
        if not selected:
            if action == 'current':
                return None
            raise web.HTTPConflict(reason='No unique current chat')
        hub, session, file = selected
        sid = session_id(file)
        if action == 'current':
            return {'id': sid}
        if body.get('sessionId') != sid:
            raise web.HTTPConflict(reason='Chat changed')
        if op == 'sessionQuery' and action == 'messages':
            limit = min(20, max(1, int(body.get('limit', 10))))
            rows = await asyncio.to_thread(recent, file, limit)
            if self._selected() != selected:
                raise web.HTTPConflict(reason='Chat changed')
            return rows
        if op == 'sessionQuery' and action == 'readSession':
            # Full transcript of the selected chat only, in DSH's event-log shape. Same identity check
            # as `messages`; the chat must still be selected after the read.
            title = config_store.get_session_name(file) or ''
            log = await asyncio.to_thread(session_log, file, title)
            if self._selected() != selected:
                raise web.HTTPConflict(reason='Chat changed')
            return log
        if op == 'agents' and action == 'draft':
            text = body.get('text')
            if not isinstance(text, str) or not text.strip() or len(text) > 8192:
                raise ValueError
            await hub.send_current(session, {'type': 'plugin_draft', 'sessionFile': file,
                                             'plugin': pid, 'text': text})
            return {'queuedForReview': True}
        raise web.HTTPForbidden()
