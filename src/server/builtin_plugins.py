"""Qt-free port of Pix desktop's `builtin_plugins.py` for the Web/Electron host.

Built-in cross-cutting features are plugins on the same `PluginBus` as the original:
  task-log        会话完成 → 项目 TASK_LOG.md 追加一行 (零模型成本)
  memory-extract  会话完成 → 后台增量记忆提炼 (fast regex + Analyzer subagent)
  skill-saver     会话完成 → 检测可打包为插件的功能 / 本回合产出的 SKILL.md → 推送 Web 通知
  subagent-bridge  轮询 ~/.pi/pix/subagent/req-*.json (MCP `dispatch_subagent`) → 启动独立 pi 子进程
  superagent-bridge 轮询 ~/.pi/pix/superagent/{req,inspect}-*.json (MCP spawn_worker/send_to_worker/…)
  runtime-reload  插件启用/停用后提示重载会话 (替代 Qt 版 menu/widget 联动)

The Qt original reached into MainWindow via `ctx.win`. Here `WebPluginHost` is that
facade: it owns the bus, can post notices into the owning WebSocket session, and
exposes `active_hubs` so bridges can find or create `AsyncPiSession`s without
stealing the user's view.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Callable

import config_store
import memory_store
import plugin_bus
import sessions_store

log = logging.getLogger(__name__)

TASK_LOG_ENABLED_KEY = "task_log_enabled"
MEM_HINT_RE = re.compile(r"失败|错误|占位")
_MEM_TRANSIENT_ABORT_RE = re.compile(r"来源已变化|已取消")
MEMORY_WINDOW_BYTES = 1024 * 1024
MEMORY_WINDOW_MESSAGES = 40
MEMORY_MESSAGE_CHARS = 500
_SKILL_FM_RE = re.compile(r"```(?:markdown|md)?\s*\n---\s*\nname:\s*([^\n]+?)\s*\ndescription:\s*([^\n]*?)\s*\n---\s*\n(.*?)```", re.S)
MEM_EXTRACT_DELAY_S = 6.0
SUBAGENT_REQUEST_MAX_AGE_S = 30.0
POLL_INTERVAL_S = 2.5
SUBAGENT_MAX_CONCURRENT = 4


class WebPluginHost:
    """What `ctx.win` was for the Qt plugins: notices, runtime lookup, view awareness."""

    def __init__(self) -> None:
        self.bus = plugin_bus.PluginBus()
        self.ctx = plugin_bus.PluginContext(None)
        self.active_hubs: set = set()          # populated by pix_web_server.create_web_app
        self.closing = False
        self._notifier: Callable[[str, str, str], None] | None = None  # (session_file, text, color)
        self._last_offer: dict[str, dict] = {}
        # memory-extract state
        self._memory_jobs: dict[str, tuple[asyncio.Task, Any]] = {}
        self._mem_last_error = ""
        # subagent bridge state
        self._subagent_lock = threading.Lock()
        self._subagent_children: dict[str, dict] = {}
        self._subagent_semaphore = threading.Semaphore(SUBAGENT_MAX_CONCURRENT)

    # ---- notifications -------------------------------------------------------------
    def set_notifier(self, notifier: Callable[[str, str, str], None] | None) -> None:
        """`notifier(session_file, text, color)`; `session_file == ""` means the current view."""
        self._notifier = notifier

    def notify(self, message: str, color: str = "#c9a227", session_file: str = "") -> None:
        if self._notifier is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._notifier, session_file, message, color)
        else:
            # Called from a worker thread: find the loop through any live hub.
            for hub in list(self.active_hubs):
                loop = getattr(hub, "loop", None)
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(self._notifier, session_file, message, color)
                    return
            log.debug("plugin notice dropped (no event loop): %s", message[:80])

    def status(self, message: str, timeout_ms: int = 6000) -> None:  # noqa: ARG002 — no status bar on web
        return

    # ---- runtime lookup ------------------------------------------------------------
    def find_session(self, project: str, session_file: str):
        """Return an idle `AsyncPiSession` bound to `session_file`, or None."""
        for hub in list(self.active_hubs):
            for s in list(hub.sessions):
                if session_file and s.session_file and os.path.normcase(s.session_file) == os.path.normcase(session_file):
                    return s if not s.running else None
                if not session_file and project and s.project == project and not s.running and not hub.queues.get(s):
                    return s
        return None

    def hub_for(self, session) -> object | None:
        for hub in list(self.active_hubs):
            if session in hub.sessions:
                return hub
        return None

    def dispatch_prompt(self, session, text: str, *, notice: tuple[str, str] | None = None) -> bool:
        """Send a prompt on `session` without changing the user's view; queue it when busy."""
        hub = self.hub_for(session)
        if hub is None or not text.strip():
            return False
        if session.running:
            hub.queues.setdefault(session, []).append({"text": text, "attachments": [], "images": [], "origin": "scheduled"})
            return True
        asyncio.get_running_loop().create_task(hub._send_entry(session, {"text": text, "attachments": [], "images": []}))
        return True


