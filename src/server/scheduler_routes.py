"""Scheduled-task API for the Web UI — full CRUD, run-now, pause/resume, history.

Replaces the read-only `GET /api/scheduled` stub. The trigger loop lives in
`scheduler_runtime.SchedulerRuntime`; these routes only mutate the store and ask the
runtime to run a task immediately when the user clicks "立即运行".
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aiohttp import web

import config_store
import scheduled_tasks_store as store

_NO_STORE = {"Cache-Control": "no-store"}
REPEAT_MODES = ("once", "interval", "hourly", "daily", "weekdays", "weekly", "monthly", "custom")
RUNS_IN = ("dedicated_chat", "new_chat_each_run", "existing_chat")
POLICIES = ("important_updates", "all_runs", "failed_runs_only")
_STATUSES = ("ACTIVE", "PAUSED", "COMPLETED")


def _str(body: dict, key: str, limit: int = 4000) -> str:
    v = body.get(key)
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > limit:
        raise ValueError(f"字段 {key} 格式无效或超出长度限制")
    return v


def _validate(body: dict, *, partial: bool) -> dict:
    out: dict[str, Any] = {}
    if "name" in body or not partial:
        name = _str(body, "name", 120).strip()
        if not name and not partial:
            first = (_str(body, "prompt", 20000).strip().splitlines() or [""])[0]
            name = first[:36]
        if not name:
            raise ValueError("任务名称不能为空")
        out["name"] = name
    if "prompt" in body or not partial:
        prompt = _str(body, "prompt", 20000).strip()
        if not prompt:
            raise ValueError("任务指令不能为空")
        out["prompt"] = prompt
    for key, allowed in (("repeat_mode", REPEAT_MODES), ("runs_in", RUNS_IN), ("notification_policy", POLICIES), ("status", _STATUSES)):
        if key in body:
            v = body[key]
            if v not in allowed:
                raise ValueError(f"{key} 必须是 {', '.join(allowed)} 之一")
            out[key] = v
    if "weekdays" in body:
        wd = body["weekdays"]
        if not isinstance(wd, list) or not all(isinstance(x, str) for x in wd):
            raise ValueError("weekdays 必须是字符串数组")
        out["weekdays"] = wd
    for key in ("time_str", "month_day", "interval_minutes", "once_date", "rrule", "target_session_file", "project_path", "model", "reasoning_effort"):
        if key in body:
            out[key] = body[key]
    return out


def _task_payload(t: dict) -> dict:
    keys = ("id", "name", "prompt", "status", "kind", "runs_in", "target_session_file", "project_path", "model",
            "reasoning_effort", "repeat_mode", "time_str", "weekdays", "month_day", "interval_minutes", "once_date",
            "rrule", "notification_policy", "created_at", "updated_at", "last_run_at", "next_run_at", "has_unread_run",
            "pending_run_now")
    out = {k: t.get(k) for k in keys}
    out["schedule_summary"] = store.format_schedule_summary(t, config_store.load_pix_config().get("lang", "zh"))
    nxt = t.get("next_run_at")
    out["next_run_relative"] = store.format_next_run_relative(nxt, t.get("status", "ACTIVE"), "zh") if nxt else ""
    out["runs"] = (t.get("runs") or [])[:10]
    out["project_name"] = "" if not t.get("project_path") else (config_store.get_project(t["project_path"]) or {}).get("name") or Path(t["project_path"]).name
    return out


def register_scheduler_routes(app: web.Application, scheduler) -> None:
    async def list_tasks(_req: web.Request) -> web.Response:
        tasks = await asyncio.to_thread(store.list_tasks)
        return web.json_response({"tasks": [_task_payload(t) for t in tasks], "enabled": True}, headers=_NO_STORE)

    async def create_task(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError("请求体必须是 JSON 对象")
            fields = _validate(body, partial=False)
            t = await asyncio.to_thread(
                store.create_task, fields["name"], fields["prompt"],
                repeat_mode=fields.get("repeat_mode", "daily"), time_str=fields.get("time_str", "09:00"),
                weekdays=fields.get("weekdays"), month_day=fields.get("month_day", 1),
                interval_minutes=fields.get("interval_minutes", 60), once_date=fields.get("once_date", ""),
                rrule=fields.get("rrule", ""), runs_in=fields.get("runs_in", "dedicated_chat"),
                target_session_file=fields.get("target_session_file", ""), project_path=fields.get("project_path", ""),
                model=fields.get("model", ""), reasoning_effort=fields.get("reasoning_effort", ""),
                notification_policy=fields.get("notification_policy", "important_updates"),
                status=fields.get("status", "ACTIVE"),
            )
        except (ValueError, TypeError, KeyError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "task": _task_payload(t)}, headers=_NO_STORE)

    async def update_task(req: web.Request) -> web.Response:
        tid = req.match_info["id"]
        try:
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError("请求体必须是 JSON 对象")
            fields = _validate(body, partial=True)
            t = await asyncio.to_thread(store.update_task, tid, **fields)
        except (ValueError, TypeError, KeyError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)
        if t is None:
            return web.json_response({"ok": False, "error": "未找到该定时任务"}, status=404, headers=_NO_STORE)
        return web.json_response({"ok": True, "task": _task_payload(t)}, headers=_NO_STORE)

    async def delete_task(req: web.Request) -> web.Response:
        tid = req.match_info["id"]
        ok = await asyncio.to_thread(store.delete_task, tid)
        return web.json_response({"ok": bool(ok)}, status=200 if ok else 404, headers=_NO_STORE)

    async def run_now(req: web.Request) -> web.Response:
        tid = req.match_info["id"]
        if not await scheduler.run_now(tid):
            return web.json_response({"ok": False, "error": "任务正在执行或不存在"}, status=409, headers=_NO_STORE)
        return web.json_response({"ok": True}, headers=_NO_STORE)

    async def toggle(req: web.Request) -> web.Response:
        tid = req.match_info["id"]
        t = await asyncio.to_thread(store.get_task, tid)
        if not t:
            return web.json_response({"ok": False, "error": "未找到该定时任务"}, status=404, headers=_NO_STORE)
        nxt = "PAUSED" if (t.get("status") or "ACTIVE").upper() == "ACTIVE" else "ACTIVE"
        if nxt == "ACTIVE" and t.get("repeat_mode") == "once" and t.get("last_run_at"):
            nxt = "ACTIVE"  # a finished one-shot can be re-armed
        updated = await asyncio.to_thread(store.update_task, tid, status=nxt)
        return web.json_response({"ok": True, "task": _task_payload(updated)}, headers=_NO_STORE)

    async def history(req: web.Request) -> web.Response:
        tid = req.match_info["id"]
        t = await asyncio.to_thread(store.get_task, tid)
        if not t:
            return web.json_response({"ok": False, "error": "未找到该定时任务"}, status=404, headers=_NO_STORE)
        return web.json_response({"ok": True, "runs": t.get("runs") or []}, headers=_NO_STORE)

    async def mark_read(req: web.Request) -> web.Response:
        body = await req.json()
        changed = await asyncio.to_thread(store.mark_session_runs_read, body.get("session_file"))
        return web.json_response({"ok": True, "changed": bool(changed)}, headers=_NO_STORE)

    app.router.add_get("/api/scheduled", list_tasks)
    app.router.add_post("/api/scheduled", create_task)
    app.router.add_put("/api/scheduled/{id}", update_task)
    app.router.add_delete("/api/scheduled/{id}", delete_task)
    app.router.add_post("/api/scheduled/{id}/run", run_now)
    app.router.add_post("/api/scheduled/{id}/toggle", toggle)
    app.router.add_get("/api/scheduled/{id}/history", history)
    app.router.add_post("/api/scheduled/mark-read", mark_read)
