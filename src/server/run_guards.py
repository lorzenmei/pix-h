"""Ported drift / stuck-task guards for a running Pi turn (from Pix desktop `_check_hung_tool_processes`
and the `agent_settled` auto-continue recovery).

Three layered defenses against an AI run "跑飞" (running away):

1. **Per-tool no-response timeout** — a fixed inactivity window per call, refreshed by
   `tool_execution_update`. Subagent calls get room for their own watchdog/timeout first.
   Every outstanding tool expired → request abort once; the task is NOT auto-resent.
2. **Stream silence watchdog** — no event at all for 300s while no tool is running
   (and not compacting/retrying) → abort at most 3 times per run, which lets the
   auto-continue below resume the turn.
3. **Auto-continue recovery** — when a run settles for a recoverable reason (stall abort,
   thinking-only reply, websocket/content-filter truncation) send a bounded "continue"
   prompt at most 3 times, never with `streamingBehavior` (it is a fresh turn).

Nothing here kills a legitimately long tool: timeouts are measured per tool and refreshed
by partial results. All user-facing strings are Chinese like the original.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
import time

# Keep in sync with Pix desktop main_window.py (`_check_hung_tool_processes`).
STREAM_SILENCE_TIMEOUT_S = 300.0
MAX_STALL_RECOVERIES = 3
MAX_AUTO_CONTINUES = 3
TOOL_TIMEOUT_FLOOR_S = 305.0
TOOL_TIMEOUT_GRACE_S = 15.0
BASH_DEFAULT_TIMEOUT_S = 300.0
# The worker checks for stream stalls at 600s (after its first meaningful output).
SUBAGENT_INACTIVITY_FLOOR_S = 630.0
SUBAGENT_WAIT_DEFAULT_S = 600.0
SUBAGENT_WAIT_MAX_S = 3600.0
_SUBAGENT_TOOLS = frozenset({'subagent_run', 'subagent_send', 'subagent_wait'})
WATCH_INTERVAL_S = 3.0

# Injectable for tests; production uses time.monotonic.
_clock = time.monotonic


def _now() -> float:
    return _clock()

CONTINUE_DEFAULT = "Continue immediately from your last thought and execute the next tool call or provide your response."
CONTINUE_TRUNCATED = (
    "Continue immediately from the exact point where your previous response was cut off, "
    "without repeating earlier sections."
)
_CANCELLED_REQUEST_RE = re.compile(
    r"^\s*(?:(?:request|retry)\s+cancel(?:l)?ed|(?:this|the)\s+operation\s+was\s+aborted)\s*\.?\s*$",
    re.I,
)


def is_cancelled_request_error(message: str) -> bool:
    """True for an aborted request, not a provider failure.

    Pix's request-coordinator extension raises `new Error("Request cancelled")` when Pi aborts an
    in-flight request (for example because the RPC session was shut down). Pi persists that text as
    the assistant `errorMessage`, so it must be recognised as an interruption and resumed rather
    than shown to the user as a provider error.
    """
    return bool(_CANCELLED_REQUEST_RE.match(str(message or "")))


def _finite_number(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return 0.0
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return 0.0
    return value if math.isfinite(value) else 0.0


@dataclass
class _ToolTimer:
    inactivity_window: float
    deadline: float
    warned: bool = False
    codemode: bool = False
    parent: str | None = None


@dataclass
class RunGuards:
    """Mutable per-run guard state; owned by one AsyncPiSession."""

    enabled: bool = True
    tools: dict[str, _ToolTimer] = field(default_factory=dict)
    last_event_at: float = 0.0
    stall_recoveries: int = 0
    auto_continues: int = 0
    stall_recovering: bool = False
    tool_timeout_aborting: bool = False
    last_notice_at: float = 0.0
    # Set by the session when a watchdog abort was requested; consumed on settle.
    pending_recovery: str | None = None

    # ---- lifecycle
    def reset(self) -> None:
        """Per-run state (called on agent_start). Continues persist across a recovery chain."""
        self.tools.clear()
        self.stall_recoveries = 0
        self.stall_recovering = False
        self.tool_timeout_aborting = False
        self.pending_recovery = None
        self.touch()

    def new_user_turn(self) -> None:
        """A genuine user prompt arrives: fresh budget for the next recovery chain."""
        self.reset()
        self.auto_continues = 0

    def touch(self) -> None:
        self.last_event_at = _now()

    # ---- tool bookkeeping
    @staticmethod
    def tool_deadline(args: object, tool_name: str = "") -> float:
        """Return the inactivity window in seconds, not a wall-clock deadline."""
        params = args if isinstance(args, dict) else {}
        explicit = _finite_number(params.get("timeout"))
        floor = TOOL_TIMEOUT_FLOOR_S
        if tool_name == "subagent_wait":
            # Match the local tool's seconds, default and clamp before adding grace.
            seconds = _finite_number(params.get("timeout_seconds")) or SUBAGENT_WAIT_DEFAULT_S
            base = max(1.0, min(SUBAGENT_WAIT_MAX_S, seconds))
        elif tool_name in ("subagent_run", "subagent_send"):
            floor = SUBAGENT_INACTIVITY_FLOOR_S
            # The in-process schemas have no timeout of their own; honor explicit
            # duration hints from callers when units are named, not by magnitude.
            base = max(explicit, _finite_number(params.get("timeout_seconds")),
                       _finite_number(params.get("timeout_ms")) / 1000.0)
        else:
            base = explicit if explicit > 0 else (BASH_DEFAULT_TIMEOUT_S if tool_name == "bash" else 0.0)
        return max(floor, base + TOOL_TIMEOUT_GRACE_S)

    def tool_started(self, tool_id: str, args: object = None, tool_name: str = "", *, parent: str | None = None) -> None:
        window = self.tool_deadline(args, tool_name)
        prev = self.tools.get(tool_id)
        owner = self.tools.get(parent) if parent and tool_name in _SUBAGENT_TOOLS else None
        self.tools[tool_id] = _ToolTimer(window, _now() + window, warned=prev.warned if prev else False,
                                        codemode=tool_name == 'codemode', parent=parent if owner and owner.codemode else None)
        self.touch()

    def tool_progress(self, tool_id: str) -> None:
        """Refresh the original inactivity window; do not accumulate time since start."""
        timer = self.tools.get(tool_id)
        if timer is not None:
            timer.deadline = _now() + timer.inactivity_window
        self.touch()

    def tool_finished(self, tool_id: str) -> None:
        timer = self.tools.pop(tool_id, None)
        if timer and timer.parent:
            self.tool_progress(timer.parent)  # The script can now resume with this result.
        else:
            self.touch()

    # ---- decisions (pure; the session performs the side effects)
    def expired_tools(self, now: float | None = None) -> list[str]:
        now = _now() if now is None else now
        # A codemode script awaiting a known child is not silent. No tool name
        # or text from a result is inferred as a relationship; the RPC gives it.
        waiting_parents = {t.parent for t in self.tools.values() if t.parent and now < t.deadline}
        return [tid for tid, t in self.tools.items() if now >= t.deadline and tid not in waiting_parents]

    def should_abort_for_tools(self, now: float | None = None) -> tuple[bool, list[str]]:
        """True when EVERY outstanding tool has expired and we have not yet aborted for it."""
        if not self.tools or self.tool_timeout_aborting:
            return False, []
        expired = self.expired_tools(now)
        if len(expired) != len(self.tools):
            return False, expired
        self.tool_timeout_aborting = True
        return True, expired

    def is_silent(self, now: float | None = None) -> bool:
        if self.tools or not self.last_event_at:
            return False
        now = _now() if now is None else now
        return (now - self.last_event_at) >= STREAM_SILENCE_TIMEOUT_S

    def can_recover_stall(self) -> bool:
        if self.stall_recoveries >= MAX_STALL_RECOVERIES or self.stall_recovering:
            return False
        self.stall_recoveries += 1
        self.stall_recovering = True
        self.touch()
        return True

    def take_pending_recovery(self) -> str | None:
        reason, self.pending_recovery = self.pending_recovery, None
        return reason

    def next_auto_continue(self, reason: str) -> str | None:
        """Return the continue prompt if this settle is recoverable, else None."""
        if self.auto_continues >= MAX_AUTO_CONTINUES:
            return None
        self.auto_continues += 1
        if reason == "stall":
            return CONTINUE_DEFAULT
        if reason == "truncated":
            return CONTINUE_TRUNCATED
        return CONTINUE_DEFAULT


TOOL_TIMEOUT_NOTICE = "⚠ 工具长时间无响应，已请求中止；不会自动重发任务。请确认工具执行结果后再决定是否继续；如仍未停止，可手动中止。"
TOOL_EXPIRED_NOTICE = "⚠ 工具 {tool_id} 已超过无响应时限。"
STALL_NOTICE = "⚠ 任务已 {seconds} 秒无任何响应，正在自动恢复继续 ({n}/{max})…"
STALL_GAVE_UP_NOTICE = "⚠ 任务多次长时间无响应，已停止自动恢复；请手动中止或重新发送任务。"
