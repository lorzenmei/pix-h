"""Project-scoped Blueprint persistence. Drafts and session references are inert data."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
import logging
from pathlib import Path
import sqlite3
import time
from uuid import UUID

from aiohttp import web

import config_store

_MAX_BODY = 1024 * 1024
_MAX_LINKS = 512
_MAX_DRAFTS = 128
_TEXT = {'taskKey': 64, 'name': 128, 'task': 16000, 'retryGuidance': 2000}
_LISTS = {'dependsOn': 64, 'writePaths': 512, 'acceptance': 2000}


class _Error(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _text(value, field: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or '\0' in value:
        raise _Error(f'{field} 必须是最多 {limit} 字符的字符串')
    value.encode('utf-8')  # Reject unpaired surrogates before binding SQLite parameters.
    return value


def parallel_limit(value: object) -> int | None:
    if value is not None and (type(value) is not int or not 1 <= value <= 16):
        raise ValueError('本次并发上限必须为 1 到 16 的整数，或留空跟随全局')
    return value


def _tasks(tasks) -> str:
    # Blank fields, unfinished commands and broken dependencies are valid while editing.
    if not isinstance(tasks, list) or len(tasks) > 16:
        raise _Error('tasks 必须是最多 16 项的数组')
    for task in tasks:
        if not isinstance(task, dict) or task.keys() - _TEXT.keys() - _LISTS.keys() - {'stage'}:
            raise _Error('任务字段无效')
        for key, limit in _TEXT.items():
            if key != 'retryGuidance' or key in task:
                _text(task.get(key), key, limit)
        stage = task.get('stage', 1)
        if type(stage) is not int or not 1 <= stage <= 16:
            raise _Error('stage 必须是 1 到 16 的整数')
        for key, limit in _LISTS.items():
            values = task.get(key, [])
            if not isinstance(values, list) or len(values) > 64:
                raise _Error(f'{key} 必须是最多 64 项的数组')
            for value in values:
                _text(value, key, limit)
    return json.dumps(tasks, ensure_ascii=False, separators=(',', ':'))


def _validate(op: str, body: dict) -> dict:
    project = _text(body.get('project'), 'project', 4096)
    if not project or not any(item['path'] == project for item in config_store.list_projects()):
        raise _Error('请选择已登记工程')
    data = {'project': project}
    if op in ('save', 'link', 'conversation'):
        data['sessionFile'] = _text(body.get('sessionFile'), 'sessionFile', 4096)
    if op == 'conversation':
        if not data['sessionFile'].strip():
            raise _Error('请选择已保存的对话')
        return data
    if op == 'list':
        return data
    if op == 'link':
        data['batchId'] = _text(body.get('batchId'), 'batchId', 128)
        if not data['batchId'].strip():
            raise _Error('batchId 不能为空')
        if 'id' not in body and 'revision' not in body:
            return data
    key = _text(body.get('id'), 'id', 36)
    try:
        data['id'] = str(UUID(key))
    except ValueError:
        raise _Error('草案 id 必须是 UUID') from None
    if op == 'get':
        return data
    rev = body.get('revision')
    if type(rev) is not int or not 0 <= rev < 2**53 - 1:
        raise _Error('revision 无效')
    data['revision'] = rev
    if op == 'save':
        try:
            data['maxParallel'] = parallel_limit(body.get('maxParallel'))
        except ValueError as exc:
            raise _Error(str(exc)) from exc
        data.update(goal=_text(body.get('goal'), 'goal', 10000),
                    workspace=_text(body.get('workspace'), 'workspace', 4096),
                    tasks=_tasks(body.get('tasks')), taskCount=len(body['tasks']))
    return data


def _transaction(db: sqlite3.Connection, op: str, data: dict) -> dict:
    if op == 'conversation':
        # This projection is an exact lookup, never a read of the supplied file.
        rows = db.execute('''SELECT id,revision,goal,updatedAt,taskCount,workspace,tasks,maxParallel
                             FROM drafts WHERE project=:project AND sessionFile=:sessionFile
                             ORDER BY updatedAt DESC,rowid DESC LIMIT 8''', data)
        drafts = []
        for row in rows:
            draft = dict(row)
            draft['tasks'] = [{'name': t['name'], 'task': t['task'][:160], 'stage': t.get('stage', 1)}
                              for t in json.loads(draft['tasks'])]
            drafts.append(draft)
        links = db.execute('''SELECT batchId FROM links WHERE project=:project AND sessionFile=:sessionFile
                              ORDER BY rowid DESC''', data)
        return {'drafts': drafts, 'batchIds': [row[0] for row in links]}
    if op == 'list':
        rows = db.execute('''SELECT id,revision,goal,updatedAt,taskCount,sessionFile,workspace
                             FROM drafts WHERE project=:project ORDER BY updatedAt DESC,rowid DESC''', data)
        drafts = [dict(row) for row in rows]
        links = db.execute('SELECT batchId,sessionFile FROM links WHERE project=:project', data)
        return {'drafts': drafts, 'links': {row[0]: row[1] for row in links}}
    if op == 'get':
        row = db.execute('''SELECT id,revision,goal,workspace,sessionFile,tasks,updatedAt,maxParallel
                            FROM drafts WHERE project=:project AND id=:id''', data).fetchone()
        if not row:
            raise _Error('草案不存在', 404)
        draft = {**dict(row), 'tasks': json.loads(row['tasks'])}
        if draft['maxParallel'] is None:
            del draft['maxParallel']
        return {'draft': draft}

    if op == 'save':
        row = db.execute('SELECT revision FROM drafts WHERE project=:project AND id=:id', data).fetchone()
        if data['revision'] != (row[0] if row else 0):
            raise _Error('草案已更改或删除，请刷新', 409)
        if not row:
            count = db.execute('SELECT count(*) FROM drafts WHERE project=:project', data).fetchone()[0]
            if count >= _MAX_DRAFTS:
                raise _Error('工程草案数量已达上限', 409)
        data.update(revision=data['revision'] + 1, updatedAt=time.time())
        db.execute('''INSERT OR REPLACE INTO drafts
                      (project,id,revision,goal,workspace,sessionFile,tasks,taskCount,updatedAt,maxParallel)
                      VALUES (:project,:id,:revision,:goal,:workspace,:sessionFile,:tasks,:taskCount,:updatedAt,:maxParallel)''', data)
        return {'revision': data['revision']}

    if 'id' in data:
        deleted = db.execute('DELETE FROM drafts WHERE project=:project AND id=:id AND revision=:revision', data)
        if deleted.rowcount != 1:
            raise _Error('草案已更改或删除，请刷新', 409)
    if op == 'link':
        db.execute('''INSERT OR REPLACE INTO links (project,batchId,sessionFile)
                      VALUES (:project,:batchId,:sessionFile)''', data)
        db.execute('''DELETE FROM links WHERE rowid IN
                      (SELECT rowid FROM links WHERE project=? ORDER BY rowid DESC LIMIT -1 OFFSET ?)''',
                   (data['project'], _MAX_LINKS))
    return {}


def _handle(op: str, body: dict) -> dict:
    if not config_store.get_market_native_enabled('pix-blueprint'):
        raise _Error('蓝图插件未启用', 403)
    data = _validate(op, body)
    root = config_store.PIX_DIR
    if op == 'conversation' and not (root / 'blueprint_drafts.sqlite3').exists():
        return {'drafts': [], 'batchIds': []}
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / 'blueprint_drafts.sqlite3')) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('''CREATE TABLE IF NOT EXISTS drafts (
            project TEXT, id TEXT, revision INTEGER, goal TEXT, workspace TEXT, sessionFile TEXT,
            tasks TEXT, taskCount INTEGER, updatedAt REAL, maxParallel INTEGER, PRIMARY KEY(project,id))''')
        # Older libraries have no batch cap. Double-check after acquiring the write lock.
        def needs_upgrade():
            return not any(row[1] == 'maxParallel' for row in db.execute('PRAGMA table_info(drafts)'))
        if needs_upgrade():
            db.execute('BEGIN IMMEDIATE')
            if needs_upgrade():
                db.execute('ALTER TABLE drafts ADD COLUMN maxParallel INTEGER')
            db.commit()
        db.execute('''CREATE TABLE IF NOT EXISTS links (
            project TEXT, batchId TEXT, sessionFile TEXT, PRIMARY KEY(project,batchId))''')
        # Serialize version checks with writes across connections, including after a client disconnect.
        db.execute('BEGIN' if op in ('list', 'get', 'conversation') else 'BEGIN IMMEDIATE')
        return _transaction(db, op, data)


async def launch_source(project: str, draft_id: str, revision: int) -> dict | None:
    """Do not launch an editor's stale copy after another window saved or launched it."""
    try:
        data = await asyncio.to_thread(_handle, 'get', {'project': project, 'id': draft_id})
    except _Error:
        return None
    draft = data['draft']
    return draft if type(revision) is int and draft['revision'] == revision else None


