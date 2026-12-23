"""Blueprint-only draft/launch flow; SuperAgent still owns all actual execution."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from functools import partial
import hashlib
import json
import sqlite3
from pathlib import Path
from uuid import UUID

from aiohttp import web

import config_store
from blueprint_context import ContextError, adjustment_text, chat_context, planning_prompt
from blueprint_drafts import launch_source, parallel_limit, record_batch
from blueprint_schedule import Reservation, Reservations, binding, valid_run_at
from blueprint_templates import has_placeholders
from superagent_plan import plan_write_conflicts, validate_dispatch_plan


def _matches_saved_tasks(source: dict, assignments: list[dict]) -> bool:
    # The editor retains blank lines while typing. Apply its launch normalization
    # before consuming a saved revision, so unrelated tasks cannot retire the draft.
    prepared = []
    for raw in source['tasks']:
        task = dict(raw)
        for key in ('writePaths', 'acceptance'):
            task[key] = [s.strip() for s in raw.get(key, []) if s.strip()]
        if not task.get('retryGuidance', '').strip():
            task.pop('retryGuidance', None)
        prepared.append(task)
    try:
        return validate_dispatch_plan(prepared) == [{'acceptance': [], **item} for item in assignments]
    except ValueError:
        return False


def register_blueprint_routes(app, *, runtime, epoch, halt, router):
    # Intentionally independent of SuperAgent's direct-dispatch planning lock.
    planning = asyncio.Lock()
    previews = asyncio.Lock()
    launches: OrderedDict[str, tuple[str, int, dict]] = OrderedDict()
    schedules = Reservations(app, epoch)

    async def action(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except (ValueError, TypeError, RecursionError):
            body = None
        return await process(req.path, body)

    async def process(path: str, body: dict, due: Reservation | None = None) -> web.Response:
        from worker_routes import _error, _safe_router_error, _select_models

        if not isinstance(body, dict):
            return _error("invalid_request", "请求格式无效")
        if not config_store.get_market_native_enabled("pix-blueprint"):
            return _error("blueprint_disabled", "蓝图插件未启用", 403)
        goal, project = body.get("goal"), body.get("project")
        if path in ('/api/blueprint/history', '/api/blueprint/schedule/list', '/api/blueprint/schedule/cancel'):
            registered = next((item for item in config_store.list_projects() if item['path'] == project), None)
            if registered is None:
                return _error("invalid_project", "请选择已登记工程")
            if path != '/api/blueprint/history':
                return schedules.manage(project, body, cancel=path.endswith('/cancel'))
            batch_id = body.get("batchId")
            if not isinstance(batch_id, str) or not batch_id.strip() or len(batch_id) > 128 or "\0" in batch_id:
                return _error("invalid_batch", "请选择有效的历史批次")
            rt = runtime()
            try:
                plan = rt.batch_history_plan(batch_id, config_store.project_folders(registered))
            except ValueError as exc:
                return _error("history_unavailable", str(exc), 409)
            if plan is None:
                return _error("batch_not_found", "当前工程工作区中未找到该批次，可能已清理", 404)
            return web.json_response({"ok": True, **plan})

        preview = path == '/api/blueprint/preview'
        is_plan = path == '/api/blueprint/plan'
        scheduled = path == '/api/blueprint/schedule/create'
        tasks = body.get('tasks')
        if not preview:
            change = body.get('adjustment') if is_plan else None
            if any(isinstance(text, str) and 'sjhp-peace' in text for text in (goal, change)) or any(
                isinstance(value, str) and "sjhp-peace" in value
                for item in (tasks if isinstance(tasks, list) else []) if isinstance(item, dict)
                for value in item.values()
            ):
                halt()
                return _error("terminated", "[pix] 终止密钥已确认, 一切行为已停止。", 409)
            if not isinstance(goal, str) or not goal.strip() or len(goal.strip()) > 10000 or "\0" in goal:
                return _error("invalid_goal", "目标不能为空或超过 10000 字符")
            goal = goal.strip()
        if not isinstance(project, str) or project not in {item['path'] for item in config_store.list_projects()}:
            return _error("invalid_project", "请选择已登记工程")
        cwd = Path(config_store.get_project_main_folder(project))
        if not cwd.is_absolute() or not cwd.is_dir():
            return _error("invalid_workspace", "工作目录不存在")
        if is_plan or preview:
            lock = previews if preview else planning
            if not preview and planning.locked():
                return _error("blueprint_planning", "蓝图正在生成另一份计划", 409)
            async with lock:
                generation = epoch()
                try:
                    adjustment = '' if preview else adjustment_text(body)
                except ContextError as exc:
                    return _error('invalid_adjustment', str(exc))
                history = structure = ''
                pinned = not preview and 'contextId' in body
                if pinned and ('chat' not in body or not isinstance(body['contextId'], str)):
                    return _error('invalid_chat', '上下文标识需要对应的会话引用')
                if preview or 'chat' in body:
                    chat = body.get('chat')
                    try:
                        history, structure, context_id = await asyncio.to_thread(chat_context, project, cwd, chat)
                    except ContextError as exc:
                        if pinned:
                            return _error('context_changed', '上下文已变化或不可用，请重新预览', 409)
                        return _error('invalid_chat', str(exc))
                    if ((pinned and body['contextId'] != context_id)
                            or Path(config_store.get_project_main_folder(project)) != cwd):
                        return _error('context_changed', '上下文已变化，请重新预览', 409)
                    if epoch() != generation or not config_store.get_market_native_enabled('pix-blueprint'):
                        return _error('plan_cancelled', '蓝图规划已取消', 409)
                    if preview:
                        return web.json_response({'ok': True, 'history': history, 'structure': structure,
                                                  'contextId': context_id},
                                                 headers={'Cache-Control': 'no-store'})
                prompt = planning_prompt(goal, adjustment, history, structure)
                models = _select_models()
                if not models:
                    return _error("model_missing", "请先配置可用的文本模型")
                for model in models:
                    try:
                        result = await asyncio.to_thread(router, model, prompt, str(cwd))
                    except Exception as exc:
                        failure = _safe_router_error(exc, model)
                        if epoch() != generation or not config_store.get_market_native_enabled("pix-blueprint"):
                            return _error("plan_cancelled", "蓝图规划已取消", 409)
                        continue
                    if epoch() != generation or not config_store.get_market_native_enabled("pix-blueprint"):
                        return _error("plan_cancelled", "蓝图规划已取消", 409)
                    if result is None:
                        return _error("invalid_plan", "Router 未返回可编辑的计划，可改用手动添加节点")
                    return web.json_response({"ok": True, "tasks": result, "workspace": str(cwd)})
                return _error("model_request_failed", failure)

        revision = body.get('draftRevision')
        if scheduled:
            if body.get('authorized') is not True:
                return _error('authorization_required', '请明确授权本次定时执行')
            if type(revision) is not int or not 1 <= revision < 2**53 or not isinstance(body.get('requestId'), str):
                return _error('draft_required', '只能预约已保存的草案版本')
            if due is None and not valid_run_at(body.get('runAt')):
                return _error('invalid_run_at', '请选择未来七天内的执行时间（Unix 秒）')
        try:
            token = str(UUID(str(body.get("requestId"))))
            limit = parallel_limit(body.get('maxParallel'))
            assignments = validate_dispatch_plan(tasks)
        except ValueError as exc:
            return _error("invalid_plan", str(exc))
        if has_placeholders(goal, assignments):
            return _error('unfilled_parameters', '请填写所有模板参数后再执行')
        if body.get("workspace") != str(cwd):
            return _error("workspace_changed", "工程主目录已变化，请重新打开蓝图草案。", 409)
        # Always enforce explicit, scoped write paths for drafts (empty is read-only).
        for item in assignments:
            item.setdefault("writePaths", [])
        # For persisted drafts requestId is the stable draft UUID, including across editor restarts.
        signature = hashlib.sha256(json.dumps([project, str(cwd), goal, assignments, revision, limit], sort_keys=True).encode()).hexdigest()
        generation = due.generation if due else epoch()
        conflicts = [] if token in launches else await asyncio.to_thread(plan_write_conflicts, assignments, str(cwd), limit)
        source = None
        if 'draftRevision' in body and token not in launches:
            try:
                source = await launch_source(project, token, revision)
            except (OSError, sqlite3.Error):
                return _error('draft_unavailable', '无法读取草案，未启动任务', 503)
            if token not in launches and (source is None or source['workspace'] != str(cwd)
                                          or source['goal'].strip() != goal or source.get('maxParallel') != limit
                                          or not _matches_saved_tasks(source, assignments)):
                return _error('draft_changed', '草案已变更、删除或执行，请刷新后再试。', 409)
        # Recheck after the async read. Admission below has no await until the receipt is cached.
        if token in launches:
            prior, status, result = launches[token]
            if scheduled or prior != signature:
                return _error("request_conflict", "此请求已提交，请重新打开草案。", 409)
            return web.json_response(result, status=status)
        if schedules.closed or generation != epoch() or not config_store.get_market_native_enabled('pix-blueprint'):
            return _error('plan_cancelled', '蓝图执行已取消', 409)
        if due is None and schedules.reserved(token):
            return _error('already_scheduled', '此草案已预约，请先取消原预约。', 409)
        registered = next((item for item in config_store.list_projects() if item['path'] == project), None)
        if not registered or Path(config_store.get_project_main_folder(project)) != cwd or not cwd.is_dir():
            return _error('workspace_changed', '工程目录已变化，请重新核对。', 409)
        if conflicts:
            if scheduled:
                return _error('write_conflict', '定时执行不允许并行写入冲突。', 409, conflicts=conflicts)
            confirmation = hashlib.sha256((token + signature + json.dumps(conflicts)).encode()).hexdigest()
            if body.get('conflictId') != confirmation:
                return _error('write_conflict', '并行节点可能写入同一位置，尚未启动任务。', 409,
                              conflicts=conflicts, conflictId=confirmation)
        if not config_store.get_superagent_enabled():
            return _error("disabled", "SuperAgent 尚未启用")
        rt = runtime()
        if rt.paused or (scheduled and config_store.get_superagent_paused()):
            return _error("paused", "SuperAgent 已暂停处理，请到 SuperAgent 恢复。", 409)
        models = _select_models()
        roles = config_store.get_superagent_role_models()
        worker_model = roles.get('worker') or (models[0] if models else None)
        if scheduled and roles.get('worker'):
            # A role override can outlive its provider and need not be a router candidate.
            from worker_routes import _resolve_model_entry, list_dsh_adaptation_models
            if not _resolve_model_entry(worker_model, models):
                worker_model = _resolve_model_entry(worker_model, list_dsh_adaptation_models())
                if worker_model:
                    models = [*models, worker_model]
        if not worker_model:
            return _error("model_missing", "请先配置可用的文本模型")
        if scheduled:
            if source is None:
                return _error('draft_required', '只能预约已保存的草案版本')
            try:
                stamp = binding(source, registered, cwd, models, roles)
            except (OSError, RuntimeError):
                return _error('workspace_changed', '工程目录不可用，请重新核对。', 409)
            if due is None:
                # Retain only the validated launch payload, not the request, credentials,
                # conflict confirmations or arbitrary extra fields from the client.
                reviewed = dict(project=project, workspace=str(cwd), goal=goal, tasks=assignments,
                                requestId=token, draftRevision=revision, maxParallel=limit, authorized=True)
                entry = Reservation(project, token, goal, body['runAt'], generation, stamp)
                return schedules.reserve(entry, partial(process, path, reviewed))
            if due.binding != stamp:
                return _error('schedule_changed', '草案、工程或模型已变化，未执行预约。', 409)
            if not due.on_time():
                return _error('schedule_expired', '已错过预约时间，未启动任务。', 409)
        batch = rt.begin_batch(goal, str(cwd), planning=True, max_parallel=limit,
                               worker_model={key: worker_model[key] for key in ("provider", "id")})
        result = rt.submit_plan(batch.batch_id, assignments)
        rt.close_dispatch(batch.batch_id, outcome="" if result.get("ok") else "blocked", result=result.get("error", ""))
        status = 200 if result.get("ok") else 400
        result = {**result, "batchId": batch.batch_id}
        if result.get("ok"):
            launches[token] = (signature, status, result)
            if len(launches) > 128:
                launches.popitem(last=False)
            if source:
                await record_batch(project, result, source['sessionFile'], source)
        return web.json_response(result, status=status)

    app.router.add_post("/api/blueprint/history", action)
    app.router.add_post("/api/blueprint/preview", action)
    app.router.add_post("/api/blueprint/plan", action)
    app.router.add_post("/api/blueprint/launch", action)
    for op in ('create', 'list', 'cancel'):
        app.router.add_post('/api/blueprint/schedule/' + op, action)
