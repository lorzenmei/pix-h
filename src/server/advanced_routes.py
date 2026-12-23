"""Advanced preferences and bounded, on-demand diagnostics for headless Pix."""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
import copy
import heapq
from itertools import islice
import json
import math
import os
from pathlib import Path
import re
import stat
import time

from aiohttp import web

import config_store
import sessions_store
from request_coordinator import request_coordinator_snapshot, refresh_request_coordinator_settings


_BOOL_KEYS = {
    "lite_system_prompt": (config_store.get_lite_system_prompt, config_store.set_lite_system_prompt),
    "mcp_enabled": (config_store.get_mcp_enabled, config_store.set_mcp_enabled),
    "sensitive_filter_enabled": (config_store.get_sensitive_filter_enabled, config_store.set_sensitive_filter_enabled),
    "superagent_enabled": (config_store.get_superagent_enabled, config_store.set_superagent_enabled),
    "subagents_enabled": (config_store.get_subagents_enabled, config_store.set_subagents_enabled),
}
_CHOICES = {
    "codemode": (("off", "on", "only"), config_store.get_codemode_mode, config_store.set_codemode_mode),
    "subagent_max_agents": ((2, 4, 6, 8, 12, 16), config_store.get_subagent_max_agents, config_store.set_subagent_max_agents),
    "subagent_max_depth": ((1, 2, 3, 4), config_store.get_subagent_max_depth, config_store.set_subagent_max_depth),
    "subagent_max_turns": ((30, 60, 100, 200, 0), config_store.get_subagent_max_turns, config_store.set_subagent_max_turns),
    "subagent_idle_ttl_minutes": ((5, 10, 30, 60, 0), config_store.get_subagent_idle_ttl_minutes, config_store.set_subagent_idle_ttl_minutes),
}
_RESOURCE_BOUNDS = {**config_store.EXECUTION_RESOURCE_BOUNDS,
                    "superagent_max_workers": config_store.SUPERAGENT_MAX_WORKERS_BOUNDS}
_FRACTIONAL = {"retry_base_seconds", "retry_max_seconds"}
_WORKER_LIMIT_HANDLER = web.AppKey("advanced_worker_limit", Callable)
_SUBAGENT_ID = re.compile(r"(?:sub_[a-zA-Z0-9_-]{1,128}|sa-[0-9a-f]{6,12})\Z")
_SUBAGENT_OUTPUT_PREVIEW = 16_000
_SUBAGENT_OUTPUT_CAP = 256 * 1024
_SUBAGENT_ACTIVE = {"running", "starting", "queued", "pending"}
_SUBAGENT_RECENT = 10
_SUBAGENT_ARCHIVE_AGE_MS = 24 * 60 * 60 * 1000
_SAFE_TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,96}\Z")
_REPORTS: OrderedDict[str, _TaskReport] = OrderedDict()
_TITLES: set[asyncio.Task] = set()


def _settings() -> dict:
    return {**{key: getter() for key, (getter, _) in _BOOL_KEYS.items()},
            **{key: getter() for key, (_, getter, _) in _CHOICES.items()},
            "title_local_only": not config_store.get_title_llm_enabled()}


def _set_preference(key: str, value: object) -> None:
    if type(value) is bool:
        if key == "title_local_only":
            config_store.set_title_llm_enabled(not value)
            return
        if key in _BOOL_KEYS:
            _BOOL_KEYS[key][1](value)
            if key == "subagents_enabled":
                try:
                    import plugin_runtime
                    plugin_runtime.sync_subagent_mcp_registration(value)
                except Exception:
                    pass
            return
    if key in _CHOICES:
        choices, _, setter = _CHOICES[key]
        if type(value) is type(choices[0]) and value in choices:
            setter(value)
            return
    raise web.HTTPBadRequest(text="Invalid advanced preference")


def _resource_snapshot() -> dict:
    coordinator = request_coordinator_snapshot()
    return {
        "settings": {**config_store.get_execution_resource_settings(),
                     "superagent_max_workers": config_store.get_superagent_max_workers()},
        "bounds": _RESOURCE_BOUNDS,
        "coordinator": {key: coordinator[key] for key in
                        ("broker_running", "active", "queued", "background_active")},
    }