async def inherit_batch_link(previous: str, cwd: str, receipt: dict) -> None:
    """Only inherit a stored link for the original batch and current workspace owner."""
    def lookup():
        db_path = config_store.PIX_DIR / 'blueprint_drafts.sqlite3'
        project = config_store.project_folder_map().get(config_store._path_key(cwd))
        if not project or not db_path.is_file():
            return None
        with closing(sqlite3.connect(db_path)) as db:
            return db.execute('SELECT project,sessionFile FROM links WHERE project=? AND batchId=?',
                              (project, previous)).fetchone()
    try:
        row = await asyncio.to_thread(lookup)
        if row and row[1]:
            await record_batch(row[0], receipt, row[1])
    except (sqlite3.Error, OSError, ValueError):
        receipt['linkWarning'] = True


async def record_batch(project: str, receipt: dict, session_file: str, draft: dict | None = None) -> None:
    """A failed navigation update must not turn a successful dispatch into a retry."""
    if not receipt.get('ok') or not (draft or session_file):
        return
    link = dict(project=project, batchId=receipt['batchId'], sessionFile=session_file)
    if draft:
        link.update(id=draft['id'], revision=draft['revision'])
    try:
        await asyncio.to_thread(_handle, 'link', link)
    except (_Error, sqlite3.Error, OSError, ValueError):
        logging.getLogger(__name__).exception('Could not link dispatched batch %s', receipt['batchId'])
        receipt['linkWarning'] = True


