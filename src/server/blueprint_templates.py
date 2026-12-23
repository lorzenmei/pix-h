"""Portable blueprint documents: no authority, filesystem roots or execution state."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from aiohttp import web

import config_store
from blueprint_drafts import _Error, _tasks, _text, parallel_limit
from superagent_plan import validate_dispatch_plan

_FORMAT = 'pix-blueprint/v1'
_SLOT = re.compile(r'\{\{([\w.-]{1,40})\}\}')
_MAX_SIZE = 512 * 1024


def has_placeholders(goal, tasks):
    return (any('{{' in s for s in _fields(goal, tasks)) or
            any('{{' in s for t in tasks for s in [t['name'], *t.get('acceptance', [])]))


def _fields(goal, tasks):
    yield goal
    for t in tasks:
        yield t['task']
        yield t.get('retryGuidance', '')
        yield from t.get('writePaths', [])


def _parameters(doc):
    keys = {}
    count = 0
    for field in _fields(doc['goal'], doc['tasks']):
        for slot in _SLOT.finditer(field):
            keys[slot[1]] = None
            count += 1
        if '{{' in _SLOT.sub('', field):
            raise _Error('参数请使用 {{名称}}，名称限 1–40 个字母、数字、中文、点、横线或下划线')
    if len(keys) > 24 or count > 128:
        raise _Error('最多 24 个参数，合计出现不超过 128 次')
    return list(keys)


def _document(raw):
    if (not isinstance(raw, dict) or raw.get('format') != _FORMAT or
            raw.keys() - {'format', 'title', 'goal', 'tasks', 'maxParallel'}):
        raise _Error('仅支持 pix-blueprint/v1 模板，不接受执行状态、会话或其他字段')
    title = _text(raw.get('title'), 'title', 100).strip()
    goal = _text(raw.get('goal'), 'goal', 10000).strip()
    if not title or not goal:
        raise _Error('请填写模板名称与工程目标')
    _tasks(raw.get('tasks'))
    tasks = validate_dispatch_plan(raw['tasks'])
    for task in tasks:
        task.setdefault('writePaths', [])
        if any('{{' in s for s in [task['name'], *task.get('acceptance', [])]):
            raise _Error('节点名称和验收命令不能使用模板参数')
    doc = dict(format=_FORMAT, title=title, goal=goal, tasks=tasks)
    limit = parallel_limit(raw.get('maxParallel'))
    if limit is not None:
        doc['maxParallel'] = limit
    _parameters(doc)
    if len(_encode(doc).encode()) > _MAX_SIZE:
        raise _Error('模板过大，最大 512 KiB', 413)
    return doc


def _encode(doc):
    return json.dumps(doc, ensure_ascii=False, separators=(',', ':'))


def _render(doc, values):
    if not isinstance(values, dict) or set(values) != set(_parameters(doc)):
        raise _Error('请填写全部模板参数，不要添加额外字段')
    for key, value in values.items():
        if not _text(value, key, 512).strip() or any(c in value for c in ('{{', '}}', '\r', '\n')):
            raise _Error('参数不能留空、嵌套或换行')

    def replace(s):
        return _SLOT.sub(lambda match: values[match[1]].strip(), s)

    tasks = []
    for t in doc['tasks']:
        item = dict(t, task=replace(t['task']), writePaths=[replace(p) for p in t['writePaths']])
        if 'retryGuidance' in t:
            item['retryGuidance'] = replace(t['retryGuidance'])
        tasks.append(item)
    # Validate expanded paths, graph and lengths again. No expression or command evaluation.
    result = _document(dict(doc, goal=replace(doc['goal']), tasks=tasks))
    if _parameters(result):
        raise _Error('参数替换后仍有占位符')
    return {k: result[k] for k in ('goal', 'tasks', 'maxParallel') if k in result}


_BUILTINS = {
    'pix-release': dict(format=_FORMAT, title='Pix-H · 发布前检查', goal='复核 Pix-H {{版本}} 的发布准备情况',
                        maxParallel=1, tasks=[
        dict(taskKey='changes', name='release-review', task='只读核对 {{版本}} 变更、版本号、发行说明与未提交文件，列出遗漏。'),
        dict(taskKey='packaging', name='host-review', stage=2,
             task='检查 onefile 构建入口、版本命名和内置后端自检。只运行指定离线测试，不打包、不发布。',
             acceptance=['python -m unittest tests.test_packaging_size tests.test_portable_naming']),
    ]),
    'dsh-review': dict(format=_FORMAT, title='DSH · 插件兼容性验收', goal='评估 {{插件}} 的 Pix-H 兼容性', tasks=[
        dict(taskKey='contract', name='contract-review', task='只读分析 {{插件}} 的本地清单、宿主依赖和权限。缺少资料请注明，不联网安装。'),
        dict(taskKey='client', name='client-review', task='只读对照 {{插件}} 的客户端入口、插槽和 SDK 支持情况，不更改上游代码。'),
        dict(taskKey='report', name='compatibility-review', stage=2,
             task='结合前序证据，归纳 {{插件}} 已支持、受限、未验证能力，并给出离线回归建议。不得修改配置、授权或调用模型做测试。'),
    ]),
}


def _summary(key, doc, stamp):
    return dict(id=key, title=doc['title'], taskCount=len(doc['tasks']), parameters=_parameters(doc),
                updatedAt=stamp, builtin=key in _BUILTINS)


def _store(op, project, body):
    key = _text(body.get('id', ''), 'id', 64)
    root = config_store.PIX_DIR
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / 'blueprint_drafts.sqlite3')) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS templates (
            project TEXT, id TEXT, document TEXT, updated REAL, PRIMARY KEY(project,id))''')
        if op == 'list':
            rows = db.execute('SELECT id,document,updated FROM templates WHERE project=? ORDER BY updated DESC', (project,))
            entries = [_summary(k, json.loads(data), stamp) for k, data, stamp in rows]
            return {'templates': entries + [_summary(k, d, 0) for k, d in _BUILTINS.items()]}
        if op == 'save':
            doc = _document(body.get('document'))
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT COUNT(*) FROM templates WHERE project=?', (project,)).fetchone()[0] >= 64:
                raise _Error('每个工程最多保存 64 个模板', 409)
            key = str(uuid4())
            db.execute('INSERT INTO templates VALUES(?,?,?,?)', (project, key, _encode(doc), time.time()))
            return {'id': key}
        if op == 'delete':
            if db.execute('DELETE FROM templates WHERE project=? AND id=?', (project, key)).rowcount != 1:
                raise _Error('模板不存在或不可删除', 404)
            return {}
        if key in _BUILTINS:
            doc = _document(_BUILTINS[key])
        else:
            row = db.execute('SELECT document FROM templates WHERE project=? AND id=?', (project, key)).fetchone()
            if not row:
                raise _Error('模板不存在', 404)
            doc = _document(json.loads(row[0]))
        if op == 'get':
            return {'document': doc}
        cwd = Path(config_store.get_project_main_folder(project))
        if not cwd.is_absolute() or not cwd.is_dir():
            raise _Error('工程主目录不存在')
        return {'plan': dict(_render(doc, body.get('values')), workspace=str(cwd))}


def _skills(body):
    from composer_add_routes import discover_local_skills
    if config_store.get_skills_mode() == 'off':
        raise _Error('请先在设置中启用 Skills', 403)
    entries = discover_local_skills(use_cache=False)
    if 'name' not in body:
        return {'skills': [s['name'] for s in entries]}
    name = _text(body['name'], 'name', 128)
    found = next((s for s in entries if s['name'] == name), None)
    if not found:
        raise _Error('本机未找到该 Skill', 404)
    path = Path(found['path'])
    if path.name != 'SKILL.md' or path.is_symlink() or not path.is_file():
        raise _Error('Skill 不可用')
    with path.open('r', encoding='utf-8-sig') as stream:
        excerpt = stream.read(4001)
    return {'excerpt': excerpt[:4000], 'truncated': len(excerpt) > 4000}


def _extract(runtime, registered, body):
    batch = _text(body.get('batchId'), 'batchId', 128)
    plan = runtime.batch_history_plan(batch, config_store.project_folders(registered))
    if not plan:
        raise _Error('当前工程未找到该批次', 404)
    row = next((b for b in runtime.board_batch_rows() if b['batchId'] == batch), None)
    if (not row or row['status'] != 'completed' or not row['finishedAt'] or row['counts']['needsHuman']
            or row['counts']['done'] != len(plan['tasks']) or row['verifiedCount'] != row['requiredChecks']):
        raise _Error('只能直接提取已完成且通过验收的批次；其他批次请先复制为草案核对', 409)
    plan.pop('workspace')
    return {'document': dict(plan, format=_FORMAT, title=plan['goal'].splitlines()[0][:100])}


def register_blueprint_templates(app, runtime):
    async def action(req):
        try:
            if not config_store.get_market_native_enabled('pix-blueprint'):
                raise _Error('蓝图插件未启用', 403)
            raw = bytearray()
            async for chunk in req.content.iter_chunked(65536):
                if len(raw) + len(chunk) > 1024 * 1024:
                    raise _Error('请求过大', 413)
                raw.extend(chunk)
            body = json.loads(raw.decode('utf-8'))
            if not isinstance(body, dict):
                raise _Error('请求格式无效')
            project = _text(body.get('project'), 'project', 4096)
            registered = next((p for p in config_store.list_projects() if p['path'] == project), None)
            if not registered:
                raise _Error('请选择已登记工程')
            op = req.path.rsplit('/', 1)[1]
            if op == 'extract':
                body = _extract(runtime(), registered, body)
                op = 'save'
            if op == 'skills':
                result = await asyncio.to_thread(_skills, body)
            else:
                result = await asyncio.to_thread(_store, op, project, body)
            return web.json_response({'ok': True, **result}, headers={'Cache-Control': 'no-store'})
        except _Error as exc:
            return web.json_response({'error': str(exc)}, status=exc.status)
        except (UnicodeError, RecursionError):
            return web.json_response({'error': '模板编码或嵌套无效'}, status=400)
        except ValueError as exc:
            return web.json_response({'error': str(exc)}, status=400)
        except (sqlite3.Error, OSError):
            return web.json_response({'error': '无法读取或保存蓝图资源'}, status=503)

    for op in ('list', 'get', 'save', 'delete', 'render', 'extract', 'skills'):
        app.router.add_post('/api/blueprint/templates/' + op, action)
