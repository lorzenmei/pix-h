"""Codex 风格定时任务 (Scheduled Tasks / Automations) 存储、RRULE 解析与下次运行时间计算。

支持:
- 存储路径: `~/.pi/pix/scheduled_tasks.json` (原子写入, 供 GUI 主进程与 MCP/CLI 跨进程同步)
- 完整兼容 Codex Desktop 的 `automations` 字段模型:
  * `id`: UUID 字符串
  * `name`: 任务标题 (Scheduled task title)
  * `prompt`: 任务指令 (Describe what Pix should do)
  * `status`: `"ACTIVE"` | `"PAUSED"` | `"COMPLETED"`
  * `kind`: `"heartbeat"` (复用绑定会话) | `"cron"` (每次新建独立会话)
  * `runs_in`: `"dedicated_chat"` (New chat for this task) | `"new_chat_each_run"` (New chat each run) | `"existing_chat"` (指定已有会话)
  * `target_session_file`: 绑定的会话 `.jsonl` 路径 (当 `runs_in` 为 `existing_chat` 或 `dedicated_chat` 已创建会话后)
  * `project_path`: 目标工程目录路径 (空字符串表示无工程 General 会话)
  * `model`: 可选模型 ID (None/空表示使用当前默认模型)
  * `reasoning_effort`: 可选思考级别 (`low`/`medium`/`high`/`xhigh`, 空表示默认)
  * `repeat_mode`: `"daily"` | `"weekdays"` | `"weekly"` | `"monthly"` | `"hourly"` | `"interval"` | `"once"` | `"custom"`
  * `time_str`: `"09:00"` (24 小时制 `"HH:MM"`)
  * `weekdays`: `["MO", "TU", ...]` (用于 `weekly`)
  * `month_day`: `1..31` (用于 `monthly`)
  * `interval_minutes`: 整数分钟数 (用于 `interval`, 如 `30`, `60`, `120`)
  * `once_date`: `"YYYY-MM-DD"` (用于 `once`)
  * `rrule`: RFC 5545 RRULE 字符串 (如 `"FREQ=DAILY;BYHOUR=9;BYMINUTE=0"`)
  * `notification_policy`: `"important_updates"` | `"all_runs"` | `"failed_runs_only"`
  * `next_run_at`: 下次运行 Unix 时间戳 (秒, float/int, None 表示暂停或已完成)
  * `last_run_at`: 上次运行 Unix 时间戳 (秒)
  * `has_unread_run`: bool (是否有未读运行结果)
  * `pending_run_now`: bool (由 MCP / CLI 触发立即运行标记, GUI 轮询消费)
  * `runs`: 历史运行记录列表 `[{'id', 'started_at', 'finished_at', 'status', 'session_file', 'summary'}]`
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import time
import uuid

import config_store

SCHEDULED_TASKS_FILE = config_store.PIX_DIR / "scheduled_tasks.json"

WEEKDAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
WEEKDAY_NAMES_EN = {
    "MO": "Mon", "TU": "Tue", "WE": "Wed", "TH": "Thu",
    "FR": "Fri", "SA": "Sat", "SU": "Sun",
}
WEEKDAY_NAMES_ZH = {
    "MO": "周一", "TU": "周二", "WE": "周三", "TH": "周四",
    "FR": "周五", "SA": "周六", "SU": "周日",
}


def format_time_12h(hh_mm: str) -> str:
    """将 '09:00' / '14:30' 格式化为 Codex 风格 '9:00 AM' / '2:30 PM'。"""
    try:
        parts = (hh_mm or "09:00").strip().split(":")
        h = int(parts[0]) % 24
        m = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        h, m = 9, 0
    ampm = "AM" if h < 12 else "PM"
    h12 = h % 12
    if h12 == 0:
        h12 = 12
    return f"{h12}:{m:02d} {ampm}"


def parse_time_str(raw: str) -> tuple[int, int]:
    """解析 '09:00' 或 '9:00 AM' / '2:30 PM' 为 (hour_24, minute)。"""
    s = (raw or "09:00").strip().upper()
    m12 = re.match(r"^(\d{1,2}):(\d{2})\s*(AM|PM)$", s)
    if m12:
        h = int(m12.group(1)) % 12
        if m12.group(3) == "PM":
            h += 12
        return h, min(59, max(0, int(m12.group(2))))
    m24 = re.match(r"^(\d{1,2}):(\d{2})$", s)
    if m24:
        return min(23, max(0, int(m24.group(1)))), min(59, max(0, int(m24.group(2))))
    return 9, 0


def build_rrule_from_fields(
    repeat_mode: str,
    time_str: str = "09:00",
    weekdays: list[str] | None = None,
    month_day: int = 1,
    interval_minutes: int = 60,
    once_date: str = "",
    custom_rrule: str = "",
) -> str:
    """根据 UI 字段生成规范化 RRULE 字符串。"""
    mode = (repeat_mode or "daily").strip().lower()
    h, m = parse_time_str(time_str)
    if mode == "custom" and custom_rrule.strip():
        r = custom_rrule.strip()
        return r[6:] if r.upper().startswith("RRULE:") else r
    if mode == "once":
        dt_s = once_date.strip() or datetime.now().strftime("%Y-%m-%d")
        return f"ONCE:{dt_s}T{h:02d}:{m:02d}"
    if mode == "hourly":
        return f"FREQ=HOURLY;INTERVAL=1;BYMINUTE={m}"
    if mode == "interval":
        mins = max(1, int(interval_minutes or 60))
        if mins % 60 == 0:
            return f"FREQ=HOURLY;INTERVAL={mins // 60};BYMINUTE={m}"
        return f"FREQ=MINUTELY;INTERVAL={mins}"
    if mode == "weekdays":
        return f"FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR={h};BYMINUTE={m}"
    if mode == "weekly":
        days = [d.upper() for d in (weekdays or ["MO"]) if d.upper() in WEEKDAY_CODES]
        if not days:
            days = ["MO"]
        return f"FREQ=WEEKLY;BYDAY={','.join(days)};BYHOUR={h};BYMINUTE={m}"
    if mode == "monthly":
        md = max(1, min(31, int(month_day or 1)))
        return f"FREQ=MONTHLY;BYMONTHDAY={md};BYHOUR={h};BYMINUTE={m}"
    return f"FREQ=DAILY;BYHOUR={h};BYMINUTE={m}"


def parse_rrule_to_fields(rrule: str) -> dict:
    """将 RRULE 字符串反解为 UI 结构化字段。"""
    raw = (rrule or "").strip()
    if raw.upper().startswith("RRULE:"):
        raw = raw[6:].strip()
    out = {
        "repeat_mode": "daily",
        "time_str": "09:00",
        "weekdays": ["MO"],
        "month_day": 1,
        "interval_minutes": 60,
        "once_date": datetime.now().strftime("%Y-%m-%d"),
    }
    if not raw:
        return out
    if raw.upper().startswith("ONCE:"):
        rest = raw[5:].strip()
        if "T" in rest:
            d_part, t_part = rest.split("T", 1)
            h, m = parse_time_str(t_part)
            out["repeat_mode"] = "once"
            out["once_date"] = d_part.strip()
            out["time_str"] = f"{h:02d}:{m:02d}"
            return out
    kv: dict[str, str] = {}
    for seg in raw.split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            kv[k.strip().upper()] = v.strip().upper()
    freq = kv.get("FREQ", "DAILY")
    interval = int(kv.get("INTERVAL", "1") or "1") if kv.get("INTERVAL", "1").isdigit() else 1
    byhour = int(kv["BYHOUR"]) if kv.get("BYHOUR", "").isdigit() else 9
    byminute = int(kv["BYMINUTE"]) if kv.get("BYMINUTE", "").isdigit() else 0
    out["time_str"] = f"{byhour:02d}:{byminute:02d}"

    if freq == "MINUTELY":
        out["repeat_mode"] = "interval"
        out["interval_minutes"] = max(1, interval)
    elif freq == "HOURLY":
        if interval == 1:
            out["repeat_mode"] = "hourly"
            out["interval_minutes"] = 60
        elif interval == 24 and "BYHOUR" not in kv:
            out["repeat_mode"] = "daily"
        else:
            out["repeat_mode"] = "interval"
            out["interval_minutes"] = interval * 60
    elif freq == "DAILY":
        out["repeat_mode"] = "daily"
    elif freq == "WEEKLY":
        byday = [d.strip() for d in kv.get("BYDAY", "MO").split(",") if d.strip() in WEEKDAY_CODES]
        if not byday:
            byday = ["MO"]
        out["weekdays"] = byday
        if byday == ["MO", "TU", "WE", "TH", "FR"]:
            out["repeat_mode"] = "weekdays"
        else:
            out["repeat_mode"] = "weekly"
    elif freq == "MONTHLY":
        md_s = kv.get("BYMONTHDAY", "1").split(",")[0]
        out["repeat_mode"] = "monthly"
        out["month_day"] = int(md_s) if md_s.isdigit() else 1
    else:
        out["repeat_mode"] = "custom"
    return out


def compute_next_run_at(task: dict, now_ts: float | None = None) -> float | None:
    """根据任务的 rrule / repeat_mode 计算下一次触发的 Unix 时间戳 (秒)。"""
    if (task.get("status") or "ACTIVE").upper() != "ACTIVE":
        return None
    now = float(now_ts if now_ts is not None else time.time())
    dt_now = datetime.fromtimestamp(now)
    rrule = (task.get("rrule") or "").strip()
    fields = parse_rrule_to_fields(rrule) if rrule else {
        "repeat_mode": task.get("repeat_mode") or "daily",
        "time_str": task.get("time_str") or "09:00",
        "weekdays": task.get("weekdays") or ["MO"],
        "month_day": int(task.get("month_day") or 1),
        "interval_minutes": int(task.get("interval_minutes") or 60),
        "once_date": task.get("once_date") or dt_now.strftime("%Y-%m-%d"),
    }
    mode = fields["repeat_mode"]
    h, m = parse_time_str(fields["time_str"])

    if mode == "once":
        try:
            target_dt = datetime.strptime(f"{fields['once_date']} {h:02d}:{m:02d}", "%Y-%m-%d %H:%M")
            ts = target_dt.timestamp()
            last_run = task.get("last_run_at")
            if last_run and float(last_run) >= ts - 1.0:
                return None
            return ts
        except Exception:
            return now + 3600.0

    if mode == "interval":
        mins = max(1, int(fields.get("interval_minutes") or 60))
        base = float(task.get("last_run_at") or task.get("created_at") or now)
        nxt = base + mins * 60.0
        if nxt <= now:
            steps = int((now - base) // (mins * 60.0)) + 1
            nxt = base + steps * mins * 60.0
        return nxt

    if mode == "hourly":
        cand = dt_now.replace(minute=m, second=0, microsecond=0)
        if cand.timestamp() <= now + 1.0:
            cand += timedelta(hours=1)
        return cand.timestamp()

    if mode == "daily":
        cand = dt_now.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand.timestamp() <= now + 1.0:
            cand += timedelta(days=1)
        return cand.timestamp()

    if mode in ("weekdays", "weekly"):
        allowed = (
            {0, 1, 2, 3, 4}
            if mode == "weekdays"
            else {WEEKDAY_CODES.index(d) for d in (fields.get("weekdays") or ["MO"]) if d in WEEKDAY_CODES}
        )
        if not allowed:
            allowed = {0}
        for add_d in range(0, 8):
            cand = (dt_now + timedelta(days=add_d)).replace(hour=h, minute=m, second=0, microsecond=0)
            if cand.weekday() in allowed and cand.timestamp() > now + 1.0:
                return cand.timestamp()
        return now + 86400.0

    if mode == "monthly":
        md = max(1, min(28, int(fields.get("month_day") or 1)))
        try:
            cand = dt_now.replace(day=md, hour=h, minute=m, second=0, microsecond=0)
        except ValueError:
            cand = dt_now.replace(day=28, hour=h, minute=m, second=0, microsecond=0)
        if cand.timestamp() <= now + 1.0:
            yr = cand.year + (1 if cand.month == 12 else 0)
            mo = 1 if cand.month == 12 else (cand.month + 1)
            cand = cand.replace(year=yr, month=mo, day=md)
        return cand.timestamp()

    # Custom fallback: daily at h:m
    cand = dt_now.replace(hour=h, minute=m, second=0, microsecond=0)
    if cand.timestamp() <= now + 1.0:
        cand += timedelta(days=1)
    return cand.timestamp()


def format_schedule_summary(task: dict, lang: str = "en") -> str:
    """生成 Codex 风格人类可读计划摘要 (如 'Daily at 9:00 AM', 'Weekdays at 9:00 AM', 'Every 30 minutes')。"""
    rrule = (task.get("rrule") or "").strip()
    fields = parse_rrule_to_fields(rrule) if rrule else {
        "repeat_mode": task.get("repeat_mode") or "daily",
        "time_str": task.get("time_str") or "09:00",
        "weekdays": task.get("weekdays") or ["MO"],
        "month_day": int(task.get("month_day") or 1),
        "interval_minutes": int(task.get("interval_minutes") or 60),
        "once_date": task.get("once_date") or "",
    }
    mode = fields["repeat_mode"]
    t12 = format_time_12h(fields["time_str"])
    is_zh = lang == "zh"

    if mode == "once":
        d_str = fields.get("once_date") or ""
        return f"单次 ({d_str} {t12})" if is_zh else f"Once on {d_str} at {t12}"
    if mode == "hourly":
        _, m = parse_time_str(fields["time_str"])
        return f"每小时 (:{m:02d})" if is_zh else f"Hourly at :{m:02d}"
    if mode == "interval":
        mins = max(1, int(fields.get("interval_minutes") or 60))
        if mins % 60 == 0:
            hrs = mins // 60
            if is_zh:
                return f"每 {hrs} 小时"
            return "Hourly" if hrs == 1 else f"Every {hrs} hours"
        return f"每 {mins} 分钟" if is_zh else (f"Every minute" if mins == 1 else f"Every {mins} minutes")
    if mode == "weekdays":
        return f"工作日 {t12}" if is_zh else f"Weekdays at {t12}"
    if mode == "weekly":
        wmap = WEEKDAY_NAMES_ZH if is_zh else WEEKDAY_NAMES_EN
        days_lbl = ", ".join(wmap.get(d, d) for d in (fields.get("weekdays") or ["MO"]))
        return f"每周 {days_lbl} {t12}" if is_zh else f"{days_lbl} at {t12}"
    if mode == "monthly":
        md = int(fields.get("month_day") or 1)
        return f"每月 {md} 日 {t12}" if is_zh else f"Monthly on day {md} at {t12}"
    if mode == "custom":
        return rrule or ("自定义计划" if is_zh else "Custom schedule")
    return f"每天 {t12}" if is_zh else f"Daily at {t12}"


def format_next_run_relative(next_run_at: float | None, status: str = "ACTIVE", lang: str = "en") -> str:
    """格式化下次运行时间 (如 'Today at 9:00 AM', 'Tomorrow at 9:00 AM', 'Paused')。"""
    st = (status or "ACTIVE").upper()
    is_zh = lang == "zh"
    if st == "PAUSED":
        return "已暂停" if is_zh else "Paused"
    if st == "COMPLETED":
        return "已完成" if is_zh else "Completed"
    if not next_run_at:
        return "未排期" if is_zh else "Not scheduled"
    dt = datetime.fromtimestamp(float(next_run_at))
    now = datetime.now()
    t12 = format_time_12h(dt.strftime("%H:%M"))
    diff_days = (dt.date() - now.date()).days
    if diff_days == 0:
        return f"今天 {t12}" if is_zh else f"Today at {t12}"
    if diff_days == 1:
        return f"明天 {t12}" if is_zh else f"Tomorrow at {t12}"
    if 1 < diff_days < 7:
        wcode = WEEKDAY_CODES[dt.weekday()]
        wname = (WEEKDAY_NAMES_ZH if is_zh else WEEKDAY_NAMES_EN)[wcode]
        return f"{wname} {t12}" if is_zh else f"{wname} at {t12}"
    return f"{dt.strftime('%b %d')} {t12}" if not is_zh else f"{dt.month}月{dt.day}日 {t12}"


def normalize_task_project_path(project_path: str | None) -> str:
    """将无工程通用目录 (`__projectless__` 或 `Documents/Codex`) 规范化为空字符串 `""` (No project / General)。"""
    raw = str(project_path or "").strip()
    if not raw or config_store.is_projectless(raw):
        return ""
    try:
        pl_norm = os.path.normcase(os.path.normpath(str(config_store.get_projectless_dir())))
        raw_norm = os.path.normcase(os.path.normpath(raw))
        if raw_norm == pl_norm:
            return ""
        # 若该路径不在用户注册的工程列表中且位于 Documents/Codex 下, 视为无工程 (No project)
        reg_norms = {
            os.path.normcase(os.path.normpath(str(p.get("path") if isinstance(p, dict) else p)))
            for p in (config_store.load_pix_config().get("projects") or [])
            if p
        }
        if raw_norm not in reg_norms and raw_norm.startswith(pl_norm + os.sep):
            return ""
    except Exception:
        pass
    return raw


def _load_raw() -> dict:
    if not SCHEDULED_TASKS_FILE.is_file():
        return {"version": 1, "tasks": []}
    try:
        data = json.loads(SCHEDULED_TASKS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("tasks"), list):
            changed = False
            for t in data["tasks"]:
                if isinstance(t, dict):
                    orig_p = str(t.get("project_path") or "")
                    norm_p = normalize_task_project_path(orig_p)
                    if norm_p != orig_p:
                        t["project_path"] = norm_p
                        changed = True
            if changed:
                _save_raw(data)
            return data
    except Exception:
        pass
    return {"version": 1, "tasks": []}


def _save_raw(data: dict) -> None:
    SCHEDULED_TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SCHEDULED_TASKS_FILE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, SCHEDULED_TASKS_FILE)


def get_model_supported_reasoning_levels(model_spec: str) -> tuple[list[str], str]:
    """查询指定模型 (`provider/id` 或 `id`) 在 `models.json` 中支持的思考级别列表及推荐默认值。

    返回 `(supported_levels, default_level)`:
    - 若模型不支持思考 (`reasoning is False`), 返回 `([], "")`
    - 否则根据 `thinkingLevelMap` 提取真实支持的档位 (如 `['low', 'medium', 'high']` 或 `['low', 'medium', 'high', 'xhigh', 'max']`)
    """
    spec = (model_spec or "").strip()
    if not spec:
        return ["low", "medium", "high", "xhigh"], "high"
    want_prov, want_id = (spec.split("/", 1) if "/" in spec else ("", spec))
    models_cfg = config_store.read_models()
    provs = models_cfg.get("providers") if isinstance(models_cfg, dict) else {}
    hit_mod: dict | None = None
    if isinstance(provs, dict):
        for p_name, pcfg in provs.items():
            if want_prov and p_name != want_prov:
                continue
            if not isinstance(pcfg, dict):
                continue
            for m in pcfg.get("models") or []:
                if isinstance(m, dict) and str(m.get("id") or "").strip().lower() == want_id.lower():
                    hit_mod = m
                    break
            if hit_mod is not None:
                break
    if hit_mod is None:
        return ["low", "medium", "high", "xhigh"], "high"
    if not hit_mod.get("reasoning", True):
        return [], ""
    tmap = hit_mod.get("thinkingLevelMap")
    if isinstance(tmap, dict):
        ordered = ["minimal", "low", "medium", "high", "xhigh", "max"]
        levels = [k for k in ordered if tmap.get(k) == k]
        if not levels:
            levels = [k for k in ordered if tmap.get(k) is not None]
        if levels:
            def_lvl = "high" if "high" in levels else ("medium" if "medium" in levels else levels[-1])
            return levels, def_lvl
    return ["low", "medium", "high", "xhigh"], "high"


def resolve_agent_model_and_reasoning(project_path: str = "", session_file: str = "") -> tuple[str, str]:
    """解析当前发起定时任务的 Agent 正在使用的模型 (`provider/id`) 与思考强度 (`reasoning_effort`)。

    按优先级依次回溯:
    1) 指定 `session_file` 或 `project_path` 下最近活跃 `.jsonl` 会话中的最新模型与 `thinkingLevel`
    2) `config_store.get_project_model(project_path)`
    3) `~/.pi/agent/settings.json` 中的 `defaultProvider` / `defaultModel` / `defaultThinkingLevel`
    """
    cand_files: list[Path] = []
    if session_file and Path(session_file).is_file():
        cand_files.append(Path(session_file))
    else:
        sess_root = config_store.PI_AGENT_DIR / "sessions"
        if sess_root.is_dir():
            norm_proj = os.path.normcase(os.path.normpath(project_path)) if project_path else ""
            recent_jsonl = sorted(
                sess_root.glob("*/*.jsonl"),
                key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
                reverse=True,
            )[:12]
            if norm_proj:
                for jf in recent_jsonl:
                    try:
                        with open(jf, "r", encoding="utf-8", errors="ignore") as fh:
                            first = json.loads(fh.readline() or "{}")
                        if os.path.normcase(os.path.normpath(str(first.get("cwd") or ""))) == norm_proj:
                            cand_files.append(jf)
                            break
                    except Exception:
                        continue
            if not cand_files and recent_jsonl:
                cand_files.append(recent_jsonl[0])

    found_prov = ""
    found_model = ""
    found_thinking = ""
    for jf in cand_files:
        try:
            lines = jf.read_text(encoding="utf-8", errors="ignore").splitlines()[-80:]
            for ln in reversed(lines):
                if not ln.strip():
                    continue
                obj = json.loads(ln)
                otype = obj.get("type")
                if not found_thinking and otype == "thinking_level_change" and obj.get("thinkingLevel"):
                    found_thinking = str(obj["thinkingLevel"]).strip()
                if not found_model and otype == "model_change" and obj.get("modelId"):
                    found_prov = str(obj.get("provider") or "custom").strip()
                    found_model = str(obj["modelId"]).strip()
                if otype == "message":
                    msg = obj.get("message") or {}
                    if not found_model and msg.get("model"):
                        found_prov = str(msg.get("provider") or "custom").strip()
                        found_model = str(msg["model"]).strip()
                    if not found_thinking and msg.get("thinkingLevel"):
                        found_thinking = str(msg["thinkingLevel"]).strip()
                if found_model and found_thinking:
                    break
        except Exception:
            pass
        if found_model:
            break

    if not found_model and project_path:
        pm = config_store.get_project_model(project_path)
        if isinstance(pm, dict) and pm.get("id"):
            found_prov = str(pm.get("provider") or "custom")
            found_model = str(pm["id"])

    settings = config_store.read_settings()
    if not found_model and isinstance(settings, dict):
        found_prov = str(settings.get("defaultProvider") or "custom")
        found_model = str(settings.get("defaultModel") or "")
    if not found_thinking and isinstance(settings, dict):
        found_thinking = str(settings.get("defaultThinkingLevel") or "high")

    model_spec = f"{found_prov}/{found_model}" if (found_prov and found_model) else found_model
    supported, def_lvl = get_model_supported_reasoning_levels(model_spec)
    if not supported:
        eff_thinking = ""
    elif found_thinking in supported:
        eff_thinking = found_thinking
    else:
        eff_thinking = def_lvl
    return model_spec, eff_thinking


def list_tasks() -> list[dict]:
    data = _load_raw()
    tasks = data.get("tasks") or []
    tasks.sort(key=lambda t: (0 if (t.get("status") or "ACTIVE") == "ACTIVE" else 1, -(t.get("updated_at") or 0)))
    return tasks


def _match_task_in_list(tasks: list[dict], task_id_or_name: str) -> dict | None:
    tid = (task_id_or_name or "").strip()
    if not tid:
        return tasks[0] if len(tasks) == 1 else None
    tid_low = tid.lower()
    for t in tasks:
        if t.get("id") == tid or (t.get("name") or "").strip().lower() == tid_low:
            return t
    for t in tasks:
        if tid_low in (t.get("name") or "").strip().lower() or (t.get("id") or "").lower().startswith(tid_low):
            return t
    return None


def get_task(task_id: str) -> dict | None:
    return _match_task_in_list(list_tasks(), task_id)


def create_task(
    name: str,
    prompt: str,
    repeat_mode: str = "daily",
    time_str: str = "09:00",
    weekdays: list[str] | None = None,
    month_day: int = 1,
    interval_minutes: int = 60,
    once_date: str = "",
    rrule: str = "",
    runs_in: str = "dedicated_chat",
    target_session_file: str = "",
    project_path: str = "",
    model: str = "",
    reasoning_effort: str = "",
    notification_policy: str = "important_updates",
    status: str = "ACTIVE",
) -> dict:
    """创建一条新的定时任务并写入 `~/.pi/pix/scheduled_tasks.json`。"""
    now = time.time()
    clean_name = (name or "").strip() or (prompt or "").strip().splitlines()[0][:36] or "Scheduled task"
    clean_prompt = (prompt or "").strip()
    if rrule.strip():
        parsed = parse_rrule_to_fields(rrule)
        eff_rrule = rrule.strip()[6:] if rrule.strip().upper().startswith("RRULE:") else rrule.strip()
        repeat_mode = parsed["repeat_mode"]
        time_str = parsed["time_str"]
        weekdays = parsed["weekdays"]
        month_day = parsed["month_day"]
        interval_minutes = parsed["interval_minutes"]
        once_date = parsed["once_date"]
    else:
        eff_rrule = build_rrule_from_fields(
            repeat_mode=repeat_mode,
            time_str=time_str,
            weekdays=weekdays,
            month_day=month_day,
            interval_minutes=interval_minutes,
            once_date=once_date,
        )

    eff_runs_in = (runs_in or "dedicated_chat").strip()
    if eff_runs_in not in ("dedicated_chat", "new_chat_each_run", "existing_chat"):
        eff_runs_in = "existing_chat" if target_session_file else "dedicated_chat"
    project_path = normalize_task_project_path(project_path)
    kind = "cron" if eff_runs_in == "new_chat_each_run" else "heartbeat"

    eff_model = (model or "").strip()
    eff_reasoning = (reasoning_effort or "").strip()
    if not eff_model or not eff_reasoning:
        def_m, def_r = resolve_agent_model_and_reasoning(project_path, target_session_file)
        if not eff_model:
            eff_model = def_m
        if not eff_reasoning:
            eff_reasoning = def_r
    supported_lvls, fallback_lvl = get_model_supported_reasoning_levels(eff_model)
    if not supported_lvls:
        eff_reasoning = ""
    elif eff_reasoning not in supported_lvls:
        eff_reasoning = fallback_lvl

    task = {
        "id": str(uuid.uuid4()),
        "name": clean_name,
        "prompt": clean_prompt,
        "status": (status or "ACTIVE").upper(),
        "kind": kind,
        "runs_in": eff_runs_in,
        "target_session_file": (target_session_file or "").strip(),
        "project_path": (project_path or "").strip(),
        "model": eff_model,
        "reasoning_effort": eff_reasoning,
        "repeat_mode": repeat_mode,
        "time_str": time_str,
        "weekdays": list(weekdays or ["MO"]),
        "month_day": int(month_day or 1),
        "interval_minutes": int(interval_minutes or 60),
        "once_date": once_date or datetime.now().strftime("%Y-%m-%d"),
        "rrule": eff_rrule,
        "notification_policy": notification_policy or "important_updates",
        "created_at": now,
        "updated_at": now,
        "last_run_at": None,
        "next_run_at": None,
        "has_unread_run": False,
        "pending_run_now": False,
        "runs": [],
    }
    task["next_run_at"] = compute_next_run_at(task, now_ts=now)

    data = _load_raw()
    data.setdefault("tasks", []).append(task)
    _save_raw(data)
    return task


def update_task(task_id: str, **updates) -> dict | None:
    """Update a task, recalculating its schedule only when timing or status changes."""
    data = _load_raw()
    tasks = data.get("tasks") or []
    hit = _match_task_in_list(tasks, task_id)
    if hit is None:
        return None

    for k, v in updates.items():
        if v is not None:
            hit[k] = v

    if "model" in updates or "reasoning_effort" in updates:
        sup_lvls, def_lvl = get_model_supported_reasoning_levels(hit.get("model") or "")
        if not sup_lvls:
            hit["reasoning_effort"] = ""
        elif (hit.get("reasoning_effort") or "") not in sup_lvls:
            hit["reasoning_effort"] = def_lvl

    timing_changed = any(updates.get(k) is not None for k in (
        "repeat_mode", "time_str", "weekdays", "month_day", "interval_minutes", "once_date",
    ))
    if updates.get("rrule"):
        parsed = parse_rrule_to_fields(str(updates["rrule"]))
        for pk, pv in parsed.items():
            if pk not in updates:
                hit[pk] = pv
    elif timing_changed:
        hit["rrule"] = build_rrule_from_fields(
            repeat_mode=hit.get("repeat_mode") or "daily",
            time_str=hit.get("time_str") or "09:00",
            weekdays=hit.get("weekdays") or ["MO"],
            month_day=int(hit.get("month_day") or 1),
            interval_minutes=int(hit.get("interval_minutes") or 60),
            once_date=hit.get("once_date") or "",
        )

    if "runs_in" in updates:
        hit["kind"] = "cron" if hit["runs_in"] == "new_chat_each_run" else "heartbeat"

    hit["updated_at"] = time.time()
    if "next_run_at" not in updates and (timing_changed or "rrule" in updates or "status" in updates or "next_run_at" not in hit):
        hit["next_run_at"] = compute_next_run_at(hit, now_ts=hit["updated_at"])
    _save_raw(data)
    return hit


def delete_task(task_id: str) -> bool:
    data = _load_raw()
    tasks = data.get("tasks") or []
    hit = _match_task_in_list(tasks, task_id)
    if hit is None:
        return False
    target_id = hit.get("id")
    data["tasks"] = [t for t in tasks if t.get("id") != target_id]
    _save_raw(data)
    return True


def request_run_now(task_id: str) -> dict | None:
    """标记某条定时任务立即执行 (由 GUI 轮询或直接执行)。"""
    return update_task(task_id, pending_run_now=True)


def record_task_run_started(task_id: str, session_file: str = "") -> dict | None:
    """记录任务开始执行并推进 `last_run_at` 与 `next_run_at`。"""
    data = _load_raw()
    now = time.time()
    for t in data.get("tasks") or []:
        if t.get("id") == task_id:
            t["last_run_at"] = now
            t["pending_run_now"] = False
            if t.get("runs_in") == "dedicated_chat" and session_file and not t.get("target_session_file"):
                t["target_session_file"] = session_file
            if t.get("repeat_mode") == "once":
                t["status"] = "COMPLETED"
                t["next_run_at"] = None
            else:
                t["next_run_at"] = compute_next_run_at(t, now_ts=now + 2.0)
            run_entry = {
                "id": str(uuid.uuid4()),
                "started_at": now,
                "finished_at": None,
                "status": "running",
                "session_file": session_file,
                "summary": "",
            }
            runs = t.setdefault("runs", [])
            runs.insert(0, run_entry)
            del runs[30:]
            t["updated_at"] = now
            _save_raw(data)
            return t
    return None


def record_task_run_finished(
    task_id: str,
    session_file: str = "",
    ok: bool = True,
    summary: str = "",
    mark_unread: bool = True,
) -> dict | None:
    data = _load_raw()
    now = time.time()
    for t in data.get("tasks") or []:
        if t.get("id") == task_id:
            if session_file and t.get("runs_in") == "dedicated_chat":
                t["target_session_file"] = session_file
            runs = t.get("runs") or []
            if runs:
                runs[0]["finished_at"] = now
                runs[0]["status"] = "completed" if ok else "failed"
                if session_file:
                    runs[0]["session_file"] = session_file
                if summary:
                    runs[0]["summary"] = summary[:240]
            t["has_unread_run"] = bool(mark_unread)
            t["updated_at"] = now
            _save_raw(data)
            return t
    return None


def mark_session_runs_read(session_file: str | None) -> bool:
    """当用户在侧栏或主视图中打开并查看了某个会话时, 自动清除关联到该会话的所有定时任务未读圆点 (`has_unread_run = False`)。"""
    if not session_file:
        return False
    sf_norm = os.path.normcase(os.path.normpath(str(session_file)))
    sess_title = (config_store.get_session_name(str(session_file)) or "").strip()
    data = _load_raw()
    changed = False
    for t in data.get("tasks") or []:
        if not isinstance(t, dict) or not t.get("has_unread_run"):
            continue
        matched = False
        tsf = str(t.get("target_session_file") or "").strip()
        if tsf and os.path.normcase(os.path.normpath(tsf)) == sf_norm:
            matched = True
        if not matched:
            for r in (t.get("runs") or []):
                rsf = str((r or {}).get("session_file") or "").strip()
                if rsf and os.path.normcase(os.path.normpath(rsf)) == sf_norm:
                    matched = True
                    break
        if not matched and sess_title and t.get("name"):
            tname = str(t.get("name")).strip()
            if sess_title in (tname, f"🕒 {tname}"):
                matched = True
                if t.get("runs_in") == "dedicated_chat" and not tsf:
                    t["target_session_file"] = str(session_file)
        if matched:
            t["has_unread_run"] = False
            changed = True
    if changed:
        _save_raw(data)
    return changed


def ensure_scheduler_mcp_installed() -> None:
    """自动部署 `~/.pi/pix/mcp/` 下的全套可移植 MCP 服务器与 7 大核心技能并注册到 `~/.pi/agent/mcp.json`。"""
    try:
        import plugin_runtime
        plugin_runtime.ensure_portable_plugins_installed()
    except Exception:
        pass


def main_cli() -> None:
    parser = argparse.ArgumentParser(description="Pix Scheduled Tasks CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List all scheduled tasks as JSON")

    p_create = sub.add_parser("create", help="Create a scheduled task")
    p_create.add_argument("--name", required=True)
    p_create.add_argument("--prompt", required=True)
    p_create.add_argument("--repeat", default="daily", choices=["daily", "weekdays", "weekly", "monthly", "hourly", "interval", "once", "custom"])
    p_create.add_argument("--time", default="09:00")
    p_create.add_argument("--weekdays", default="MO")
    p_create.add_argument("--month-day", type=int, default=1)
    p_create.add_argument("--interval-minutes", type=int, default=60)
    p_create.add_argument("--once-date", default="")
    p_create.add_argument("--rrule", default="")
    p_create.add_argument("--runs-in", default="dedicated_chat", choices=["dedicated_chat", "new_chat_each_run", "existing_chat"])
    p_create.add_argument("--session-file", default="")
    p_create.add_argument("--project", default="")
    p_create.add_argument("--notifications", default="important_updates", choices=["important_updates", "all_runs", "failed_runs_only"])
    p_create.add_argument("--status", default="ACTIVE", choices=["ACTIVE", "PAUSED"])

    p_upd = sub.add_parser("update", help="Update an existing scheduled task")
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--name")
    p_upd.add_argument("--prompt")
    p_upd.add_argument("--rrule")
    p_upd.add_argument("--status", choices=["ACTIVE", "PAUSED", "COMPLETED"])

    p_del = sub.add_parser("delete", help="Delete a scheduled task")
    p_del.add_argument("--id", required=True)

    p_run = sub.add_parser("run-now", help="Trigger a scheduled task immediately")
    p_run.add_argument("--id", required=True)

    args = parser.parse_args()
    if args.cmd == "list":
        print(json.dumps(list_tasks(), ensure_ascii=False, indent=2))
    elif args.cmd == "create":
        w_list = [d.strip().upper() for d in args.weekdays.split(",") if d.strip()]
        t = create_task(
            name=args.name,
            prompt=args.prompt,
            repeat_mode=args.repeat,
            time_str=args.time,
            weekdays=w_list,
            month_day=args.month_day,
            interval_minutes=args.interval_minutes,
            once_date=args.once_date,
            rrule=args.rrule,
            runs_in=args.runs_in,
            target_session_file=args.session_file,
            project_path=args.project,
            notification_policy=args.notifications,
            status=args.status,
        )
        print(json.dumps(t, ensure_ascii=False, indent=2))
    elif args.cmd == "update":
        upd = {}
        for k in ("name", "prompt", "rrule", "status"):
            val = getattr(args, k, None)
            if val is not None:
                upd[k] = val
        t = update_task(args.id, **upd)
        print(json.dumps(t, ensure_ascii=False, indent=2))
    elif args.cmd == "delete":
        ok = delete_task(args.id)
        print(json.dumps({"deleted": ok, "id": args.id}))
    elif args.cmd == "run-now":
        t = request_run_now(args.id)
        print(json.dumps(t, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main_cli()
