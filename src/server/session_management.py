"""Review and mutate the local chat catalog; never operate on project directories."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from aiohttp import web

import config_store as config
from conversation_hub import ConversationHub
from draft_routes import forget_purged_drafts
import scheduled_tasks_store
import session_library as library
from session_library import norm
from worker_routes import ACTIVE_WORKER_CHATS_KEY


def _linked_files():
    linked = set()
    # Do not normalize or rewrite task configuration while previewing a cleanup.
    path = scheduled_tasks_store.SCHEDULED_TASKS_FILE
    if path.is_file():
        data = json.loads(path.read_text(encoding='utf-8'))
        for task in data['tasks']:
            if not isinstance(task, dict):
                raise ValueError('Invalid scheduled task')
            linked.add(norm(task.get('target_session_file')))
            linked.update(norm(run.get('session_file')) for run in (task.get('runs') or []) if isinstance(run, dict))
    db = config.PIX_DIR / 'blueprint_drafts.sqlite3'
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
            for table in ('drafts', 'links'):
                if conn.execute('SELECT 1 FROM sqlite_master WHERE type="table" AND name=?', (table,)).fetchone():
                    linked.update(norm(row[0]) for row in conn.execute(f'SELECT sessionFile FROM {table}'))
    return linked - {''}


def _busy(hubs, scheduler):
    sessions = set(ConversationHub._adoptable.values())
    busy = set()
    for hub in hubs:
        sessions.update(hub.sessions)
        busy.update(hub.pending)
        busy.update(hub.preparing)
        busy.update(hub._queue_jobs)
        busy.update(s for s, queue in hub.queues.items() if queue)
        if hub.selecting and hub.current:
            busy.add(hub.current)
    busy.update(s for s in sessions if s.running or getattr(s, 'finishing', False)
                or getattr(s, 'manual_compacting', False))
    files = {norm(s.session_file) for s in busy}
    for run in scheduler.active.values():
        files.add(norm(run.get('session_file') or getattr(run.get('session'), 'session_file', '')))
    return files - {''}, {norm(s.project) for s in busy}


def _inventory(body):
    # Review and project purges require the complete inventory. Single actions
    # must not parse every unrelated chat, even when the cache is cold.
    only = None
    if body and body.get('action') != 'purgeProject':
        only = {item['file'] for item in body.get('items', [])
                if isinstance(item, dict) and isinstance(item.get('file'), str)}
    chats = library.scan(only)
    linked = _linked_files()
    projects = [{'path': config.PROJECTLESS_KEY, 'name': '通用对话'}]
    projects.extend({'path': p['path'], 'name': p.get('name') or Path(p['path']).name or p['path']}
                    for p in config.list_projects())
    return chats, linked, projects


def register_session_management(app, hubs, scheduler):
    lock = asyncio.Lock()
    changing = set()

    async def handle(req):
        try:
            async with lock:
                data = await dispatch(req)
            return web.json_response(data, headers={'Cache-Control': 'no-store'})
        except library.Conflict as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=409)
        except (ValueError, TypeError, KeyError):
            return web.json_response({'ok': False, 'error': '无效的对话请求或记录'}, status=400)
        except (OSError, sqlite3.Error):
            return web.json_response({'ok': False, 'error': '对话文件或关联记录不可用，请刷新重试'}, status=409)

    async def dispatch(req):
        single = req.method == 'DELETE'
        body = {}
        if single:
            file = req.query.get('file')
            if not file:
                legacy = await req.json()
                file = legacy.get('file') if isinstance(legacy, dict) else None
            if not isinstance(file, str) or not file:
                raise ValueError('file')
            body = {'action': 'trash', 'items': [{'file': file}]}
        elif req.method == 'POST':
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError('body')
        catalog, linked, projects = await asyncio.to_thread(_inventory, body)
        if single and file not in catalog:
            raise web.HTTPNotFound(text=json.dumps({'error': '对话文件不存在或已被删除'}), content_type='application/json')
        if req.method == 'POST' or single:
            chats = library.select(catalog, body, single=single)
        else:
            chats = list(catalog.values())
        busy, busy_projects = _busy(hubs, scheduler)
        worker_chats = app.get(ACTIVE_WORKER_CHATS_KEY)
        if worker_chats:
            busy.update(norm(f) for f in worker_chats())
        for chat in chats:
            key = norm(str(chat.original))
            chat.row['protected'] = 'running' if key in busy else 'linked' if key in linked else ''
        if req.method in ('GET', 'HEAD'):
            return {'sessions': [c.row for c in chats], 'projects': projects}
        action = body['action']
        if action == 'purgeProject' and norm(body['project']) in busy_projects:
            raise library.Conflict('工程仍有任务运行，请稍后重试')
        if action in ('trash', 'purgeProject'):
            changing.update(norm(str(c.path)) for c in chats if not c.row['protected'])
        try:
            result = await asyncio.to_thread(library.apply, chats, body)
            if action in ('purge', 'purgeProject') and result['files']:
                await asyncio.to_thread(forget_purged_drafts, result['files'])
            if changing:
                removed = {norm(f) for f in result['files']}
                # Release idle Pi handles so a future switch cannot reuse a deleted chat.
                for hub in list(hubs):
                    for s in list(hub.sessions):
                        if norm(s.session_file) in removed and not s.running:
                            await hub.release(s)
            if single and result['skipped']:
                raise library.Conflict('对话正在使用、关联任务或文件被占用，未删除')
            return result
        finally:
            changing.clear()

    app.router.add_get('/api/sessions/manage', handle)
    app.router.add_post('/api/sessions/manage', handle)
    app.router.add_delete('/api/session', handle)
    return changing