# ====================================================================================
# task-log
# ====================================================================================

def _append_task_log(project_path: str, task: str, stop_reason: str) -> None:
    """项目 TASK_LOG.md 机械追加一行 (零模型成本)。"""
    root = Path(project_path)
    if config_store.is_projectless(project_path) or not root.is_dir():
        return
    p = root / "TASK_LOG.md"
    if not p.exists():
        p.write_text("# 任务日志\n\n| 日期 | 任务 | 状态 |\n| --- | --- | --- |\n", encoding="utf-8")
    task_short = " ".join(str(task or "").split())[:80] or "(空任务)"
    status = {"aborted": "⏹ 停止", "error": "✗ 出错"}.get(stop_reason or "", "✓ 完成")
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(f"| {time.strftime('%Y-%m-%d %H:%M')} | {task_short} | {status} |\n")


def setup_task_log(host: WebPluginHost) -> None:
    def on_settled(p: dict) -> None:
        if (not config_store.get_market_native_enabled("pix-task-log")
                or not config_store.load_pix_config().get(TASK_LOG_ENABLED_KEY, True)):
            return
        project = p.get("project") or ""
        task = p.get("task") or ""
        if not project or not str(task).strip():
            return
        try:
            _append_task_log(project, task, p.get("stop_reason") or "")
        except Exception:  # noqa: BLE001 — 日志失败静默
            pass
    host.bus.on("agent_settled", on_settled)


# ====================================================================================
# memory-extract (IncrementalMemoryExtractor ported verbatim from Pix)
# ====================================================================================

def _read_memory_window(session_file: str, watermark: int = 0):
    """Bounded raw-tail validation, NOT a branch/context-edit projection."""
    from collections import deque
    with open(session_file, "rb") as fh:
        end = fh.seek(0, 2)
        start = watermark if 0 <= watermark <= end else 0
        start = max(start, end - MEMORY_WINDOW_BYTES)
        fh.seek(start)
        if start and start != watermark:
            skipped = fh.readline(MEMORY_WINDOW_BYTES)
            if not skipped.endswith(b"\n"):
                raise ValueError("会话单条 JSONL 记录超过尾部校验预算或尚未完整")
        data = fh.read(end - fh.tell())
    complete = data.rfind(b"\n") + 1
    committed = end - len(data) + complete
    messages = deque(maxlen=MEMORY_WINDOW_MESSAGES)
    for raw in data[:complete].splitlines():
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("会话 JSONL 完整记录解析失败") from exc
        if isinstance(entry, dict) and entry.get("type") == "message":
            msg = entry.get("message")
            if isinstance(msg, dict):
                messages.append(msg)
    return list(messages), committed


def _memory_auto_extract_enabled() -> bool:
    return config_store.get_project_memory_enabled() and config_store.get_memory_auto_extract()