def _valid_resource(key: str, value: object) -> bool:
    bounds = _RESOURCE_BOUNDS.get(key)
    numeric = type(value) is int or (key in _FRACTIONAL and type(value) is float and math.isfinite(value))
    return bool(bounds and numeric and bounds[0] <= value <= bounds[1])


def bind_worker_limit(app: web.Application, set_limit: Callable[[int], None]) -> None:
    """Receive future-worker admission changes without constructing a runtime."""
    app[_WORKER_LIMIT_HANDLER] = set_limit


def _session_key(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096 or "\0" in value:
        return ""
    try:
        path = Path(value)
        if not path.is_absolute() or path.suffix.lower() != ".jsonl":
            return ""
        path = path.resolve()
        if not path.is_relative_to(sessions_store._sessions_root().resolve()):
            return ""
        return os.path.normcase(str(path))
    except (ValueError, OSError, RuntimeError):
        return ""


def _read_json(path: Path, limit: int) -> dict:
    try:
        if not _regular(path, directory=False):
            return {}
        with path.open("rb") as f:
            raw = f.read(limit + 1)
        item = json.loads(raw) if len(raw) <= limit else None
        return item if isinstance(item, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _natural(value: object) -> int:
    return min(value, 9_007_199_254_740_991) if type(value) is int and value >= 0 else 0


def _regular(path: Path, *, directory: bool) -> bool:
    try:
        info = path.lstat()
        reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return not reparse and (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
    except OSError:
        return False


def _subagent_matches(item: dict, session_key: str) -> bool:
    parent = item.get("parentSessionFile")
    if parent:
        return _session_key(parent) == session_key
    # The extension's compatibility key lowercases a full path, not the ID.
    key = item.get("parentSessionKey")
    return _session_key(key) == session_key


def _subagent_visibility() -> dict:
    state = config_store.load_pix_config().get("subagent_inspector_visibility")
    return state if isinstance(state, dict) else {}


def _set_subagent_visibility(agent_id: str, hidden: bool) -> None:
    def change(cfg):
        previous = cfg.get("subagent_inspector_visibility")
        state = dict(previous) if isinstance(previous, dict) else {}
        # A restored record stays in the main list even if it meets auto-archive rules.
        state.pop(agent_id, None)
        state[agent_id] = "hidden" if hidden else "restored"
        while len(state) > 4000:
            state.pop(next(iter(state)))
        cfg["subagent_inspector_visibility"] = state
    config_store.update_pix_config(change)


def _subagents(session_key: str, agent_id: str = "", *, include_archived: bool = False, full: bool = False) -> dict:
    root = config_store.PIX_DIR / "subagent"
    folder = root / "agents"
    def read(aid: str) -> dict:
        item = _read_json(folder / f"{aid}.json", 8 * 1024 * 1024)
        return item if item.get("id") == aid and _subagent_matches(item, session_key) else {}

    def text(value, limit):
        if not isinstance(value, str):
            return ""
        if secrets is None:
            return value[:limit]
        # Preserve enough trailing text for credentials crossing the display boundary.
        return config_store.redact_sensitive_text(value[:limit + 4096], secrets)[:limit]

    def summary(item):
        retry = item.get("retry") if item.get("status") == "running" else None
        retry = ({k: _natural(retry.get(k)) for k in ("attempt", "maxRetries", "nextAt")}
                 if isinstance(retry, dict) else None)
        return {"id": item["id"], **{k: text(item.get(k), 160) for k in ("name", "role", "model", "status")},
                **{k: _natural(item.get(k)) for k in ("turns", "depth", "maxTurns", "toolCallsCount", "updatedAt", "elapsedMs")},
                **({"retry": retry} if retry and 0 < retry["attempt"] <= retry["maxRetries"] and retry["nextAt"] else {})}

    empty = {"selected": bool(session_key), "agents": [], "archived": [], "archivedCount": 0, "limited": False}
    if not session_key or not _regular(root, directory=True) or not _regular(folder, directory=True):
        return empty
    secrets = config_store.load_known_local_secrets() if config_store.get_sensitive_filter_enabled() else None
    if agent_id:
        item = read(agent_id) if _SUBAGENT_ID.fullmatch(agent_id) else {}
        if not item:
            return empty
        # Only the inspector may request the larger, still bounded text. Never
        # return a raw snapshot (routing metadata, tool args and thinking).
        raw = item.get("lastOutput")
        raw = raw if isinstance(raw, str) else ""
        limit = _SUBAGENT_OUTPUT_CAP if full else _SUBAGENT_OUTPUT_PREVIEW
        output = text(raw, _SUBAGENT_OUTPUT_CAP + 1)
        # Legacy snapshots silently stopped at 32,000 UTF-16 units. Do not
        # represent a possibly incomplete historical copy as a full result.
        legacy_cut = ("storageTruncated" not in item and 16_000 <= len(raw) <= 32_000
                      and len(raw.encode("utf-16-le", errors="surrogatepass")) == 64_000)
        result = {"id": agent_id, "updatedAt": _natural(item.get("updatedAt")), "output": output[:limit],
                  "outputTruncated": not full and len(output) > limit,
                  "callbackTruncated": item.get("callbackTruncated") is True,
                  "storageTruncated": legacy_cut or item.get("storageTruncated") is True
                                      or max(len(raw), len(output)) > _SUBAGENT_OUTPUT_CAP}
        if full:
            return {"agent": result}
        transcript = item.get("transcript")
        item_summary = summary(item)
        hidden = item_summary["status"] not in _SUBAGENT_ACTIVE and _subagent_visibility().get(agent_id) == "hidden"
        return {**empty, "agent": {
            **item_summary, **result, "hidden": hidden, "task": text(item.get("task"), 8000),
            "error": text(item.get("error"), 2000),
            "transcript": [{"role": text(entry.get("role"), 32), "toolName": text(entry.get("toolName"), 96),
                            "text": text(entry.get("text"), 4000), "pending": entry.get("pending") is True}
                           for entry in (transcript[-30:] if isinstance(transcript, list) else []) if isinstance(entry, dict)],
        }}

    # Atomic per-agent files are authoritative. The shared index is only an
    # advisory fast path and can lose updates when independent Pi processes race.
    index = _read_json(root / "index.json", 1024 * 1024).get("agents")
    candidates = [row["id"] for row in index[:40] if isinstance(row, dict) and isinstance(row.get("id"), str)
                  and _SUBAGENT_ID.fullmatch(row["id"]) and _subagent_matches(row, session_key)] if isinstance(index, list) else []
    walked = 0
    def files():
        nonlocal walked
        for path in islice(folder.iterdir(), 4097):
            walked += 1
            if path.suffix == ".json" and _SUBAGENT_ID.fullmatch(path.stem) and _regular(path, directory=False):
                try:
                    yield path.stat().st_mtime_ns, path.stem
                except OSError:
                    continue

    try:
        recent = heapq.nlargest(257, files())
    except OSError:
        recent = []
    candidates.extend(aid for _, aid in recent[:256])
    agents, scanned_bytes = [], 0
    limited = walked > 4096 or len(recent) > 256
    for aid in dict.fromkeys(candidates):
        try:
            scanned_bytes += (folder / f"{aid}.json").stat().st_size
        except OSError:
            continue
        if scanned_bytes > 16 * 1024 * 1024:
            limited = True
            break
        if item := read(aid):
            agents.append(summary(item))
    agents.sort(key=lambda item: (-item["updatedAt"], item["id"]))
    visibility = _subagent_visibility()
    cutoff = int(time.time() * 1000) - _SUBAGENT_ARCHIVE_AGE_MS
    active, recent, restored, archived = [], [], [], []
    for item in agents:
        placement = visibility.get(item["id"])
        if item["status"] in _SUBAGENT_ACTIVE:
            active.append(item)
        elif placement == "restored":
            restored.append(item)
        elif (placement == "hidden" or len(recent) >= _SUBAGENT_RECENT
              or (0 < item["updatedAt"] < cutoff)):
            archived.append({**item, "hidden": placement == "hidden"})
        else:
            recent.append(item)
    return {**empty, "agents": active + restored + recent, "archivedCount": len(archived),
            "archived": archived if include_archived else [], "limited": limited}


class _TaskReport:
    """Transient RPC timings. Copy only explicit counters; do not retain RPC payloads."""
    def __init__(self):
        self.history = deque(maxlen=10)
        self.current: dict | None = None
        self.context_stats = {"tokens": 0, "context_window": 0}
        self.started = 0.0
        self.tools: dict = {}
        self.arguments_ready: dict = {}

    def begin(self):
        self.started = time.monotonic()
        self.tools.clear()
        self.arguments_ready.clear()
        self.current = {"status": "running", "marks_ms": {}, "tool_executions": [], "tool_count": 0,
                        "tool_total_ms": 0, "retry_events": 0, "connect_timeouts": 0, "retry_backoff_ms": 0,
                        "request_admissions": 0, "request_wait_ms": {},
                        "queue_events": 0, "queue_total_ms": 0, "queue_max_ms": 0}

    def elapsed(self) -> float:
        return round((time.monotonic() - self.started) * 1000, 2)

    def finish(self, status: str):
        if self.current and self.current["status"] == "running":
            self.current.update(status=status, elapsed_ms=self.elapsed())
            self.history.append(self.current)
        self.tools.clear()
        self.arguments_ready.clear()

    def snapshot(self) -> dict:
        current = copy.deepcopy(self.current)
        if current and current["status"] == "running":
            current["elapsed_ms"] = self.elapsed()
        return {"clock": "local_monotonic", "current": current,
                "history": copy.deepcopy(list(self.history)), "context_stats": dict(self.context_stats)}


async def _title_from_prompt(session_file: str, prompt: str, notify: Callable[[], Awaitable[None]] | None) -> None:
    def redacted(text: str) -> str:
        if config_store.get_sensitive_filter_enabled():
            return config_store.redact_sensitive_text(text, config_store.load_known_local_secrets())
        return text

    def save_local():
        if (not _regular(Path(session_file), directory=False) or config_store.get_session_name(session_file)
                or sessions_store.get_session_file_name(session_file)):
            return None
        safe = redacted(prompt)
        local = sessions_store.auto_derive_title(safe)
        if not local:
            return None
        with config_store._PIX_CFG_LOCK:
            if config_store.get_session_name(session_file):
                return None
            config_store.set_session_name(session_file, local, automatic=True)
        return safe, local

    def refine(safe, local):
        if not config_store.get_title_llm_enabled() or config_store.get_session_name(session_file) != local:
            return False
        title = redacted(sessions_store.generate_llm_title(safe, session_id=session_file))[:64]
        if (not title or title == local or not _regular(Path(session_file), directory=False)
                or sessions_store.get_session_file_name(session_file)):
            return False
        with config_store._PIX_CFG_LOCK:
            if (not config_store.get_title_llm_enabled() or config_store.is_session_name_manual(session_file)
                    or config_store.get_session_name(session_file) != local):
                return False
            config_store.set_session_name(session_file, title, automatic=True)
        return True

    async def changed():
        if notify is not None:
            try:
                await notify()
            except (OSError, RuntimeError):
                pass  # The originating socket may no longer be open.

    try:
        title = await asyncio.to_thread(save_local)
        if title is not None:
            await changed()
            if config_store.get_title_llm_enabled() and await asyncio.to_thread(refine, *title):
                await changed()
    except (OSError, RuntimeError, ValueError):
        pass  # Titles are optional and must not affect RPC success.


class AdvancedSession:
    """One foreground Pi process, fed only by the host's existing RPC lifecycle."""
    def __init__(self, on_title_changed: Callable[[], Awaitable[None]] | None = None):
        self._notify = on_title_changed
        self.reset(existing=True)

    def reset(self, *, existing: bool = False):
        self.offline()
        self._title_pending = not existing
        self._title_ready = False
        self._prompt_id: str | None = None
        self._new_session_id: str | None = None
        self._title_text = ""
        self._report = _TaskReport()
        self._stop_reason = "settled"
        self._file_key = ""
        self._former_file_key = ""
        self._stderr_pending = b""
        self._stderr_overlong = False

    def _remember(self, session_file: str):
        # Only resolve a path on first binding or an explicit session change.
        if not session_file or self._file_key:
            return
        key = _session_key(session_file)
        if not key or key == self._former_file_key:
            return
        self._file_key = key
        previous = _REPORTS.get(key)
        if previous is not None:
            self._report.history.extend(copy.deepcopy(list(previous.history)))
            if self._report.current is None and self._report.history:
                self._report.current = self._report.history[-1]
            self._report.context_stats = dict(previous.context_stats)
        _REPORTS[key] = self._report
        _REPORTS.move_to_end(key)
        while len(_REPORTS) > 128:
            _REPORTS.popitem(last=False)
        self._schedule_title(session_file)

    def _schedule_title(self, session_file: str):
        if self._file_key and self._title_ready:
            if self._title_text and len(_TITLES) < 16:
                work = asyncio.create_task(_title_from_prompt(session_file, self._title_text, self._notify))
                _TITLES.add(work)
                work.add_done_callback(_TITLES.discard)
            self._title_text = ""
            self._title_ready = False

    def before_send(self, payload: dict, *, session_file: str):
        kind = payload.get("type")
        if kind == "new_session":
            self._new_session_id = payload.get("id")
        if kind != "prompt" or payload.get("streamingBehavior") or self._prompt_id is not None:
            return
        self._remember(session_file)
        self._prompt_id = payload.get("id")
        self._stop_reason = "settled"
        self._report.begin()
        text = payload.get("message")
        if self._title_pending:
            self._title_text = text[:3500] if isinstance(text, str) else ""
        self._report.current["marks_ms"]["prompt_dispatch"] = self._report.elapsed()

    def failed_send(self, payload: dict):
        if payload.get("type") == "prompt" and payload.get("id") == self._prompt_id:
            self._prompt_id = None
            if not self._title_ready:
                self._title_text = ""
            self._report.finish("dispatch_failed")

    def offline(self):
        if getattr(self, "_report", None):
            self._report.finish("offline")
        self._prompt_id = None
        self._title_text = ""
        self._title_ready = False

    def queue_delay(self, seconds: float):
        task = self._report.current
        if task is not None and type(seconds) in (float, int) and 0 <= seconds <= 86400:
            ms = round(seconds * 1000, 2)
            task["queue_events"] += 1
            task["queue_total_ms"] += ms
            task["queue_max_ms"] = max(task["queue_max_ms"], ms)

    def observe_stderr_chunk(self, chunk: bytes):
        """Accept existing fixed-size pipe reads; never buffer arbitrary log lines."""
        prefix = b"[pix-request] "
        lines = chunk.split(b"\n")
        for index, fragment in enumerate(lines):
            if not self._stderr_overlong:
                candidate = self._stderr_pending + fragment
                if len(candidate) <= 512 and (candidate.startswith(prefix) or prefix.startswith(candidate)):
                    self._stderr_pending = candidate
                else:
                    self._stderr_pending = b""
                    self._stderr_overlong = True
            if index < len(lines) - 1:
                if not self._stderr_overlong:
                    self.observe_stderr(self._stderr_pending)
                self._stderr_pending = b""
                self._stderr_overlong = False

    def observe_stderr(self, line: bytes):
        if not line.startswith(b"[pix-request] ") or len(line) > 512:
            return
        try:
            payload = json.loads(line[14:])
        except (ValueError, RecursionError):
            return
        task = self._report.current
        if task is None or task["status"] != "running" or not isinstance(payload, dict) or payload.get("event") != "admitted":
            return
        purpose, wait = payload.get("purpose"), payload.get("wait_ms")
        if purpose in ("foreground", "worker", "background") and type(wait) in (int, float) and 0 <= wait <= 86400000:
            waits = task["request_wait_ms"]
            waits[purpose] = round(waits.get(purpose, 0) + wait, 2)
            task["request_admissions"] += 1

    def observe(self, rec: dict, *, session_file: str):
        self._remember(session_file)
        kind = rec.get("type")
        report = self._report
        task = report.current
        if kind == "response":
            self._response(rec)
            return
        if task is None or task["status"] != "running":
            return
        marks = task["marks_ms"]
        if kind == "agent_start":
            marks.setdefault("agent_started", report.elapsed())
        elif kind == "message_update":
            event = rec.get("assistantMessageEvent")
            if not isinstance(event, dict):
                return
            marks.setdefault("first_assistant_event", report.elapsed())
            if event.get("type") in ("thinking_delta", "text_delta", "toolcall_delta"):
                marks.setdefault("first_content_received", report.elapsed())
            if event.get("type") == "text_delta" and event.get("delta"):
                marks.setdefault("first_text_received", report.elapsed())
            if event.get("type") == "toolcall_start":
                marks.setdefault("first_tool_arguments_started", report.elapsed())
            if event.get("type") == "toolcall_end":
                marks.setdefault("first_tool_arguments_completed", report.elapsed())
                call = event.get("toolCall")
                cid = call.get("id") if isinstance(call, dict) else None
                if isinstance(cid, str) and len(cid) <= 256 and len(report.arguments_ready) < 256:
                    report.arguments_ready[cid] = report.elapsed()
        elif kind in ("tool_execution_start", "tool_execution_end"):
            self._tool(rec, task)
        elif kind == "message_end" and isinstance(message := rec.get("message"), dict) and message.get("role") == "assistant":
            reason = message.get("stopReason")
            self._stop_reason = reason if reason in ("aborted", "error") else "settled"
            error = message.get("errorMessage")
            if reason == "error" and isinstance(error, str) and "UND_ERR_CONNECT_TIMEOUT" in error:
                task["connect_timeouts"] += 1
        elif kind in ("auto_retry_start", "summarization_retry_scheduled"):
            task["retry_events"] += 1
            delay = rec.get("delayMs")
            if type(delay) in (int, float) and 0 <= delay <= 86400000:
                task["retry_backoff_ms"] += delay  # scheduled; a user may cancel before it elapses
        elif kind == "agent_settled":
            marks.setdefault("settled_received", report.elapsed())
            outcome = rec.get("outcome")
            if outcome in ("aborted", "error", "success"):
                self._stop_reason = "settled" if outcome == "success" else outcome
            report.finish(self._stop_reason)
            self._prompt_id = None
            if self._title_pending and self._title_text and self._stop_reason == "settled":
                self._title_pending = False
                self._title_ready = True
                self._schedule_title(session_file)

    def _response(self, rec: dict):
        command, raw = rec.get("command"), rec.get("data")
        data = raw if isinstance(raw, dict) else {}
        if command == "get_session_stats" and rec.get("success") and isinstance(stats := data.get("contextUsage"), dict):
            self._report.context_stats = {"tokens": _natural(stats.get("tokens")),
                                          "context_window": _natural(stats.get("contextWindow"))}
        elif command == "prompt" and self._prompt_id is not None and rec.get("id") == self._prompt_id:
            if data.get("disposition") == "handled":
                self._report.finish("handled")
                self._prompt_id = None
                if not self._title_ready:
                    self._title_text = ""
            elif not rec.get("success"):
                self.failed_send({"type": "prompt", "id": self._prompt_id})
        elif (command == "new_session" and self._new_session_id is not None and rec.get("id") == self._new_session_id
              and rec.get("success") and not data.get("cancelled")):
            previous = self._file_key
            self.reset()
            self._former_file_key = previous

    def _tool(self, rec: dict, task: dict):
        report = self._report
        cid = rec.get("toolCallId")
        if not isinstance(cid, str) or len(cid) > 256:
            return
        if rec.get("type") == "tool_execution_start":
            now = report.elapsed()
            task["marks_ms"].setdefault("first_tool_execution_started", now)
            task["tool_count"] += 1
            name = rec.get("toolName")
            ready = report.arguments_ready.pop(cid, None)
            if len(report.tools) < 256:
                report.tools[cid] = (now, name if isinstance(name, str) and _SAFE_TOOL.fullmatch(name) else "tool",
                                     None if ready is None else round(now - ready, 2))
        elif (started := report.tools.pop(cid, None)) is not None:
            since, name, prepare = started
            duration = round(report.elapsed() - since, 2)
            task["tool_total_ms"] += duration
            results = task["tool_executions"]
            results.append({"tool": name, "execution_ms": duration, "arguments_to_execution_ms": prepare,
                            "is_error": rec.get("isError") is True})
            del results[:-50]


def register_advanced_routes(app: web.Application) -> None:
    from engine_routes import _json_object

    async def get_settings(_req):
        return web.json_response(_settings())

    async def set_settings(req):
        body = await _json_object(req)
        if len(body) != 1:
            raise web.HTTPBadRequest(text="Expected one advanced preference")
        try:
            with config_store._PIX_CFG_LOCK:
                _set_preference(*next(iter(body.items())))
                return web.json_response(_settings())
        except (OSError, ValueError):
            raise web.HTTPConflict(text="Could not save advanced preference") from None

    async def get_resources(_req):
        return web.json_response(_resource_snapshot())

    async def set_resources(req):
        patch = await _json_object(req)
        if not patch or not all(_valid_resource(k, v) for k, v in patch.items()):
            raise web.HTTPBadRequest(text="Invalid execution resource settings")
        try:
            settings = config_store.set_execution_resource_settings(patch)
            if request_coordinator_snapshot()["initialized"]:
                refresh_request_coordinator_settings(settings)
            handler = req.app.get(_WORKER_LIMIT_HANDLER)
            if handler and "superagent_max_workers" in patch:
                handler(config_store.get_superagent_max_workers())
            return web.json_response(_resource_snapshot())
        except (OSError, ValueError):
            raise web.HTTPConflict(text="Could not save execution resources") from None

    async def performance(req):
        key = _session_key(req.query.get("sessionFile"))
        report = _REPORTS.get(key)
        return web.json_response({"selected": bool(key), "available": bool(report and report.current),
                                  **(report.snapshot() if report else {})})

    async def inspect(req):
        key = _session_key(req.query.get("sessionFile"))
        aid = req.query.get("agentId", "")
        if aid and not _SUBAGENT_ID.fullmatch(aid):
            raise web.HTTPBadRequest(text="Invalid subagent ID")
        full = req.query.get("full") == "1"
        if full and not aid:
            raise web.HTTPBadRequest(text="Full result requires a subagent ID")
        payload = await asyncio.to_thread(_subagents, key, aid, include_archived=req.query.get("archived") == "1", full=full)
        if aid and "agent" not in payload:
            raise web.HTTPNotFound(text="Subagent not found for selected session")
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def set_subagent_visibility(req):
        body = await req.json()
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="Invalid subagent visibility")
        key, aid, hidden = _session_key(body.get("sessionFile")), body.get("agentId"), body.get("hidden")
        if not key or not isinstance(aid, str) or not _SUBAGENT_ID.fullmatch(aid) or type(hidden) is not bool:
            raise web.HTTPBadRequest(text="Invalid subagent visibility")
        item = (await asyncio.to_thread(_subagents, key, aid)).get("agent")
        if not item:
            raise web.HTTPNotFound(text="Subagent not found for selected session")
        if item["status"] in _SUBAGENT_ACTIVE:
            raise web.HTTPConflict(text="Active subagents cannot be hidden or restored")
        await asyncio.to_thread(_set_subagent_visibility, aid, hidden)
        return web.json_response({"ok": True})

    app.router.add_get("/api/settings/advanced", get_settings)
    app.router.add_post("/api/settings/advanced", set_settings)
    app.router.add_get("/api/settings/advanced/resources", get_resources)
    app.router.add_post("/api/settings/advanced/resources", set_resources)
    app.router.add_get("/api/settings/advanced/performance", performance)
    app.router.add_get("/api/settings/advanced/subagents", inspect)
    app.router.add_post("/api/settings/advanced/subagents", set_subagent_visibility)
