"""pix SuperAgent 运行时 (Qt 侧): Worker 长时会话管理 + 双道筛选 + Manager 查岗。

与 SubagentRuntime (一次性子任务) 的区别:
- Worker 在任务运行时可接收筛选后的补充消息；任务结束后回收会话，空闲卡片可派新任务
- 双道筛选: fast_path (程序层, 零 LLM) → slow_path (Analyzer LLM, 仅候选事件)
- Manager 查岗: 独立 LLM 定时评估各 Worker 是否有实质进展, 不对则注入矫正消息
- 结果策略: 成功→通知用户完成了什么; 失败→静默记录 (不打扰)
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable

import asyncio
from host_events import Timer, Event
from worker_rpc import WorkerRpc as PiRpcClient

import config_store
import sessions_store
from pi_backend import build_rpc_args, get_constitution, resolve_pi_argv
from superagent_core import (
    SuperAgentBatch, WorkerSpec, batch_summary_message_id, ctrl_dir, detect_drifting, detect_spinning,
    fast_path_filter, final_result_marker, format_manager_summary_markdown, manager_summary_day_key,
    new_worker_id, parse_slow_path_verdict, resolve_worker_changed_files,
    sanitize_task_keywords, slow_path_judge_prompt, terminal_outcome, terminal_stop_status,
    worker_completion_summary, worker_failure_reason, worker_result_anchor,
)

from superagent_plan import (
    dependency_decision, dispatch_priorities, execution_stage, is_test_command, parse_spawn_metadata,
    stage_decision, test_command_evidence, validate_dispatch_plan, write_targets_overlap,
)
from superagent_workspace import MergeResult, Workspace, WorkspaceError, discard_workspace, merge_workspace, prepare_workspace

log = logging.getLogger(__name__)

DEFAULT_WORKER_LIMIT = 4
MAX_WORKERS = DEFAULT_WORKER_LIMIT  # Legacy override of the default for existing runtime callers/tests.
MAX_RESTORED_WORKERS = 16
RESTORE_RETENTION_S = 24 * 3600
MANAGER_INTERVAL_MS = 5 * 60 * 1000     # 查岗周期: 5 分钟
TOOL_SIG_WINDOW = 6
SNAPSHOT_THROTTLE_S = 0.4               # 快照写盘节流窗口: 400ms

_WORKER_NUM_SUFFIX_RE = re.compile(r"^(.+?)(?:-?(\d+))$")

_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ui-worker", (
        "ui", "界面", "前端", "样式", "按钮", "弹窗", "面板", "侧栏", "菜单",
        "看板", "卡片", "图标", "布局", "颜色", "主题", "交互", "窗口", "视图",
        "页面", "组件", "表单", "widget", "dialog", "qss", "stylesheet", "main_window", "board",
    )),
    ("calibration-worker", (
        "标定", "校准", "calibration", "calibrate", "外参", "内参", "相机", "畸变",
        "点云", "传感器", "对齐", "误差分析", "标定板", "extrinsic", "intrinsic",
    )),
    ("document-worker", (
        "文档", "说明", "手册", "报告", "纪要", "markdown", "readme", "changelog",
        "注释", "汇总文档", "设计稿", "规范", "doc", "docs", "撰写", "写作",
    )),
    ("test-worker", (
        "测试", "单测", "用例", "回归", "验收", "unittest", "pytest", "断言",
        "覆盖率", "test_", "tests", "自检", "mock",
    )),
    ("backend-worker", (
        "后端", "接口", "服务", "运行时", "存储", "数据库", "协议", "解析",
        "路由", "模型", "配置", "进程", "并发", "算法", "核心", "鉴权", "api", "rpc",
        "mcp", "runtime", "backend", "server", "store", "core",
    )),
)


def extract_worker_base_category(name: str) -> str:
    """提取基础类别名（如 'ui-worker1' / 'ui-worker-2' / 'ui-worker' -> 基础类 'ui-worker'）。"""
    raw = (name or "").strip()
    if not raw:
        return "backend-worker"
    m = _WORKER_NUM_SUFFIX_RE.match(raw)
    if m:
        prefix = m.group(1).rstrip("-")
        if prefix.endswith("worker") or len(prefix) >= 2:
            if prefix == "worker":
                return "backend-worker"
            return prefix
    if raw == "worker":
        return "backend-worker"
    return raw


def _extract_worker_index(name: str, base: str) -> int:
    """提取同类 Worker 的序号: 'ui-worker' / 'ui-worker1' -> 1, 'ui-worker2' -> 2。"""
    raw = (name or "").strip()
    if raw == base:
        return 1
    m = _WORKER_NUM_SUFFIX_RE.match(raw)
    if m and m.group(1).rstrip("-") == base:
        try:
            return max(1, int(m.group(2)))
        except ValueError:
            return 1
    return 1


def infer_worker_category(task: str, default: str = "backend-worker") -> str:
    """按任务内容推断粗粒度大类职责 Worker 名 (ui-worker / calibration-worker / document-worker / backend-worker / test-worker)。"""
    low = (task or "").lower()
    best_cat = default
    best_score = 0
    for cat, kws in _CATEGORY_KEYWORDS:
        score = sum(1 for kw in kws if kw in low)
        if score > best_score:
            best_score = score
            best_cat = cat
    return best_cat


class SuperAgentRuntime:
    def __init__(self, parent=None):
        self._slow_path_ready = Event(queued=True)
        self._workspace_ready = Event(queued=True)
        self._workspace_merged = Event(queued=True)
        self._slow_path_ready.connect(self._deliver_after_slow_path)
        self._workspace_ready.connect(self._on_workspace_ready)
        self._workspace_merged.connect(self._on_workspace_merged)
        self._workspace_preparing: dict[str, threading.Event] = {}
        self._copy_threads: list[threading.Thread] = []
        self._workspaces: dict[str, Workspace] = {}
        self._merge_pending: dict[str, WorkerSpec] = {}
        self._merge_job: tuple[WorkerSpec, threading.Event] | None = None
        self._dispatching = False
        self._stopping = False
        self._retiring_workers: dict[str, WorkerSpec] = {}
        configured = config_store.get_execution_resource_settings().get("superagent_max_workers")
        if configured is None:
            # Also accept stores that expose the local Worker setting separately
            # from the provider request policy.
            configured = getattr(config_store, "get_superagent_max_workers", lambda: DEFAULT_WORKER_LIMIT)()
        self._worker_limit = None if configured == DEFAULT_WORKER_LIMIT else self._normalize_worker_limit(configured)
        self._delivery_seq = 0
        self._delivery_tokens: dict[str, int] = {}
        self._workers: dict[str, WorkerSpec] = {}
        self._clients: dict[str, PiRpcClient] = {}
        self._notifier: Callable[[str, dict], None] = lambda e, p: None
        self._win = None
        self._manager_timer: Timer | None = None
        self._last_persist_ts: dict[str, float] = {}
        self._dirty_workers: set[str] = set()
        self._flush_timer: Timer | None = None
        self._batches: dict[str, SuperAgentBatch] = {}
        self._batch_workers: dict[str, list[WorkerSpec]] = {}
        self._off_board_workers: set[str] = set()  # Restored snapshots hidden by board limits, not cleared.
        self._plan_seeds: dict[str, dict] = {}  # atomic admission; discarded once worker snapshots exist
        self._dispatch_scheduled = False
        self._current_batch: SuperAgentBatch | None = None
        self._dispatch_seq: int = 0
        self._daily_summary_sessions: dict[tuple[str, str, str], str] = {}
        self._events: list[dict] = []
        self._persisted_target_cwd: str = ""
        self._active_file_owners: dict[str, str] = {}
        self._conflict_alerted_pairs: set[tuple[str, str, str]] = set()
        self._paused = bool(config_store.get_superagent_paused())
        self._health: dict[str, dict] = {}
        self._outbox: dict[str, dict] = {}
        self._outbox_seq = 0
        self._outbox_timer: Timer | None = None
        self.load_persisted_state()
        self._recoverable_batches = tuple(self._batches)

    def begin_batch(self, user_goal: str, cwd: str = "", day_key: str = "", *,
                    origin_session: str = "", origin_token: str = "",
                    owner_key: str = "", planning: bool = False, attachment_paths: tuple[str, ...] = (),
                    make_current: bool = True, worker_model: dict | None = None,
                    max_parallel: int | None = None) -> SuperAgentBatch:
        """Router 批次须等本轮派工关口关闭后才可汇总。"""
        eff_cwd = (cwd or "").strip()
        if (not eff_cwd or config_store.is_virtual_project(eff_cwd)
                or (config_store.is_projectless(eff_cwd) and not os.path.isabs(eff_cwd))):
            eff_cwd = (getattr(self._win, "_superagent_target_cwd", "") if self._win else "") or self._persisted_target_cwd or ""
        bid = f"b-{int(time.time() * 1000)}-{len(self._batches) + 1}"
        owner = owner_key or getattr(self._win, "active_path", "")
        now_ts = time.time()
        eff_day = (day_key or manager_summary_day_key(now_ts)).strip()
        batch = SuperAgentBatch(
            batch_id=bid, user_goal=(user_goal or "").strip(), cwd=eff_cwd,
            created_at=now_ts,
            agent_key=owner if config_store.is_superagent(owner) else config_store.SUPERAGENT_KEY,
            day_key=eff_day, parent_session_file=origin_session, origin_token=origin_token,
            dispatch_closed=not planning, max_parallel=max_parallel,
            worker_model={k: worker_model[k] for k in ("provider", "id")
                          if worker_model and isinstance(worker_model.get(k), str)},
            attachment_paths=tuple(dict.fromkeys(os.path.abspath(p) for p in attachment_paths if p)),
        )
        self._batches[bid] = batch
        self._batch_workers[bid] = []
        if make_current:
            if eff_cwd:
                self._persisted_target_cwd = eff_cwd
            self._current_batch = batch
        self._write_board_state_now()
        return batch

    def withdraw_unsubmitted_plan(self, batch_id: str) -> bool:
        """Return a Router-only plan for review without creating a failed execution."""
        batch = self._batches.get(batch_id)
        if not batch or batch.dispatch_closed or batch.plan_committed_at or batch.worker_ids:
            return False
        self._batches.pop(batch_id)
        self._batch_workers.pop(batch_id, None)
        if self._current_batch is batch:
            self._current_batch = None
        self.record_board_event(f'Router · {batch_id} · 写入范围重叠，转入草案审核')
        self._write_board_state_now()
        return True

    def close_dispatch(self, batch_id: str, *, outcome: str = "", result: str = "",
                       origin_session: str = "") -> None:
        batch = self._batches.get(batch_id)
        if batch is None or batch.dispatch_closed:
            return
        batch.parent_session_file = batch.parent_session_file or origin_session
        # A model failure after committing the plan does not invalidate the execution graph.
        if outcome == "blocked" and batch.plan_committed_at:
            outcome, result = "", ""
        batch.router_outcome = outcome
        batch.router_result = result[-16000:]
        if outcome == "aborted":
            was_dispatching, self._dispatching = self._dispatching, True
            try:
                for w in list(self._batch_workers.get(batch_id, [])):
                    if w.status in ("running", "queued"):
                        self.abort_worker(w.worker_id)
            finally:
                self._dispatching = was_dispatching
        batch.dispatch_closed = True
        self._write_board_state_now()
        self._dispatch_queued()
        self._check_batch_completion(batch_id)

    def batch_notice_history(self) -> list[dict]:
        return [dict(b.notice) for b in self._batches.values() if b.notice][-20:]

    def pending_batch_notices(self) -> list[dict]:
        return [dict(b.notice) for b in self._batches.values() if b.notice and not b.notice_dismissed]

    def dismiss_batch_notice(self, batch_id: str) -> bool:
        batch = self._batches.get(batch_id)
        if batch is None or not batch.notice:
            return False
        batch.notice_dismissed = True
        if self._write_board_state_now():
            return True
        batch.notice_dismissed = False
        return False

    def retry_batch_summary(self, batch_id: str) -> None:
        batch = self._batches.get(batch_id)
        if batch and batch.notice.get("outcome") == "save_failed":
            self._check_batch_completion(batch_id, retry=True)

    def set_notifier(self, fn: Callable[[str, dict], None]) -> None:
        self._notifier = fn or (lambda e, p: None)

    def recover_batches(self) -> None:
        """Close interrupted persisted Router batches without restarting any Worker."""
        recoverable, self._recoverable_batches = self._recoverable_batches, ()
        for batch_id in recoverable:
            batch = self._batches[batch_id]
            if (not (batch.origin_token or batch.parent_session_file or batch.plan_committed_at
                     or not batch.dispatch_closed) or batch.notice or batch.summarized):
                continue
            workers = self._batch_workers.get(batch.batch_id, [])
            if any(w.status in ("running", "queued") for w in workers):
                continue
            if not batch.dispatch_closed or (not workers and not batch.router_outcome):
                batch.dispatch_closed = True
                if not batch.plan_committed_at or not workers:
                    batch.router_outcome = "blocked"
                    batch.router_result = "Router or Worker execution was interrupted before the batch could close."
            self._check_batch_completion(batch.batch_id, retry=True)
        self._write_board_state_now()

    def set_win(self, win) -> None:
        self._win = win
        if win is not None and self._persisted_target_cwd and not getattr(win, "_superagent_target_cwd", ""):
            win._superagent_target_cwd = self._persisted_target_cwd

    def record_board_event(self, text: str, color: str = "#8a93a2", ts: float | None = None) -> None:
        """记录看板事件流并同步持久化至 board_state.json (保留最近 30 条)。"""
        clean = (text or "").strip()
        if not clean:
            return
        eff_ts = float(ts) if isinstance(ts, (int, float)) and ts > 0 else time.time()
        self._events.append({"text": clean, "color": color or "#8a93a2", "ts": eff_ts})
        del self._events[:-30]
        self._write_board_state_now()

    def get_persisted_events(self) -> list[dict]:
        """获取已持久化的最近看板事件列表。"""
        return list(self._events[-30:])

    def _write_board_state_now(self, *, durable: bool = False) -> bool:
        """原子写入 board_state.json (保存 workerOrder, batches, events 最近30条, targetCwd)。"""
        target_cwd = (
            (getattr(self._win, "_superagent_target_cwd", "") if self._win else "")
            or self._persisted_target_cwd
            or (self._current_batch.cwd if self._current_batch else "")
            or ""
        )
        if target_cwd:
            self._persisted_target_cwd = target_cwd
        recent_ids = set(list(self._batches)[-20:])
        state = {
            "schemaVersion": 5,
            "updatedAt": time.time(),
            "paused": bool(self._paused),
            "health": dict(self._health),
            "outbox": list(self._outbox.values())[-60:],
            "workerOrder": list(self._workers.keys()),
            "planSeeds": list(self._plan_seeds.values()),
            "currentBatchId": self._current_batch.batch_id if self._current_batch else "",
            "batches": [b.to_dict() for b in self._batches.values()
                        if ((not b.summarized and (b.parent_session_file or b.origin_token or b.plan_committed_at))
                            or (b.notice and not b.notice_dismissed) or b.batch_id in recent_ids)],
            "events": list(self._events[-30:]),
            "targetCwd": target_cwd,
        }
        try:
            p = ctrl_dir() / "board_state.json"
            tmp = p.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False)
                if durable:
                    stream.flush()
                    os.fsync(stream.fileno())
            os.replace(str(tmp), str(p))
        except OSError:
            log.warning("Unable to persist SuperAgent board state", exc_info=True)
            return False
        return True

    def load_persisted_state(self) -> None:
        """从 board_state.json 与 worker-*.json 恢复历史看板状态并执行孤儿 Worker 状态自愈。"""
        cdir = ctrl_dir()
        board_file = cdir / "board_state.json"
        worker_order: list[str] = []
        seeds: dict[str, dict] = {}
        current_bid = ""
        if board_file.is_file():
            try:
                bdata = json.loads(board_file.read_text(encoding="utf-8"))
                if isinstance(bdata, dict):
                    raw_order = bdata.get("workerOrder")
                    if isinstance(raw_order, list):
                        worker_order = [str(x).strip() for x in raw_order if str(x).strip()]
                    current_bid = str(bdata.get("currentBatchId") or "").strip()
                    raw_seeds = bdata.get("planSeeds")
                    if isinstance(raw_seeds, list):
                        seeds = {item["workerId"]: item for item in raw_seeds
                                 if isinstance(item, dict) and isinstance(item.get("workerId"), str)}
                    self._persisted_target_cwd = str(bdata.get("targetCwd") or "").strip()
                    raw_events = bdata.get("events")
                    if isinstance(raw_events, list):
                        parsed_events: list[dict] = []
                        for ev in raw_events[-30:]:
                            if isinstance(ev, dict) and str(ev.get("text") or "").strip():
                                parsed_events.append({
                                    "text": str(ev.get("text")).strip(),
                                    "color": str(ev.get("color") or "#8a93a2"),
                                    "ts": float(ev.get("ts") or time.time()),
                                })
                            elif isinstance(ev, str) and ev.strip():
                                parsed_events.append({"text": ev.strip(), "color": "#8a93a2", "ts": time.time()})
                        self._events = parsed_events[-30:]
                    raw_batches = bdata.get("batches")
                    if isinstance(raw_batches, list):
                        for bd in raw_batches:
                            if isinstance(bd, dict):
                                b_obj = SuperAgentBatch.from_dict(bd)
                                self._batches[b_obj.batch_id] = b_obj
                                self._batch_workers.setdefault(b_obj.batch_id, [])
                    raw_health = bdata.get("health")
                    if isinstance(raw_health, dict):
                        self._health = {
                            str(kind): {
                                "failures": max(0, int(item.get("failures") or 0)) if isinstance(item, dict) else 0,
                                "lastError": str(item.get("lastError") or "")[:800] if isinstance(item, dict) else "",
                                "lastAt": float(item.get("lastAt") or 0.0) if isinstance(item, dict) else 0.0,
                                "lastOkAt": float(item.get("lastOkAt") or 0.0) if isinstance(item, dict) else 0.0,
                            }
                            for kind, item in raw_health.items() if isinstance(kind, str)
                        }
                    raw_outbox = bdata.get("outbox")
                    if isinstance(raw_outbox, list):
                        now = time.time()
                        for item in raw_outbox[-60:]:
                            if not isinstance(item, dict) or item.get("status") != "pending":
                                continue
                            if not isinstance(item.get("id"), str) or not isinstance(item.get("workerId"), str):
                                continue
                            if now - float(item.get("createdAt") or 0.0) > 3600:
                                continue
                            self._outbox[item["id"]] = {
                                "id": item["id"], "workerId": item["workerId"],
                                "text": str(item.get("text") or "")[:12000], "status": "pending",
                                "attempts": max(0, int(item.get("attempts") or 0)),
                                "nextAt": 0.0, "createdAt": float(item.get("createdAt") or now),
                                "lastAt": float(item.get("lastAt") or 0.0),
                                "lastError": str(item.get("lastError") or "")[:500],
                            }
            except (OSError, ValueError):
                pass

        loaded_by_id: dict[str, WorkerSpec] = {}
        reconciled_runs: list[WorkerSpec] = []
        for wp in cdir.glob("worker-*.json"):
            try:
                wdata = json.loads(wp.read_text(encoding="utf-8"))
                if not isinstance(wdata, dict):
                    continue
                if not wdata.get("workerId") and not wdata.get("worker_id") and wp.stem.startswith("worker-"):
                    wdata["workerId"] = wp.stem[len("worker-"):]
                w = WorkerSpec.from_dict(wdata)
                loaded_by_id[w.worker_id] = w
            except (OSError, ValueError):
                continue
        for wid, data in seeds.items():
            bid = data.get("batchId")
            if wid not in loaded_by_id and isinstance(bid, str) and bid in self._batches:
                self._plan_seeds[wid] = data
                loaded_by_id[wid] = WorkerSpec.from_dict(data)
        # Never automatically replay potentially unsafe write effects on desktop restart.
        for w in loaded_by_id.values():
            # 运行中孤儿 Worker 状态自愈 (Orphan Reconciliation)
            if w.status in ("running", "queued") and w.worker_id not in self._clients:
                stop_status = terminal_stop_status(w.last_stop_reason, w.error)
                kind, _ = worker_result_anchor(w)
                pending_tools = w.last_stop_reason.lower() in ("tooluse", "tool_use")
                if pending_tools and not w.error:
                    stop_status = ""  # A tool turn is normal in a running snapshot, not a settled failure.
                can_reconcile = (w.status == "running" and not pending_tools and w.workspace_merge != "isolated"
                                 and w.phase not in ("merge_pending", "merging"))
                if stop_status:
                    w.status = stop_status
                elif can_reconcile and kind:
                    w.status = "done" if kind == "TASK_COMPLETE" else "failed"
                else:
                    w.status = "aborted"
                    w.last_activity = "软件重启，任务已中断"
                if w.status == "failed":
                    w.last_activity = w.error = worker_failure_reason(w)
                w.interrupted = w.status == "aborted"
                w.phase = "terminal"
                w.phase_started_at = time.time()
                if not w.finished_at:
                    w.finished_at = w.last_progress_at or time.time()
                reconciled_runs.append(w)

        for rw in reconciled_runs:
            self._write_snapshot_now(rw, write_board=False)

        for w in loaded_by_id.values():
            if w.batch_id in self._batches:
                self._batch_workers.setdefault(w.batch_id, []).append(w)

        now = time.time()
        latest_bid = current_bid or (list(self._batches.keys())[-1] if self._batches else "")
        ordered_ids: list[str] = []
        for wid in worker_order:
            if wid in loaded_by_id and wid not in ordered_ids:
                ordered_ids.append(wid)
        remaining = [w for wid, w in loaded_by_id.items() if wid not in ordered_ids]
        remaining.sort(key=lambda w: max(w.finished_at, w.last_progress_at, w.created_at))
        ordered_ids.extend(w.worker_id for w in remaining)

        # 按最近批次/24h内保留 + 同名空闲归并 + 最多保留最近16张卡片
        candidates: list[WorkerSpec] = []
        for wid in ordered_ids:
            w = loaded_by_id[wid]
            ref_ts = max(w.finished_at, w.last_progress_at, w.created_at)
            if (now - ref_ts) <= RESTORE_RETENTION_S or (latest_bid and w.batch_id == latest_bid):
                candidates.append(w)
        if not candidates:
            candidates = [loaded_by_id[wid] for wid in ordered_ids[-MAX_RESTORED_WORKERS:]]

        by_name: dict[str, WorkerSpec] = {}
        name_order: list[str] = []
        for w in candidates:
            key = w.name.strip() or w.worker_id
            if key not in by_name:
                by_name[key] = w
                name_order.append(key)
            else:
                prev = by_name[key]
                prev_ts = max(prev.finished_at, prev.last_progress_at, prev.created_at)
                cur_ts = max(w.finished_at, w.last_progress_at, w.created_at)
                if cur_ts >= prev_ts:
                    merged_hist = list(prev.history_runs or [])
                    if prev.task:
                        merged_hist.append({
                            "task": prev.task[:600],
                            "status": prev.status,
                            "turns": prev.turns,
                            "changed_files": [
                                (f.get("path") if isinstance(f, dict) else str(f))
                                for f in (prev.changed_files or [])
                            ][:20],
                            "change_ids": list(prev.change_ids or [])[:10],
                            "summary_tail": (prev.result_text or "")[-600:],
                            "finished_at": prev.finished_at or prev_ts,
                        })
                    merged_hist.extend(w.history_runs or [])
                    w.history_runs = merged_hist[-5:]
                    by_name[key] = w

        final_workers = [by_name[k] for k in name_order][-MAX_RESTORED_WORKERS:]
        self._workers = {w.worker_id: w for w in final_workers}
        self._off_board_workers = loaded_by_id.keys() - self._workers.keys()
        if latest_bid and latest_bid in self._batches:
            self._current_batch = self._batches[latest_bid]
        self._outbox = {item_id: item for item_id, item in self._outbox.items()
                        if item.get("workerId") in self._workers}
        if self._outbox and not self._paused:
            try:
                self._ensure_outbox_timer()
            except RuntimeError:  # constructed outside the aiohttp loop (tests/tools)
                pass
        if reconciled_runs:
            self._write_board_state_now()

    def _protected_batch(self, run: WorkerSpec) -> bool:
        batch = self._batches.get(run.batch_id)
        return bool(batch and not batch.summarized and
                    (batch.parent_session_file or batch.origin_token or not batch.dispatch_closed or batch.notice
                     or batch.plan_committed_at
                     or any(execution_stage(w.plan) > 1 for w in self._batch_workers.get(batch.batch_id, ()))))

    # ------------------------------------------------------------ 查询

    def workers(self) -> list[dict]:
        return [dict(run_summary(w), task=w.task[:80], failStrikes=w.fail_strikes)
                for w in self._workers.values()]

    def _board_wait(self, run: WorkerSpec, occupants: dict[str, WorkerSpec]) -> str:
        if run.status == 'awaiting_answer':
            return '等待人工答复'
        if run.status == 'running' and run.phase in ('merge_pending', 'merging', 'waiting_request_quota', 'awaiting_approval'):
            return {'merge_pending': '等待隔离修改合并', 'merging': '正在合并到源码',
                    'waiting_request_quota': '等待模型请求额度', 'awaiting_approval': '等待人工批准'}[run.phase]
        if run.status != 'queued':
            return ''
        if self._paused:
            return '任务中心已暂停处理'
        decision, reason, phase = self._worker_dependency(run)
        if decision != 'ready':
            if phase == 'waiting_stage' and decision == 'waiting':
                pending = [w.plan.get('taskKey') or w.name for w in self._batch_workers.get(run.batch_id, ())
                           if execution_stage(w.plan) < execution_stage(run.plan) and self._handoff_state(w) != 'done']
                if pending:
                    return reason + '：' + '、'.join(pending)
            return reason.replace('Waiting for dependency: ', '等待前置节点：')
        if run.worker_id in occupants:
            return '等待上一轮进程退出'
        if self.batch_at_limit(run.batch_id, occupants=occupants):
            return '已达本批次并发上限'
        human_extra = run.plan.get('humanPriority') and not any(w.plan.get('humanPriority') for w in occupants.values())
        if len(occupants) >= self._effective_worker_limit() and not human_extra:
            return '等待全局执行名额'
        return '已就绪，等待调度'

    def _board_checks(self, run: WorkerSpec) -> list[dict]:
        # Use exactly the same freshness and source-workspace rules as Manager.
        checks = run.plan.get('acceptance') or []
        if not checks:
            return []
        floor = self._verification_floor(run, self._batch_workers.get(run.batch_id, ()))
        observed = {v.get('command'): v for v in run.verification}
        result = []
        for command in checks:
            evidence = observed.get(command)
            state = ('missing' if not evidence else 'isolated' if run.workspace_merge else
                     'stale' if evidence.get('startedAt', 0) < floor else
                     'observed' if run.status != 'done' else 'verified')
            result.append({'command': command, 'state': state,
                           'startedAt': evidence.get('startedAt') if evidence else None,
                           'exitCode': evidence.get('exitCode') if evidence else None})
        return result

    def worker_evidence(self, worker_id: str) -> dict:
        run = self._workers[worker_id]
        return {'checks': self._board_checks(run), 'writePaths': run.plan.get('writePaths'),
                'repairAttempts': run.repair_attempts, **self.worker_metrics(run)}

    def board_worker_rows(self) -> list[dict]:
        """Compact live rows; the full log and result are read on demand."""
        rows = []
        occupants = self._worker_occupants()
        for run in self._workers.values():
            row = run_summary(run)
            checks = self._board_checks(run)
            row.update(self.worker_metrics(run), waitReason=self._board_wait(run, occupants),
                       requiredChecks=len(checks), verifiedCount=sum(c['state'] == 'verified' for c in checks),
                       retryBatchId=run.plan.get('retryBatchId'), retryOf=run.plan.get('retryOf'))
            row.pop("result")
            row["changeCount"] = len(row.pop("changedFiles")) or len(row["changeIds"])
            row.pop("changeIds")
            row.pop("workspacePath")
            row.update(task=run.task[:240], stage=execution_stage(run.plan),
                       taskKey=run.plan.get("taskKey", ""), dependsOn=list(run.plan.get("dependsOn") or []),
                       interrupted=run.interrupted, finishedAt=run.finished_at,
                       attentionQuestion=run.attention_question, needsReview=run.needs_review,
                       followupRounds=run.followup_rounds,
                       reportState=self._report_state(run),
                       reportSummary=str((run.report or {}).get("summary") or "")[:600],
                       needsHuman=self._needs_human(run)[0], humanReason=self._needs_human(run)[1],
                       clearable=run.status not in ("queued", "running", "awaiting_answer") and not self._protected_batch(run))
            rows.append(row)
        return rows

    def worker_snapshot(self, worker_id: str) -> dict | None:
        run = self._workers.get(worker_id)
        return run.to_dict() if run else None

    def board_batch_rows(self) -> list[dict]:
        """All live batches plus recent history. Saved totals survive card clearing."""
        recent = set(list(self._batches)[-20:]) | {run.batch_id for run in self._workers.values()}
        rows = []
        for batch_id, batch in reversed(self._batches.items()):
            if batch_id not in recent and batch.dispatch_closed:
                continue
            workers = self._batch_workers.get(batch_id, ())
            counts = {status: sum(run.status == status for run in workers)
                      for status in ("queued", "running", "done", "failed", "aborted")}
            awaiting_answer = sum(run.status == "awaiting_answer" for run in workers)
            needs_review = sum(run.status == "done" and run.needs_review for run in workers)
            notice = batch.notice
            # Persisted notice counts are authoritative even after finished snapshots were deleted.
            for status in ("done", "failed", "aborted"):
                counts[status] = notice.get(f"{status}Count", counts[status])
            counts["awaitingAnswer"] = awaiting_answer
            counts["needsReview"] = needs_review
            status = (notice.get("outcome") or ("planning" if not batch.dispatch_closed else
                      "running" if counts["running"] else "awaiting_answer" if awaiting_answer else
                      "queued" if counts["queued"] else "interrupted"))
            human_reasons: dict[str, int] = {}
            for run in workers:
                needs, reason = self._needs_human(run)
                if needs:
                    human_reasons[reason] = human_reasons.get(reason, 0) + 1
            counts["needsHuman"] = sum(human_reasons.values())
            totals = [w.usage['totalTokens'] for w in workers if 'totalTokens' in w.usage]
            rows.append({"batchId": batch_id, "userGoal": batch.user_goal, "cwd": batch.cwd,
                         "maxParallel": batch.max_parallel, "reportedTokens": sum(totals) if totals else None,
                         "reportingWorkers": len(totals),
                         "status": status, "createdAt": batch.created_at, "finishedAt": batch.finished_at,
                         "workerCount": len(batch.worker_ids), "counts": counts,
                         "humanReasons": human_reasons,
                         "verifiedCount": notice.get("verifiedCount", 0), "requiredChecks": notice.get("requiredChecks", 0),
                         "hasReport": bool(batch.summary_session_file), "hasRouterNote": bool(batch.router_result)})
        return rows

    def batch_history_plan(self, batch_id: str, folders: list[str]) -> dict | None:
        """Read a complete draft in admission order, never a board preview or a past-run summary."""
        batch = self._batches.get(batch_id)
        if batch is None:
            return None

        def path_key(path: str) -> str:
            return os.path.normcase(os.path.normpath(path)) if os.path.isabs(path) else ""

        key = path_key(batch.cwd)
        workspace = next((folder for folder in folders if key and path_key(folder) == key), None)
        if workspace is None:
            return None  # Do not reveal the existence of another project's batch.
        if not os.path.isdir(workspace):
            raise ValueError("历史计划的工作目录已不存在")
        if not batch.worker_ids or not (batch.plan_committed_at or batch.dispatch_closed):
            raise ValueError("该批次没有完整的任务计划")
        if not batch.user_goal.strip() or len(batch.user_goal) > 10000 or "\0" in batch.user_goal:
            raise ValueError("历史目标缺失或不符合蓝图要求，无法重建计划")

        # _batch_workers retains cleared cards for reporting. Only include workers
        # still on the board or restored from snapshots beyond its display limit.
        workers = {w.worker_id: w for w in self._batch_workers.get(batch_id, ())}
        if (len(workers) != len(batch.worker_ids)
                or batch.notice.get("workerCount", len(workers)) != len(workers)):
            raise ValueError("历史任务已清理或数量不一致，无法重建完整计划")
        tasks = []
        for wid in batch.worker_ids:
            run = workers.get(wid)
            if (run is None or run.batch_id != batch_id or path_key(run.cwd) != key
                    or (self._workers.get(wid) is not run and wid not in self._off_board_workers)):
                raise ValueError("历史任务已清理、缺失或工作目录不匹配，无法重建完整计划")
            metadata = {field: run.plan[field] for field in (
                "taskKey", "stage", "dependsOn", "writePaths", "acceptance", "retryGuidance"
            ) if field in run.plan}
            tasks.append({"name": run.name, "task": run.task, **metadata})
        try:
            assignments = validate_dispatch_plan(tasks)
        except ValueError as exc:
            raise ValueError("历史任务元数据或依赖关系无效，无法重建完整计划") from exc
        return {"goal": batch.user_goal, "workspace": workspace, "tasks": assignments,
                **({"maxParallel": batch.max_parallel} if batch.max_parallel is not None else {})}

    def batch_report_reference(self, batch_id: str) -> tuple[str, str, str] | None:
        """Resolve only a known batch, never a client-supplied session path or entry ID."""
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        return batch.summary_session_file, batch_summary_message_id(batch_id), batch.router_result

    def worker_count(self) -> int:
        return len([w for w in self._workers.values() if w.status == "running"])

    @staticmethod
    def _normalize_worker_limit(limit: int) -> int:
        try:
            return max(1, min(8, int(limit)))
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_WORKER_LIMIT

    def _worker_occupants(self) -> dict[str, WorkerSpec]:
        active = {wid: w for wid, w in self._workers.items() if w.status == "running"
                  and w.phase not in ("merge_pending", "merging")}
        return active | self._retiring_workers

    def _effective_worker_limit(self) -> int:
        return MAX_WORKERS if self._worker_limit is None else self._worker_limit

    def worker_capacity(self) -> tuple[int, int]:
        """All batches share the same slots, including preparing and retiring Workers."""
        return len(self._worker_occupants()), self._effective_worker_limit()

    def batch_at_limit(self, batch_id: str, *, occupants: dict[str, WorkerSpec] | None = None) -> bool:
        """Check the batch's own cap against the same execution slots as the global policy."""
        batch = self._batches.get(batch_id)
        if batch is None or batch.max_parallel is None:
            return False
        if occupants is None:
            occupants = self._worker_occupants()
        return sum(w.batch_id == batch_id for w in occupants.values()) >= batch.max_parallel

    def set_worker_limit(self, limit: int) -> None:
        """Apply an in-memory limit; the settings UI owns persistence."""
        previous = self._effective_worker_limit()
        self._worker_limit = self._normalize_worker_limit(limit)
        if self._worker_limit > previous:
            self._schedule_dispatch()

    @property
    def paused(self) -> bool:
        return bool(self._paused)

    def set_paused(self, paused: bool) -> dict:
        """Pause new launches and held input delivery; running turns are not interrupted."""
        self._paused = bool(paused)
        config_store.set_superagent_paused(self._paused)
        if self._paused:
            if self._outbox_timer is not None and self._outbox_timer.isActive():
                self._outbox_timer.stop()
            self.record_board_event("Board · 已暂停处理 (新派发/启动/投递将等待)")
        else:
            self.record_board_event("Board · 已恢复处理")
            self._schedule_dispatch()
            self._ensure_outbox_timer()
            self._flush_outbox()
        self._write_board_state_now()
        return {"ok": True, "paused": self._paused}

    _HEALTH_LABELS = {
        "dispatch": ("派发", "Dispatch"),
        "worker": ("Worker 运行", "Worker run"),
        "delivery": ("消息投递", "Input delivery"),
        "merge": ("工作区合并", "Workspace merge"),
        "summary": ("汇总保存", "Summary save"),
    }

    def record_health(self, kind: str, ok: bool, error: str = "") -> None:
        """Track consecutive failures per subsystem; only 3+ in a row become a system problem."""
        now = time.time()
        item = self._health.setdefault(kind, {"failures": 0, "lastError": "", "lastAt": 0.0, "lastOkAt": 0.0})
        if ok:
            item["failures"] = 0
            item["lastOkAt"] = now
        else:
            item["failures"] = int(item.get("failures") or 0) + 1
            item["lastError"] = str(error or "")[:800]
            item["lastAt"] = now
        self._write_board_state_now()

    def health_problems(self) -> list[dict]:
        problems = []
        for kind, item in self._health.items():
            failures = int(item.get("failures") or 0)
            if failures < 3:
                continue
            zh, en = self._HEALTH_LABELS.get(kind, (kind, kind))
            problems.append({"kind": kind, "label": zh, "labelEn": en, "failures": failures,
                             "lastError": str(item.get("lastError") or ""), "at": float(item.get("lastAt") or 0.0)})
        return sorted(problems, key=lambda row: (-row["failures"], row["kind"]))

    def clear_health(self) -> None:
        self._health.clear()
        self._write_board_state_now()

    def _report_state(self, run: WorkerSpec) -> str:
        state = str((run.report or {}).get("state") or "")
        if state:
            return state
        if run.status == "awaiting_answer":
            return "blocked"
        if run.status == "failed":
            return "failed"
        if run.status == "done":
            return "ready"
        if run.status == "aborted":
            return "dropped"
        return "progress" if run.status == "running" else "waiting"

    def _needs_human(self, run: WorkerSpec) -> tuple[bool, str]:
        """One canonical 'needs a person' reason for the board's attention queue."""
        if run.status == "awaiting_answer":
            return True, "answer"
        if run.status == "done" and run.needs_review:
            return True, "review"
        if run.status == "failed" and not run.plan.get('retryBatchId'):
            return True, "failed"
        if run.last_delivery_status == "rejected":
            return True, "delivery"
        if run.workspace_merge == "conflict":
            return True, "merge"
        return False, ""

    def board_snapshot(self) -> dict:
        workers = self.board_worker_rows()
        batches = self.board_batch_rows()
        order = {"answer": 0, "review": 1, "failed": 2, "delivery": 3, "merge": 4}
        attention = [row for row in workers if row.get("needsHuman")]
        attention.sort(key=lambda row: (order.get(row.get("humanReason"), 9), -float(row.get("lastEventAt") or 0)))
        running = sum(1 for row in workers if row.get("status") == "running")
        queued = sum(1 for row in workers if row.get("status") == "queued")
        blocked = sum(1 for row in workers if row.get("status") == "failed")
        done = sum(1 for row in workers if row.get("status") == "done")
        capacity = self.worker_capacity()
        summary = {
            "needsHuman": len(attention), "running": running, "queued": queued,
            "blocked": blocked, "done": done, "total": len(workers),
            "capacityUsed": capacity[0], "capacityLimit": capacity[1], "paused": self._paused,
        }
        return {
            "workers": workers, "batches": batches,
            "events": [{"text": event["text"][:1000], "ts": event["ts"]} for event in self.get_persisted_events()],
            "capacity": capacity, "planning": False, "enabled": config_store.get_superagent_enabled(),
            "paused": self._paused, "attention": attention, "summary": summary,
            "health": self.health_problems(),
        }

    # ------------------------------------------------------------ Worker 派生 (Router 经 MCP 文件桥调用)

    def submit_plan(self, batch_id: str, tasks: object) -> dict:
        """Validate the graph, persist one admission, then schedule effects away from IPC."""
        batch = self._batches.get(batch_id)
        if self._stopping or batch is None or batch.dispatch_closed or batch.plan_committed_at or batch.worker_ids:
            return {"ok": False, "errorCode": "plan_closed", "error": "批次不存在、已经登记，或已通过旧接口派工"}
        try:
            assignments = validate_dispatch_plan(tasks)
        except ValueError as exc:
            return {"ok": False, "errorCode": "invalid_plan", "error": str(exc)}
        if not resolve_pi_argv():
            return {"ok": False, "errorCode": "worker_unavailable", "error": "未找到 pi CLI"}
        if not os.path.isdir(batch.cwd) or not os.path.isabs(batch.cwd):
            return {"ok": False, "errorCode": "invalid_workspace", "error": "批次工作目录不存在或非绝对路径"}
        role_worker = config_store.get_superagent_role_models().get("worker")
        model = role_worker or batch.worker_model or (getattr(self._win, "_current_model", None) if self._win else None) or {}
        names = {w.name for w in self._workers.values()}
        worker_ids = set(self._workers)
        staged: list[WorkerSpec] = []
        now = time.time()
        for item in assignments:
            label = extract_worker_base_category(item["name"]) or infer_worker_category(item["task"])
            name, index = label, 1
            while name in names:
                index += 1
                name = f"{label}{index}"
            names.add(name)
            plan = parse_spawn_metadata(item)
            stage = execution_stage(plan)
            wid = new_worker_id()
            while wid in worker_ids:
                wid = new_worker_id()
            worker_ids.add(wid)
            run = WorkerSpec(worker_id=wid, name=name, task=item["task"], cwd=batch.cwd,
                             model=copy.deepcopy(model), status="queued", phase="waiting_stage" if stage > 1 else "queued",
                             plan=plan, batch_id=batch_id, root_task=batch.user_goal,
                             parent_session_file=batch.parent_session_file, created_at=now, last_progress_at=now)
            staged.append(run)
        for run in staged:
            self._workers[run.worker_id] = run
            self._plan_seeds[run.worker_id] = run.to_dict()
        batch.worker_ids[:] = [run.worker_id for run in staged]
        self._batch_workers[batch_id] = staged
        batch.plan_committed_at = now
        if not self._write_board_state_now(durable=True):
            for run in staged:
                self._workers.pop(run.worker_id, None)
                self._plan_seeds.pop(run.worker_id, None)
            batch.worker_ids.clear()
            batch.plan_committed_at = 0.0
            self._batch_workers[batch_id] = []
            return {"ok": False, "errorCode": "plan_save_failed", "error": "批次计划无法落盘，未启动 Worker"}
        self._schedule_dispatch()
        return {"ok": True, "batchId": batch_id, "workers": [
            {"workerId": w.worker_id, "name": w.name, "taskKey": w.plan["taskKey"],
             "stage": execution_stage(w.plan), "status": "queued"} for w in staged]}

    def _schedule_dispatch(self) -> None:
        if self._paused:
            return
        if not self._dispatch_scheduled and not self._stopping:
            self._dispatch_scheduled = True
            asyncio.get_running_loop().call_soon(self._flush_launch_effect)

    def _flush_launch_effect(self) -> None:
        self._dispatch_scheduled = False
        touched: set[str] = set()
        for wid in tuple(self._plan_seeds):
            if (run := self._workers.get(wid)) is not None:
                self._write_snapshot_now(run, write_board=False)
                touched.add(run.batch_id)
        for bid in touched:
            batch = self._batches[bid]
            self._notifier("superagent_plan_submitted", {"batchId": bid, "workerCount": len(batch.worker_ids)})
        if touched:
            self._write_board_state_now()
        self._dispatch_queued()

    def spawn_worker(self, name: str, task: str, cwd: str = "", model=None, *,
                     batch_id: str = "", metadata: dict | None = None) -> dict:
        """Register a new assignment, optionally in an explicitly named open Router batch."""
        return self._spawn_worker(name, task, cwd, model, batch_id=batch_id, metadata=metadata)

    def retry_worker(self, worker_id: str, *, fallback_cwd: str = "") -> dict:
        """Retry a failed/aborted assignment in its own batch, retaining its write and test scope."""
        run = self._workers.get(worker_id)
        if run is None:
            return {"ok": False, "errorCode": "worker_not_found", "error": "未找到 Worker"}
        if run.plan.get('retryBatchId'):
            return {"ok": False, "errorCode": "already_retried", "error": "该节点已有独立返工批次，请查看该批次"}
        if run.status not in ("failed", "aborted") or worker_id in self._retiring_workers:
            return {"ok": False, "errorCode": "worker_inactive", "error": "只能重试已失败或已中止的 Worker"}
        if self._paused:
            return {"ok": False, "errorCode": "paused", "error": "SuperAgent 已暂停处理，请恢复后重试"}
        metadata = {k: run.plan[k] for k in ("writePaths", "acceptance", "retryGuidance") if k in run.plan}
        metadata["humanPriority"] = True
        retry_model = run.model
        role = config_store.get_superagent_role_models().get("worker")
        if role and (role.get("provider"), role.get("id")) == (
                (run.model or {}).get("provider"), (run.model or {}).get("id")):
            fallback = (role.get("fallback") or [None])[0]
            if isinstance(fallback, dict) and fallback.get("provider") and fallback.get("id"):
                retry_model = {"provider": fallback["provider"], "id": fallback["id"]}
        result = self._spawn_worker(run.name, run.task, run.cwd or fallback_cwd, retry_model,
                                    metadata=metadata, retry_of=run)
        if result.get('ok'):
            run.plan['retryBatchId'] = result['batchId']
            self._persist_worker_snapshot(run, immediate=True)
        return result

    def _spawn_worker(self, name: str, task: str, cwd: str, model, *, batch_id: str = "",
                      metadata: dict | None = None, retry_of: WorkerSpec | None = None) -> dict:
        task = (task or "").strip()
        if not task:
            return {"ok": False, "error": "task 为空"}
        try:
            plan = parse_spawn_metadata(metadata or {})
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if retry_of is not None:
            plan["humanPriority"] = True
        raw_name = (name or "").strip() or infer_worker_category(task)
        base_cat = extract_worker_base_category(raw_name)
        same_cat = [
            w for w in self._workers.values()
            if extract_worker_base_category(w.name) == base_cat
        ]
        idle_same_cat = [w for w in same_cat if w.status in ("done", "failed", "aborted")
                         and w.worker_id not in self._retiring_workers and not self._protected_batch(w)
                         and retry_of is None]  # A retry must not overwrite the failed node or its evidence.
        idle_same_cat.sort(key=lambda w: (
            0 if w.name == raw_name else 1,
            _extract_worker_index(w.name, base_cat),
            w.created_at,
        ))
        reused_run: WorkerSpec | None = idle_same_cat[0] if idle_same_cat else None

        batch = self._batches.get(batch_id) if batch_id else self._current_batch
        if batch_id and (batch is None or batch.dispatch_closed or batch.plan_committed_at or batch.summarized or batch.notice):
            return {"ok": False, "errorCode": "stale_batch", "batchId": batch_id,
                    "error": "Router 批次不存在或已结束派工；新任务请使用当前提示中的本轮 batchId"}
        if self._stopping:
            return {"ok": False, "error": "Worker runtime is stopping"}
        if not resolve_pi_argv():
            return {"ok": False, "error": "未找到 pi CLI"}

        # Legacy Python callers can share an unscoped manual batch, but an implicit
        # call must never attach to a Router plan (even after it closes).
        if retry_of is not None or (not batch_id and batch and
                                    (not batch.dispatch_closed or batch.parent_session_file or batch.origin_token)):
            batch = None
        eff_cwd = (cwd or (batch.cwd if batch_id and batch else "")).strip()
        def unresolved(path: str) -> bool:
            return not path or config_store.is_virtual_project(path) or (
                config_store.is_projectless(path) and not os.path.isabs(path))

        if unresolved(eff_cwd):
            eff_cwd = (getattr(self._win, "_superagent_target_cwd", "") if self._win else "") or self._persisted_target_cwd or ""
        if unresolved(eff_cwd):
            projs = config_store.list_projects()
            eff_cwd = projs[0]["path"] if projs else str(config_store.get_projectless_dir())
        parent_sf = ""
        if self._win is not None and hasattr(self._win, "_runtimes"):
            import os as _os
            cwd_n = _os.path.normcase(_os.path.normpath(eff_cwd)) if eff_cwd else ""
            for r_cand in self._win._runtimes.values():
                r_p = _os.path.normcase(_os.path.normpath(str(getattr(r_cand, "path", "") or "")))
                if cwd_n and r_p == cwd_n and getattr(r_cand, "session_file", ""):
                    parent_sf = str(r_cand.session_file)
                    if getattr(r_cand, "streaming", False):
                        break
        if retry_of is not None:
            previous_batch = self._batches.get(retry_of.batch_id)
            parent_sf = retry_of.parent_session_file or parent_sf
            plan["retryContext"] = self._retry_prerequisite_context(retry_of)
            plan['retryOf'] = retry_of.worker_id
            if retry_of.plan.get('taskKey'):
                plan['taskKey'] = retry_of.plan['taskKey']
            batch = self.begin_batch(user_goal=task, cwd=eff_cwd, make_current=False, max_parallel=1,
                                     origin_session=previous_batch.parent_session_file if previous_batch else "",
                                     origin_token=previous_batch.origin_token if previous_batch else "",
                                     owner_key=previous_batch.agent_key if previous_batch else "",
                                     attachment_paths=previous_batch.attachment_paths if previous_batch else ())
        elif batch is None or batch.summarized or batch.notice:
            preserve_current = self._current_batch is not None and not self._current_batch.dispatch_closed
            batch = self.begin_batch(user_goal=task, cwd=eff_cwd, make_current=not preserve_current)
        if plan.get("taskKey") and any(w.plan.get("taskKey") == plan["taskKey"]
                                       for w in self._batch_workers.get(batch.batch_id, [])):
            return {"ok": False, "error": f"Duplicate taskKey: {plan['taskKey']}"}

        if not model:
            model = config_store.get_superagent_role_models().get("worker")
        model = model or batch.worker_model
        reused = reused_run is not None
        if reused_run is not None:
            run = reused_run
            wid = run.worker_id
            resolved_name = run.name
            self._stop_worker_client(wid)
            self._active_file_owners = {p: owner for p, owner in self._active_file_owners.items() if owner != wid}
            self._conflict_alerted_pairs = {pair for pair in self._conflict_alerted_pairs if wid not in pair[1:]}
            if run.task:
                prev_files = [
                    (f.get("path") if isinstance(f, dict) else str(f))
                    for f in (run.changed_files or [])
                    if (f.get("path") if isinstance(f, dict) else str(f))
                ]
                run.history_runs.append({
                    "task": (run.task or "")[:600],
                    "status": run.status,
                    "turns": int(run.turns or 0),
                    "changed_files": prev_files[:20],
                    "change_ids": list(run.change_ids or [])[:10],
                    "summary_tail": (run.result_text or "").strip()[-600:],
                    "finished_at": float(run.finished_at or time.time()),
                })
                del run.history_runs[:-5]
            if run.batch_id and (batch is None or run.batch_id != batch.batch_id):
                old_bw = self._batch_workers.get(run.batch_id) or []
                for idx_bw, item_bw in enumerate(old_bw):
                    if item_bw is run:
                        old_bw[idx_bw] = copy.deepcopy(run)
            run.task = task
            run.cwd = eff_cwd
            run.model = model or run.model or (getattr(self._win, "_current_model", None) if self._win else None) or {}
            run.status = "queued"
            run.turns = 0
            run.reset_metrics()
            run.last_progress_at = time.time()
            run.last_activity = ""
            run.tool_calls = []
            run.result_text = ""
            run.result_marker = None
            run._worker_retry_exhausted = False
            run.last_stop_reason = run.error = ""
            run.fail_strikes = 0
            run.finished_at = run.execution_finished_at = 0.0
            run.change_ids = []
            run.changed_files = []
            run.interrupted = False
        else:
            if same_cat:
                existing_indices = [_extract_worker_index(w.name, base_cat) for w in same_cat]
                next_idx = max(max(existing_indices, default=1) + 1, len(same_cat) + 1, 2)
                existing_names = {w.name for w in self._workers.values()}
                while f"{base_cat}{next_idx}" in existing_names:
                    next_idx += 1
                resolved_name = f"{base_cat}{next_idx}"
            else:
                resolved_name = base_cat if raw_name != base_cat and raw_name.startswith(base_cat) else raw_name
            wid = new_worker_id()
            run = WorkerSpec(worker_id=wid, name=resolved_name, task=task, cwd=eff_cwd,
                             status="queued", phase="queued")
            run.model = model or (getattr(self._win, "_current_model", None) if self._win else None) or {}
            self._workers[wid] = run
        if retry_of is not None:
            run.model = model or {}
        run.parent_session_file = batch.parent_session_file or parent_sf
        run.plan = plan
        run.verification = []
        run.repair_attempts = 0
        run.workspace_path = run.workspace_merge = ""

        if batch is not None:
            if not batch.cwd and eff_cwd:
                batch.cwd = eff_cwd
            run.batch_id = batch.batch_id
            run.root_task = batch.user_goal or task
            if wid not in batch.worker_ids:
                batch.worker_ids.append(wid)
            bw = self._batch_workers.setdefault(batch.batch_id, [])
            if run not in bw:
                bw.append(run)

        run.phase = "waiting_stage" if execution_stage(plan) > 1 else "queued"
        run.phase_started_at = time.time()
        run.started_at = run.last_event_at = run.last_delivery_at = 0.0
        run.last_event_type = run.last_delivery_status = run.last_delivery_error = ""
        self._persist_worker_snapshot(run, immediate=True)
        self._notifier("superagent_worker_spawned", dict(run_summary(run), reused=reused))
        self._dispatch_queued()
        result = {"ok": run.status not in ("failed", "aborted"), "workerId": wid,
                  "name": resolved_name, "reused": reused, "batchId": batch.batch_id,
                  "status": run.status, "queued": run.status == "queued", "phase": run.phase}
        if not result["ok"]:
            result.update(errorCode="dispatch_failed", error=run.error or run.last_activity or "Worker 派发失败")
        return result

    def _retry_prerequisite_context(self, run: WorkerSpec) -> list[dict]:
        depends_on = list(run.plan.get("dependsOn") or [])
        workers = self._batch_workers.get(run.batch_id, ())
        stage = execution_stage(run.plan)
        keyed = {w.plan.get("taskKey") or w.worker_id: w for w in workers}
        for key, worker in keyed.items():
            if execution_stage(worker.plan) < stage and key not in depends_on:
                depends_on.append(key)
        if not depends_on:
            return copy.deepcopy(run.plan.get("retryContext") or [])
        context = []
        for key in depends_on[:8]:
            predecessor = keyed.get(key)
            context.append({"key": key, "status": predecessor.status if predecessor else "missing",
                            "summary": (predecessor.result_text or predecessor.error)[-1000:]
                            if predecessor else ""})
        return context

    _TARGET_FILE_RE = re.compile(
        r"(?<![A-Za-z0-9_])([A-Za-z0-9_./\\-]+\.(?:py|js|mjs|ts|tsx|jsx|vue|css|scss|html|json|yaml|yml|toml|md|c|cpp|h|hpp|rs|go|java|cs))(?!\w)",
        re.I,
    )

    @classmethod
    def _extract_target_files(cls, task: str) -> set[str]:
        """从任务描述中提取明确提及的目标文件名集合, 用于细粒度同文件写冲突判定。"""
        out: set[str] = set()
        for m in cls._TARGET_FILE_RE.finditer(task or ""):
            raw = m.group(1).replace("\\", "/").strip("/")
            name = raw.rsplit("/", 1)[-1].lower()
            if name and name not in ("config.json", "package.json", "readme.md"):
                out.add(name)
        return out

    @staticmethod
    def _cwd_overlaps(left: str, right: str) -> bool:
        """判断两个工作目录是否相同或互为父子目录。"""
        if not left or not right:
            return True
        a = os.path.normcase(os.path.realpath(os.path.abspath(left)))
        b = os.path.normcase(os.path.realpath(os.path.abspath(right)))
        try:
            return os.path.commonpath([a, b]) in (a, b)
        except ValueError:  # Different Windows drives.
            return False

    @classmethod
    def _has_explicit_file_conflict(cls, left: WorkerSpec, right: WorkerSpec) -> bool:
        """Decide when overlapping assignments need isolated copies, not execution locks."""
        if not cls._cwd_overlaps(left.cwd, right.cwd):
            return False
        if left.plan.get("writePaths") == [] or right.plan.get("writePaths") == []:
            return False
        if "writePaths" not in left.plan or "writePaths" not in right.plan:
            # Legacy tasks only identify basenames. Compare conservatively with a
            # structured assignment too, including retries that retain writePaths.
            def basenames(run: WorkerSpec) -> set[str]:
                if "writePaths" not in run.plan:
                    return cls._extract_target_files(run.task)
                return {p.rsplit("/", 1)[-1].lower() for p in run.plan["writePaths"]}
            a, b = basenames(left), basenames(right)
            return not a or not b or bool(a & b)
        def targets(run: WorkerSpec) -> set[str]:
            return {os.path.normcase(os.path.realpath(os.path.join(run.cwd, p))) for p in run.plan["writePaths"]}
        return write_targets_overlap(targets(left), targets(right))

    def _handoff_state(self, worker: WorkerSpec) -> str:
        if worker.status == "done" and self._missing_verification(worker):
            return "blocked"
        return worker.status

    def _worker_dependency(self, run: WorkerSpec) -> tuple[str, str, str]:
        stage = execution_stage(run.plan)
        if stage == 1 and not run.plan.get("dependsOn"):
            return "ready", "", "queued"
        batch = self._batches.get(run.batch_id)
        closed = batch is None or batch.dispatch_closed or bool(batch.plan_committed_at)
        if stage > 1 and batch is not None and batch.router_outcome in ("blocked", "aborted"):
            return "blocked", "Router 未完成派工，未启动后续阶段", "waiting_stage"
        workers = self._batch_workers.get(run.batch_id, ())
        keyed = {w.plan["taskKey"]: w for w in workers if w.plan.get("taskKey")}
        decision, reason = dependency_decision(run.plan, {k: w.plan for k, w in keyed.items()},
                                               {k: self._handoff_state(w) for k, w in keyed.items()},
                                               dispatch_closed=closed)
        if decision == "blocked":
            return decision, reason, "waiting_dependency"
        if stage > 1:
            states: dict[int, list[str]] = {}
            for worker in workers:
                earlier = execution_stage(worker.plan)
                if earlier < stage:
                    states.setdefault(earlier, []).append(self._handoff_state(worker))
            barrier, detail = stage_decision(stage, states, dispatch_closed=closed)
            if barrier != "ready":
                return barrier, detail, "waiting_stage"
        return decision, reason, "waiting_dependency" if decision != "ready" else "queued"

    def _runnable_order(self) -> list[WorkerSpec]:
        queued = [w for w in self._workers.values() if w.status == "queued"]
        groups: dict[str, list[WorkerSpec]] = {}
        for worker in queued:
            groups.setdefault(worker.batch_id, []).append(worker)
        ordered = []
        for bid, candidates in groups.items():
            batch = self._batches.get(bid)
            if batch and batch.plan_committed_at:
                plans = {w.plan["taskKey"]: w.plan for w in self._batch_workers.get(bid, ()) if w.plan.get("taskKey")}
                scores = dispatch_priorities(plans)
                # On a tie, finish an already-started dependency chain before unrelated work.
                candidates.sort(key=lambda w: (not w.plan.get("humanPriority"),
                                               -scores.get(w.plan.get("taskKey"), 0),
                                               -execution_stage(w.plan), not w.plan.get("dependsOn")))
            ordered.extend(candidates)
        # A person's retry/answer outranks new work even when its batch is unscoped.
        ordered.sort(key=lambda w: not w.plan.get("humanPriority"))
        return ordered

    def _dispatch_queued(self) -> None:
        if self._dispatching or self._stopping or self._paused:
            return
        self._dispatching = True
        try:
            while not self._stopping:
                self._drain_workspace_merges()
                for run in self._runnable_order():
                    if run.status != "queued":
                        continue
                    decision, reason, wait_phase = self._worker_dependency(run)
                    if decision == "waiting":
                        if run.last_activity != reason or run.phase != wait_phase:
                            run.last_activity = reason
                            self._set_phase(run, wait_phase)
                            self._persist_worker_snapshot(run)
                        continue
                    if decision == "blocked":
                        run.status = "failed"
                        run.last_activity = run.error = reason
                        self._finalize_worker_terminal(run)
                        break  # Restart the scan; other dependents may now be blocked.
                    active = self._worker_occupants()
                    human_extra = bool(run.plan.get("humanPriority")) and not any(
                        w.plan.get("humanPriority") for w in active.values())
                    # Human priority can exceed the shared limit, never a batch's own cap.
                    if (run.worker_id in active or self.batch_at_limit(run.batch_id, occupants=active)
                            or (len(active) >= self._effective_worker_limit() and not human_extra)):
                        if run.phase != "queued":
                            run.last_activity = ""
                            self._set_phase(run, "queued")
                            self._persist_worker_snapshot(run)
                        continue
                    merging = list(self._merge_pending.values())
                    if self._merge_job is not None:
                        merging.append(self._merge_job[0])
                    isolate = run.plan.get("writePaths") != [] and (
                        any(self._has_explicit_file_conflict(run, w) for w in active.values())
                        or any(self._merge_write_conflict(run, w) for w in merging))
                    run.status = "running"
                    run.started_at = time.time()
                    run.last_activity = ""
                    if run.worker_id in self._workspaces or not isolate:
                        self._start_reserved_worker(run)
                    else:
                        self._prepare_worker_workspace(run)
                    # A Pi CLI cold start is synchronous. Yield before starting another
                    # one, even when several slots opened at once or a start failed.
                    if any(w.status == "queued" for w in self._workers.values()):
                        self._schedule_dispatch()
                    return
                else:
                    break
        finally:
            self._dispatching = False

    def _start_reserved_worker(self, run: WorkerSpec) -> None:
        run._usage_seen.clear()  # Fresh --no-session client, even for an in-place repair.
        self._set_phase(run, "waiting_model")
        try:
            self._start_worker(run)
        except Exception as exc:  # noqa: BLE001
            log.warning("worker start failed", exc_info=True)
            run.status = "failed"
            run.last_activity = run.error = f"Worker 启动失败: {exc}"
            self._finalize_worker_terminal(run, defer_dispatch=True)

    def _prepare_worker_workspace(self, run: WorkerSpec) -> None:
        token = threading.Event()
        self._workspace_preparing[run.worker_id] = token
        self._set_phase(run, "preparing_workspace")
        run.last_activity = "存在并行写入，正在准备隔离副本"
        self._persist_worker_snapshot(run, immediate=True)
        self._notifier("superagent_worker_updated", run_summary(run))
        source, store = run.cwd, ctrl_dir() / "workspaces"

        def prepare() -> None:
            workspace, error = None, ""
            try:
                workspace = prepare_workspace(source, store, cancel=token)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
            if token.is_set():
                if workspace is not None:
                    self._discard_worker_workspace(workspace)
                return
            try:
                self._workspace_ready.emit(run, token, workspace, error)
            except RuntimeError:
                if workspace is not None:
                    self._discard_worker_workspace(workspace)

        thread = threading.Thread(target=prepare, name="pix-superagent-copy", daemon=True)
        self._copy_threads = [job for job in self._copy_threads if job.is_alive()]
        self._copy_threads.append(thread)
        thread.start()

    @staticmethod
    def _discard_worker_workspace(workspace: Workspace) -> None:
        try:
            discard_workspace(workspace)
        except (WorkspaceError, OSError):
            log.warning("Worker workspace could not be cleaned", exc_info=True)

    def _on_workspace_ready(self, run: WorkerSpec, token: threading.Event, workspace: Workspace | None, error: str) -> None:
        if self._workspace_preparing.get(run.worker_id) is not token or run.status != "running":
            if workspace is not None:
                threading.Thread(target=self._discard_worker_workspace, args=(workspace,), daemon=True).start()
            return
        self._workspace_preparing.pop(run.worker_id)
        if workspace is None:
            run.status = "failed"
            run.last_activity = run.error = f"无法创建隔离副本（未直接写入源码）: {error}"
            self._finalize_worker_terminal(run)
            return
        self._workspaces[run.worker_id] = workspace
        run.workspace_path = str(workspace.root)
        run.workspace_merge = "isolated"
        run.last_activity = "隔离副本就绪，开始并行执行"
        self._persist_worker_snapshot(run, immediate=True)
        self._start_reserved_worker(run)

    @classmethod
    def _merge_write_conflict(cls, left: WorkerSpec, right: WorkerSpec) -> bool:
        if left.plan.get("writePaths") == [] or right.plan.get("writePaths") == []:
            return False
        if "writePaths" not in left.plan or "writePaths" not in right.plan:
            return cls._cwd_overlaps(left.cwd, right.cwd)
        return cls._has_explicit_file_conflict(left, right)

    def _drain_workspace_merges(self) -> None:
        if self._merge_job is not None or self._stopping:
            return
        for wid, run in list(self._merge_pending.items()):
            if wid in self._retiring_workers:
                continue  # Do not inspect the isolated tree until its process is gone.
            batch = self._batches.get(run.batch_id)
            if batch is not None and not (batch.dispatch_closed or batch.plan_committed_at):
                continue
            # Unknown write sets stay conservative; a confirmed disjoint writer need not delay a handoff.
            if any(w.worker_id not in self._workspaces and self._merge_write_conflict(run, w)
                   for w in self._worker_occupants().values() if w is not run
                   and (w.worker_id in self._clients or w.worker_id in self._retiring_workers)):
                continue
            workspace = self._workspaces[wid]
            cancel = threading.Event()
            self._merge_pending.pop(wid)
            self._merge_job = (run, cancel)
            self._set_phase(run, "merging")
            run.last_activity = "正在比对并合并隔离修改"
            self._persist_worker_snapshot(run, immediate=True)
            self._notifier("superagent_worker_updated", run_summary(run))
            allowed = run.plan.get("writePaths")

            def merge() -> None:
                result, error = None, ""
                try:
                    result = merge_workspace(workspace, allowed_paths=allowed, cancel=cancel)
                except Exception as exc:  # noqa: BLE001
                    error = str(exc)
                if result is not None and not result.conflicts and not cancel.is_set():
                    self._discard_worker_workspace(workspace)
                try:
                    self._workspace_merged.emit(run, cancel, result, error)
                except RuntimeError:
                    pass

            # Allow an in-progress write/rollback to finish even if the Qt window is closed.
            threading.Thread(target=merge, name="pix-superagent-merge", daemon=False).start()
            return

    def _on_workspace_merged(self, run: WorkerSpec, cancel: threading.Event,
                             result: MergeResult | None, error: str) -> None:
        if self._merge_job is None or self._merge_job[0] is not run or self._merge_job[1] is not cancel:
            return
        self._merge_job = None
        self._workspaces.pop(run.worker_id, None)
        if self._workers.get(run.worker_id) is not run:
            return
        if result is not None and result.change_id:
            run.change_ids.append(result.change_id)
            for path in result.files:
                self._record_worker_changed_file(run, path, check_conflict=False)
        merge_ok = not (error or result is None or result.conflicts)
        self.record_health("merge", merge_ok, error or ("; ".join(result.conflicts) if result is not None else "merge failed"))
        if error or result is None or result.conflicts:
            run.workspace_merge = "conflict"
            run.status = "aborted" if cancel.is_set() else "failed"
            details = error or "; ".join(result.conflicts if result is not None else ())
            run.error = f"隔离修改未全部合并: {details}\n保留副本: {run.workspace_path}"
            run.last_activity = run.error
        else:
            run.workspace_merge = "applied"
            run.workspace_path = ""
            run.status = "done"
            run.last_activity = "隔离修改已合并到源码"
        self._finalize_worker_terminal(run, workspace_finalized=True)

    def cancel_workspace_jobs(self) -> None:
        if self._merge_job is not None:
            self._merge_job[1].set()
        for event in self._workspace_preparing.values():
            event.set()
        self._workspace_preparing.clear()
        # Bounded drain: do not tear down the control folder while copies are still creating files.
        deadline = time.monotonic() + 1
        for thread in self._copy_threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))

    def _start_worker(self, run: WorkerSpec) -> None:
        """Start the already-owned queued spec; never re-route it through spawn_worker."""
        wid, resolved_name, task = run.worker_id, run.name, run.task
        argv = resolve_pi_argv()
        if not argv:
            run.status = "failed"
            run.last_activity = "未找到 pi CLI"
            self._finalize_worker_terminal(run, defer_dispatch=True)
            return
        history_section = ""
        if run.history_runs:
            h_lines = ["\n# 你在此工程的前序完成记录（供参考）"]
            for idx_h, h in enumerate(run.history_runs[-3:], 1):
                h_task = str(h.get("task") or "").strip().partition('\n')[0][:120]
                h_status = str(h.get("status") or "done")
                h_files = ", ".join(str(x) for x in (h.get("changed_files") or [])[:6])
                h_tail = str(h.get("summary_tail") or "").strip().replace("\n", " ")[:200]
                line = f"{idx_h}. [{h_status}] 任务: {h_task}"
                if h_files:
                    line += f" | 修改文件: {h_files}"
                if h_tail:
                    line += f" | 结论摘要: {h_tail}"
                h_lines.append(line)
            history_section = "\n".join(h_lines) + "\n"

        # 注入当前并行同伴分工边界声明: 让多 Worker 在同工程下高效并行的同时自觉隔离修改范围
        peers = [
            w for w in self._workers.values()
            if w.worker_id != wid and w.status in ("running", "queued")
        ]
        peer_section = ""
        if peers:
            p_lines = ["\n# 当前与你并行协作的同伴 Worker（请严格遵守职责边界，勿修改同伴负责的文件）"]
            for pw in peers[:4]:
                p_task = " ".join((pw.task or "").strip().split())[:110]
                p_lines.append(f"- [{pw.name}]: {p_task}")
            p_lines.append("注意：你正在与上述同伴并行工作，请仅修改你自身子任务涉及的文件/函数；编辑前先 read 最新文件内容。\n")
            peer_section = "\n".join(p_lines)

        run._active_tool_calls = {}
        run._verification_calls = {}
        workspace = self._workspaces.get(wid)
        if workspace is not None:
            task += (f"\n你在临时隔离工作目录 {workspace.root} 中执行。使用相对路径。"
                     f"需求中指向源码目录 {run.cwd} 的文件应改用隔离副本中的对应路径。"
                     "不要在隔离目录外写文件，也不要提交或操作原仓库；结果将由 Manager 安全地合并回源码。")
        batch = self._batches.get(run.batch_id)
        if batch and batch.attachment_paths:
            task += ("\n用户附件（绝对路径，均为只读参考；需要时用 read 工具查看，不要修改附件）：\n"
                     + json.dumps(batch.attachment_paths, ensure_ascii=False))
        checks = run.plan.get("acceptance") or []
        checks = run.plan.get("repairChecks", checks)
        acceptance_only = bool(checks) and run.plan.get("writePaths") == []
        if checks:
            task += "\n验收必须用 bash 单独运行以下命令（不要拼接命令），不要只在最终回复里声称已测：\n"
            task += "\n".join(f"- {command}" for command in checks)
        dependencies = set(run.plan.get("dependsOn") or [])
        stage = execution_stage(run.plan)
        predecessors = [w for w in self._batch_workers.get(run.batch_id, ()) if w.plan.get("taskKey") in dependencies]
        if stage > 1:
            task += f"\n当前是第 {stage} 阶段。前序阶段已交付并合并；以当前源码和接口为准，无需重复前序任务。"
            predecessors.extend(w for w in self._batch_workers.get(run.batch_id, ())
                                if execution_stage(w.plan) == stage - 1 and w not in predecessors)
        for w in predecessors[:8]:
            reference = ctrl_dir() / f"worker-{w.worker_id}.json"
            task += (f"\n前置任务 [{w.plan.get('taskKey') or w.name}] 摘要:\n{w.result_text[-600:]}"
                     f"\n需要完整交付记录时再只读查看: {reference}")
        if acceptance_only:
            task += ("\n写入范围：无。可用 bash 逐条原样运行上述验收命令，不得修改工程文件。"
                     "临时产物仅可放在工程外的系统临时目录；本会话已禁用 Python 字节码写入，并将 pytest 缓存移到临时目录，"
                     "无需在命令中添加环境变量前缀或参数。这不会限制测试本身的写入；"
                     "如果测试必须写入工程或产生持久化交付物，报告阻塞并申请明确写入范围。")
        elif "writePaths" in run.plan:
            paths = run.plan["writePaths"]
            task += "\n写入范围：" + (", ".join(paths) if paths else "只读，不修改工程文件")
        if "retryContext" in run.plan:
            task += "\n这是一次独立重试。前置任务记录仅供参考；请核对当前工程状态，不要假定缺失或失败的前置任务已完成。"
            for entry in run.plan["retryContext"]:
                task += f"\n旧前置任务 [{entry['key']}] ({entry['status']}):\n{entry['summary']}"
        if run.repair_attempts:
            if acceptance_only:
                task += "\n这是一次定向补验，仅重跑未通过的验收，不修改工程文件。"
            else:
                task += ("\n这是一次定向补验/修复，只处理未通过的验收，不重复执行已交付内容。"
                         "可先重跑指定测试，确需修复时只修改你的写入范围。")
        if (run.repair_attempts or "retryContext" in run.plan) and run.plan.get("retryGuidance"):
            task += "\n" + run.plan["retryGuidance"]
        if isinstance(run.plan.get("followupContext"), dict):
            fctx = run.plan["followupContext"]
            prev_summary = str(fctx.get("previousSummary") or "").strip()
            prev_question = str(fctx.get("previousQuestion") or "").strip()
            user_msg = str(fctx.get("message") or "").strip()
            task += f"\n\n【第 {max(1, run.followup_rounds)} 轮原地追问 / 人类回复】\n"
            if prev_question:
                task += f"上一轮你提出的待确认问题：{prev_question}\n"
            if prev_summary:
                task += f"上一轮进展摘要（请在此基础上继续，避免重复已完成工作）：\n{prev_summary}\n"
            task += f"用户最新回复 / 返工指令：\n{user_msg}"
        client = PiRpcClient(self)
        self._clients[wid] = client
        prompt = (
            get_constitution(include_full=True)
            + f"# 你的身份: Worker '{resolved_name}' (pix SuperAgent 成员)\n"
              "你是长时自治工程代理: 独立完成分配的任务, 全套工具可用。\n"
              "工作约定:\n"
              "- 持续推进任务直到完成; 每次工具调用都要有实质产出, 避免重复无效尝试\n"
              "- 遇到阻碍: 换方法而不是原样重试; 两次失败后记录障碍转做可推进的部分\n"
              "- 最终回复可以先写结果详情，再在最后一行单独声明状态（无引号、无列表或代码块）\n"
              "- 完成时最后一行: TASK_COMPLETE: <完成了什么的简述>\n"
              "- 若遇到必须由人类拍板的关键歧义或缺失信息（无法安全推断），不要瞎猜也不要直接失败，最后一行: TASK_NEED_INPUT: <简短清晰的一句话问题>\n"
              "- 确实无法完成时最后一行: TASK_BLOCKED: <当前仍未解决的原因>\n"
            + history_section
            + peer_section
            + (("\n# 团队补充要求\n" + config_store.get_superagent_prompt("worker") + "\n")
               if config_store.get_superagent_prompt("worker") else "")
        )
        # PiRpcClient already enables the change extension; task text is sent once as the user prompt.
        args = build_rpc_args(
            argv, prompt,
            ["--no-session", "--tools", "read,grep,find,ls,bash,edit,write"],
            mcp_enabled=False, skills_mode="off", codemode_mode="off")
        if run.model.get("provider") and run.model.get("id"):
            args += ["--provider", run.model["provider"], "--model", run.model["id"]]

        opts = {"isolated_source": run.cwd} if workspace is not None else {}
        if acceptance_only:
            opts["acceptance_only"] = True
        ok, err = client.start(cwd=str(workspace.root) if workspace else run.cwd,
                               extra_args=args[len(argv) - 1:], **opts)
        if not ok:
            run.status = "failed"
            run.last_activity = f"Worker 启动失败: {err}"
            self._finalize_worker_terminal(run, defer_dispatch=True)
            return

        self._dispatch_seq += 1
        # Ignore delayed events from a stopped client, including after idle reuse.
        client.eventReceived.connect(
            lambda rec, r=run, c=client: self._on_worker_event(r, rec)
            if self._clients.get(r.worker_id) is c else None)
        client.processExited.connect(
            lambda code, reason, r=run, c=client: self._on_worker_exit(r, code, reason)
            if self._clients.get(r.worker_id) is c else None)

        def prompted(ok: bool, data: Any, error: str | None) -> None:
            if self._clients.get(wid) is client and run.status == "running" and not ok:
                run.status = "failed"
                run.error = str(error or "prompt rejected")
                run.last_stop_reason = "error"
                run.last_activity = f"Worker prompt rejected: {run.error}"
                self._finalize_worker_terminal(run, defer_dispatch=True)

        try:
            rid = client.prompt(task, on_done=prompted, timeout_ms=20000)
            if not rid:
                prompted(False, None, "prompt not sent")
        except Exception as exc:  # noqa: BLE001
            prompted(False, None, str(exc))
        if self._clients.get(wid) is client:
            self._persist_worker_snapshot(run, immediate=True)
            self._notifier("superagent_worker_updated", run_summary(run))
            self._ensure_manager_timer()

    # ------------------------------------------------------------ Worker 事件

    def _write_snapshot_now(self, run: WorkerSpec, write_board: bool = True) -> None:
        self._last_persist_ts[run.worker_id] = time.time()
        self._dirty_workers.discard(run.worker_id)
        try:
            p = ctrl_dir() / f"worker-{run.worker_id}.json"
            tmp = p.with_suffix(".tmp")
            snap_d = run.to_dict()
            snap_d["fullTask"] = (run.task or "")[:12000]
            snap_d["fullResult"] = (run.result_text or "")[-24000:]
            snap_d["updatedAt"] = int(time.time() * 1000)
            tmp.write_text(json.dumps(snap_d, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(p))
            self._plan_seeds.pop(run.worker_id, None)
        except OSError:
            if run.worker_id in self._plan_seeds:
                self._plan_seeds[run.worker_id] = run.to_dict()
        if write_board:
            self._write_board_state_now()

    def _flush_dirty_snapshots(self) -> None:
        dirty_ids = list(self._dirty_workers)
        self._dirty_workers.clear()
        wrote_any = False
        for wid in dirty_ids:
            run = self._workers.get(wid)
            if run is not None:
                self._write_snapshot_now(run, write_board=False)
                wrote_any = True
        if wrote_any:
            self._write_board_state_now()

    def flush_all_snapshots(self) -> None:
        """应用退出或强刷时立即将全部 Worker 快照与 board_state.json 落盘。"""
        if self._flush_timer is not None and self._flush_timer.isActive():
            self._flush_timer.stop()
        self._dirty_workers.clear()
        for run in list(self._workers.values()):
            self._write_snapshot_now(run, write_board=False)
        self._write_board_state_now()

    def _persist_worker_snapshot(self, run: WorkerSpec, immediate: bool = False) -> None:
        """将 Worker 最新状态写入控制目录 (400ms 节流合并高频事件, 终态/派生立即落盘)。"""
        now = time.time()
        last = self._last_persist_ts.get(run.worker_id, 0.0)
        if immediate or (now - last) >= SNAPSHOT_THROTTLE_S:
            self._write_snapshot_now(run)
            return
        self._dirty_workers.add(run.worker_id)
        if self._flush_timer is None:
            self._flush_timer = Timer()
            self._flush_timer.setSingleShot(True)
            self._flush_timer.timeout.connect(self._flush_dirty_snapshots)
        if not self._flush_timer.isActive():
            self._flush_timer.start(int(SNAPSHOT_THROTTLE_S * 1000))

    def _stop_worker_client(self, worker_id: str) -> None:
        """Retire a client without allowing its callbacks to affect its replacement."""
        client = self._clients.pop(worker_id, None)
        if client is None:
            return
        run = self._workers.get(worker_id)
        if run is not None:
            self._retiring_workers[worker_id] = run
        try:
            client.stop()
        finally:
            self._retiring_workers.pop(worker_id, None)

    def _check_file_write_conflict(self, run: WorkerSpec, f_path: str) -> None:
        """检测并行 Worker 跨文件并发写冲突, 发现冲突时通过 deliver_to_worker 提醒并通知看板事件流。"""
        raw_p = (f_path or "").strip()
        if not raw_p:
            return
        full_p = raw_p
        if run.cwd and not os.path.isabs(raw_p):
            full_p = os.path.join(run.cwd, raw_p)
        norm_key = os.path.normcase(os.path.normpath(full_p))
        owner_wid = self._active_file_owners.get(norm_key)
        if not owner_wid or owner_wid == run.worker_id:
            self._active_file_owners[norm_key] = run.worker_id
            return
        other = self._workers.get(owner_wid)
        if other is None:
            self._active_file_owners[norm_key] = run.worker_id
            return
        same_active_context = (
            other.status == "running"
            or (run.batch_id and other.batch_id == run.batch_id)
        )
        if not same_active_context:
            self._active_file_owners[norm_key] = run.worker_id
            return
        pair_key = (norm_key, owner_wid, run.worker_id)
        if pair_key in self._conflict_alerted_pairs:
            return
        self._conflict_alerted_pairs.add(pair_key)
        warn_msg = (
            f"[Manager 并发冲突提醒] 检测到文件 `{raw_p}` 同时被 Worker [{other.name}] 与 [{run.name}] 修改。"
            "请仅修改与你职责相关的代码区域，修改前先 read 最新文件内容，避免覆盖对方改动。"
        )
        if run.status == "running":
            self.deliver_to_worker(run, warn_msg)
        if other.status == "running":
            self.deliver_to_worker(other, warn_msg)
        conflict_summary = f"⚡ 并发写冲突提醒: [{run.name}] 与 [{other.name}] 均修改了 {raw_p}"
        self.record_board_event(conflict_summary, "#c9a227")
        try:
            self._notifier("superagent_file_conflict", {
                "file": raw_p,
                "workers": [other.name, run.name],
                "summary": conflict_summary,
            })
            self._notifier("superagent_manager_report", {
                "interventions": [conflict_summary],
                "checked": max(1, self.worker_count()),
            })
        except Exception:  # noqa: BLE001
            pass

    def _record_worker_changed_file(self, run: WorkerSpec, file_entry: str | dict, check_conflict: bool = True) -> None:
        """记录 Worker 已更改的文件项 (去重并保留新增/修改/删除及行数统计, 可选触发并发写冲突检测)。"""
        if isinstance(file_entry, dict):
            f_path = str(file_entry.get("path") or file_entry.get("file") or "").strip()
            if not f_path:
                return
            if check_conflict:
                self._check_file_write_conflict(run, f_path)
            norm_target = os.path.normcase(os.path.normpath(f_path))
            for idx, existing in enumerate(run.changed_files):
                ex_p = existing.get("path") if isinstance(existing, dict) else str(existing)
                if ex_p and os.path.normcase(os.path.normpath(str(ex_p))) == norm_target:
                    run.changed_files[idx] = dict(file_entry)
                    return
            run.changed_files.append(dict(file_entry))
        elif isinstance(file_entry, str):
            f_path = file_entry.strip()
            if not f_path:
                return
            if check_conflict:
                self._check_file_write_conflict(run, f_path)
            norm_target = os.path.normcase(os.path.normpath(f_path))
            for existing in run.changed_files:
                ex_p = existing.get("path") if isinstance(existing, dict) else str(existing)
                if ex_p and os.path.normcase(os.path.normpath(str(ex_p))) == norm_target:
                    return
            run.changed_files.append(f_path)

    def _record_worker_change_id(self, run: WorkerSpec, change_id: str) -> None:
        """记录 Worker 产生的 turn_changes round id 并同步提取变更文件清单。"""
        cid = str(change_id or "").strip()
        if not cid or run.workspace_merge == "isolated":
            return  # A private path is never exposed as a revertable source checkpoint.
        if cid not in run.change_ids:
            run.change_ids.append(cid)
        try:
            import turn_changes
            cs = turn_changes.load_changes([cid])
            for fc in cs.files:
                self._record_worker_changed_file(run, {
                    "path": fc.path,
                    "status": fc.status,
                    "additions": fc.additions,
                    "deletions": fc.deletions,
                })
        except Exception:
            pass

    def worker_metrics(self, run: WorkerSpec) -> dict:
        """Observed per-counter sums and active elapsed time; never infer from wall timestamps."""
        return {"usage": dict(run.usage) or None, "elapsedSeconds": run.measured_seconds()}

    def _set_phase(self, run: WorkerSpec, phase: str) -> None:
        # Admission is a local overlay on model/retry phases, not a replacement
        # for a running tool, approval, workspace transition, etc.
        run._quota_resume_phase = None
        if (phase in ("waiting_model", "retrying") and getattr(run, "_quota_waits", None)
                and not getattr(run, "_active_tool_calls", None)):
            run._quota_resume_phase = phase
            phase = "waiting_request_quota"
        if run.phase != phase:
            run.phase = phase
            run.phase_started_at = time.time()
        executing = run.status == "running" and phase in ("waiting_model", "generating_tool", "executing_tool")
        # The board pause only prevents admission, not execution of an active turn.
        run.set_execution_clock(executing)

    def _on_worker_admission(self, run: WorkerSpec, kind: str, record: dict) -> None:
        if (record.get("purpose", "foreground") != "foreground"
                or run.phase in ("preparing_workspace", "merge_pending", "merging", "terminal")):
            return
        request_id = record.get("request_id")
        if request_id is not None and not isinstance(request_id, str):
            return
        waits = getattr(run, "_quota_waits", None)
        if waits is None:
            waits = run._quota_waits = set()
        if kind == "request_admission_wait":
            if request_id in waits:
                return
            waits.add(request_id)
        elif request_id in waits:
            waits.remove(request_id)
            if not waits:
                run._quota_resumed_at = time.time()
        else:
            return
        run.last_event_at = time.time()
        run.last_event_type = kind
        self._set_phase(run, getattr(run, "_quota_resume_phase", None) or run.phase)
        self._persist_worker_snapshot(run)
        self._notifier("superagent_worker_updated", run_summary(run))

    def _clear_worker_admission(self, run: WorkerSpec) -> None:
        run._quota_waits = set()
        run._quota_resumed_at = 0.0
        if run.phase == "waiting_request_quota":
            self._set_phase(run, getattr(run, "_quota_resume_phase", None) or "waiting_model")

    @staticmethod
    def _record_worker_usage(run: WorkerSpec, record: dict) -> bool:
        """Count final assistant messages, not deltas, turn echoes or aggregate envelopes."""
        snapshot = record.get("type") != "message_end"
        messages = record.get("messages") if snapshot else None
        if not isinstance(messages, list) or not messages:
            messages = [record.get("message")]
        seen = run._usage_seen
        before = len(seen)
        if snapshot and any(key[0] == "turn" for key in seen):
            return False  # Cannot safely reconcile a replay of anonymous message_end events.
        for msg in messages:
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            usage = run.reported_usage(msg.get("usage"))
            if not usage:
                continue
            # A snapshot may add an id or omit a responseId on the same Pi message.
            keys = {(field, value) for field in ("responseId", "id", "timestamp")
                    if type(value := msg.get(field)) in (str, int) and value != ""}
            if not keys:
                if snapshot and before:
                    continue
                content = hash(json.dumps(msg.get("content"), sort_keys=True))
                keys.add(("turn", run.turns, tuple(usage.items()), content))
            if not seen.isdisjoint(keys):
                continue
            seen.update(keys)
            for field, value in usage.items():
                run.usage[field] = run.usage.get(field, 0) + value
        return len(seen) != before

    @staticmethod
    def _apply_worker_message(run: WorkerSpec, msg: dict) -> None:
        run.last_stop_reason = str(msg.get("stopReason") or "")
        run.error = str(msg.get("errorMessage") or msg.get("error") or "")
        text = "\n\n".join(str(block.get("text") or "") for block in (msg.get("content") or [])
                           if isinstance(block, dict) and block.get("type") == "text").rstrip()
        # Parse before truncation (a discarded prefix might contain a fence opener).
        run.result_marker = final_result_marker(text)[:1000]
        run.result_text = text[-16000:]
        if text.strip():
            run.last_progress_at = time.time()

    def _apply_worker_snapshot(self, run: WorkerSpec, record: dict) -> None:
        final = record.get("message")
        if not isinstance(final, dict) or final.get("role") != "assistant":
            final = next((m for m in reversed(record.get("messages") or [])
                          if isinstance(m, dict) and m.get("role") == "assistant"), None)
        exhausted = getattr(run, "_worker_retry_exhausted", False)
        if final is not None and not exhausted and terminal_stop_status(run.last_stop_reason, "") != "aborted":
            self._apply_worker_message(run, final)
        reason = str(record.get("stopReason") or "")
        error = str(record.get("errorMessage") or record.get("error") or "")
        current = terminal_stop_status(run.last_stop_reason, run.error)
        incoming = terminal_stop_status(reason, error)
        # An envelope saying "stop" does not turn a failed assistant result into a success.
        if incoming == "aborted":
            run.last_stop_reason = reason
        elif reason and not exhausted and current != "aborted" and (incoming == "failed" or not current):
            run.last_stop_reason = reason
        run.error = error or run.error

    def _on_worker_event(self, run: WorkerSpec, record: dict) -> None:
        if run.status != "running":
            return
        etype = str(record.get("type") or "")
        if etype in ("request_admission_wait", "request_admission_granted", "request_admission_end"):
            self._on_worker_admission(run, etype, record)
            return
        if etype == "request_admission_heartbeat":
            return  # Legacy watchdog signal, not a matched quota transition.
        if etype == "auto_retry_end" and record.get("success") is False:
            self._clear_worker_admission(run)
        run.last_event_at = time.time()
        run.last_event_type = etype
        active_tools = getattr(run, "_active_tool_calls", None)
        if active_tools is None:
            active_tools = run._active_tool_calls = {}
        tool_id = str(record.get("toolCallId") or record.get("toolName") or "unknown")
        if (etype == "tool_execution_end" and not record.get("toolCallId")
                and not record.get("toolName") and len(active_tools) == 1):
            tool_id = next(iter(active_tools))  # Legacy single-tool event only.
        if etype == "tool_execution_start":
            active_tools[tool_id] = active_tools.get(tool_id, 0) + 1
        elif etype == "tool_execution_end" and tool_id in active_tools:
            active_tools[tool_id] -= 1
            if active_tools[tool_id] <= 0:
                active_tools.pop(tool_id, None)
        phase = {
            "agent_start": "waiting_model", "message_start": "waiting_model",
            "turn_start": "waiting_model", "tool_call": "generating_tool",
            "tool_execution_start": "executing_tool", "tool_execution_update": "executing_tool",
            "tool_execution_end": "waiting_model", "auto_retry_start": "retrying",
            "auto_retry_end": "waiting_model", "approval_request": "awaiting_approval",
            "approval_response": "waiting_model", "extension_ui_response": "waiting_model",
        }.get(etype)
        if etype == "extension_ui_request" and record.get("method") in ("confirm", "select", "input"):
            phase = "awaiting_approval"
        elif etype == "message_update":
            event = record.get("assistantMessageEvent") or {}
            update_type = str(event.get("type") or "")
            if update_type.startswith("toolcall_"):
                phase = "generating_tool"
            elif update_type in ("text_delta", "thinking_delta"):
                phase = "waiting_model"
                run.last_progress_at = time.time()
        if active_tools and phase == "waiting_model":
            phase = "executing_tool"
        if phase:
            self._set_phase(run, phase)
        if etype in ("agent_end", "agent_settled") or (etype == "auto_retry_end" and record.get("success") is False):
            run.set_execution_clock(False)
        if etype in ("tool_execution_end", "tool_execution_update"):
            run.last_progress_at = time.time()
        checks = run.plan.get("acceptance") or []
        if checks and etype == "tool_execution_end" and record.get("toolName") in ("edit", "write"):
            run.verification = []
            run._verification_calls = {}
        if checks and etype == "tool_execution_start":
            name = record.get("toolName")
            if name in ("edit", "write", "bash"):
                args = record.get("args")
                command = args.get("command") if isinstance(args, dict) else None
                if name != "bash" or not is_test_command(command):
                    run.verification = []
                    run._verification_calls = {}
                else:
                    run.verification = [v for v in run.verification if v.get("command") != command.strip()]
        if checks and record.get("toolCallId"):
            pending = getattr(run, "_verification_calls", None)
            if pending is None:
                pending = run._verification_calls = {}
            if etype == "tool_execution_start" and record.get("toolName") == "bash":
                pending[tool_id] = (record, time.time()) if tool_id not in pending else (None, 0)
            elif etype == "tool_execution_end":
                started, started_at = pending.pop(tool_id, (None, 0))
                if started and (evidence := test_command_evidence(started, record)) and evidence["command"] in checks:
                    run.verification = [v for v in run.verification if v.get("command") != evidence["command"]]
                    run.verification.append(dict(evidence, startedAt=started_at))
        if etype not in ("message_end", "agent_end", "agent_settled"):
            self._persist_worker_snapshot(run)
        if etype == "agent_start":
            run.result_text = run.last_stop_reason = run.error = ""
            run.result_marker = None
            run._worker_retry_exhausted = False
        elif etype == "turn_start":
            # A new turn has not produced a final message yet.
            run.result_text = run.result_marker = ""
            run.turns += 1
            self._persist_worker_snapshot(run)
        elif etype == "entry_appended":
            entry = record.get("entry") or {}
            if entry.get("customType") == "pix-turn-changes":
                data = entry.get("data") or {}
                cids: list[str] = []
                if isinstance(data.get("changeIds"), list):
                    cids.extend(str(x).strip() for x in data["changeIds"] if str(x).strip())
                cid = str(data.get("changeId") or "").strip()
                if cid and cid not in cids:
                    cids.append(cid)
                for one_cid in cids:
                    self._record_worker_change_id(run, one_cid)
                self._persist_worker_snapshot(run)
        elif etype in ("tool_call", "tool_execution_start"):
            if etype == "tool_execution_start":
                name = str(record.get("toolName") or "?")
                raw_args = record.get("args") or {}
            else:
                name = str((record.get("call") or {}).get("name") or "?")
                raw_args = (record.get("call") or {}).get("arguments") or {}
            if run.workspace_merge != "isolated" and name in ("edit", "write") and isinstance(raw_args, dict):
                f_path = str(raw_args.get("path") or raw_args.get("file_path") or raw_args.get("file") or "").strip()
                if f_path:
                    self._record_worker_changed_file(run, f_path)
            args = json.dumps(raw_args, ensure_ascii=False)[:80]
            sig = f"{name}:{args}"
            if not run.tool_calls or run.tool_calls[-1].get("sig") != sig:
                run.fail_strikes = 0
            run.tool_calls.append({"sig": sig, "name": name, "at": time.time()})
            del run.tool_calls[:-20]
            run.last_activity = sig
            run.last_progress_at = time.time()
            self._persist_worker_snapshot(run)
        elif etype == "message_end":
            msg = record.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                # Only the newest assistant message can supply text and status.
                run._worker_retry_exhausted = False
                self._apply_worker_message(run, msg)
            changed = self._record_worker_usage(run, record)
            self._persist_worker_snapshot(run, immediate=changed)
        elif etype == "auto_retry_end" and record.get("success") is False:
            run._worker_retry_exhausted = True
            if terminal_stop_status(run.last_stop_reason, run.error) != "aborted":
                run.last_stop_reason = "error"
            run.error = str(record.get("errorMessage") or record.get("error") or "retry exhausted")
        elif etype in ("agent_end", "agent_settled"):
            # Synthesized agent_settled carries no messages; agent_end can supply them.
            self._record_worker_usage(run, record)
            self._apply_worker_snapshot(run, record)
            if etype == "agent_settled":
                self._settle_worker_result(run)
            else:
                self._persist_worker_snapshot(run, immediate=True)

    def _settle_worker_result(self, run: WorkerSpec, exit_code: int | None = None, exit_reason: str = "") -> None:
        run.set_execution_clock(False)
        stop_status = terminal_stop_status(run.last_stop_reason, run.error)
        kind, _ = worker_result_anchor(run)
        if stop_status == "aborted":
            run.status = "aborted"
        elif exit_code is not None and (exit_code != 0 or (not stop_status and not kind
                                                            and run.last_stop_reason != "stop")):
            run.status = "failed"
            run.error = run.error or exit_reason or f"Worker process exited before a final result (code {exit_code})"
        else:
            run.status = terminal_outcome(run.last_stop_reason, run.error, run.result_text, marker=run.result_marker)
        if run.status == "awaiting_answer":
            _, detail = worker_result_anchor(run)
            question = (detail or run.last_activity or "需要人工确认关键细节").strip()[:1000]
            self._clear_worker_admission(run)
            if (copy_cancel := self._workspace_preparing.pop(run.worker_id, None)) is not None:
                copy_cancel.set()
            if run.worker_id in self._workspaces:
                self._merge_pending.pop(run.worker_id, None)
                self._workspaces.pop(run.worker_id, None)
                run.workspace_merge = "retained"
            run.attention_question = question
            run.needs_review = False
            run.report = {"state": "blocked", "summary": f"待确认: {question}", "at": time.time()}
            run.error = ""
            run.last_activity = f"待确认: {question}"
            run._active_tool_calls = {}
            self._set_phase(run, "awaiting_answer")
            self._stop_worker_client(run.worker_id)
            self._persist_worker_snapshot(run, immediate=True)
            self._notify_user(f"❓ Worker [{run.name}] 等待确认: {question}", color="#c9a227", run=run)
            self._notifier("superagent_worker_attention", {
                "workerId": run.worker_id, "batchId": run.batch_id, "name": run.name, "question": question,
            })
            self._notifier("superagent_worker_updated", run_summary(run))
            self._dispatch_queued()
            return
        if run.status == "failed":
            if not (stop_status or run.error or kind == "TASK_BLOCKED"):
                run.error = "Worker settled without a result"
            run.last_activity = run.error = worker_failure_reason(run)
        elif run.status == "aborted":
            run.last_activity = run.error or f"Worker stopped: {run.last_stop_reason}"
        self._finalize_worker_terminal(run)

    def _on_worker_exit(self, run: WorkerSpec, code: int, reason: str) -> None:
        if run.status == "running":
            self._settle_worker_result(run, code, reason)

    @classmethod
    def _verification_floor(cls, run: WorkerSpec, workers: list[WorkerSpec]) -> float:
        return max((w.finished_at for w in workers if w is not run and cls._cwd_overlaps(w.cwd, run.cwd)
                    and (w.plan.get("writePaths") != [] or w.changed_files or w.change_ids)), default=0)

    @staticmethod
    def _missing_verification(run: WorkerSpec, not_before: float = 0.0) -> set[str]:
        observed = {v.get("command") for v in run.verification if v.get("startedAt", 0) >= not_before}
        return set(run.plan.get("acceptance") or []) - observed

    def _queue_verification_repair(self, run: WorkerSpec, missing: set[str]) -> bool:
        if not missing or run.repair_attempts or self._stopping or run.status == "aborted":
            return False
        if self._workers.get(run.worker_id) is not run:
            return False
        self._stop_worker_client(run.worker_id)
        run.repair_attempts = 1
        run.plan["repairChecks"] = sorted(missing)
        run.status = "queued"
        run.last_stop_reason = run.error = run.result_text = ""
        run.result_marker = None
        run.report = {}
        run._worker_retry_exhausted = False
        run.finished_at = run.execution_finished_at = 0
        run.last_activity = "验收未通过，仅重试: " + ", ".join(sorted(missing))
        self._set_phase(run, "queued")
        self._persist_worker_snapshot(run, immediate=True)
        self._notifier("superagent_worker_updated", run_summary(run))
        self._dispatch_queued()
        return True

    def _finalize_worker_terminal(self, run: WorkerSpec, *, workspace_finalized: bool = False,
                                  defer_dispatch: bool = False) -> None:
        """Settle source runs directly; integrate isolated runs before releasing dependencies."""
        if run.phase == "terminal" and run.finished_at:
            return
        run.set_execution_clock(False)
        self._clear_worker_admission(run)
        if (copy_cancel := self._workspace_preparing.pop(run.worker_id, None)) is not None:
            copy_cancel.set()
        missing = self._missing_verification(run)
        kind, detail = worker_result_anchor(run)
        reported_block = run.status == "failed" and kind == "TASK_BLOCKED" and worker_failure_reason(run) == detail
        if not workspace_finalized and missing:
            if (run.status == "done" or (reported_block and run.last_stop_reason == "stop")) and (
                    self._queue_verification_repair(run, missing)):
                return
            if run.status == "done":
                run.last_activity = "验收证据缺失: " + ", ".join(sorted(missing))
        if run.started_at and not run.execution_finished_at:
            run.execution_finished_at = time.time()
        if not workspace_finalized and run.worker_id in self._workspaces:
            if run.status == "done":
                run.status = "running"
                self._stop_worker_client(run.worker_id)
                self._set_phase(run, "merge_pending")
                run.last_activity = "隔离任务已完成，等待合并到源码"
                self._merge_pending[run.worker_id] = run
                self._persist_worker_snapshot(run, immediate=True)
                self._notifier("superagent_worker_updated", run_summary(run))
                self._dispatch_queued()
                return
            self._merge_pending.pop(run.worker_id, None)
            self._workspaces.pop(run.worker_id, None)
            run.workspace_merge = "retained"
            run.last_activity += f"；未写回源码，副本: {run.workspace_path}"
        run.finished_at = time.time()
        run._active_tool_calls = {}
        run.attention_question = ""
        if run.status == "done":
            run.needs_review = True
        else:
            run.needs_review = False
        report_state = ("ready" if run.status == "done" else "failed" if run.status == "failed"
                        else "dropped" if run.status == "aborted" else "waiting")
        report_summary = (worker_completion_summary(run, limit=300) if run.status == "done"
                          else (worker_failure_reason(run) if run.status == "failed" else run.last_activity))
        run.report = {"state": report_state, "summary": str(report_summary or "")[:1000], "at": time.time()}
        self.record_health("worker", run.status == "done", run.error if run.status == "failed" else "")
        self._set_phase(run, "terminal")
        self._stop_worker_client(run.worker_id)
        self._persist_worker_snapshot(run, immediate=True)
        batch_id = run.batch_id
        if run.status == "done":
            summary = worker_completion_summary(run, limit=100)
            self._notify_user(f"✅ Worker [{run.name}] 完成了任务: {summary or '(见详细结果)'}",
                              detail=run.result_text, run=run)
        elif reported_block:
            self._notify_user(f"⚠ Worker [{run.name}] 无法完成任务: {detail}", color="#c9a227", run=run)
        self._notifier("superagent_worker_settled", run_summary(run))
        if batch_id:
            self._check_batch_completion(batch_id)
        if defer_dispatch:
            self._schedule_dispatch()
        else:
            self._dispatch_queued()

    def _check_batch_completion(self, batch_id: str, *, retry: bool = False) -> None:
        batch = self._batches.get(batch_id)
        if (batch is None or not batch.dispatch_closed or batch.summarized
                or (batch.notice and not retry) or self._stopping):
            return
        workers = self._batch_workers.get(batch_id) or []
        if (not workers and not batch.router_outcome) or any(
                w.status in ("running", "queued", "awaiting_answer") for w in workers):
            return
        verified = 0
        required = 0
        for w in workers:
            checks = set(w.plan.get("acceptance") or [])
            if not checks:
                continue
            required += len(checks)
            last_write = self._verification_floor(w, workers)
            missing_checks = self._missing_verification(w, last_write)
            if (not retry and not batch.router_outcome and w.status == "done" and not w.workspace_merge
                    and w.plan.get("writePaths") == [] and not (w.changed_files or w.change_ids)
                    and all(p.status == "done" for p in workers)
                    and self._queue_verification_repair(w, missing_checks)):
                return
            if w.status == "done" and not w.workspace_merge:
                verified += len(checks - missing_checks)
        done = sum(w.status == "done" for w in workers)
        failed = sum(w.status == "failed" for w in workers)
        aborted = sum(w.status == "aborted" for w in workers)
        missing = len(set(batch.worker_ids) - {w.worker_id for w in workers})
        if batch.router_outcome == "aborted" or (workers and aborted == len(workers) and not missing):
            outcome = "aborted"
        elif failed or aborted or missing or batch.router_outcome == "blocked":
            outcome = "partial" if done else "blocked"
        elif (not workers and batch.router_outcome == "direct") or (required and verified == required):
            outcome = "completed"
        else:
            outcome = "unverified"
        batch.finished_at = batch.finished_at or time.time()
        try:
            sf = self._manager_create_summary_session(batch, workers)
            self.record_health("summary", bool(sf), "" if sf else "汇总会话保存失败")
        except Exception as exc:  # noqa: BLE001
            log.warning("superagent batch summary save failed", exc_info=True)
            self.record_health("summary", False, str(exc))
            sf = None
        notice = dict(batch.notice if sf else {}, batchId=batch_id,
                      parentSessionFile=batch.parent_session_file, originToken=batch.origin_token,
                      agentKey=batch.agent_key, cwd=batch.cwd, userGoal=batch.user_goal,
                      sessionFile=sf or "", summaryMessageId=batch_summary_message_id(batch_id) if sf else "",
                      outcome=outcome if sf else "save_failed", workerCount=len(batch.worker_ids),
                      doneCount=done, failedCount=failed + missing, abortedCount=aborted,
                      verifiedCount=verified, requiredChecks=required,
                      elapsedSeconds=max(0, batch.finished_at - batch.created_at))
        batch.summary_session_file = sf or ""
        batch.summarized = bool(sf)
        batch.notice = notice
        batch.notice_dismissed = False
        self._write_board_state_now()
        try:
            self._notifier("superagent_batch_summarized", dict(notice))
        except Exception:  # noqa: BLE001
            log.warning("superagent batch summary notify failed", exc_info=True)

    def _manager_create_summary_session(self, batch: SuperAgentBatch, workers: list[WorkerSpec]) -> str | None:
        """Manager 将本批次全部 Worker 的结果按自然日 (1 天生命周期) 创建或追加至当日汇总会话文件。"""
        from pathlib import Path
        day_str = (batch.day_key or manager_summary_day_key(batch.created_at)).strip()
        batch.day_key = day_str

        batch_change_ids: list[str] = []
        batch_changed_files: list[dict] = []
        for w in workers:
            for cid in (w.change_ids or []):
                if cid and cid not in batch_change_ids:
                    batch_change_ids.append(cid)
            for cf in resolve_worker_changed_files(w):
                self._record_worker_changed_file(w, cf, check_conflict=False)
                batch_changed_files.append(cf)

        report_md = format_manager_summary_markdown(batch, workers)
        evidence_lines = []
        for w in workers:
            for command in w.plan.get("acceptance") or []:
                last_write = self._verification_floor(w, workers)
                observed = (not w.workspace_merge and w.status == "done"
                            and command not in self._missing_verification(w, last_write))
                evidence_lines.append(f"- {w.name}: `{command}` — " + ("exit 0" if observed else "not verified"))
        if evidence_lines:
            report_md += "\n\n### Verification evidence\n" + "\n".join(evidence_lines)
        workspace_lines = []
        for w in workers:
            if w.workspace_path:
                workspace_lines.append(f"- {w.name}：保留副本 `{w.workspace_path}`；{w.error or w.last_activity}")
            elif w.workspace_merge == "applied":
                workspace_lines.append(f"- {w.name}：隔离修改已合并；副本中的测试不计作源码集成验收。")
        if workspace_lines:
            report_md += "\n\n### 隔离副本合并\n" + "\n".join(workspace_lines)
        if batch.router_result:
            report_md += "\n\n---\n\n" + batch.router_result
        message_id = batch_summary_message_id(batch.batch_id)
        base_title = sessions_store.auto_derive_title(batch.user_goal, max_len=32) or (batch.user_goal or "任务")[:24]
        title = f"👑 [汇总 {day_str}] {base_title} [汇总]"
        user_txt = batch.user_goal or "\n".join(w.task for w in workers)

        clean_cwd = sessions_store._resolve_synthesized_cwd(batch.cwd)
        daily_key = (sessions_store.norm_path(clean_cwd), batch.agent_key or "", day_str)
        existing_sf = self._daily_summary_sessions.get(daily_key)
        if existing_sf and not Path(existing_sf).is_file():
            existing_sf = None
        if not existing_sf:
            existing_sf = sessions_store.find_daily_manager_session(
                cwd=batch.cwd,
                day_key=day_str,
                superagent_owner=batch.agent_key,
            )

        reused_session = bool(existing_sf)
        if existing_sf:
            sf = sessions_store.append_synthesized_turn(
                file_path=existing_sf,
                user_text=user_txt,
                assistant_text=report_md,
                model_id="superagent-manager",
                provider="pix",
                change_ids=batch_change_ids,
                mark_superagent=True,
                mark_unread=True,
                superagent_owner=batch.agent_key,
                summary_message_id=message_id,
            )
        else:
            sf = sessions_store.create_synthesized_session(
                cwd=batch.cwd,
                title=title,
                user_text=user_txt,
                assistant_text=report_md,
                superagent_owner=batch.agent_key,
                change_ids=batch_change_ids,
                day_key=day_str,
                reuse_daily=True,
                summary_message_id=message_id,
            )

        if sf:
            self._daily_summary_sessions[daily_key] = sf
            batch.notice = {"title": title, "dayKey": day_str, "reusedSession": reused_session,
                            "changeIds": batch_change_ids, "changedFiles": batch_changed_files}
        return sf

    def _notify_user(self, text: str, color: str = "#98c379", detail: str = "", *, run: WorkerSpec) -> None:
        """Only legacy assignments use chat notices; board batches use board events and result cards."""
        batch = self._batches.get(run.batch_id)
        if batch and (batch.parent_session_file or batch.origin_token):
            return
        try:
            self._notifier("superagent_notice", {
                "text": text,
                "color": color,
                "detail": detail[-3000:],
                "cwd": run.cwd,
                "parentSessionFile": run.parent_session_file,
            })
        except Exception:  # noqa: BLE001
            log.warning("superagent notify failed", exc_info=True)

    # ------------------------------------------------------------ 消息筛选与投递

    def route_message(self, text: str, source: str = "user", target_worker: str = "") -> dict:
        """Router 转来的用户消息: 双道筛选 → 投递目标 Worker。

        返回 {"action": "delivered"|"muted"|"no-worker"|"pending-slow", ...}
        """
        running = [w for w in self._workers.values() if w.status == "running"]
        if target_worker:
            explicit = [w for w in running if w.name == target_worker or w.worker_id == target_worker]
            if explicit:
                return self._deliver_targets(explicit, text)
            return {"action": "no-worker", "reason": "target is not running", "targets": []}
        names = [w.name for w in running]
        ok, reason = fast_path_filter(text, source=source, worker_names=names)
        if not ok:
            return {"action": "muted", "reason": reason}
        if reason == "candidate" and running:
            # 第二道语义层: 交给 Analyzer LLM 判断 (异步, 结果经 _apply_slow_path)
            self._async_slow_path(text, running)
            return {"action": "pending-slow", "reason": "candidate"}
        if not running:
            return {"action": "no-worker"}
        # priority/mentioned: 直接投递 (mentioned → 指定 worker; priority → 全部)
        targets = self._resolve_targets(text, running, reason)
        return self._deliver_targets(targets, text)

    def _deliver_targets(self, targets: list[WorkerSpec], text: str) -> dict:
        submitted = [w for w in targets if self.deliver_to_worker(w, text)]
        accepted = [w.name for w in submitted if w.last_delivery_status == "accepted"]
        pending = [w.name for w in submitted if w.last_delivery_status == "pending"]
        return {"action": "pending-delivery" if pending else ("delivered" if accepted else "delivery-failed"),
                "targets": [w.name for w in submitted], "acceptedTargets": accepted,
                "pendingTargets": pending}

    def _resolve_targets(self, text: str, running: list[WorkerSpec], reason: str) -> list[WorkerSpec]:
        low = text.lower()
        named = [w for w in running if w.name.lower() in low or f"@{w.name}" in low]
        if named:
            return named
        return running  # priority 信号广播给全部运行中 Worker

    def _trim_outbox(self, keep: int = 60) -> None:
        if len(self._outbox) <= keep:
            return
        items = sorted(self._outbox.values(),
                       key=lambda item: (item.get("status") != "pending", -float(item.get("createdAt") or 0.0)))
        self._outbox = {str(item["id"]): item for item in items[:keep]}

    def _persist_outbox(self) -> None:
        self._write_board_state_now()

    def _ensure_outbox_timer(self) -> None:
        if self._paused:
            return
        if not any(item.get("status") == "pending" for item in self._outbox.values()):
            if self._outbox_timer is not None and self._outbox_timer.isActive():
                self._outbox_timer.stop()
            return
        if self._outbox_timer is None:
            self._outbox_timer = Timer()
            self._outbox_timer.setInterval(2000)
            self._outbox_timer.timeout.connect(self._flush_outbox)
        if not self._outbox_timer.isActive():
            self._outbox_timer.start()

    def _flush_outbox(self) -> None:
        if self._paused:
            return
        now = time.time()
        attempted = False
        for item in list(self._outbox.values()):
            if item.get("status") != "pending" or float(item.get("nextAt") or 0.0) > now:
                continue
            attempted = True
            self._attempt_delivery(item)
        if not any(item.get("status") == "pending" for item in self._outbox.values()):
            if self._outbox_timer is not None and self._outbox_timer.isActive():
                self._outbox_timer.stop()
        if attempted:
            self._persist_outbox()

    def _attempt_delivery(self, item: dict, on_done: Callable[[bool, Any, str | None], None] | None = None) -> bool:
        """Attempt one outbox item; failures stay pending with bounded backoff."""
        run = self._workers.get(str(item.get("workerId") or ""))
        now = time.time()
        client = self._clients.get(run.worker_id) if run is not None else None
        if (run is None or run.status != "running" or client is None or not client.is_running()):
            item.update(status="failed", lastError="Worker is not running", lastAt=now)
            self.record_health("delivery", False, str(item.get("lastError") or ""))
            return False
        item["attempts"] = int(item.get("attempts") or 0) + 1
        item["lastAt"] = now
        run.last_delivery_at = now
        self._delivery_seq += 1
        token = self._delivery_seq
        self._delivery_tokens[run.worker_id] = token
        run.last_delivery_status = "pending"
        run.last_delivery_error = ""
        accepted = True

        def done(ok: bool, data: Any, error: str | None) -> None:
            nonlocal accepted
            accepted = bool(ok)
            if (self._workers.get(run.worker_id) is run
                    and self._delivery_tokens.get(run.worker_id) == token
                    and self._clients.get(run.worker_id) is client):
                run.last_delivery_status = "accepted" if ok else "rejected"
                run.last_delivery_error = str(error or "")[:500]
                self._persist_worker_snapshot(run)
                self._notifier("superagent_worker_updated", run_summary(run))
            if ok:
                item.update(status="sent", lastError="", lastAt=time.time())
                self.record_health("delivery", True)
            else:
                item["lastError"] = str(error or "delivery failed")[:500]
                item["lastAt"] = time.time()
                if int(item.get("attempts") or 0) >= 6:
                    item["status"] = "failed"
                    self.record_health("delivery", False, item["lastError"])
                else:
                    item["status"] = "pending"
                    delay = min(30.0, 2.0 ** max(1, int(item.get("attempts") or 1)))
                    item["nextAt"] = time.time() + delay
                    self._ensure_outbox_timer()
            self._persist_outbox()
            if on_done is not None:
                on_done(bool(ok), data, error)

        try:
            rid = client.prompt(str(item.get("text") or ""), on_done=done,
                                streaming_behavior="steer", timeout_ms=15000)
            if not rid:
                done(False, None, "prompt not sent")
            self._persist_worker_snapshot(run)
            self._persist_outbox()
            return bool(rid) and accepted
        except Exception as exc:  # noqa: BLE001
            done(False, None, str(exc))
            return False

    def deliver_to_worker(self, run: WorkerSpec, text: str,
                          on_done: Callable[[bool, Any, str | None], None] | None = None) -> bool:
        """Queue an input in the persisted outbox, then attempt it immediately unless paused.

        A command id is not an acknowledgement. Persisted pending/sent/failed states and retries
        replace the old fire-and-forget prompt so a reconnect or restart does not lose a reply.
        """
        value = str(text or "")[:12000]
        if not value:
            return False
        self._outbox_seq += 1
        item = {
            "id": f"dlv-{self._outbox_seq}",
            "workerId": run.worker_id,
            "text": value,
            "status": "pending",
            "attempts": 0,
            "nextAt": 0.0,
            "createdAt": time.time(),
            "lastAt": 0.0,
            "lastError": "",
        }
        self._outbox[str(item["id"])] = item
        self._trim_outbox()
        if self._paused:
            run.last_delivery_at = time.time()
            run.last_delivery_status = "pending"
            run.last_delivery_error = ""
            self._persist_worker_snapshot(run)
            self._persist_outbox()
            return True
        self._attempt_delivery(item, on_done)
        if item.get("status") == "pending":
            self._ensure_outbox_timer()
        self._persist_outbox()
        # The outbox owns retries: a transport failure is queued, not dropped.
        return item.get("status") in ("pending", "sent")

    # ------------------------------------------------------------ 第二道: 语义层 (异步 Analyzer 调用)

    def _async_slow_path(self, text: str, running: list[WorkerSpec]) -> None:
        """候选事件 → Analyzer LLM 判断 (不阻塞主线程)。"""
        import threading
        summaries = [f"{w.name}: {w.task[:60]} (状态 {w.status})" for w in running]
        identities = [(w.worker_id, w.started_at) for w in running]

        def _run():
            try:
                import model_capabilities
                cands = [a for a in (model_capabilities.resolve_modality_analyzer_candidates("image") or [])
                         if all(ord(ch) < 128 for ch in str(a.get("apiKey") or ""))
                         and str(a.get("apiKey") or "").strip()]
                role_manager = config_store.get_superagent_role_models().get("manager")
                if role_manager:
                    for candidate in model_capabilities.list_available_analyzer_models(None):
                        if ((str(candidate.get("provider") or ""), str(candidate.get("id") or ""))
                                == (role_manager.get("provider"), role_manager.get("id"))
                                and str(candidate.get("apiKey") or "").strip()):
                            cands = [candidate]
                            break
                if not cands:
                    return
                judge_prompt = slow_path_judge_prompt(text, summaries)
                manager_extra = config_store.get_superagent_prompt("manager")
                if manager_extra:
                    judge_prompt += "\n\n团队补充筛选要求：\n" + manager_extra
                verdict_raw = model_capabilities._call_analyzer_endpoint(
                    cands[0], judge_prompt, [],
                    max_tokens=10, timeout=20, purpose="worker")
                route = parse_slow_path_verdict(verdict_raw)
                if route:
                    self._slow_path_ready.emit(text, identities)
            except Exception:  # noqa: BLE001 — 语义层失败静默 (宁可不扰民)
                log.warning("slow path judge failed", exc_info=True)

        threading.Thread(target=_run, daemon=True, name="pix-superagent-slowpath").start()

    def _deliver_after_slow_path(self, text: str, identities: list[tuple[str, float]]) -> None:
        still_running = [self._workers[wid] for wid, started_at in identities
                         if wid in self._workers and self._workers[wid].status == "running"
                         and self._workers[wid].started_at == started_at]

        for w in self._resolve_targets(text, still_running, "priority"):
            def delivered(ok: bool, _data: Any, _error: str | None,
                          run: WorkerSpec = w, started_at: float = w.started_at) -> None:
                if ok and self._workers.get(run.worker_id) is run and run.started_at == started_at:
                    self._notify_user(f"📨 消息已转达 Worker: {text[:60]}", color="#8a93a2", run=run)

            self.deliver_to_worker(w, text, on_done=delivered)

    # ------------------------------------------------------------ Manager 查岗

    def _ensure_manager_timer(self) -> None:
        if self._manager_timer is None:
            self._manager_timer = Timer()
            self._manager_timer.setInterval(MANAGER_INTERVAL_MS)
            self._manager_timer.timeout.connect(self.manager_patrol)
        if not self._manager_timer.isActive():
            self._manager_timer.start()

    def _inspect_worker_rpc(self, w: WorkerSpec, *, emit_report: bool = True) -> bool:
        client = self._clients.get(w.worker_id)
        if client is None or not client.is_running() or not hasattr(client, "get_state"):
            return False
        started_at = w.started_at
        w._last_inspection_at = time.time()

        def inspected(ok: bool, _data: Any, error: str | None) -> None:
            if (not emit_report or self._clients.get(w.worker_id) is not client
                    or w.status != "running" or w.started_at != started_at):
                return
            detail = "RPC responsive" if ok else f"RPC inspection failed: {error or 'unknown'}"
            self._notifier("superagent_manager_report", {
                "interventions": [f"{w.name}: {w.phase}; {detail}"], "checked": 1})

        try:
            client.get_state(on_done=inspected)
        except Exception as exc:  # noqa: BLE001
            inspected(False, None, str(exc))
        return True

    def _patrol_single(self, w: WorkerSpec) -> str | None:
        """检查单个运行中 Worker: 发现打转/跑偏时介入矫正或标记失败。"""
        # Legitimate local waits, tools, approvals and backoff cannot justify a kill.
        if (getattr(w, "_active_tool_calls", None) or getattr(w, "_quota_waits", None)
                or w.phase in ("preparing_workspace", "merge_pending", "merging", "executing_tool",
                               "awaiting_approval", "retrying", "waiting_request_quota")):
            return None
        now = time.time()
        resumed = getattr(w, "_quota_resumed_at", 0.0)
        if w.phase == "waiting_model" and w.last_progress_at < resumed and now - resumed < 8 * 60:
            return None  # Stale tool history says nothing about the newly admitted request.
        spinning, why1 = detect_spinning(w, TOOL_SIG_WINDOW)
        keywords = sanitize_task_keywords(w.task)
        drifting, why2 = detect_drifting(w, keywords)
        if not (spinning or drifting):
            quiet_since = max(w.last_event_at, w.last_progress_at, w.started_at)
            if (now - quiet_since > 600 and now - getattr(w, "_last_inspection_at", 0.0) > 300
                    and self._inspect_worker_rpc(w)):
                return f"{w.name}: quiet {w.phase}; inspecting RPC (not terminated)"
            return None
        why = why1 or why2
        w.fail_strikes += 1
        idle_min = (now - max(w.last_progress_at, resumed)) / 60
        if w.fail_strikes >= 2 and idle_min > 8:
            w.status = "failed"
            self._notify_user(f"⚠ Worker [{w.name}] 多轮无实质进展, 已标记失败 ({why})",
                              color="#c9a227", run=w)
            self._finalize_worker_terminal(w)
            return f"{w.name}: {why} (已终止标记失败)"
        nudge = (f"[Manager 查岗] 检测到你可能{('原地打转: ' + why1) if spinning else ('偏离任务: ' + why2)}。"
                 f"请重新审视任务目标「{w.task[:80]}」, 换一种方法推进; "
                 "如果任务确实无法完成, 在最终回复最后一行单独输出 TASK_BLOCKED: <当前原因>。")
        submitted = self.deliver_to_worker(w, nudge)
        outcome = {"pending": "矫正待确认", "accepted": "已介入", "rejected": "矫正投递失败"}
        return f"{w.name}: {why} ({outcome.get(w.last_delivery_status) if submitted else '矫正投递失败'})"

    def inspect_worker(self, worker_id: str, *, emit_report: bool = True) -> dict:
        """手动立即查岗指定 Worker；调用方直接显示结论时可不广播。"""
        w = self._workers.get(worker_id)
        if w is None:
            return {"ok": False, "summary": f"未找到 Worker {worker_id}"}
        if w.status != "running":
            summary = f"{w.name}: 当前状态 [{w.status}] ({w.turns} 回合)"
        else:
            idle_s = max(0, int(time.time() - w.last_progress_at))
            act = (w.last_activity or "等待工具调用")[:48]
            phase = "等待请求配额" if w.phase == "waiting_request_quota" else w.phase
            summary = f"{w.name}: 当前阶段 [{phase}] ({w.turns} 回合, 最近动作 {act}, {idle_s}s前)"
            self._inspect_worker_rpc(w, emit_report=emit_report)
        if emit_report:
            self._notifier("superagent_manager_report", {"interventions": [summary], "checked": 1})
        return {"ok": True, "summary": summary, "intervened": False}

    def manager_patrol(self) -> None:
        """Manager 查岗: 程序层检测 (打转/跑偏) → 介入矫正。"""
        running = [w for w in self._workers.values() if w.status == "running" and w.worker_id in self._clients]
        if not running:
            if self._manager_timer is not None:
                self._manager_timer.stop()
            return
        interventions = []
        for w in running:
            res = self._patrol_single(w)
            if res:
                interventions.append(res)
        if interventions:
            self._notifier("superagent_manager_report",
                           {"interventions": interventions, "checked": len(running)})

    def followup_worker(self, worker_id: str, message: str) -> dict:
        """原地追问/返工或回复待确认 Worker：运行中走实时 steer，非运行中复用上下文重新排队续跑。"""
        text = str(message or "").strip()
        if not text or len(text) > 10000:
            return {"ok": False, "errorCode": "invalid_message", "error": "追问内容不能为空或超过 10000 字符"}
        run = self._workers.get(worker_id)
        if run is None:
            return {"ok": False, "errorCode": "worker_not_found", "error": "未找到 Worker"}
        if run.status == "queued":
            return {"ok": False, "errorCode": "worker_queued", "error": "Worker 尚在排队等待启动，请稍候"}
        if run.status == "running" and worker_id in self._clients:
            delivered = self.deliver_to_worker(run, text)
            if delivered:
                mode = "queued_paused" if self._paused else "steer"
                run.last_activity = (f"已排队，恢复后发送: {text[:80]}" if self._paused
                                     else f"已注入追问: {text[:80]}")
                self._persist_worker_snapshot(run, immediate=True)
                self._notifier("superagent_worker_updated", run_summary(run))
                return {"ok": True, "mode": mode, "worker": run_summary(run)}
            return {"ok": False, "errorCode": "deliver_failed", "error": "无法向运行中的 Worker 投递追问"}

        # Archive prior round summary and queue an in-place follow-up run (lightweight Ticket iteration).
        prev_status = run.status
        prev_question = run.attention_question
        prev_summary = (run.result_text or run.error or run.last_activity or "")[-1400:]
        run.history_runs.append({
            "round": run.followup_rounds + 1,
            "status": prev_status,
            "question": prev_question[:300],
            "summary": prev_summary[-600:],
            "finishedAt": run.finished_at or time.time(),
        })
        run.history_runs = run.history_runs[-5:]
        run.followup_rounds += 1
        run.plan = {
            **run.plan,
            "humanPriority": True,
            "followupContext": {
                "previousStatus": prev_status,
                "previousQuestion": prev_question[:600],
                "previousSummary": prev_summary,
                "message": text[:6000],
            },
        }
        run.status = "queued"
        run.interrupted = False
        run.attention_question = ""
        run.needs_review = False
        run.report = {}
        run.error = ""
        run.last_stop_reason = ""
        run.result_text = ""
        run.result_marker = None
        run.finished_at = 0.0
        run.execution_finished_at = 0.0
        run.repair_attempts = 0
        run._worker_retry_exhausted = False
        run.last_activity = (
            f"已回复确认，继续执行: {text[:80]}" if prev_status == "awaiting_answer"
            else f"原地追问/返工: {text[:80]}"
        )
        self._set_phase(run, "queued")
        batch = self._batches.get(run.batch_id) if run.batch_id else None
        if batch is not None and (batch.summarized or batch.notice):
            batch.summarized = False
            batch.notice = {}
            batch.finished_at = 0.0
            batch.dispatch_closed = True
        self._persist_worker_snapshot(run, immediate=True)
        self._notifier("superagent_worker_updated", run_summary(run))
        self._dispatch_queued()
        return {"ok": True, "mode": "requeue", "worker": run_summary(run)}

    def acknowledge_worker_review(self, worker_id: str) -> dict:
        """将已完成 Worker 标记为已审阅确认。"""
        run = self._workers.get(worker_id)
        if run is None:
            return {"ok": False, "errorCode": "worker_not_found", "error": "未找到 Worker"}
        if run.needs_review:
            run.needs_review = False
            self._persist_worker_snapshot(run, immediate=True)
            self._notifier("superagent_worker_updated", run_summary(run))
        return {"ok": True, "worker": run_summary(run)}

    # ------------------------------------------------------------ 终止

    def abort_worker(self, worker_id: str) -> bool:
        """终止单个 Worker (看板「终止」按钮): 停止进程并将 status='aborted' 持久化写盘。"""
        run = self._workers.get(worker_id)
        if run is None or run.status not in ("running", "queued", "awaiting_answer"):
            return False
        if self._merge_job is not None and self._merge_job[0] is run:
            self._merge_job[1].set()
            return True
        run.status = "aborted"  # Cancel queued work before any callback can dispatch it.
        run.last_activity = "已手动终止"
        self._finalize_worker_terminal(run, defer_dispatch=True)
        return True

    def remove_worker(self, worker_id: str) -> bool:
        """从看板与控制目录彻底移除指定 Worker 卡片与快照。"""
        wid = (worker_id or "").strip()
        if not wid:
            return False
        run = self._workers.get(wid)
        if run is not None and run.status in ("running", "queued"):
            self.abort_worker(wid)
            if run.status == "running":
                return False  # A cancelled merge is still rolling back.
        if run is not None and self._protected_batch(run):
            return False
        self._stop_worker_client(wid)
        removed = self._workers.pop(wid, None) is not None
        self._off_board_workers.discard(wid)
        self._dirty_workers.discard(wid)
        self._last_persist_ts.pop(wid, None)
        p = ctrl_dir() / f"worker-{wid}.json"
        if p.exists():
            try:
                p.unlink(missing_ok=True)
                removed = True
            except OSError:
                pass
        self._write_board_state_now()
        return removed

    def clear_finished_workers(self) -> int:
        """一键清理全部已完成/受阻/已中止 (status != 'running') 的历史 Worker 卡片与快照。"""
        finished_ids = [
            wid for wid, w in list(self._workers.items())
            if w.status not in ("running", "queued") and not self._protected_batch(w)
        ]
        for wid in finished_ids:
            self._workers.pop(wid, None)
            self._dirty_workers.discard(wid)
            self._last_persist_ts.pop(wid, None)
            try:
                (ctrl_dir() / f"worker-{wid}.json").unlink(missing_ok=True)
            except OSError:
                pass
        if finished_ids:
            self._write_board_state_now()
        return len(finished_ids)

    def kill_all(self) -> int:
        if self._stopping:
            return 0
        self._stopping = True
        self.cancel_workspace_jobs()
        self._merge_pending.clear()
        self._workspaces.clear()
        n = 0
        try:
            # Mark ALL queued/running specs before stopping clients (stop can emit exit).
            for run in list(self._workers.values()):
                if run.status in ("running", "queued"):
                    run.status = "aborted"
                    run.finished_at = time.time()
                    self._clear_worker_admission(run)
                    self._set_phase(run, "terminal")
                    self._write_snapshot_now(run, write_board=False)
                    n += 1
            for wid in list(self._clients):
                self._stop_worker_client(wid)
            self._workers.clear()
            self._dirty_workers.clear()
            self._delivery_tokens.clear()
            self._write_board_state_now()
            if self._flush_timer is not None:
                self._flush_timer.stop()
            if self._manager_timer is not None:
                self._manager_timer.stop()
                self._manager_timer = None
        finally:
            self._stopping = False
        return n


def run_summary(run: WorkerSpec) -> dict:
    return {"workerId": run.worker_id, "name": run.name, "task": run.task,
            "status": run.status, "turns": run.turns, "cwd": run.cwd,
            "phase": run.phase, "phaseStartedAt": run.phase_started_at,
            "lastEventAt": run.last_event_at, "lastEventType": run.last_event_type,
            "lastProgressAt": run.last_progress_at, "lastActivity": run.last_activity,
            "startedAt": run.started_at, "batchId": run.batch_id, "stage": run.plan.get("stage"),
            "lastDeliveryAt": run.last_delivery_at,
            "lastDeliveryStatus": run.last_delivery_status,
            "lastDeliveryError": run.last_delivery_error,
            "lastStopReason": run.last_stop_reason, "error": run.error,
            "workspacePath": run.workspace_path, "workspaceMerge": run.workspace_merge,
            "changeIds": list(run.change_ids),
            "changedFiles": list(run.changed_files),
            "attentionQuestion": run.attention_question,
            "needsReview": run.needs_review,
            "followupRounds": run.followup_rounds,
            "result": (run.result_text or "")[-3000:]}
