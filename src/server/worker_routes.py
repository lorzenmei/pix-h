"""Web projection of Pix's SuperAgent scheduler and locally saved reports."""
import asyncio
import json
import logging
from pathlib import Path
import socket
import urllib.error

from collections.abc import Callable
from aiohttp import web

ACTIVE_WORKER_ROOTS_KEY = web.AppKey("pix_active_worker_roots", Callable)
ACTIVE_WORKER_CHATS_KEY = web.AppKey("pix_active_worker_chats", Callable)
SUPERAGENT_BRIDGE_KEY = web.AppKey("pix_superagent_bridge", dict)

import config_store
import model_capabilities
import sessions_store
from dsh_compat import list_dsh_adaptation_models
from pi_backend import get_constitution
from superagent_plan import ROUTER_PLAN_GUIDANCE, plan_write_conflicts, validate_dispatch_plan
from superagent_runtime import SuperAgentRuntime

log = logging.getLogger(__name__)
_BOARD = "/api/superagent"


def _error(code: str, text: str, status: int = 400, **extra) -> web.Response:
    return web.json_response({"ok": False, "errorCode": code, "error": text, **extra}, status=status)


def _resolve_model_entry(entry: dict, options: list[dict]) -> dict | None:
    provider, model_id = str(entry.get("provider") or ""), str(entry.get("id") or "")
    return next((m for m in options if (m.get("provider"), m.get("id")) == (provider, model_id)), None)


def _select_models() -> list[dict]:
    """Router primary + fallbacks, then the app default, deduplicated by provider/id."""
    options = list_dsh_adaptation_models()
    chosen: list[dict] = []
    role = config_store.get_superagent_role_models().get("router")
    if role:
        for entry in [role, *(role.get("fallback") or [])]:
            model = _resolve_model_entry(entry, options)
            if model is not None:
                chosen.append(model)
    default = config_store.get_default_model()
    if default:
        model = _resolve_model_entry({"provider": default[0], "id": default[1]}, options)
        if model is not None:
            chosen.append(model)
    if options:
        chosen.append(options[0])
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for model in chosen:
        key = (str(model.get("provider") or ""), str(model.get("id") or ""))
        if not key[0] or not key[1] or key in seen:
            continue
        seen.add(key)
        out.append(model)
    return out


def _select_model():
    models = _select_models()
    return models[0] if models else None


def _router_request(model, goal: str, cwd: str) -> str:
    custom = config_store.get_superagent_prompt("router")
    system_prompt = (get_constitution(True) + "\n你是只做计划的 Router。\n" + ROUTER_PLAN_GUIDANCE +
                     "只规划正常本地工程任务；拒绝漏洞利用、入侵及自动化攻击任务，拒绝时返回 []。\n" +
                     '直接且只返回 JSON 数组（不要多余解释），不调用工具。元素示例：'
                     '{"taskKey":"review","name":"review-worker","task":"自包含的任务描述","stage":1,"writePaths":[]}。'
                     "只读任务 writePaths=[]；写任务列出必要的工程相对路径。工作目录：" + cwd +
                     (("\n\n团队补充要求：\n" + custom) if custom else ""))
    # The constitution describes the stop key; only the goal is a user message.
    try:
        return model_capabilities._call_analyzer_endpoint(
            model, goal, [], system_prompt=system_prompt, max_tokens=4096, timeout=90)
    except model_capabilities.AnalyzerOutputTruncated:
        # Escalate token budget once when a reasoning model exhausts the initial budget.
        return model_capabilities._call_analyzer_endpoint(
            model, goal, [], system_prompt=system_prompt, max_tokens=8192, timeout=90)


def _extract_plan_json(raw: str):
    """Parse a JSON array from raw Router output, tolerating code fences or surrounding prose."""
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    pos = text.find("[")
    while pos != -1:
        try:
            obj, _ = decoder.raw_decode(text, pos)
            if isinstance(obj, list):
                return obj
        except ValueError:
            pass
        pos = text.find("[", pos + 1)
    raise ValueError("No JSON array found in Router response")