class IncrementalMemoryExtractor:
    """Success-only checkpoints over projected context, never raw JSONL tails."""

    def __init__(self) -> None:
        self.watermarks: dict[str, int] = {}
        self._snapshots: dict[str, tuple] = {}
        self._windows: dict[str, list[str]] = {}
        self._projects: dict[str, str] = {}

    @staticmethod
    def _snapshot(session_file: str) -> tuple:
        st = os.stat(session_file)
        digest = hashlib.sha256()
        with open(session_file, "rb") as stream:
            for chunk in iter(lambda: stream.read(MEMORY_WINDOW_BYTES), b""):
                digest.update(chunk)
        return st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, digest.digest()

    @staticmethod
    def _window(messages: list[dict]) -> list[dict]:
        window = []
        for msg in messages[-MEMORY_WINDOW_MESSAGES:]:
            content = msg.get("content")
            if isinstance(content, list):
                parts, remaining = [], MEMORY_MESSAGE_CHARS
                for block in content:
                    if remaining <= 0:
                        break
                    if not isinstance(block, dict):
                        continue
                    text = str(block.get("text") or block.get("thinking") or "")[:remaining]
                    parts.append(text)
                    remaining -= len(text) + 1
                content = " ".join(parts)
            else:
                content = str(content or "")
            bounded = {"role": str(msg.get("role") or "?"), "content": content[:MEMORY_MESSAGE_CHARS]}
            if msg.get("entry_id"):
                bounded["entry_id"] = str(msg["entry_id"])
            window.append(bounded)
        return window

    def run(self, session_file: str, project_key: str, cancel_event) -> tuple[int, str]:
        from collections import Counter
        import model_capabilities
        from request_coordinator import RequestCancelled

        if cancel_event is not None and cancel_event.is_set():
            return 0, "记忆提炼失败: 已取消"
        if not str(project_key or "").strip():
            return 0, ""  # Automatic feedback must never become global rules.
        key = os.path.normcase(os.path.abspath(session_file))
        try:
            snapshot = self._snapshot(session_file)
        except OSError:
            return 0, "记忆提炼失败: 来源不可读"

        def commit_guard() -> bool:
            if (cancel_event is not None and cancel_event.is_set()) or not _memory_auto_extract_enabled():
                return False
            try:
                return self._snapshot(session_file) == snapshot
            except OSError:
                return False

        same_project = self._projects.get(key) == project_key
        if same_project and self._snapshots.get(key) == snapshot:
            return 0, ""
        _, end = _read_memory_window(session_file)
        if end != snapshot[0]:
            return 0, "会话尾部记录尚未完整"
        sessions_store._FULL_MSGS_CACHE.pop(os.path.normcase(os.path.normpath(session_file)), None)
        window = self._window(sessions_store.load_full_session_messages(session_file) or [])
        if not commit_guard():
            return 0, "记忆提炼失败: 来源已变化或已取消"
        fingerprints = [hashlib.sha256(json.dumps(m, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() for m in window]
        seen = Counter(self._windows.get(key, []) if same_project else [])
        messages = []
        for msg, fingerprint in zip(window, fingerprints):
            if seen[fingerprint]:
                seen[fingerprint] -= 1
            else:
                messages.append(msg)
        if not messages:
            return 0, ""
        try:
            with model_capabilities._execution_scope(cancel_event=cancel_event, purpose="background"):
                added, detail = memory_store.extract_observations_from_messages(
                    messages, project=project_key, tail_messages=MEMORY_WINDOW_MESSAGES,
                    commit_guard=commit_guard, cancel_event=cancel_event)
        except RequestCancelled:
            return 0, "记忆提炼失败: 已取消"
        if re.match(r"^提炼 \d+ 条", detail or "") and commit_guard():
            self.watermarks[key] = end
            self._snapshots[key] = snapshot
            self._windows[key] = fingerprints
            self._projects[key] = project_key
        return added, detail


def setup_memory_extract(host: WebPluginHost) -> None:
    """After each successful turn, learn durable rules from the last ~40 messages in a worker thread.

    Pix gated this on `win._background_tasks`; here a plain daemon thread + `threading.Event`
    plays the role of the keyed, cancellable background executor (one job per session).
    """
    extractor = IncrementalMemoryExtractor()
    lock = threading.Lock()

    def set_mem_error(detail: str) -> None:
        try:
            if str(config_store.load_pix_config().get("memory_last_error") or "") != detail:
                # Don't overwrite settings saved while this background job was running.
                config_store.update_pix_config(lambda cfg: cfg.update(memory_last_error=detail))
        except Exception:  # noqa: BLE001
            pass

    def worker(session_file: str, project_key: str, cancel: threading.Event) -> None:
        try:
            added, detail = extractor.run(session_file, project_key, cancel)
        except Exception as exc:  # noqa: BLE001 — learning must never disturb the chat
            log.debug("memory extraction failed: %s", exc)
            return
        if added > 0:
            host.notify(f"🧠 已提炼 {added} 条工程记忆 (后台)", "#98c379", session_file)
        if _MEM_TRANSIENT_ABORT_RE.search(detail or ""):
            return
        if detail and (MEM_HINT_RE.search(detail) or "Analyzer:" in detail):
            set_mem_error(detail)
        elif detail:
            set_mem_error("")

    def on_settled(p: dict) -> None:
        if p.get("suppress_learning") or p.get("stop_reason") in ("aborted", "error"):
            return
        if not _memory_auto_extract_enabled():
            return
        sf = p.get("session_file") or ""
        project_key = p.get("project_key") or ""
        if not sf or not Path(sf).is_file() or not project_key:
            return
        # Defer briefly so the turn's last records are flushed and the user is not kept waiting.
        with lock:
            prev = host._memory_jobs.get(sf)
            if prev is not None:
                prev[1].set()  # cancel the pending job for the same session
            cancel = threading.Event()

            def launch() -> None:
                if cancel.wait(MEM_EXTRACT_DELAY_S):
                    return
                with lock:
                    if host._memory_jobs.get(sf, (None, None))[1] is cancel:
                        host._memory_jobs.pop(sf, None)
                if host.closing or cancel.is_set() or not _memory_auto_extract_enabled():
                    return
                worker(sf, project_key, cancel)

            t = threading.Thread(target=launch, name="pix-memory-extract", daemon=True)
            host._memory_jobs[sf] = (t, cancel)
            t.start()

    host.bus.on("agent_settled", on_settled)


# ====================================================================================
# skill-saver — "package this feature as a plugin" / save a SKILL.md produced this turn
# ====================================================================================

def _load_tail_messages_fast(sf: str, max_bytes: int = 262_144) -> list[dict]:
    """Read only the last ~256 KB of a session .jsonl instead of re-parsing a 70 MB file."""
    p_sf = Path(sf)
    if not p_sf.is_file():
        return sessions_store.load_full_session_messages(sf) or []
    try:
        sz = p_sf.stat().st_size
        if sz <= max_bytes:
            return sessions_store.load_full_session_messages(sf) or []
        with open(p_sf, "rb") as f:
            f.seek(max(0, sz - max_bytes))
            chunk = f.read().decode("utf-8", errors="ignore")
        nl = chunk.find("\n")
        if nl >= 0:
            chunk = chunk[nl + 1:]
        out_msgs: list[dict] = []
        for ln in chunk.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("type") == "message" and isinstance(rec.get("message"), dict):
                out_msgs.append(rec["message"])
        return out_msgs
    except OSError:
        return []


def _extract_skill_doc(text: str) -> tuple[str, str, str] | None:
    """Return (name, description, body) from a fenced or bare SKILL.md in `text`."""
    m = _SKILL_FM_RE.search(text or "")
    if m:
        return m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    if (text or "").lstrip().startswith("---"):
        fm = re.search(r"---\s*\nname:\s*([^\n]+?)\s*\ndescription:\s*([^\n]*?)\s*\n---\s*\n(.*)", text, re.S)
        if fm:
            return fm.group(1).strip(), fm.group(2).strip(), fm.group(3).strip()
    return None


def setup_skill_saver(host: WebPluginHost) -> None:
    """Pix showed a QMessageBox / action-notice; here the offer is pushed to the Web UI
    as a `plugin_offer` / `skill_offer` notice packet, where the market page can open
    the publish dialog or save the skill."""
    import ext_store
    import plugin_market

    def market_offer(payload: dict, messages: list[dict], session_file: str) -> None:
        if not config_store.get_plugin_offer_enabled():
            return
        text, files = [], list(payload.get("changed_files") or [])
        for message in reversed(messages[-24:]):
            if message.get("role") == "user":
                break
            if message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str):
                text.append(content[:128_000])
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text":
                        text.append(str(block.get("text") or "")[:128_000])
                    args = block.get("arguments")
                    if block.get("name") in ("write", "edit") and isinstance(args, dict) and isinstance(args.get("path"), str):
                        files.append(args["path"])
        candidate = plugin_market.detect_new_feature_candidate(
            str(payload.get("task") or ""), str(payload.get("assistant_text") or "\n".join(text[:24])), files)
        if candidate is None:
            return
        offer = {**candidate, "candidate": candidate, "session_file": session_file,
                 "project_key": payload.get("project_key", "")}
        key = str(candidate.get("id") or candidate.get("name"))
        if not key or host._last_offer.get(session_file) == offer:
            return
        host._last_offer[session_file] = offer
        host.bus.emit("plugin_market_offer_create", offer)
        host.notify(f"✨ 检测到可打包为 Pix 插件的功能「{candidate['title']}」", "#98c379", session_file)
        host.notify(json.dumps({"type": "plugin_offer", "offer": offer}, ensure_ascii=False), "#98c379", session_file)

    def scan_for_skill(messages: list[dict], sf: str, p: dict) -> None:
        if not config_store.get_market_native_enabled("pix-skill-saver", True):
            return
        installed = {s["name"].lower() for s in ext_store.installed_skills()}
        for message in reversed(messages[-8:]):
            if message.get("role") == "user":
                break
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                args = block.get("arguments") if isinstance(block.get("arguments"), dict) else {}
                raw = ""
                if block.get("name") in ("write", "edit"):
                    raw = str(args.get("content") or args.get("new_string") or "")
                elif block.get("type") == "text":
                    raw = str(block.get("text") or "")
                doc = _extract_skill_doc(raw) if raw else None
                if not doc:
                    continue
                name, description, body = doc
                if name.lower() in installed:
                    continue
                skill_offer = {"name": name, "description": description, "content": body,
                               "session_file": sf, "project_key": p.get("project_key", "")}
                host.notify(f"✨ 检测到本回合产出了技能文档「{name}」, 可一键保存为插件", "#98c379", sf)
                host.notify(json.dumps({"type": "skill_offer", "offer": skill_offer}, ensure_ascii=False), "#98c379", sf)
                return

    def offer(sf: str, p: dict) -> None:
        if host.closing:
            return
        try:
            msgs = _load_tail_messages_fast(sf)
        except Exception:  # noqa: BLE001
            return
        market_offer(p, msgs, sf)
        scan_for_skill(msgs, sf, p)

    def on_settled(p: dict) -> None:
        if p.get("suppress_learning") or p.get("stop_reason") in ("aborted", "error"):
            return
        sf = p.get("session_file") or ""
        if not sf or not Path(sf).is_file():
            return
        threading.Timer(1.5, offer, args=(sf, p)).start()  # let the JSONL flush first

    host.bus.on("agent_settled", on_settled)


def save_offered_skill(name: str, content: str) -> tuple[bool, str]:
    """Called by the API route when the user clicks "保存为技能" on a skill_offer notice."""
    import ext_store
    return ext_store.import_skill_from_session(name, content)


# ====================================================================================
# market-native-lifecycle — replaces the Qt menu/widget reconciliation of Pix
# ====================================================================================

def setup_market_native_lifecycle(host: WebPluginHost) -> None:
    """When a native plugin is enabled/disabled, tell open chats what changed.

    Pix showed/hid menu actions and restarted idle runtimes here. On the web the renderer
    already reflects feishu/phone/UML gates from `/api/native-market`; what is missing is
    the "skills / prompts / MCP changed → takes effect in new sessions" notice.
    """
    def on_state_changed(p: dict) -> None:
        if p.get("change") == "adaptation" or not isinstance(p.get("plugin_id"), str):
            return
        plugin = p.get("plugin") if isinstance(p.get("plugin"), dict) else {}
        needs_runtime = p["plugin_id"] in ("pix-cad-3d", "pix-game-engines", "pix-remote-ssh") or any(
            plugin.get(k) for k in ("skill_md", "prompt_md", "mcp"))
        if needs_runtime:
            host.notify("插件已变更：技能 / 提示模板 / MCP 将在新会话或重新打开对话后生效。", "#c9a227", "")

    host.bus.on("plugin_state_changed", on_state_changed)


# ====================================================================================
# install
# ====================================================================================

def install_builtin_plugins(host: WebPluginHost) -> None:
    setup_task_log(host)
    setup_memory_extract(host)
    setup_skill_saver(host)
    setup_market_native_lifecycle(host)
    from builtin_plugins_bridges import install_bridges
    install_bridges(host)
