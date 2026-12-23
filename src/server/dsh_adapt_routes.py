"""Background job routes for live AI DSH->TSX plugin adaptation progress."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging
import re
import threading
import time
from typing import Any
import uuid

from aiohttp import web

import dsh_web_plugins

log = logging.getLogger(__name__)

_MAX_HISTORY = 24
_MAX_CONCURRENT = 3
_MAX_STEPS = 64
_JOB_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
_NO_STORE = {"Cache-Control": "no-store"}


def _str_field(body: dict[str, Any], key: str, limit: int) -> str:
    val = body.get(key)
    if val is None:
        return ""
    if not isinstance(val, str) or len(val) > limit or "\x00" in val:
        raise ValueError(f"字段 {key} 格式无效或超出长度限制")
    return val


class DshAdaptJobManager:
    """Thread-safe bounded manager for async AI plugin adaptation jobs."""

    def __init__(self, *, max_history: int = _MAX_HISTORY, max_concurrent: int = _MAX_CONCURRENT) -> None:
        self._max_history = max_history
        self._max_concurrent = max_concurrent
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._tasks: set[asyncio.Task[Any]] = set()

    def _prune_locked(self) -> None:
        while len(self._jobs) >= self._max_history:
            evict_id = next(
                (jid for jid, job in self._jobs.items() if job["status"] != "running"),
                None,
            )
            if evict_id is None:
                break
            self._jobs.pop(evict_id, None)

    def _append_step_locked(self, job: dict[str, Any], stage: str, message: str, detail: str = "") -> None:
        step: dict[str, Any] = {
            "ts": int(time.time() * 1000),
            "stage": stage,
            "message": message,
        }
        if detail:
            step["detail"] = detail[:1000]
        steps = job["steps"]
        if len(steps) >= _MAX_STEPS:
            del steps[0]
        steps.append(step)

    def start_job(
        self,
        *,
        source_input: str,
        preferred_model: tuple[str, str] | None = None,
        allow_online: bool = True,
        extra_instructions: str = "",
        expected_integrity: str | None = None,
        user_spec: bool = False,
    ) -> str:
        job_id = uuid.uuid4().hex[:16]
        now = time.monotonic()
        cancel_event = threading.Event()
        job: dict[str, Any] = {
            "id": job_id,
            "status": "running",
            "stage": "evidence",
            "model": f"{preferred_model[0]}/{preferred_model[1]}" if preferred_model else "",
            "evidence_summary": "",
            "started_at": now,
            "finished_at": None,
            "cancel_event": cancel_event,
            "steps": [],
            "result": None,
            "error": None,
        }
        with self._lock:
            running = sum(1 for item in self._jobs.values() if item["status"] == "running")
            if running >= self._max_concurrent:
                raise RuntimeError(f"当前已有 {self._max_concurrent} 个 AI 改造任务运行中，请稍候再试")
            self._prune_locked()
            self._append_step_locked(job, "evidence", "已启动 AI 插件改造任务，准备收集与核验资料…")
            self._jobs[job_id] = job

        def on_progress(event: dict[str, Any]) -> None:
            stage = str(event.get("stage") or "").strip() or "generate"
            message = str(event.get("message") or "").strip()
            detail = str(event.get("detail") or "").strip()
            with self._lock:
                cur = self._jobs.get(job_id)
                if cur is None:
                    return
                if cur["status"] == "cancelled" and stage != "cancelled":
                    return
                if cur["status"] == "running":
                    cur["stage"] = stage
                if isinstance(event.get("model"), str) and event["model"]:
                    cur["model"] = event["model"]
                if isinstance(event.get("evidence_summary"), str) and event["evidence_summary"]:
                    cur["evidence_summary"] = event["evidence_summary"]
                if message:
                    last = cur["steps"][-1] if cur["steps"] else None
                    if not (last and last.get("stage") == stage and last.get("message") == message):
                        self._append_step_locked(cur, stage, message, detail)

        def cancel_check() -> bool:
            return cancel_event.is_set()

        def worker() -> None:
            try:
                res = dsh_web_plugins.adapt_dsh_to_tsx_plugin(
                    source_input,
                    preferred_model=preferred_model,
                    allow_online=allow_online,
                    extra_instructions=extra_instructions,
                    expected_integrity=expected_integrity,
                    user_spec=user_spec,
                    on_progress=on_progress,
                    cancel_check=cancel_check,
                )
            except dsh_web_plugins.AdaptationCancelled:
                with self._lock:
                    cur = self._jobs.get(job_id)
                    if cur is not None:
                        cur["status"] = "cancelled"
                        cur["stage"] = "cancelled"
                        if cur["finished_at"] is None:
                            cur["finished_at"] = time.monotonic()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    cur = self._jobs.get(job_id)
                    if cur is not None:
                        if cancel_event.is_set() or cur["status"] == "cancelled":
                            cur["status"] = "cancelled"
                            cur["stage"] = "cancelled"
                        else:
                            cur["status"] = "error"
                            cur["stage"] = "error"
                            cur["error"] = str(exc)
                            last = cur["steps"][-1] if cur["steps"] else None
                            if not (last and last.get("stage") == "error"):
                                self._append_step_locked(cur, "error", f"AI 改造失败：{exc}")
                        if cur["finished_at"] is None:
                            cur["finished_at"] = time.monotonic()
            else:
                with self._lock:
                    cur = self._jobs.get(job_id)
                    if cur is not None:
                        if cancel_event.is_set() or cur["status"] == "cancelled":
                            cur["status"] = "cancelled"
                            cur["stage"] = "cancelled"
                            if cur["finished_at"] is None:
                                cur["finished_at"] = time.monotonic()
                        else:
                            cur["status"] = "done"
                            cur["stage"] = "done"
                            cur["model"] = str(res.get("model") or cur["model"])
                            cur["evidence_summary"] = str(res.get("evidence_summary") or cur["evidence_summary"])
                            cur["result"] = res
                            cur["finished_at"] = time.monotonic()

        task = asyncio.create_task(asyncio.to_thread(worker))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job_id

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        if not _JOB_ID_RE.fullmatch(job_id or ""):
            return None
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            end_ts = job["finished_at"] if job["finished_at"] is not None else time.monotonic()
            elapsed_ms = max(0, int((end_ts - job["started_at"]) * 1000))
            payload: dict[str, Any] = {
                "ok": True,
                "id": job["id"],
                "status": job["status"],
                "stage": job["stage"],
                "model": job["model"],
                "evidence_summary": job["evidence_summary"],
                "elapsed_ms": elapsed_ms,
                "steps": [dict(s) for s in job["steps"]],
            }
            if job["result"] is not None:
                payload["result"] = job["result"]
            if job["error"] is not None:
                payload["error"] = job["error"]
            return payload

    def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        if not _JOB_ID_RE.fullmatch(job_id or ""):
            return None
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job["cancel_event"].set()
            if job["status"] == "running":
                job["status"] = "cancelled"
                job["stage"] = "cancelled"
                job["finished_at"] = time.monotonic()
                self._append_step_locked(job, "cancelled", "已取消改造任务")
            return {"ok": True, "id": job["id"], "status": job["status"]}

    async def shutdown(self) -> None:
        with self._lock:
            for job in self._jobs.values():
                job["cancel_event"].set()
        tasks = list(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def register_dsh_adapt_routes(app: web.Application) -> DshAdaptJobManager:
    """Register live AI DSH->TSX adaptation job routes on the aiohttp app."""
    manager = DshAdaptJobManager()

    async def api_adapt_start(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError("请求体必须是 JSON 对象")
            reference = _str_field(body, "reference", 1024).strip()
            source = _str_field(body, "source", 18000).strip()
            integrity = _str_field(body, "integrity", 96).strip()
            extra = _str_field(body, "extra_instructions", 4000).strip()
            provider = _str_field(body, "provider", 160).strip()
            model = _str_field(body, "model", 160).strip()
            source_input = reference or source
            if not source_input:
                raise ValueError("请输入 DSH 包名/命令，或粘贴插件描述/源码")
            preferred = (provider, model) if provider and model else None
            allow_online = True if reference else bool(body.get("allow_online", True))
            user_spec = False if reference else bool(body.get("user_spec", False))
            job_id = manager.start_job(
                source_input=source_input,
                preferred_model=preferred,
                allow_online=allow_online,
                extra_instructions=extra,
                expected_integrity=integrity or None,
                user_spec=user_spec,
            )
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)
        except RuntimeError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=429, headers=_NO_STORE)
        return web.json_response({"ok": True, "job_id": job_id}, headers=_NO_STORE)

    async def api_adapt_job(req: web.Request) -> web.Response:
        job_id = req.match_info["id"]
        snap = manager.get_job(job_id)
        if snap is None:
            return web.json_response({"ok": False, "error": "未找到该改造任务"}, status=404, headers=_NO_STORE)
        return web.json_response(snap, headers=_NO_STORE)

    async def api_adapt_cancel(req: web.Request) -> web.Response:
        job_id = req.match_info["id"]
        res = manager.cancel_job(job_id)
        if res is None:
            return web.json_response({"ok": False, "error": "未找到该改造任务"}, status=404, headers=_NO_STORE)
        return web.json_response(res, headers=_NO_STORE)

    async def _on_cleanup(_app: web.Application) -> None:
        await manager.shutdown()

    app.on_cleanup.append(_on_cleanup)
    app.router.add_post("/api/plugins/dsh/adapt/start", api_adapt_start)
    app.router.add_get("/api/plugins/dsh/adapt/jobs/{id}", api_adapt_job)
    app.router.add_post("/api/plugins/dsh/adapt/jobs/{id}/cancel", api_adapt_cancel)
    return manager