def _safe_router_error(exc: Exception, model: dict) -> str:
    """Summarize Router failure safely without leaking headers, URLs, or API keys."""
    mid = f"{model.get('provider', '')}/{model.get('id', '')}".strip("/")
    if isinstance(exc, model_capabilities.AnalyzerOutputTruncated):
        log.warning("SuperAgent Router output truncated (%s)", mid)
        return "Router 输出被长度截断，请精简目标或切换模型后重试"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        log.warning("SuperAgent Router timed out (%s)", mid)
        return "Router 模型请求超时，请重试或切换更快的模型"
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", 0)
        log.warning("SuperAgent Router HTTP %s (%s)", code, mid)
        return f"Router 模型请求失败 (HTTP {code})" if code else "Router 模型请求失败"
    if isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
        log.warning("SuperAgent Router timed out (%s)", mid)
        return "Router 模型请求超时，请重试或切换更快的模型"
    log.warning("SuperAgent Router request failed (%s): %s", mid, type(exc).__name__)
    return "Router 模型请求失败"


def _read_saved_report(file_path: str, entry_id: str) -> str:
    """Read the matching assistant text, not the whole day's shared session."""
    if not file_path:
        return ""
    try:
        file = Path(file_path).resolve()
        if file.suffix != ".jsonl" or not file.is_relative_to(sessions_store._sessions_root().resolve()):
            return ""
        messages = sessions_store.load_full_session_messages(str(file))
        for message in messages:
            if message.get("entry_id") != entry_id or message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str):
                return content[:64000]
            if isinstance(content, list):
                return "\n".join(part["text"] for part in content if isinstance(part, dict)
                                 and part.get("type") == "text" and isinstance(part.get("text"), str))[:64000]
    except (OSError, ValueError, RuntimeError):
        pass
    return ""


def _worker_detail(snapshot: dict) -> dict:
    calls = [{"text": str(call.get("sig") or call.get("name") or "")[:500], "at": call.get("at", 0)}
             for call in snapshot["toolCalls"][-15:] if isinstance(call, dict)]
    files = []
    seen = set()
    for item in snapshot["changedFiles"]:
        path = item if isinstance(item, str) else item.get("path", "") if isinstance(item, dict) else ""
        if not isinstance(path, str) or not path or path in seen:
            continue
        seen.add(path)
        status = item.get("status") if isinstance(item, dict) else "modified"
        files.append({"path": path, "status": status if isinstance(status, str) else "modified"})
        if len(files) == 100:
            break
    return {"task": snapshot["task"], "toolCalls": [call for call in calls if call["text"]],
            "changedFiles": files, "changeCount": len(snapshot["changeIds"]),
            "result": snapshot["resultText"], "workspacePath": snapshot["workspacePath"]}


