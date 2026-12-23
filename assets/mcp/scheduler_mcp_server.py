#!/usr/bin/env python3
"""pix Scheduled Tasks MCP server (stdio, JSON-RPC 2.0, 纯标准库, 零第三方依赖)。

提供与 OpenAI Codex Desktop 100% 兼容的定时任务 (Scheduled Tasks / Automations) 工具集:
- `automation_update`     Codex Desktop 原生 `automation_update` 兼容工具 (create / update / view / delete / list)
- `schedule_task_create`  创建定时任务 (支持 daily / weekdays / weekly / monthly / hourly / interval / once / custom RRULE)
- `schedule_task_list`    列出所有定时任务及状态、下次运行时间、历史运行记录
- `schedule_task_update`  修改定时任务 (标题、指令、时间、频率、暂停/恢复 ACTIVE/PAUSED)
- `schedule_task_delete`  删除定时任务
- `schedule_task_run_now` 立即触发执行某条定时任务
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

# 允许直接导入同仓库或同目录下的 scheduled_tasks_store
_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent.parent / "src"):
    if (_cand / "scheduled_tasks_store.py").is_file() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

import scheduled_tasks_store as store  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}


def _fmt_task(t: dict) -> dict:
    return {
        "id": t.get("id"),
        "name": t.get("name"),
        "prompt": t.get("prompt"),
        "status": t.get("status"),
        "kind": t.get("kind"),
        "runs_in": t.get("runs_in"),
        "target_session_file": t.get("target_session_file") or None,
        "project_path": t.get("project_path") or None,
        "model": t.get("model") or None,
        "reasoning_effort": t.get("reasoning_effort") or None,
        "rrule": t.get("rrule"),
        "schedule_summary": store.format_schedule_summary(t, "en"),
        "next_run": store.format_next_run_relative(t.get("next_run_at"), t.get("status", "ACTIVE"), "en"),
        "next_run_at": t.get("next_run_at"),
        "last_run_at": t.get("last_run_at"),
        "notification_policy": t.get("notification_policy"),
        "runs_count": len(t.get("runs") or []),
    }


def tool_automation_update(args: dict) -> str:
    mode = (args.get("mode") or "create").strip().lower().replace("-", "_")
    if mode == "list":
        items = [_fmt_task(t) for t in store.list_tasks()]
        return json.dumps({"mode": "list", "count": len(items), "tasks": items}, ensure_ascii=False, indent=2)
    if mode == "view":
        tid = args.get("id") or args.get("name") or ""
        t = store.get_task(str(tid))
        if not t:
            return json.dumps({"error": f"Scheduled task not found: {tid}"}, ensure_ascii=False)
        return json.dumps({"mode": "view", "task": _fmt_task(t), "runs": (t.get("runs") or [])[:10]}, ensure_ascii=False, indent=2)
    if mode == "delete":
        tid = str(args.get("id") or args.get("name") or "")
        ok = store.delete_task(tid)
        return json.dumps({
            "mode": "delete",
            "id": tid,
            "deleteStatus": "deleted" if ok else "not_found",
            "message": "Deleted automation in the app." if ok else "Automation already does not exist in the app.",
        }, ensure_ascii=False, indent=2)
    if mode in ("create", "suggested_create"):
        kind = (args.get("kind") or "heartbeat").strip().lower()
        runs_in = args.get("runs_in") or ("new_chat_each_run" if kind == "cron" else "dedicated_chat")
        target_session = args.get("targetThreadId") or args.get("target_session_file") or ""
        if target_session and runs_in == "dedicated_chat":
            runs_in = "existing_chat"
        proj = args.get("projectId") or args.get("project_path") or os.getcwd()
        t = store.create_task(
            name=str(args.get("name") or "Scheduled task"),
            prompt=str(args.get("prompt") or ""),
            repeat_mode=str(args.get("repeat") or "daily"),
            time_str=str(args.get("time") or "09:00"),
            rrule=str(args.get("rrule") or ""),
            runs_in=runs_in,
            target_session_file=str(target_session),
            project_path=str(proj),
            model=str(args.get("model") or ""),
            reasoning_effort=str(args.get("reasoningEffort") or ""),
            notification_policy=str(args.get("notificationPolicy") or "important_updates"),
            status=str(args.get("status") or "ACTIVE"),
        )
        return json.dumps({"mode": "create", "message": "Created automation in the app.", "task": _fmt_task(t)}, ensure_ascii=False, indent=2)
    if mode in ("update", "suggested_update"):
        tid = str(args.get("id") or args.get("name") or "")
        upd: dict = {}
        for src_k, dst_k in (
            ("name", "name"),
            ("prompt", "prompt"),
            ("rrule", "rrule"),
            ("status", "status"),
            ("runs_in", "runs_in"),
            ("targetThreadId", "target_session_file"),
            ("target_session_file", "target_session_file"),
            ("projectId", "project_path"),
            ("project_path", "project_path"),
            ("model", "model"),
            ("reasoningEffort", "reasoning_effort"),
            ("notificationPolicy", "notification_policy"),
        ):
            if src_k in args and args[src_k] is not None:
                upd[dst_k] = args[src_k]
        t = store.update_task(tid, **upd)
        if not t:
            return json.dumps({"error": f"Scheduled task not found: {tid}"}, ensure_ascii=False)
        return json.dumps({"mode": "update", "message": "Updated automation in the app.", "task": _fmt_task(t)}, ensure_ascii=False, indent=2)
    return json.dumps({"error": f"Unsupported mode: {mode}"}, ensure_ascii=False)


def tool_schedule_task_create(args: dict) -> str:
    weekdays = args.get("weekdays")
    if isinstance(weekdays, str):
        weekdays = [d.strip().upper() for d in weekdays.split(",") if d.strip()]
    t = store.create_task(
        name=str(args.get("name") or "Scheduled task"),
        prompt=str(args.get("prompt") or ""),
        repeat_mode=str(args.get("repeat") or "daily"),
        time_str=str(args.get("time") or "09:00"),
        weekdays=weekdays,
        month_day=int(args.get("month_day") or 1),
        interval_minutes=int(args.get("interval_minutes") or 60),
        once_date=str(args.get("once_date") or ""),
        rrule=str(args.get("rrule") or ""),
        runs_in=str(args.get("runs_in") or "dedicated_chat"),
        target_session_file=str(args.get("target_session_file") or ""),
        project_path=str(args.get("project_path") if "project_path" in args else os.getcwd()),
        model=str(args.get("model") or ""),
        reasoning_effort=str(args.get("reasoning_effort") or ""),
        notification_policy=str(args.get("notifications") or "important_updates"),
        status=str(args.get("status") or "ACTIVE"),
    )
    return json.dumps({"created": True, "task": _fmt_task(t)}, ensure_ascii=False, indent=2)


def tool_schedule_task_list(_args: dict) -> str:
    items = [_fmt_task(t) for t in store.list_tasks()]
    return json.dumps({"count": len(items), "tasks": items}, ensure_ascii=False, indent=2)


def tool_schedule_task_update(args: dict) -> str:
    tid = str(args.get("id") or "")
    upd: dict = {}
    for k in (
        "name", "prompt", "repeat_mode", "time_str", "weekdays",
        "month_day", "interval_minutes", "once_date", "rrule",
        "status", "runs_in", "target_session_file", "project_path",
        "model", "reasoning_effort", "notification_policy",
    ):
        if k in args and args[k] is not None:
            upd[k] = args[k]
    if "repeat" in args and args["repeat"] is not None:
        upd["repeat_mode"] = args["repeat"]
    if "time" in args and args["time"] is not None:
        upd["time_str"] = args["time"]
    if "notifications" in args and args["notifications"] is not None:
        upd["notification_policy"] = args["notifications"]
    t = store.update_task(tid, **upd)
    if not t:
        return json.dumps({"updated": False, "error": f"Task not found: {tid}"}, ensure_ascii=False)
    return json.dumps({"updated": True, "task": _fmt_task(t)}, ensure_ascii=False, indent=2)


def tool_schedule_task_delete(args: dict) -> str:
    tid = str(args.get("id") or "")
    ok = store.delete_task(tid)
    return json.dumps({"deleted": ok, "id": tid}, ensure_ascii=False)


def tool_schedule_task_run_now(args: dict) -> str:
    tid = str(args.get("id") or "")
    t = store.request_run_now(tid)
    if not t:
        return json.dumps({"triggered": False, "error": f"Task not found: {tid}"}, ensure_ascii=False)
    return json.dumps({"triggered": True, "task": _fmt_task(t)}, ensure_ascii=False, indent=2)


TOOLS = [
    {
        "name": "automation_update",
        "description": (
            "Create, update, view, list, or delete a scheduled task (automation) in Pix/Codex Desktop. "
            "Supports RRULE schedules (e.g. FREQ=DAILY;BYHOUR=9;BYMINUTE=0, FREQ=WEEKLY;BYDAY=MO,WE,FR;BYHOUR=9;BYMINUTE=0, "
            "FREQ=MINUTELY;INTERVAL=30) and both heartbeat (reuse thread) and cron (new chat each run) modes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["create", "suggested_create", "update", "suggested_update", "view", "delete", "list"],
                    "description": "Operation mode.",
                },
                "id": {"type": "string", "description": "Task UUID or title (required for view/update/delete)."},
                "name": {"type": "string", "description": "Short human-readable scheduled task title."},
                "prompt": {"type": "string", "description": "Instructions for what the agent should do when the task runs."},
                "rrule": {"type": "string", "description": "RFC 5545 RRULE string (e.g. FREQ=DAILY;BYHOUR=9;BYMINUTE=0) or ONCE:YYYY-MM-DDTHH:MM."},
                "kind": {"type": "string", "enum": ["heartbeat", "cron"], "description": "heartbeat reuses a dedicated/linked chat; cron starts a new chat each run."},
                "status": {"type": "string", "enum": ["ACTIVE", "PAUSED"], "description": "Task status (default ACTIVE)."},
                "projectId": {"type": "string", "description": "Optional project directory path."},
                "targetThreadId": {"type": "string", "description": "Optional session file path to run in."},
                "model": {"type": "string", "description": "Optional model ID or provider/model (e.g. 'custom/Gemini 4 Argon')."},
                "reasoningEffort": {"type": "string", "enum": ["minimal", "low", "medium", "high", "xhigh"], "description": "Optional reasoning level."},
                "notificationPolicy": {"type": "string", "enum": ["important_updates", "all_runs", "failed_runs_only"]},
            },
            "required": ["mode"],
        },
    },
    {
        "name": "schedule_task_create",
        "description": "Create a new scheduled task in Pix with structured repeat/time or RRULE settings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Scheduled task title."},
                "prompt": {"type": "string", "description": "Prompt describing what the agent should do on each run."},
                "repeat": {
                    "type": "string",
                    "enum": ["daily", "weekdays", "weekly", "monthly", "hourly", "interval", "once", "custom"],
                    "description": "Repeat frequency (default: daily).",
                },
                "time": {"type": "string", "description": "Time of day in HH:MM (24h) or '9:00 AM' format (default: '09:00')."},
                "weekdays": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Weekday codes for weekly repeat: MO, TU, WE, TH, FR, SA, SU.",
                },
                "month_day": {"type": "integer", "description": "Day of month (1..31) for monthly repeat."},
                "interval_minutes": {"type": "integer", "description": "Interval in minutes for interval repeat (e.g. 30, 60, 120)."},
                "once_date": {"type": "string", "description": "Date YYYY-MM-DD for one-time scheduled task."},
                "rrule": {"type": "string", "description": "Optional raw RRULE string (overrides repeat/time if provided)."},
                "runs_in": {
                    "type": "string",
                    "enum": ["dedicated_chat", "new_chat_each_run", "existing_chat"],
                    "description": "Where the task runs: 'dedicated_chat' (New chat for this task), 'new_chat_each_run' (New chat each run), or 'existing_chat'.",
                },
                "target_session_file": {"type": "string", "description": "Session .jsonl path when runs_in='existing_chat'."},
                "project_path": {"type": "string", "description": "Workspace folder path where the task runs."},
                "model": {"type": "string", "description": "Optional model ID or provider/model (e.g. 'custom/Gemini 4 Argon')."},
                "reasoning_effort": {"type": "string", "enum": ["minimal", "low", "medium", "high", "xhigh"], "description": "Optional reasoning effort level."},
                "notifications": {
                    "type": "string",
                    "enum": ["important_updates", "all_runs", "failed_runs_only"],
                    "description": "Notification policy (default: important_updates).",
                },
                "status": {"type": "string", "enum": ["ACTIVE", "PAUSED"], "description": "Initial status (default: ACTIVE)."},
            },
            "required": ["name", "prompt"],
        },
    },
    {
        "name": "schedule_task_list",
        "description": "List all scheduled tasks in Pix with their status, schedule summary, and next run time.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "schedule_task_update",
        "description": "Update an existing scheduled task's title, prompt, schedule, destination, or status (ACTIVE/PAUSED).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Task UUID or title."},
                "name": {"type": "string"},
                "prompt": {"type": "string"},
                "repeat": {"type": "string", "enum": ["daily", "weekdays", "weekly", "monthly", "hourly", "interval", "once", "custom"]},
                "time": {"type": "string"},
                "weekdays": {"type": "array", "items": {"type": "string"}},
                "month_day": {"type": "integer"},
                "interval_minutes": {"type": "integer"},
                "once_date": {"type": "string"},
                "rrule": {"type": "string"},
                "runs_in": {"type": "string", "enum": ["dedicated_chat", "new_chat_each_run", "existing_chat"]},
                "target_session_file": {"type": "string"},
                "project_path": {"type": "string"},
                "notifications": {"type": "string", "enum": ["important_updates", "all_runs", "failed_runs_only"]},
                "status": {"type": "string", "enum": ["ACTIVE", "PAUSED", "COMPLETED"]},
            },
            "required": ["id"],
        },
    },
    {
        "name": "schedule_task_delete",
        "description": "Delete a scheduled task by ID or title.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "Task UUID or title to delete."}},
            "required": ["id"],
        },
    },
    {
        "name": "schedule_task_run_now",
        "description": "Trigger a scheduled task to run immediately.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "Task UUID or title to run immediately."}},
            "required": ["id"],
        },
    },
]

_DISPATCH = {
    "automation_update": tool_automation_update,
    "schedule_task_create": tool_schedule_task_create,
    "schedule_task_list": tool_schedule_task_list,
    "schedule_task_update": tool_schedule_task_update,
    "schedule_task_delete": tool_schedule_task_delete,
    "schedule_task_run_now": tool_schedule_task_run_now,
}


def _send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _on_call(rid, params: dict) -> None:
    name = params.get("name", "")
    args = params.get("arguments") or {}
    handler = _DISPATCH.get(name)
    if handler is None:
        _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool: {name}"}})
        return
    try:
        text = handler(args)
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as exc:  # noqa: BLE001
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}})


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method", "")
        rid = msg.get("id")
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            _send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "pix-scheduler", "version": "1.0.0"},
                },
            })
        elif method.startswith("notifications/"):
            continue
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            _on_call(rid, msg.get("params") or {})
        elif method == "resources/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"resources": []}})
        elif rid is not None:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}})


if __name__ == "__main__":
    main()
