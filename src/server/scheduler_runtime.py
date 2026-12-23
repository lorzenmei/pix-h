"""Scheduled-task runtime for the Web host — a Qt-free port of Pix `_tick_scheduled_tasks` /
`_execute_scheduled_task` (main_window.py). The store, RRULE math and MCP tools were already
present; nothing ever *fired* a task. This module owns the trigger loop.

Design: one asyncio task ticks every 3 s. A due task runs on a headless `ConversationHub`
(its own `AsyncPiSession`, `view=None`, invisible) so the user's open chat is never switched.
The session is reused for `dedicated_chat`, resumed for `existing_chat`, and fresh for
`new_chat_each_run`. Run start/finish are recorded via `scheduled_tasks_store`, the user is
notified through the plugin host, and the catalog is refreshed so the sidebar shows the new chat.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import time
from typing import Any

import config_store
import scheduled_tasks_store as store

log = logging.getLogger(__name__)

TICK_SECONDS = 3.0
PROMPT_TIMEOUT_S = 3600


class SchedulerRuntime:
    def __init__(self, host, *, compaction_busy=None) -> None:
        self.host = host
        self.compaction_busy = compaction_busy
        self.task: asyncio.Task | None = None
        self.hub = None            # headless ConversationHub
        self.active: dict[str, dict] = {}   # task_id -> {session, started_at, session_file}
        self._closing = False

    # ---- lifecycle -------------------------------------------------------------------
    def start(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        self._closing = True
        if self.task is not None and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        if self.hub is not None:
            await self.hub.close()

    async def _loop(self) -> None:
        while not self._closing:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 — the scheduler must never die
                log.warning("scheduler tick failed", exc_info=True)
            await asyncio.sleep(TICK_SECONDS)

    # ---- headless hub ------------------------------------------------------------------
    def _ensure_hub(self):
        if self.hub is not None:
            return self.hub
        from conversation_hub import ConversationHub

        async def send(packet: dict) -> None:
            # Route notices to the real UI (no view tag → every open window sees them).
            await self._broadcast(packet)

        self.hub = ConversationHub(send, self._make_session, compaction_busy=self.compaction_busy)
        self.hub.visible = False
        self.hub.observe = lambda s, packet: None
        self.host.active_hubs.add(self.hub)
        return self.hub

    def _make_session(self, receive):
        from pix_web_server import AsyncPiSession
        return AsyncPiSession(receive, compaction_busy=self.compaction_busy)

    # Only globally-safe packets may cross from the headless hub into the user's UI.
    #
    # Everything else is *session-scoped*: forwarding it with a `view` tag (as send_scoped does)
    # makes the frontend view-filter useless, so
    #   - `pi_event`  → the scheduled chat's answer stream is rendered inside the user's open chat (and
    #                   its `agent_settled` clears that chat's streaming state),
    #   - `connected` → the frontend adopts the scheduled sessionFile as the active session, which
    #                   switches the composer draft into the scheduled chat,
    #   - `queue` / `boost_state` / `rpc_offline` → overwrite the open chat's queue and status.
    # The scheduled chat's own content must stay in its session file; the user is told via
    # `task_finished` (completion card) plus the scheduler's own host notices.
    _BROADCAST_ALLOWED = frozenset({"catalog_changed", "task_finished"})

    async def _broadcast(self, packet: dict) -> None:
        """Forward only global notifications from the headless hub to every real UI hub."""
        ptype = packet.get("type")
        if ptype not in self._BROADCAST_ALLOWED:
            return
        if ptype == "catalog_changed":
            # Never leak the scheduler's own runningFiles: an empty list would clear the run rings
            # of the conversations the user is actually watching.
            packet = {"type": "catalog_changed"}
        for h in list(self.host.active_hubs):
            if h is self.hub:
                continue
            try:
                await h.send_scoped(packet)
            except Exception:  # noqa: BLE001
                pass

    # ---- tick ---------------------------------------------------------------------------
    async def tick(self, now: float | None = None) -> str | None:
        """Pix semantics: `pending_run_now` first, else ACTIVE and `next_run_at <= now`; ≤1 task per tick."""
        now = time.time() if now is None else now
        for t in store.list_tasks():
            tid = t.get("id")
            if not tid or tid in self.active:
                continue
            if t.get("pending_run_now"):
                await self.execute(tid, now=now)
                return tid
            if (t.get("status") or "ACTIVE").upper() == "ACTIVE":
                nxt = t.get("next_run_at")
                if nxt is not None and float(nxt) <= now:
                    await self.execute(tid, now=now)
                    return tid
        return None

    async def run_now(self, task_id: str) -> bool:
        t = store.get_task(task_id)
        if not t or task_id in self.active:
            return False
        store.request_run_now(task_id)
        await self.execute(t["id"])
        return True

    # ---- execute -------------------------------------------------------------------------
    async def execute(self, task_id: str, *, now: float | None = None) -> None:
        t = store.get_task(task_id)
        if not t:
            return
        prompt = (t.get("prompt") or "").strip()
        if not prompt:
            return
        name = t.get("name") or "Scheduled task"
        runs_in = t.get("runs_in") or "dedicated_chat"
        raw_proj = (t.get("project_path") or "").strip()
        proj_key = raw_proj if (raw_proj and Path(raw_proj).is_dir()) else config_store.PROJECTLESS_KEY
        target_sf = (t.get("target_session_file") or "").strip()

        if runs_in == "new_chat_each_run":
            use_sf, start_empty = None, True
        elif runs_in == "existing_chat" and target_sf and Path(target_sf).is_file():
            use_sf, start_empty = target_sf, False
        else:
            use_sf = target_sf if (target_sf and Path(target_sf).is_file()) else None
            start_empty = not use_sf

        store.record_task_run_started(task_id, session_file=use_sf or "")
        policy = t.get("notification_policy") or "important_updates"
        if policy != "failed_runs_only":
            self.host.notify(f"🕒 正在运行定时任务: {name}", "#c9a227", "")

        hub = self._ensure_hub()
        try:
            # allow_adopt=False: never steal a session a user's UI hub is still driving.
            session = await hub.select(proj_key, use_sf or "", start_empty, view=None, allow_adopt=False)
        except Exception as exc:  # noqa: BLE001
            store.record_task_run_finished(task_id, ok=False, summary=str(exc)[:200], mark_unread=False)
            self.host.notify(f"⚠ 定时任务启动失败: {name}: {exc}", "#e06c75", "")
            return
        if runs_in == "dedicated_chat" and start_empty and session.session_file:
            store.update_task(task_id, target_session_file=session.session_file)
        self.active[task_id] = {"session": session, "started_at": time.time(), "session_file": session.session_file}

        # Apply the task's model / reasoning for this run (Pix: set_model + set_thinking_level).
        model_spec = (t.get("model") or "").strip()
        if model_spec:
            prov, mid = model_spec.split("/", 1) if "/" in model_spec else ("", model_spec)
            if not prov:
                cur = getattr(session, "_model", None) or {}
                prov = cur.get("provider") or "custom"
            await session._rpc_reply({"type": "set_model", "provider": prov, "modelId": mid})
        reasoning = (t.get("reasoning_effort") or "").strip()
        if reasoning:
            await session.send_cmd({"type": "set_thinking_level", "level": reasoning})
        if start_empty and runs_in == "dedicated_chat" and session.session_file:
            config_store.set_session_name(session.session_file, name, automatic=False)

        entry = {"text": prompt, "attachments": [], "images": []}
        if session.running:
            hub.queues.setdefault(session, []).append({**entry, "origin": "scheduled"})
        elif not await hub._send_entry(session, entry):
            store.record_task_run_finished(task_id, ok=False, summary="Pi 后端未运行", mark_unread=False)

    # ---- completion (called from the session settle hook) ------------------------------------
    async def on_session_settled(self, session) -> None:
        for task_id, info in list(self.active.items()):
            if info["session"] is not session:
                continue
            del self.active[task_id]
            result = getattr(session, "last_completion", None)
            ok = bool(result and result.status == "success")
            summary = (result.reply if result else "")[:200]
            store.record_task_run_finished(task_id, session_file=session.session_file or "", ok=ok,
                                           summary=summary, mark_unread=True)
            if not ok:
                t = store.get_task(task_id) or {}
                self.host.notify(f"⚠ 定时任务未成功完成: {t.get('name') or task_id}", "#e06c75", "")
        # Refresh the sidebar so a newly created scheduled chat appears.
        await self._broadcast({"type": "catalog_changed", "runningFiles": []})
