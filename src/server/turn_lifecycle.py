"""Track an RPC run through tool phases, retries and the terminal settle event."""
from __future__ import annotations

from dataclasses import dataclass
import time
from uuid import uuid4


@dataclass(frozen=True)
class TurnResult:
    id: str
    status: str
    elapsed_ms: int
    finished_at: int
    reply: str
    error: str = ""


def idle_state(data: dict) -> bool:
    """Legacy fallback needs an explicit idle answer, not a missing/falsey value."""
    count = data.get("pendingMessageCount", 0)
    return (data.get("isStreaming") is False and type(count) is int and count == 0
            and data.get("isCompacting", False) is False and data.get("isRetrying", False) is False)


def _assistant_result(message: dict) -> tuple[str, str, str]:
    reason = message.get("stopReason")
    error_text = str(message.get("errorMessage") or "").strip()[:2000]
    if reason in ("error", "aborted"):
        return reason, "", error_text
    if reason not in (None, "stop", "end_turn", "stop_sequence") or message.get("errorMessage"):
        return "unknown", "", error_text
    content = message.get("content")
    if isinstance(content, str):
        reply = content[:3000].strip()
    else:
        if not isinstance(content, list):
            return "unknown", "", error_text
        parts, left = [], 3000
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("toolCall", "tool_use"):
                return "unknown", "", error_text
            if left and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"][:left])
                left -= len(parts[-1])
        reply = "".join(parts).strip()
    return ("success", reply, error_text) if reply else ("unknown", "", error_text)


class TurnLifecycle:
    """One logical run, including intermediate model/tool phases and auto retries."""
    def __init__(self):
        self.run_id = ""
        self.started = 0.0
        self.revision = 0
        self.native_seen = False
        self.recovered = False
        self.end_seen = self.retrying = self.compacting = False
        self.tools: set[str] = set()
        self.tools_overflow = False
        self.status, self.reply, self.error = "unknown", "", ""

    @property
    def probe_key(self) -> tuple[str, int] | None:
        if (self.run_id and self.end_seen and not self.retrying and not self.compacting
                and not self.tools and not self.tools_overflow):
            return self.run_id, self.revision
        return None

    def observe(self, rec: dict) -> None:
        kind = rec.get("type")
        if kind == "agent_start":
            if not self.run_id:
                self.run_id = uuid4().hex
                self.started = time.monotonic()
                self.compacting = self.tools_overflow = False
                self.tools.clear()
            self.end_seen = self.retrying = False
            self.status, self.reply, self.error = "unknown", "", ""
        elif not self.run_id:
            return
        elif kind == "agent_end":
            if rec.get("willRetry"):
                self.retrying = True
                self.end_seen = False
            else:
                self.end_seen = True
        elif kind in ("auto_retry_start", "summarization_retry_scheduled"):
            self.retrying = True
        elif kind == "auto_retry_end":
            self.retrying = False
            if rec.get("success"):
                self.end_seen = False
            else:
                value = rec.get("finalError")
                detail = value.strip()[:2000] if isinstance(value, str) else ""
                if self.status == "aborted" or detail.casefold() == "retry cancelled":
                    self.status, self.reply, self.error = "aborted", "", ""
                else:
                    self.status, self.reply, self.error = "error", "", detail or self.error
                self.end_seen = True
        elif kind == "summarization_retry_finished":
            self.retrying = False
        elif kind in ("compaction_start", "auto_compaction_start"):
            self.compacting = True
        elif kind in ("compaction_end", "auto_compaction_end"):
            self.compacting = False
            if rec.get("willRetry"):
                self.end_seen = False
        elif isinstance(kind, str) and kind.startswith(("message_", "tool_execution_", "turn_")):
            self.end_seen = False
            message = rec.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                if kind == "message_end":
                    self.status, self.reply, self.error = _assistant_result(message)
                elif kind == "message_start":
                    self.status, self.reply, self.error = "unknown", "", ""
            tool = rec.get("toolCallId")
            if isinstance(tool, str):
                if kind == "tool_execution_start":
                    if len(self.tools) < 512 and len(tool) <= 256:
                        self.tools.add(tool)
                    else:
                        self.tools_overflow = True
                elif kind == "tool_execution_end":
                    self.tools.discard(tool)
        else:
            return
        self.revision += 1

    def acknowledge_abort(self, run_id: str) -> None:
        if run_id and self.run_id == run_id:
            self.status, self.reply = "aborted", ""
            self.error = ""  # a user-requested abort is not a provider failure
            self.end_seen = True
            self.revision += 1

    def finish(self, *, native: bool) -> TurnResult | None:
        if native:
            # A late, untagged native record from a recovered run must not stop
            # the next run before that run has its own terminal indication.
            if self.recovered and self.run_id and not self.end_seen:
                return None
            self.native_seen = True
        if not self.run_id:
            return None
        result = TurnResult(self.run_id, self.status, max(0, round((time.monotonic() - self.started) * 1000)),
                            int(time.time() * 1000), self.reply, self.error)
        self.run_id = ""
        self.recovered |= not native
        self.reply = ""
        self.error = ""
        return result
