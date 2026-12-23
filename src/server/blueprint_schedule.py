"""Session-only wakeups. Admission, receipts and all worker scheduling belong to launch."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from time import time
from uuid import uuid4

from aiohttp import web

_MAX_ENTRIES = 128
_MAX_DELAY = 7 * 86400
# Allow event-loop jitter and the asynchronous draft read, not catch-up after sleep.
_MAX_LATENESS = 5


def valid_run_at(value: object) -> bool:
    now = time()
    return type(value) in (int, float) and now < value <= now + _MAX_DELAY


def binding(source: dict, project: dict, cwd: Path, models: list[dict], roles: dict) -> str:
    # Include saved metadata (notably updatedAt/sessionFile) even if a deleted draft
    # was recreated with the same UUID and revision. Never retain provider credentials.
    stat = cwd.stat()
    identity = [str(cwd.resolve(strict=True)), stat.st_dev, stat.st_ino]
    roots = [project['path'], project.get('added_at'), project.get('folders')]
    selected = [(m['provider'], m['id'], m.get('api'), m.get('baseUrl')) for m in models]
    data = json.dumps([source, roots, identity, selected, roles], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass
class Reservation:
    project: str
    token: str
    goal: str
    run_at: float
    generation: int
    binding: str
    id: str = field(default_factory=lambda: str(uuid4()))
    status: str = 'pending'
    batch_id: str = ''
    error: str = ''
    timer: asyncio.TimerHandle | None = None

    def public(self) -> dict:
        row = dict(id=self.id, goal=self.goal, runAt=self.run_at, status=self.status)
        if self.batch_id:
            row['batchId'] = self.batch_id
        if self.error:
            row['error'] = self.error
        return row

    def on_time(self) -> bool:
        return self.run_at <= time() <= self.run_at + _MAX_LATENESS

    def disarm(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


class Reservations:
    """Owned by a single aiohttp application and only mutated on its event loop."""

    def __init__(self, app, epoch):
        self.entries: dict[str, Reservation] = {}
        self.running: set[asyncio.Task] = set()
        self.closed = False
        self.epoch = epoch
        app.on_shutdown.append(self._shutdown)

    def _invalidate_halted(self):
        generation = self.epoch()
        for entry in self.entries.values():
            if entry.status == 'pending' and entry.generation != generation:
                entry.disarm()
                entry.status, entry.error = 'failed', '蓝图执行已终止'

    def reserved(self, token: str) -> bool:
        self._invalidate_halted()
        return any(r.token == token and r.status in ('pending', 'running') for r in self.entries.values())

    def manage(self, project: str, body: dict, *, cancel: bool) -> web.Response:
        from worker_routes import _error

        self._invalidate_halted()
        if not cancel:
            rows = [r.public() for r in self.entries.values() if r.project == project]
            return web.json_response({'ok': True, 'schedules': rows}, headers={'Cache-Control': 'no-store'})
        key = body.get('id')
        if not isinstance(key, str) or not key:
            return _error('invalid_schedule', '请选择预约')
        entry = self.entries.get(key)
        if not entry or entry.project != project:
            return _error('schedule_not_found', '未找到预约', 404)
        if entry.status != 'pending':
            return _error('schedule_started', '该预约已开始或结束，不能取消', 409)
        entry.disarm()
        del self.entries[key]
        return web.json_response({'ok': True})

    def reserve(self, entry: Reservation, submit) -> web.Response:
        from worker_routes import _error

        if self.closed or not valid_run_at(entry.run_at):
            return _error('schedule_expired', '预约已过期或宿主正在退出', 409)
        if len(self.entries) >= _MAX_ENTRIES:
            old = next((k for k, r in self.entries.items() if r.status in ('submitted', 'failed')), None)
            if old is None:
                return _error('schedule_full', '本次会话的预约已达上限', 409)
            del self.entries[old]
        loop = asyncio.get_running_loop()
        # call_at can fire up to one monotonic clock tick early (notably on Windows).
        entry.timer = loop.call_at(loop.time() + (entry.run_at - time()) + 0.02, self._wake, entry, submit)
        self.entries[entry.id] = entry
        return web.json_response({'ok': True, 'schedule': entry.public()})

    def _wake(self, entry, submit):
        if self.entries.get(entry.id) is not entry or entry.status != 'pending':
            return
        entry.timer = None  # Do not keep the launch payload in completed history.
        if entry.generation != self.epoch() or not entry.on_time():
            entry.status, entry.error = 'failed', '预约已终止或错过执行时间'
            return
        entry.status = 'running'
        task = asyncio.create_task(self._submit(entry, submit))
        self.running.add(task)
        task.add_done_callback(self.running.discard)

    async def _submit(self, entry, submit):
        try:
            response = await submit(entry)
            result = json.loads(response.text)
            entry.batch_id = result.get('batchId', '')
            if result.get('ok'):
                entry.status = 'submitted'
            else:
                entry.status, entry.error = 'failed', result.get('error') or '提交失败'
        except Exception:
            # Never expose exception details (provider configuration, paths, etc.) or retry.
            entry.status, entry.error = 'failed', '预约执行失败，请检查草案和配置'

    async def _shutdown(self, _app):
        self.closed = True
        for entry in self.entries.values():
            entry.disarm()
        self.entries.clear()
        # A wakeup still validating cannot pass final admission. Let any already
        # submitted receipt finish recording its draft association before cleanup.
        if self.running:
            await asyncio.gather(*self.running, return_exceptions=True)