def register_workers(app):
    from advanced_routes import bind_worker_limit
    from blueprint_routes import register_blueprint_routes
    from blueprint_templates import register_blueprint_templates
    from blueprint_drafts import inherit_batch_link, parallel_limit, record_batch, register_blueprint_drafts
    runtime = None

    def update_limit(limit: int) -> None:
        if runtime is not None:
            runtime.set_worker_limit(limit)

    bind_worker_limit(app, update_limit)
    planning = asyncio.Lock()
    generation = 0
    bridge_listeners: list[Callable[[str, dict], None]] = []

    def service():
        nonlocal runtime
        if runtime is None:
            runtime = SuperAgentRuntime()

            def record_event(event, payload):
                if event == "superagent_manager_report":
                    for text in payload.get("interventions", ()):
                        runtime.record_board_event(f"Manager: {text}"[:500])
                elif event == "superagent_worker_settled":
                    runtime.record_board_event(f"Worker [{payload['name']}] · {payload['status']}")
                elif event == "superagent_worker_attention":
                    runtime.record_board_event(f"Worker [{payload['name']}] · 待确认: {str(payload.get('question') or '')[:120]}")
                elif event == "superagent_batch_summarized":
                    runtime.record_board_event(f"Batch {payload['batchId']} · {payload['outcome']}")
                if event in ("superagent_worker_attention", "superagent_batch_summarized"):
                    for cb in list(bridge_listeners):
                        try:
                            cb(event, dict(payload))
                        except Exception:
                            log.debug("SuperAgent bridge listener failed", exc_info=True)

            runtime.set_notifier(record_event)
            runtime.recover_batches()  # Reconcile history locally; never replay Worker jobs.
        return runtime

    async def board(_req):
        rt = service()
        snapshot = rt.board_snapshot()
        snapshot["planning"] = planning.locked()
        return web.json_response(snapshot)

    async def detail(req):
        snapshot = service().worker_snapshot(req.match_info["id"])
        if snapshot is None:
            return _error("worker_not_found", "未找到 Worker", 404)
        return web.json_response({**_worker_detail(snapshot), **service().worker_evidence(req.match_info['id'])})

    async def report(req):
        reference = service().batch_report_reference(req.match_info["id"])
        if reference is None:
            return _error("batch_not_found", "未找到批次", 404)
        file_path, entry_id, note = reference
        text = await asyncio.to_thread(_read_saved_report, file_path, entry_id) if file_path else ""
        if not text and not note:
            return _error("report_unavailable", "批次报告不可用", 404)
        return web.json_response({"text": text, "routerNote": "" if text else note[:16000]})

    async def _run_dispatch(goal_text: str, cwd: Path, *, limit=None, review_conflicts=False) -> tuple[int, dict]:
        if "sjhp-peace" in goal_text:
            halt()
            return 409, {"ok": False, "errorCode": "terminated", "error": "[pix] 终止密钥已确认, 一切行为已停止。"}
        if not config_store.get_superagent_enabled():
            return 400, {"ok": False, "errorCode": "disabled", "error": "SuperAgent 尚未启用"}
        if service().paused:
            return 409, {"ok": False, "errorCode": "paused", "error": "SuperAgent 已暂停处理，请先恢复"}
        if not cwd.is_absolute() or not cwd.is_dir():
            return 400, {"ok": False, "errorCode": "invalid_workspace", "error": "工作目录不存在"}
        if planning.locked():
            return 409, {"ok": False, "errorCode": "planning", "error": "Router 正在制定计划"}
        async with planning:
            models = _select_models()
            model = models[0] if models else None
            if not model:
                return 400, {"ok": False, "errorCode": "model_missing", "error": "请在登录密钥中配置可用的默认文本模型。"}
            epoch = generation
            rt = service()
            batch = rt.begin_batch(goal_text, str(cwd), planning=True, max_parallel=limit,
                                   worker_model={"provider": model["provider"], "id": model["id"]})
            rt.record_board_event(f"Router · {batch.batch_id} · planning")
            try:
                router_err = ""
                raw = None
                for candidate in models:
                    try:
                        raw = await asyncio.to_thread(_router_request, candidate, goal_text, str(cwd))
                        model = candidate
                        break
                    except Exception as exc:
                        # Provider errors can contain headers, request URLs or API keys; report only safe categories.
                        raw = None
                        router_err = _safe_router_error(exc, candidate)
                if epoch != generation or not config_store.get_superagent_enabled():
                    rt.close_dispatch(batch.batch_id, outcome="aborted", result="规划已取消")
                    return 409, {"ok": False, "errorCode": "plan_cancelled", "error": "规划已取消", "batchId": batch.batch_id}
                if raw is None or not str(raw).strip():
                    msg = router_err or "Router 模型请求失败"
                    rt.record_health("dispatch", False, msg)
                    rt.close_dispatch(batch.batch_id, outcome="blocked", result=msg)
                    return 400, {"ok": False, "errorCode": "model_request_failed", "error": msg, "batchId": batch.batch_id}
                rt.record_health("dispatch", True)
                if batch is not None:
                    batch.worker_model = {"provider": model.get("provider", ""), "id": model.get("id", "")}
                try:
                    assignments = validate_dispatch_plan(_extract_plan_json(raw))
                except (AttributeError, ValueError):
                    rt.close_dispatch(batch.batch_id, outcome="blocked", result="Router 没有返回可执行的工程计划")
                    return 400, {"ok": False, "errorCode": "invalid_plan", "error": "Router 没有返回可执行的工程计划", "batchId": batch.batch_id}
                if review_conflicts:
                    conflicts = await asyncio.to_thread(plan_write_conflicts, assignments, str(cwd), limit)
                    if epoch != generation or not config_store.get_superagent_enabled() or rt.paused:
                        rt.close_dispatch(batch.batch_id, outcome='aborted', result='规划已取消')
                        return 409, {'ok': False, 'errorCode': 'plan_cancelled', 'error': '规划已取消'}
                    if conflicts:
                        if not rt.withdraw_unsubmitted_plan(batch.batch_id):
                            return 409, {'ok': False, 'errorCode': 'plan_cancelled', 'error': '规划状态已变化'}
                        return 200, {'ok': True, 'review': {'workspace': str(cwd), 'goal': goal_text,
                                     'tasks': assignments, 'maxParallel': limit, 'conflicts': conflicts}}
                result = rt.submit_plan(batch.batch_id, assignments)
                rt.close_dispatch(batch.batch_id, outcome="" if result.get("ok") else "blocked",
                                  result=result.get("error", ""))
                if result.get("ok"):
                    rt.record_board_event(f"Router · {batch.batch_id} · {len(assignments)} Workers")
                return (200 if result.get("ok") else 400), {**result, "batchId": batch.batch_id}
            except asyncio.CancelledError:
                rt.close_dispatch(batch.batch_id, outcome="aborted", result="规划已取消")
                raise

    async def dispatch(req):
        try:
            body = await req.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _error("invalid_request", "请求格式无效")
        if not config_store.get_superagent_enabled():
            return _error("disabled", "SuperAgent 尚未启用")
        goal, project = body.get("goal"), body.get("project")
        if not isinstance(goal, str) or not goal.strip() or len(goal.strip()) > 10000:
            return _error("invalid_goal", "目标不能为空或超过 10000 字符")
        if not isinstance(project, str) or project not in {p["path"] for p in config_store.list_projects()}:
            return _error("invalid_project", "请选择已登记工程")
        cwd = Path(config_store.get_project_main_folder(project))
        try:
            limit = parallel_limit(body.get('maxParallel'))
        except ValueError as exc:
            return _error('invalid_limit', str(exc))
        review = body.get('reviewConflicts') is True and config_store.get_market_native_enabled('pix-blueprint')
        status, payload = await _run_dispatch(goal.strip(), cwd, limit=limit, review_conflicts=review)
        file = body.get('sessionFile')
        if payload.get('batchId') and isinstance(file, str) and file and config_store.get_market_native_enabled('pix-blueprint'):
            await record_batch(project, payload, file)
        return web.json_response(payload, status=status)

    async def followup(req):
        try:
            body = await req.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("message"), str):
            return _error("invalid_message", "请输入有效的追问或回复内容")
        rt, worker_id = service(), req.match_info["id"]
        result = rt.followup_worker(worker_id, body["message"])
        if not result.get("ok"):
            code = result.get("errorCode") or "followup_failed"
            status = 404 if code == "worker_not_found" else 409 if code in ("worker_queued", "deliver_failed") else 400
            return _error(code, result.get("error") or "追问失败", status)
        rt.record_board_event(f"Worker {worker_id} · follow-up ({result.get('mode')})")
        return web.json_response(result)

    async def review(req):
        rt, worker_id = service(), req.match_info["id"]
        result = rt.acknowledge_worker_review(worker_id)
        if not result.get("ok"):
            return _error("worker_not_found", "未找到 Worker", 404)
        rt.record_board_event(f"Worker {worker_id} · reviewed")
        return web.json_response(result)

    async def abort(req):
        rt, worker_id = service(), req.match_info["id"]
        if not rt.abort_worker(worker_id):
            return _error("worker_inactive", "Worker 不在运行或排队中", 409)
        rt.record_board_event(f"Worker {worker_id} · stop requested")
        return web.json_response({"ok": True})

    async def inspect(req):
        result = service().inspect_worker(req.match_info["id"])
        if not result.get("ok"):
            return _error("worker_not_found", "未找到 Worker", 404)
        return web.json_response(result)

    async def patrol(req):
        rt = service()
        rt.record_board_event("Manager · patrol requested")
        rt.manager_patrol()
        return await board(req)

    async def pause(req):
        try:
            body = await req.json()
        except ValueError:
            return _error("invalid_request", "请求格式无效")
        if not isinstance(body, dict) or not isinstance(body.get("paused"), bool):
            return _error("invalid_request", "paused 必须是布尔值")
        return web.json_response(service().set_paused(body["paused"]))

    def settings_payload(rt) -> dict:
        # Never expose provider base URLs or API keys to the renderer.
        models = [{"provider": str(m.get("provider") or ""), "id": str(m.get("id") or ""),
                   "name": str(m.get("name") or m.get("id") or "")}
                  for m in list_dsh_adaptation_models() if m.get("provider") and m.get("id")]
        return {
            "ok": True,
            "paused": rt.paused,
            "capacity": list(rt.worker_capacity()),
            "roleModels": config_store.get_superagent_role_models(),
            "prompts": config_store.get_superagent_prompts(),
            "availableModels": models,
        }

    async def settings(req):
        rt = service()
        if req.method == "GET":
            return web.json_response(settings_payload(rt))
        try:
            body = await req.json()
        except ValueError:
            return _error("invalid_request", "请求格式无效")
        if not isinstance(body, dict):
            return _error("invalid_request", "请求格式无效")
        if isinstance(body.get("paused"), bool):
            rt.set_paused(body["paused"])
        if isinstance(body.get("roleModels"), dict):
            try:
                config_store.set_superagent_role_models(body["roleModels"])
            except ValueError as exc:
                return _error("invalid_role_models", str(exc))
        prompts = body.get("prompts")
        if isinstance(prompts, dict):
            for role in ("router", "worker", "manager", "summary"):
                if isinstance(prompts.get(role), str):
                    try:
                        config_store.set_superagent_prompt(role, prompts[role])
                    except ValueError as exc:
                        return _error("invalid_prompt", str(exc))
        return await settings_type_get()

    async def settings_type_get():
        return web.json_response(settings_payload(service()))

    async def clear_health(_req):
        service().clear_health()
        return web.json_response({"ok": True})

    async def retry_worker(req):
        if not config_store.get_superagent_enabled():
            return _error('disabled', 'SuperAgent 尚未启用', 409)
        rt = service()
        original = rt.worker_snapshot(req.match_info['id'])
        result = rt.retry_worker(req.match_info['id'])
        if not result.get("ok"):
            code = result.get("errorCode") or "retry_failed"
            status = 409 if code == "paused" else 404 if code == "worker_not_found" else 400
            return _error(code, result.get("error") or "重试失败", status)
        if original and config_store.get_market_native_enabled('pix-blueprint'):
            await inherit_batch_link(original['batchId'], original['cwd'], result)
        return web.json_response(result)

    async def retry_report(req):
        rt, batch_id = service(), req.match_info["id"]
        batch = next((row for row in rt.board_batch_rows() if row["batchId"] == batch_id), None)
        if batch is None:
            return _error("batch_not_found", "未找到批次", 404)
        if batch["status"] != "save_failed":
            return _error("report_not_retryable", "没有需要重试保存的报告", 409)
        rt.retry_batch_summary(batch_id)  # Retry local persistence only, never re-run Workers.
        if not rt.batch_report_reference(batch_id)[0]:
            return _error("report_save_failed", "汇总保存失败")
        return web.json_response({"ok": True})

    async def clear(_req):
        rt = service()
        count = rt.clear_finished_workers()
        if count:
            rt.record_board_event(f"Board · {count} finished Worker cards cleared")
        return web.json_response({"ok": True, "count": count})

    async def remove(req):
        rt, worker_id = service(), req.match_info["id"]
        # remove_worker can also stop an active Worker; this route only clears finished rows.
        row = next((row for row in rt.board_worker_rows() if row["workerId"] == worker_id), None)
        if row is None:
            return _error("worker_not_found", "未找到 Worker", 404)
        if not row["clearable"] or not rt.remove_worker(worker_id):
            return _error("worker_protected", "无法清理此 Worker；批次可能仍在运行", 409)
        rt.record_board_event(f"Worker {worker_id} · card cleared")
        return web.json_response({"ok": True})

    def halt():
        nonlocal generation
        generation += 1
        if runtime is not None:
            runtime.kill_all()

    async def cleanup(_app):
        halt()
        if runtime is not None:
            runtime.flush_all_snapshots()

    async def _remote_dispatch(goal_text: str, cwd_str: str) -> dict:
        _status, payload = await _run_dispatch(goal_text.strip(), Path(cwd_str))
        return payload

    def _remote_reply(target: str, message: str) -> dict:
        rt = service()
        rows = rt.board_worker_rows()
        t = target.strip()
        chosen = None
        if t:
            chosen = next((r for r in rows if r["workerId"] == t or r["name"].lower() == t.lower()), None)
        else:
            waiting = [r for r in rows if r["status"] == "awaiting_answer"]
            if len(waiting) == 1:
                chosen = waiting[0]
            elif len(waiting) > 1:
                names = ", ".join(r["name"] for r in waiting)
                return {"ok": False, "error": f"当前有多个待确认 Worker ({names})，请指定名称：/sa reply <名称> <回复>"}
        if chosen is None:
            return {"ok": False, "error": f"未找到可回复的 Worker{': ' + t if t else ''}"}
        return rt.followup_worker(chosen["workerId"], message)

    def _remote_status() -> str:
        rt = service()
        rows = rt.board_worker_rows()
        if not rows:
            return "👑 SuperAgent 当前无活跃 Worker。发送 `/sa <任务目标>` 即可异步派工。"
        running = [r for r in rows if r["status"] == "running"]
        waiting = [r for r in rows if r["status"] == "awaiting_answer"]
        review = [r for r in rows if r["status"] == "done" and r.get("needsReview")]
        done = [r for r in rows if r["status"] == "done"]
        failed = [r for r in rows if r["status"] == "failed"]
        lines = [f"👑 SuperAgent 状态 · 运行 {len(running)} · 待确认 {len(waiting)} · 待审阅 {len(review)} · 完成 {len(done)} · 受阻 {len(failed)}"]
        for r in waiting[:4]:
            lines.append(f"❓ [{r['name']}] {r.get('attentionQuestion') or r.get('lastActivity') or ''}")
        if waiting:
            lines.append("回复 `/sa reply <答案>`（多条时 `/sa reply <名称> <答案>`）即可继续。")
        return "\n".join(lines)

    app[SUPERAGENT_BRIDGE_KEY] = {
        "dispatch": _remote_dispatch,
        "reply": _remote_reply,
        "status": _remote_status,
        "add_listener": bridge_listeners.append,
    }

    app.on_cleanup.append(cleanup)
    app.router.add_get(_BOARD, board)
    app.router.add_get(_BOARD + "/workers/{id}", detail)
    app.router.add_get(_BOARD + "/batches/{id}/report", report)
    app.router.add_post(_BOARD + "/batches/{id}/retry-report", retry_report)
    app.router.add_post(_BOARD + "/dispatch", dispatch)
    app.router.add_post(_BOARD + "/{id}/followup", followup)
    app.router.add_post(_BOARD + "/{id}/review", review)
    app.router.add_post(_BOARD + "/patrol", patrol)
    app.router.add_post(_BOARD + "/clear", clear)
    app.router.add_post(_BOARD + "/pause", pause)
    app.router.add_get(_BOARD + "/settings", settings)
    app.router.add_post(_BOARD + "/settings", settings)
    app.router.add_post(_BOARD + "/health/clear", clear_health)
    app.router.add_post(_BOARD + "/{id}/inspect", inspect)
    app.router.add_post(_BOARD + "/{id}/stop", abort)
    app.router.add_post(_BOARD + "/{id}/retry", retry_worker)
    def active_workers(statuses):
        if runtime is not None:
            for row in runtime.board_worker_rows():
                if row.get('status') in statuses:
                    snap = runtime.worker_snapshot(row.get('workerId', ''))
                    if snap:
                        yield snap

    def active_roots() -> list[str]:
        roots: list[str] = []
        for snap in active_workers(('running', 'queued')):
            for key in ('workspacePath', 'projectPath', 'cwd'):
                val = snap.get(key)
                if isinstance(val, str) and val:
                    roots.append(val)
        return roots

    def active_chats():
        return [snap['parentSessionFile'] for snap in active_workers(('running', 'queued', 'awaiting_answer'))
                if snap.get('parentSessionFile')]

    def draft_router(model, goal: str, cwd: str):
        raw = _router_request(model, goal, cwd)
        try:
            tasks = validate_dispatch_plan(_extract_plan_json(raw))
        except (AttributeError, ValueError):
            return None
        return tasks

    app[ACTIVE_WORKER_ROOTS_KEY] = active_roots
    app[ACTIVE_WORKER_CHATS_KEY] = active_chats
    register_blueprint_drafts(app, runtime=service)
    register_blueprint_templates(app, runtime=service)
    register_blueprint_routes(app, runtime=service, epoch=lambda: generation, halt=halt, router=draft_router)
    app.router.add_post(_BOARD + "/{id}/remove", remove)
    return halt
