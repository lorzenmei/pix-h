"""pix SuperAgent 工程 — 跨会话多 Worker 编排 (Router 前台派活 + 双道筛选 + Manager 查岗)。

架构 (与普通子代理 dispatch_subagent 的区别: 跨会话窗口、长时运行、有监督):

  Router (前台, 唯一对话窗口)
    │ 唯一职责: 派活 (dispatch_worker MCP 工具); 不亲自干活
    ↓ (文件桥: worker-req-*.json, 同 pix Subagent 模式)
  SuperAgentRuntime (pix 客户端)
    │
    ├── Worker1..N (每个 = 独立 pi 会话 + 全套工具 + 隔离上下文, 长时运行)
    │     ↑ 消息经「双道筛选」后才送达 Worker:
    │       第一道 程序层 Fast Path: 确定性规则 (来源白名单/群组范围/显式提及 @worker)
    │         → 拦截闲聊、放行任务消息, 不调 LLM
    │       第二道 语义层 Slow Path: LLM (Analyzer 模式) 按提示词规则判断
    │         → 无需介入的讨论保持静默; 缺陷反馈/任务指派才路由
    │     ↓ 结果策略: 做成了 → 通知用户"完成了什么"; 做不成 → 静默记录, 不打扰
    │
    └── Manager (独立查岗 AI, 不属于任何 Worker)
          定时 (默认 5 分钟) 收取各 Worker 的进展摘要 → 判断:
          原地打转 (重复同类工具调用无产出) / 越干越偏 (偏离任务目标)
          → 介入: 向该 Worker 注入矫正 steer 消息; 连续两次无效 → 标记失败通知 Router
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

SUPERAGENT_KEY = "__superagent__"
WORKER_CTRL_REL = Path("~/.pi/pix/superagent")

# ---------------------------------------------------------------- 数据模型


@dataclass
class WorkerSpec:
    """一个长时 Worker: 独立会话 + 全套工具 + 隔离上下文。"""

    worker_id: str
    name: str
    task: str
    cwd: str = ""
    model: dict = field(default_factory=dict)   # {"provider","id"} 空 = 跟随默认
    created_at: float = field(default_factory=time.time)
    status: str = "running"     # queued | running | done | failed | aborted
    phase: str = "waiting_model"  # queued/waiting_model/generating_tool/executing_tool/awaiting_approval/retrying/terminal
    phase_started_at: float = field(default_factory=time.time)
    last_event_at: float = 0.0    # Worker events only; steering is not progress
    last_event_type: str = ""
    started_at: float = 0.0
    last_delivery_at: float = 0.0
    last_delivery_status: str = ""  # pending | accepted | rejected
    last_delivery_error: str = ""
    turns: int = 0
    last_progress_at: float = field(default_factory=time.time)
    last_activity: str = ""     # 最近一次工具调用摘要 (Manager 查岗依据)
    tool_calls: list = field(default_factory=list)   # 最近 N 次工具签名 (打转检测)
    result_text: str = ""
    last_stop_reason: str = ""
    error: str = ""
    fail_strikes: int = 0       # Manager 连续判定"无进展"次数
    batch_id: str = ""          # 所属用户总任务批次 ID
    root_task: str = ""         # 用户原始总目标文本
    finished_at: float = 0.0    # 终态完成时间戳
    execution_finished_at: float = 0.0  # Worker finished; integration may still be pending.
    change_ids: list[str] = field(default_factory=list)   # turn_changes 检查点 ID 列表
    changed_files: list = field(default_factory=list)     # 已修改文件清单 (路径或 {"path","status","additions","deletions"})
    interrupted: bool = False   # 是否因软件重启/异常中断被孤儿自愈收敛
    history_runs: list[dict] = field(default_factory=list)  # 同类复用前序轮次轻量归档 (最近 3~5 轮)
    parent_session_file: str = ""
    plan: dict = field(default_factory=dict)
    verification: list[dict] = field(default_factory=list)
    repair_attempts: int = 0
    workspace_path: str = ""
    workspace_merge: str = ""  # isolated | applied | conflict | discarded
    attention_question: str = ""  # Worker paused awaiting human answer (TASK_NEED_INPUT)
    needs_review: bool = False    # Worker completed and awaiting user review/ack
    followup_rounds: int = 0      # Number of in-place follow-up / rework iterations
    # Structured terminal report (dsh-superagent style): state/summary/at.
    report: dict = field(default_factory=dict)
    # None denotes a legacy snapshot; empty means the final message had no anchor.
    result_marker: str | None = None
    # Assignment totals survive in-place follow-ups and verification repairs.
    usage: dict[str, int] = field(default_factory=dict)
    elapsed_seconds: float | None = None
    # Process-local only: neither a monotonic origin nor a Pi stream survives restart.
    _execution_since: float | None = field(default=None, init=False, repr=False, compare=False)
    _usage_seen: set[tuple] = field(default_factory=set, init=False, repr=False, compare=False)

    @staticmethod
    def reported_usage(raw: object) -> dict[str, int]:
        """Keep only counters actually reported by Pi, including explicit zeroes."""
        if not isinstance(raw, dict):
            return {}
        counters = {}
        for key in ("input", "output", "cacheRead", "cacheWrite", "totalTokens"):
            value = raw.get(key)
            if type(value) is int or isinstance(value, float) and value.is_integer():
                if value >= 0:
                    counters[key] = int(value)
        return counters

    def measured_seconds(self) -> float | None:
        if self._execution_since is None:
            return self.elapsed_seconds
        return (self.elapsed_seconds or 0.0) + max(0.0, time.monotonic() - self._execution_since)

    def set_execution_clock(self, executing: bool) -> None:
        if executing:
            if self._execution_since is None:
                self._execution_since = time.monotonic()
        elif self._execution_since is not None:
            self.elapsed_seconds = self.measured_seconds()
            self._execution_since = None

    def reset_metrics(self) -> None:
        self.usage = {}
        self._usage_seen.clear()
        self.elapsed_seconds = self._execution_since = None

    def __post_init__(self) -> None:
        if self.phase == "waiting_model" and self.status != "running":
            if self.status == "queued":
                self.phase = "queued"
            elif self.status == "awaiting_answer":
                self.phase = "awaiting_answer"
            else:
                self.phase = "terminal"

    def to_dict(self) -> dict:
        """序列化为 schemaVersion=2 完整持久化字典 (兼容 MCP list_workers 的 resultTail 字段)。"""
        full_res = (self.result_text or "")[-16000:]
        return {
            "schemaVersion": 2,
            "workerId": self.worker_id,
            "name": self.name,
            "task": (self.task or "")[:16000],
            "cwd": self.cwd or "",
            "model": dict(self.model or {}),
            "createdAt": float(self.created_at or 0.0),
            "status": self.status or "running",
            "turns": int(self.turns or 0),
            "lastProgressAt": float(self.last_progress_at or 0.0),
            "phase": self.phase,
            "phaseStartedAt": self.phase_started_at,
            "lastEventAt": self.last_event_at,
            "lastEventType": self.last_event_type,
            "startedAt": self.started_at,
            "lastDeliveryAt": self.last_delivery_at,
            "lastDeliveryStatus": self.last_delivery_status,
            "lastDeliveryError": self.last_delivery_error,
            "lastActivity": (self.last_activity or "")[:500],
            "toolCalls": list((self.tool_calls or [])[-20:]),
            "resultText": full_res,
            "resultMarker": self.result_marker,
            "lastStopReason": self.last_stop_reason,
            "error": self.error,
            "resultTail": full_res[-400:],
            "failStrikes": int(self.fail_strikes or 0),
            "batchId": self.batch_id or "",
            "rootTask": (self.root_task or "")[:16000],
            "finishedAt": float(self.finished_at or 0.0),
            "executionFinishedAt": self.execution_finished_at,
            "usage": dict(self.usage) or None,
            "elapsedSeconds": self.measured_seconds(),
            "changeIds": list(self.change_ids or []),
            "changedFiles": list(self.changed_files or []),
            "interrupted": bool(self.interrupted),
            "historyRuns": list((self.history_runs or [])[-5:]),
            "parentSessionFile": self.parent_session_file,
            "plan": self.plan,
            "verification": self.verification[-64:],
            "repairAttempts": self.repair_attempts,
            "workspacePath": self.workspace_path,
            "workspaceMerge": self.workspace_merge,
            "attentionQuestion": (self.attention_question or "")[:1000],
            "needsReview": bool(self.needs_review),
            "report": dict(self.report or {}),
            "followupRounds": int(self.followup_rounds or 0),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "WorkerSpec":
        """从持久化字典反序列化 WorkerSpec (兼容 schemaVersion=1 旧快照与驼峰/下划线命名)。"""
        if not isinstance(data, dict):
            data = {}
        wid = str(data.get("workerId") or data.get("worker_id") or new_worker_id()).strip()
        name = str(data.get("name") or "worker").strip()
        task = str(data.get("task") or "")[:16000]
        cwd = str(data.get("cwd") or "")
        raw_model = data.get("model")
        model = dict(raw_model) if isinstance(raw_model, dict) else {}
        try:
            created_at = float(data.get("createdAt") or data.get("created_at") or time.time())
        except (TypeError, ValueError):
            created_at = time.time()
        status = str(data.get("status") or "failed").strip() or "failed"
        try:
            turns = int(data.get("turns") or 0)
        except (TypeError, ValueError):
            turns = 0
        try:
            last_progress_at = float(
                data.get("lastProgressAt") or data.get("last_progress_at") or created_at
            )
        except (TypeError, ValueError):
            last_progress_at = created_at
        last_activity = str(data.get("lastActivity") or data.get("last_activity") or "")
        raw_tc = data.get("toolCalls") if "toolCalls" in data else data.get("tool_calls")
        tool_calls = [dict(x) for x in (raw_tc or []) if isinstance(x, dict)][-20:]
        if data.get("resultText") is not None:
            result_text = str(data.get("resultText") or "")[-16000:]
        elif data.get("result_text") is not None:
            result_text = str(data.get("result_text") or "")[-16000:]
        else:
            result_text = str(data.get("result") or data.get("resultTail") or "")[-16000:]
        try:
            fail_strikes = int(data.get("failStrikes") or data.get("fail_strikes") or 0)
        except (TypeError, ValueError):
            fail_strikes = 0
        batch_id = str(data.get("batchId") or data.get("batch_id") or "")
        root_task = str(data.get("rootTask") or data.get("root_task") or "")[:16000]
        try:
            finished_at = float(data.get("finishedAt") or data.get("finished_at") or 0.0)
        except (TypeError, ValueError):
            finished_at = 0.0
        raw_cids = data.get("changeIds") if "changeIds" in data else data.get("change_ids")
        change_ids = [str(x).strip() for x in (raw_cids or []) if str(x).strip()]
        raw_cfiles = data.get("changedFiles") if "changedFiles" in data else data.get("changed_files")
        changed_files = list(raw_cfiles or []) if isinstance(raw_cfiles, list) else []
        interrupted = bool(data.get("interrupted", False))
        raw_hist = data.get("historyRuns") if "historyRuns" in data else data.get("history_runs")
        history_runs = [dict(x) for x in (raw_hist or []) if isinstance(x, dict)][-5:]
        def timestamp(camel: str, snake: str, default: float = 0.0) -> float:
            try:
                return float(data.get(camel, data.get(snake, default)) or 0.0)
            except (TypeError, ValueError):
                return default

        default_phase = (
            "queued" if status == "queued"
            else "awaiting_answer" if status == "awaiting_answer"
            else "waiting_model" if status == "running"
            else "terminal"
        )
        try:
            followup_rounds = max(0, int(data.get("followupRounds") or data.get("followup_rounds") or 0))
        except (TypeError, ValueError):
            followup_rounds = 0
        elapsed = data.get("elapsedSeconds", data.get("elapsed_seconds"))
        if type(elapsed) not in (int, float) or not 0 <= elapsed < float("inf"):
            elapsed = None
        return cls(
            worker_id=wid,
            phase=str(data.get("phase") or default_phase),
            phase_started_at=timestamp("phaseStartedAt", "phase_started_at", created_at),
            last_event_at=timestamp("lastEventAt", "last_event_at"),
            last_event_type=str(data.get("lastEventType") or data.get("last_event_type") or ""),
            started_at=timestamp("startedAt", "started_at"),
            last_delivery_at=timestamp("lastDeliveryAt", "last_delivery_at"),
            last_delivery_status=str(data.get("lastDeliveryStatus") or data.get("last_delivery_status") or ""),
            last_delivery_error=str(data.get("lastDeliveryError") or data.get("last_delivery_error") or ""),
            name=name,
            task=task,
            cwd=cwd,
            model=model,
            created_at=created_at,
            status=status,
            turns=turns,
            last_progress_at=last_progress_at,
            last_activity=last_activity,
            tool_calls=tool_calls,
            result_text=result_text,
            result_marker=data.get("resultMarker") if isinstance(data.get("resultMarker"), str) else None,
            last_stop_reason=str(data.get("lastStopReason") or data.get("last_stop_reason") or ""),
            error=str(data.get("error") or ""),
            fail_strikes=fail_strikes,
            batch_id=batch_id,
            root_task=root_task,
            finished_at=finished_at,
            execution_finished_at=timestamp("executionFinishedAt", "execution_finished_at", 0.0),
            usage=cls.reported_usage(data.get("usage")),
            elapsed_seconds=elapsed,
            change_ids=change_ids,
            changed_files=changed_files,
            interrupted=interrupted,
            history_runs=history_runs,
            parent_session_file=str(data.get("parentSessionFile") or ""),
            plan=data.get("plan") if isinstance(data.get("plan"), dict) else {},
            verification=[v for v in (data.get("verification") or []) if isinstance(v, dict)],
            repair_attempts=1 if data.get("repairAttempts") == 1 else 0,
            workspace_path=str(data.get("workspacePath") or ""),
            workspace_merge=str(data.get("workspaceMerge") or ""),
            attention_question=str(data.get("attentionQuestion") or data.get("attention_question") or "")[:1000],
            needs_review=bool(data.get("needsReview", data.get("needs_review", False))),
            followup_rounds=followup_rounds,
            report=dict(data.get("report")) if isinstance(data.get("report"), dict) else {},
        )


_RESULT_MARKER_RE = re.compile(r"(TASK_COMPLETE|TASK_BLOCKED|TASK_NEED_INPUT):[ \t]*(\S.*)")
_RESULT_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ABORT_REASONS = {"aborted", "abort", "cancelled", "canceled"}
_FAILURE_REASONS = {"error", "failed", "length", "tooluse", "tool_use"}


def final_result_marker(text: str) -> str:
    """Only an unquoted, top-level marker on the last nonblank line is control data."""
    lines = (text or "").rstrip().splitlines()
    if not lines or not (marker := _RESULT_MARKER_RE.fullmatch(lines[-1])):
        return ""
    fence = ""
    for line in lines[:-1]:
        if (match := _RESULT_FENCE_RE.match(line)):
            delimiter, rest = match.groups()
            if not fence:
                fence = delimiter
            elif delimiter.startswith(fence) and not rest.strip():
                fence = ""
    return "" if fence else f"{marker[1]}: {marker[2]}"


def worker_result_anchor(worker: WorkerSpec) -> tuple[str, str]:
    marker = worker.result_marker if worker.result_marker is not None else final_result_marker(worker.result_text)
    match = _RESULT_MARKER_RE.fullmatch(marker)
    return match.groups() if match else ("", "")


def terminal_stop_status(stop_reason: str, error: str) -> str:
    reason = str(stop_reason or "").strip().lower()
    if reason in _ABORT_REASONS:
        return "aborted"
    if error or reason in _FAILURE_REASONS:
        return "failed"
    return ""


def terminal_outcome(stop_reason: str, error: str, text: str, *, marker: str | None = None) -> str:
    """Classify a settled Pi run; transport outcome takes precedence over model text."""
    stop_status = terminal_stop_status(stop_reason, error)
    if stop_status:
        return stop_status
    if marker is None:
        marker = final_result_marker(text)
    if (match := _RESULT_MARKER_RE.fullmatch(marker)):
        if match[1] == "TASK_BLOCKED":
            return "failed"
        if match[1] == "TASK_NEED_INPUT":
            return "awaiting_answer"
    return "done" if (text or "").strip() else "failed"


def worker_completion_summary(worker: WorkerSpec, limit: int = 140) -> str:
    if worker.status != "done":
        return ""
    kind, detail = worker_result_anchor(worker)
    if kind:
        return detail if kind == "TASK_COMPLETE" else ""
    first_line = next(iter((worker.result_text or "").strip().splitlines()), "").lstrip("#*-• ").strip()
    if "TASK_BLOCKED:" in first_line or "TASK_COMPLETE:" in first_line:
        return ""  # Keep quoted or non-terminal markers in the body, not the status headline.
    return first_line[:limit]


def worker_failure_reason(worker: WorkerSpec) -> str:
    """Use one reason in the worker snapshot, notice and Manager report."""
    if worker.error:
        return worker.error
    if terminal_stop_status(worker.last_stop_reason, "") == "failed":
        return f"Worker stopped: {worker.last_stop_reason}"
    kind, detail = worker_result_anchor(worker)
    if worker.status == "failed" and kind == "TASK_BLOCKED":
        return detail
    return worker.last_activity or ("已中止" if worker.status == "aborted" else "执行未达成预期")


@dataclass
class SuperAgentBatch:
    """一次 SuperAgent 总目标的并行执行批次: 全部 Worker 完成后由 Manager 统一汇总至当日汇总对话。"""

    batch_id: str
    user_goal: str
    cwd: str = ""
    created_at: float = field(default_factory=time.time)
    worker_ids: list[str] = field(default_factory=list)
    summarized: bool = False
    summary_session_file: str = ""
    agent_key: str = SUPERAGENT_KEY
    day_key: str = ""
    parent_session_file: str = ""
    origin_token: str = ""
    attachment_paths: tuple[str, ...] = ()
    dispatch_closed: bool = True  # Router turn has settled (legacy/manual defaults to closed).
    plan_committed_at: float = 0.0  # Full graph is sealed, even if Router is still answering.
    worker_model: dict[str, str] = field(default_factory=dict)
    router_outcome: str = ""
    router_result: str = ""
    notice: dict = field(default_factory=dict)
    notice_dismissed: bool = False
    finished_at: float = 0.0
    max_parallel: int | None = None  # None leaves admission entirely to the global policy.

    @staticmethod
    def _valid_max_parallel(value: object) -> bool:
        return value is None or (type(value) is int and 1 <= value <= 16)

    def __post_init__(self) -> None:
        if not self._valid_max_parallel(self.max_parallel):
            raise ValueError("max_parallel must be None or an integer in 1..16")

    def to_dict(self) -> dict:
        """序列化批次元数据。"""
        return {
            "batchId": self.batch_id,
            "userGoal": (self.user_goal or "")[:16000],
            "cwd": self.cwd or "",
            "createdAt": float(self.created_at or 0.0),
            "workerIds": list(self.worker_ids or []),
            "summarized": bool(self.summarized),
            "summarySessionFile": self.summary_session_file or "",
            "agentKey": self.agent_key or SUPERAGENT_KEY,
            "dayKey": self.day_key or "",
            "parentSessionFile": self.parent_session_file,
            "originToken": self.origin_token,
            "attachmentPaths": list(self.attachment_paths),
            "dispatchClosed": self.dispatch_closed,
            "planCommittedAt": self.plan_committed_at,
            "workerModel": self.worker_model,
            "routerOutcome": self.router_outcome,
            "routerResult": self.router_result[-16000:],
            "notice": self.notice,
            "noticeDismissed": self.notice_dismissed,
            "finishedAt": self.finished_at,
            "maxParallel": self.max_parallel,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SuperAgentBatch":
        """从持久化字典反序列化批次对象。"""
        if not isinstance(data, dict):
            data = {}
        bid = str(data.get("batchId") or data.get("batch_id") or f"b-{int(time.time() * 1000)}").strip()
        user_goal = str(data.get("userGoal") or data.get("user_goal") or "")
        cwd = str(data.get("cwd") or "")
        try:
            created_at = float(data.get("createdAt") or data.get("created_at") or time.time())
        except (TypeError, ValueError):
            created_at = time.time()
        raw_wids = data.get("workerIds") if "workerIds" in data else data.get("worker_ids")
        worker_ids = [str(x).strip() for x in (raw_wids or []) if str(x).strip()]
        summarized = bool(data.get("summarized", False))
        summary_session_file = str(
            data.get("summarySessionFile") or data.get("summary_session_file") or ""
        )
        agent_key = str(data.get("agentKey") or data.get("agent_key") or SUPERAGENT_KEY)
        day_key = str(data.get("dayKey") or data.get("day_key") or "")
        max_parallel = data.get("maxParallel", data.get("max_parallel"))
        return cls(
            batch_id=bid,
            user_goal=user_goal,
            cwd=cwd,
            created_at=created_at,
            worker_ids=worker_ids,
            summarized=summarized,
            summary_session_file=summary_session_file,
            agent_key=agent_key,
            day_key=day_key,
            parent_session_file=str(data.get("parentSessionFile") or ""),
            origin_token=str(data.get("originToken") or ""),
            attachment_paths=tuple(p for p in data.get("attachmentPaths", []) if isinstance(p, str))
            if isinstance(data.get("attachmentPaths"), list) else (),
            dispatch_closed=bool(data.get("dispatchClosed", True)),
            plan_committed_at=float(data.get("planCommittedAt") or 0),
            worker_model=data["workerModel"] if isinstance(data.get("workerModel"), dict) else {},
            router_outcome=str(data.get("routerOutcome") or ""),
            router_result=str(data.get("routerResult") or ""),
            notice=data.get("notice") if isinstance(data.get("notice"), dict) else {},
            notice_dismissed=bool(data.get("noticeDismissed")),
            finished_at=float(data.get("finishedAt") or 0),
            max_parallel=max_parallel if cls._valid_max_parallel(max_parallel) else None,
        )


def batch_summary_message_id(batch_id: str) -> str:
    return hashlib.sha256(batch_id.encode("utf-8")).hexdigest()[:16]


def manager_summary_day_key(ts: float | None = None) -> str:
    """按本地自然日返回 YYYY-MM-DD 日期键, 供 Manager 汇总会话 1 天生命周期复用。"""
    from datetime import datetime
    eff_ts = float(ts) if isinstance(ts, (int, float)) and ts > 0 else time.time()
    return datetime.fromtimestamp(eff_ts).strftime("%Y-%m-%d")


def resolve_worker_changed_files(w: WorkerSpec) -> list[dict]:
    """汇总单个 Worker 记录的已更改文件列表 (合并 w.changed_files 与 turn_changes 快照记录)。"""
    by_key: dict[str, dict] = {}
    order: list[str] = []

    def _put(path_str: str, status: str = "modified", additions: int | None = None, deletions: int | None = None) -> None:
        p = str(path_str or "").strip()
        if not p:
            return
        k = os.path.normcase(os.path.normpath(p))
        if k not in by_key:
            by_key[k] = {
                "path": p,
                "status": status or "modified",
                "additions": additions,
                "deletions": deletions,
            }
            order.append(k)
        else:
            cur = by_key[k]
            if status and cur.get("status") == "modified":
                cur["status"] = status
            if additions is not None:
                cur["additions"] = additions
            if deletions is not None:
                cur["deletions"] = deletions

    for item in (w.changed_files or []):
        if isinstance(item, dict):
            _put(
                str(item.get("path") or item.get("file") or ""),
                str(item.get("status") or "modified"),
                item.get("additions") if isinstance(item.get("additions"), int) else None,
                item.get("deletions") if isinstance(item.get("deletions"), int) else None,
            )
        elif isinstance(item, str):
            _put(item)

    if w.change_ids:
        try:
            import turn_changes
            cs = turn_changes.load_changes(w.change_ids)
            for fc in cs.files:
                _put(fc.path, fc.status, fc.additions, fc.deletions)
        except Exception:
            pass

    return [by_key[k] for k in order]


def _format_display_path(raw_path: str, base_cwd: str = "") -> str:
    """将路径转换为相对工程目录的规范化短路径 (若在工程目录内)。"""
    raw_p = str(raw_path or "").strip()
    if not raw_p:
        return ""
    if base_cwd:
        try:
            rel_p = os.path.relpath(raw_p, base_cwd)
            if not rel_p.startswith(".."):
                return rel_p.replace("\\", "/")
        except ValueError:
            pass
    return raw_p.replace("\\", "/")


def _normalize_worker_markdown_body(text: str) -> str:
    """降级并收敛 Worker 详细产出中的 Markdown 标题层级 (避免 #/##/### 冲乱 Manager 汇总大纲)。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    out_lines: list[str] = []
    in_fence = False
    blank_run = 0
    for line in raw.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            blank_run = 0
            out_lines.append(line)
            continue
        if not in_fence:
            if not stripped:
                blank_run += 1
                if blank_run <= 1:
                    out_lines.append("")
                continue
            blank_run = 0
            m_hdr = re.match(r"^(\s*)(#{1,6})\s+(.+?)\s*$", line)
            if m_hdr:
                hashes = m_hdr.group(2)
                title_txt = m_hdr.group(3).strip()
                # Manager 章节使用 ## 与 ###，将 Worker 内部标题统一降级收敛至 #### / #####
                target_level = 4 if len(hashes) <= 2 else 5
                out_lines.append(f"{'#' * target_level} {title_txt}")
                continue
        else:
            blank_run = 0
        out_lines.append(line)
    if in_fence:
        out_lines.append("```")
    return "\n".join(out_lines).strip()


def format_manager_summary_markdown(batch: SuperAgentBatch, workers: list[WorkerSpec]) -> str:
    """将批次内全部 Worker 的分工、轨迹、已更改文件与最终产出合成为结构化 Markdown 汇总报告。"""
    from superagent_metrics import calculate_batch_metrics
    from superagent_plan import execution_stage

    def duration(seconds: float | None) -> str:
        return "未知" if seconds is None else f"{seconds:.2f} 秒"

    staged = any(execution_stage(w.plan) > 1 for w in workers)
    if staged:
        workers = sorted(workers, key=lambda w: execution_stage(w.plan))
    timing = calculate_batch_metrics(batch, workers)
    total = len(workers)
    done_list = [w for w in workers if w.status == "done"]
    failed_list = [w for w in workers if w.status == "failed"]
    aborted_list = [w for w in workers if w.status == "aborted"]
    day_str = (batch.day_key or manager_summary_day_key(batch.created_at)).strip()

    worker_files_map: dict[str, list[dict]] = {}
    all_files_by_key: dict[str, dict] = {}
    file_workers_by_key: dict[str, list[str]] = {}
    all_change_ids: list[str] = []
    for w in workers:
        w_files = resolve_worker_changed_files(w)
        worker_files_map[w.worker_id] = w_files
        for f_info in w_files:
            fk = os.path.normcase(os.path.normpath(f_info["path"]))
            all_files_by_key[fk] = f_info
            w_owners = file_workers_by_key.setdefault(fk, [])
            if w.name not in w_owners:
                w_owners.append(w.name)
        for cid in (w.change_ids or []):
            if cid and cid not in all_change_ids:
                all_change_ids.append(cid)

    shared_files_warnings: list[str] = []
    for fk, w_names in file_workers_by_key.items():
        if len(w_names) >= 2:
            f_info = all_files_by_key[fk]
            disp_p = _format_display_path(f_info["path"], batch.cwd)
            owners_str = "、".join(f"`{wn}`" for wn in w_names)
            shared_files_warnings.append(f"`{disp_p}`（由 {owners_str} 共同修改）")

    lines: list[str] = [
        f"## 👑 SuperAgent Manager 统一汇总报告（{day_str}）",
        "",
        f"- **总任务目标**: {batch.user_goal.strip() or '(未命名任务)'}",
    ]
    if batch.cwd:
        lines.append(f"- **目标工程目录**: `{batch.cwd}`")
    lines.append(
        f"- **执行概况**: 共派发 **{total}** 个 Worker "
        f"（✅ 已完成 **{len(done_list)}** · ⚠ 受阻 **{len(failed_list)}**"
        + (f" · ⏹ 已中止 **{len(aborted_list)}**" if aborted_list else "")
        + "）"
    )
    router = "Router 全程未知"
    if timing.router_only_wall_seconds is not None:
        router = f"Router 单独处理 {duration(timing.router_only_wall_seconds)}（批次墙钟）"
    elif timing.plan_commit_seconds is not None:
        router = f"Router 至计划提交 {duration(timing.plan_commit_seconds)}（全程未知）"
    elif timing.router_to_registration_seconds is not None:
        router += f"（至最后一次可观测派工 {duration(timing.router_to_registration_seconds)}）"
    peak = "未知" if timing.peak_parallelism is None else str(timing.peak_parallelism)
    if timing.peak_parallelism is not None and timing.peak_is_partial:
        peak = f"至少 {peak}（部分执行时段未知）"
    lines.append(f"- **耗时观测**: 批次墙钟 {duration(timing.wall_seconds)} · {router} · Worker 峰值并行 {peak}")
    if all_files_by_key or all_change_ids:
        file_names = [f"`{Path(v['path']).name}`" for v in list(all_files_by_key.values())[:8]]
        files_brief = "、".join(file_names) + (" 等" if len(all_files_by_key) > 8 else "")
        if all_files_by_key:
            lines.append(
                f"- **代码变动总结**: 共修改 **{len(all_files_by_key)}** 个文件（{files_brief}）"
                + (" · 已生成可逆检查点，支持在下方卡片「查看变更 / 撤销更改」" if all_change_ids else "")
            )
        else:
            lines.append("- **代码变动总结**: 已记录本批次变更检查点，支持在下方卡片「查看变更 / 撤销更改」")
    if shared_files_warnings:
        lines.append(
            f"- **⚠ 多 Worker 共同修改的文件**: {'；'.join(shared_files_warnings)}（建议在下方变更卡片中重点核对合并结果）"
        )
    lines.append("")
    lines.append("---")
    lines.append("")

    status_cn = {"added": "新增", "deleted": "删除", "modified": "修改"}
    for idx, w in enumerate(workers, 1):
        if w.status == "done":
            badge = "✅ 已完成"
        elif w.status == "failed":
            badge = "⚠ 受阻/未完成"
        elif w.status == "aborted":
            badge = "⏹ 已中止"
        else:
            badge = f"● {w.status}"
        stage_label = f"第 {execution_stage(w.plan)} 阶段 · " if staged else ""
        lines.append(f"### {idx}. {stage_label}🛠️ Worker `[{w.name}]` — {badge}（{w.turns} 回合）")
        lines.append("")
        clean_subtask = (w.task or "").strip()
        if "\n你的子任务:" in clean_subtask:
            clean_subtask = clean_subtask.split("\n你的子任务:", 1)[1].strip()
        lines.append(f"- **子任务分工**: {clean_subtask}")
        wt = timing.workers[w.worker_id]
        execution_label = "末次执行" if w.repair_attempts else "执行"
        observed = [f"{execution_label} {duration(wt.execution_seconds)}",
                    f"排队（含依赖等待）{duration(wt.queue_seconds)}"]
        if execution_stage(w.plan) > 1:
            lower_bound = "至少 " if wt.stage_wait_min_seconds is not None else ""
            observed.append(f"阶段等待 {lower_bound}{duration(wt.stage_wait_min_seconds)}")
        if w.workspace_merge:
            observed.append(f"合并前等待 {duration(wt.merge_wait_seconds)}")
            if wt.merge_tail_seconds is not None:
                observed.append(f"合并与收尾（含等待）{duration(wt.merge_tail_seconds)}")
        lines.append("- **耗时**: " + " · ".join(observed))
        if w.tool_calls:
            recent_sigs = []
            for tc in w.tool_calls[-6:]:
                sig = str(tc.get("sig") or "").strip()
                if sig and sig not in recent_sigs:
                    recent_sigs.append(sig)
            if recent_sigs:
                lines.append(f"- **关键操作轨迹**: {', '.join(f'`{s}`' for s in recent_sigs[:4])}")

        w_files = worker_files_map.get(w.worker_id) or []
        if w_files:
            formatted_files: list[str] = []
            for fi in w_files:
                disp_p = _format_display_path(fi["path"], batch.cwd)
                st_lbl = status_cn.get(str(fi.get("status") or "modified"), "修改")
                adds = fi.get("additions")
                dels = fi.get("deletions")
                if isinstance(adds, int) and isinstance(dels, int):
                    formatted_files.append(f"`{disp_p}` ({st_lbl} +{adds} -{dels})")
                else:
                    formatted_files.append(f"`{disp_p}` ({st_lbl})")
            lines.append(f"- **已更改文件 ({len(w_files)})**: {', '.join(formatted_files)}")
        elif w.change_ids:
            lines.append(f"- **已更改文件**: 已记录 {len(w.change_ids)} 个变更检查点 (`{', '.join(w.change_ids)}`)")

        raw_res = (w.result_text or "").rstrip()
        kind, _ = worker_result_anchor(w)
        if kind:
            raw_res = "\n".join(raw_res.splitlines()[:-1])
        body_txt = _normalize_worker_markdown_body(raw_res)
        if w.status == "failed":
            lines.append(f"- **受阻原因**: {worker_failure_reason(w)}")
        elif w.status == "aborted":
            lines.append(f"- **中止原因**: {worker_failure_reason(w)}")
        elif kind == "TASK_COMPLETE" or len(body_txt.splitlines()) > 1:
            summary = worker_completion_summary(w)
            if summary:
                lines.append(f"- **完成结论**: {summary}")

        if body_txt:
            lines.append("")
            lines.append(body_txt)
        lines.append("")

    if failed_list:
        lines.append("---")
        lines.append("### ⚠ 后续建议与受阻项说明")
        for w in failed_list:
            lines.append(f"- **`[{w.name}]`**: {worker_failure_reason(w)}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------- 第一道筛选: 程序层 Fast Path

# 闲聊特征 (确定性拦截, 不调 LLM)
_CHAT_PATTERNS = (
    r"^(你好|hi|hello|在吗|早上好|晚上好|哈哈|.ok+|嗯+)[!。~\s]*$",
    r"(中午|晚上|早上|今天|明天|要不要|还是)?(去|在|点|叫|吃|喝|订|选)?(食堂|外卖|吃饭|吃什么|喝什么|啥)",   # 吃什么类闲聊
    r"^[\"'「『].*[\"'」』]$",                              # 纯引用他人
    r"^[!！。.,,\s~～]+$",                                  # 纯标点
    r"^(界面|画面|样式|主题)?(看着?|感觉)?(挺|很|好|不错|漂亮|清爽|舒服)",  # 无行动含义的评价
)
_CHAT_REGEXES = tuple(re.compile(p, re.I) for p in _CHAT_PATTERNS)

# 高优信号 (必过第一道): 缺陷反馈 / 明确指派
_PRIORITY_PATTERNS = (
    r"(白屏|崩溃|闪退|卡死|报错|异常|bug|错误|失败|漏洞|memory leak|内存泄漏)",
    r"(请|帮我|麻烦)?(修复|fix|解决|处理|排查|实现|完成|继续)",
    r"@(all|[\w-]+)",                                        # 显式提及 worker
)
_PRIORITY_REGEXES = tuple(re.compile(p, re.I) for p in _PRIORITY_PATTERNS)
_VERDICT_RE = re.compile(r"\b(route|mute)\b")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def fast_path_filter(text: str, source: str = "user",
                     worker_names: list[str] | None = None,
                     scope_allow: bool = True) -> tuple[bool, str]:
    """第一道: 程序层确定性筛选。返回 (放行?, 原因)。

    - source 不在允许范围 → 拦 (来源白名单, dsh Trigger1 语义)
    - 命中闲聊特征 → 拦 (Trigger1: "中午吃食堂还是外卖")
    - 命中高优信号 (缺陷/指派/提及) → 放 (Trigger2/3)
    - 其余 → 候选事件, 交第二道语义层
    """
    text = (text or "").strip()
    if not text:
        return False, "empty"
    if not scope_allow:
        return False, "out-of-scope"
    if source not in ("user", "worker", "manager", "webhook", "router"):
        return False, "source-denied"
    low = text.lower()
    for rx in _PRIORITY_REGEXES:
        if rx.search(low):
            return True, "priority-signal"
    for rx in _CHAT_REGEXES:
        if rx.match(low):
            return False, "chat-noise"
    # 显式 @worker 提及 → 直接路由
    if worker_names:
        for wn in worker_names:
            if wn.lower() in low or f"@{wn.lower()}" in low:
                return True, "mentioned"
    return True, "candidate"   # 候选: 交语义层


# ---------------------------------------------------------------- 第二道筛选: 语义层 Slow Path

SLOW_PATH_PROMPT = """你是消息路由判断器。背景: 多个后台 Worker ( AI 工程代理) 正在长时执行任务,
用户消息是否需要转达给 Worker? 按以下规则判断:

转达 (答 "route"):
- 用户报告了缺陷/异常/报错 (如"切换会话时偶发白屏")
- 用户明确给 Worker 指派新要求或修正方向
- 提问直接关系 Worker 正在做的任务且包含新信息

静默 (答 "mute"):
- 纯闲聊、寒暄、表情、无信息量反馈 (如"界面看着挺清爽")
- 与 Worker 任务无关的话题
- 单纯的情绪表达, 无行动含义

只输出一个词: route 或 mute。"""


def slow_path_judge_prompt(text: str, worker_summaries: list[str]) -> str:
    """构造语义层判断请求 (复用 Analyzer 单轮隔离调用模式)。"""
    ws = "\n".join(f"- {s}" for s in worker_summaries[:6]) or "(无运行中 Worker)"
    return (f"{SLOW_PATH_PROMPT}\n\n运行中 Worker:\n{ws}\n\n用户消息: {text}\n判断:")


def parse_slow_path_verdict(raw: str) -> bool:
    m = _VERDICT_RE.search((raw or "").lower())
    return bool(m and m.group(1) == "route")


# ---------------------------------------------------------------- Manager 查岗: 打转/跑偏检测

_TASK_TEMPLATE_NOISE_RE = re.compile(
    r"(?:总目标|你的子任务|子任务|目标背景|要修改的具体文件路径|实现细节与验证要求|实现细节|验证要求|【只读约束】|只读约束|任务目标)\s*[:：]?",
    re.I,
)
_PATH_IDENT_RE = re.compile(r"(?:[A-Za-z0-9_.-]+[/\\])+[A-Za-z0-9_.-]+|\b[A-Za-z_][A-Za-z0-9_-]*\.[A-Za-z0-9]{1,6}\b")
_CODE_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")
_READONLY_PROBE_TOOLS = ("read", "grep", "find", "ls")


def _extract_tool_name(call_or_sig: dict | str) -> str:
    if isinstance(call_or_sig, dict):
        n = str(call_or_sig.get("name") or "").strip().lower()
        if n and n != "?":
            return n
        sig = str(call_or_sig.get("sig") or "").strip()
    else:
        sig = str(call_or_sig or "").strip()
    return sig.split(":", 1)[0].strip().lower() if ":" in sig else ""


def detect_spinning(run: "WorkerSpec", window: int = 6) -> tuple[bool, str]:
    """原地打转检测: 最近 window 次工具调用高度重复且无新产出 (豁免分段 read 与 edit+pytest 正常循环)。"""
    calls = run.tool_calls[-window:]
    if len(calls) < window:
        return False, ""
    sigs = [str(c.get("sig", "") or "") for c in calls]
    uniq = len(set(sigs))
    # 尾部连续 4 次完全相同签名 → 明确卡在同一个调用
    if len(set(sigs[-4:])) == 1 and sigs[-1]:
        return True, f"最近 {window} 次工具调用连续 4 次完全相同 ({uniq} 种签名), 疑似原地循环"
    if uniq <= 2:
        tool_names = [_extract_tool_name(c) for c in calls]
        # 豁免正常的修改-验证循环 (如 edit/write + bash pytest 或 read + edit 交替推进)
        if any(t in ("edit", "write") for t in tool_names) and len(set(tool_names)) >= 2:
            return False, ""
        # 豁免正常的分段 read (带有不同 offset/limit 或无连续 3 次完全相同签名)
        if all(t == "read" for t in tool_names) and uniq >= 2 and all("offset" in s for s in sigs):
            return False, ""
        return True, f"最近 {window} 次工具调用仅 {uniq} 种签名, 疑似原地循环"
    return False, ""


def detect_drifting(run: "WorkerSpec", task_keywords: list[str]) -> tuple[bool, str]:
    """越干越偏检测: 最近活动与任务关键词零重叠 (同工程目录源码探路与跨语种路径调用豁免误报)。"""
    if not task_keywords or not run.last_activity:
        return False, ""
    raw_act = str(run.last_activity or "").strip()
    act = raw_act.lower()
    hits = sum(1 for kw in task_keywords if kw and kw.lower() in act)
    if hits > 0:
        return False, ""
    tool_name = _extract_tool_name(raw_act)
    # 1. 只读源码探路工具 (read / grep / find / ls) 豁免跑偏误报
    if tool_name in _READONLY_PROBE_TOOLS:
        return False, ""
    # 2. 同工程目录 (run.cwd) 下的源码操作予以豁免
    if run.cwd:
        norm_cwd = os.path.normcase(os.path.normpath(run.cwd)).replace("\\", "/").rstrip("/")
        norm_act = act.replace("\\\\", "/").replace("\\", "/")
        if norm_cwd and norm_cwd in norm_act:
            return False, ""
    # 3. 跨语种路径/命令调用豁免: 若当前工具签名仅含纯 ASCII 路径/命令 (无中文偏离描述), 避免跨语种误报
    if not _CJK_RE.search(act):
        return False, ""
    return True, "最近活动与任务关键词零重叠"


# ---------------------------------------------------------------- 持久化

def ctrl_dir() -> Path:
    d = Path(os.environ.get("PIX_SUPERAGENT_DIR", str(WORKER_CTRL_REL.expanduser())))
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_worker_id() -> str:
    return f"w-{uuid.uuid4().hex[:6]}"


def sanitize_task_keywords(task: str) -> list[str]:
    """从任务描述提取关键词 (Manager 跑偏检测用): 剥离固定模板噪声词, 优先提取文件名/路径标识符 + 中文滑窗。"""
    cleaned = _TASK_TEMPLATE_NOISE_RE.sub(" ", task or "")
    kws: list[str] = []

    def _add(tok: str) -> None:
        t = tok.strip().strip("`'\".,;:()[]{}<>")
        if t and len(t) >= 3 and t not in kws:
            kws.append(t)

    # 1. 优先提取路径与文件名标识符 (如 src/pi_backend.py -> pi_backend.py, pi_backend)
    for m in _PATH_IDENT_RE.finditer(cleaned):
        raw_p = m.group(0).replace("\\", "/").strip("/")
        base = raw_p.rsplit("/", 1)[-1]
        _add(base)
        stem = base.rsplit(".", 1)[0] if "." in base else base
        if len(stem) >= 3:
            _add(stem)

    for m in _CODE_IDENT_RE.finditer(cleaned):
        if len(kws) < 12:
            _add(m.group(0))

    # 2. 分词取长词 + 按独立中文短语补充 4 字滑窗 (不跨越换行/标点拼接噪声)
    words = [
        w.strip()
        for w in re.split(r"[\s,，。;；:：、/\\()（）\[\]{}<>《》\"'`“”‘’*•\-]+", cleaned)
        if w.strip()
    ]
    for w in words:
        if len(w) >= 4 and len(kws) < 16:
            _add(w)

    for w in words:
        if not _CJK_RE.search(w):
            continue
        for i in range(0, max(0, len(w) - 3), 2):
            seg = w[i:i + 4]
            if seg and seg not in kws and len(kws) < 24:
                kws.append(seg)
    return kws