def register_blueprint_drafts(app: web.Application, runtime=None) -> None:
    async def action(req: web.Request) -> web.Response:
        try:
            raw = bytearray()
            async for chunk in req.content.iter_chunked(65536):
                if len(raw) + len(chunk) > _MAX_BODY:
                    raise _Error('草案请求过大', 413)
                raw.extend(chunk)
            body = json.loads(raw.decode('utf-8'))
            if not isinstance(body, dict):
                raise _Error('请求格式无效')
            op = req.path.rsplit('/', 1)[1]
            result = await asyncio.to_thread(_handle, op, body)
            if op == 'conversation':
                ids = result.pop('batchIds')
                result.update(batches=[], enabled=config_store.get_superagent_enabled(), paused=False)
                if runtime and (ids or result['drafts']):
                    rt = runtime()
                    result['paused'] = rt.paused
                    if ids:
                        roots = {Path(p) for p in config_store.get_project_folders(body['project'])}
                        linked = set(ids)
                        batches = [b for b in rt.board_batch_rows()
                                   if b['batchId'] in linked and Path(b['cwd']) in roots]
                        # Never hide a still-active batch behind newer finished runs.
                        active = [b for b in batches if not b['finishedAt'] or b['counts'].get('needsHuman')]
                        finished = [b for b in batches if b not in active]
                        result['batches'] = active + finished[:8]
            return web.json_response({'ok': True, **result})
        except _Error as exc:
            return web.json_response({'error': str(exc)}, status=exc.status)
        except (ValueError, RecursionError):
            return web.json_response({'error': '请求格式无效'}, status=400)
        except (sqlite3.Error, OSError):
            logging.getLogger(__name__).exception('Blueprint draft storage failed')
            return web.json_response({'error': '草案存储不可用'}, status=500)

    for op in ('list', 'get', 'save', 'delete', 'conversation'):
        app.router.add_post('/api/blueprint/drafts/' + op, action)
