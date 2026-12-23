"""One ephemeral Pi text turn for an already-authorized DSH caller."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import tempfile

import pi_backend

__all__ = ["run_agent"]

_TIMEOUT_SECONDS = 90
_MAX_OUTPUT_BYTES = 256 * 1024
_FLAGS = (
    "--print", "--mode", "text", "--offline", "--no-approve",
    "--no-session", "--no-tools", "--no-mcp", "--no-extensions",
    "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files",
    # --no-context-files alone does not suppress SYSTEM.md or APPEND_SYSTEM.md.
    "--system-prompt", "You are a text-only assistant.",
    "--append-system-prompt", "Answer using only the supplied message.",
)


class _AgentError(RuntimeError):
    """Only fixed diagnostics, safe to pass back to the caller."""


def _command() -> list[str]:
    argv = pi_backend.resolve_pi_argv()
    if not argv:
        raise _AgentError("Pi CLI unavailable")
    # The resolver can fall back to cmd /c or include custom flags (notably
    # explicit -e paths, which override --no-extensions). Accept only a direct
    # executable or a runtime with a single script entry point.
    exe = Path(argv[0])
    if (
        exe.stem.lower() in {"cmd", "powershell", "pwsh", "sh", "bash", "zsh", "dash"}
        or exe.suffix.lower() in {".cmd", ".bat"}
        or len(argv) > 2
        or (len(argv) == 2 and (argv[1].startswith(("-", "@")) or not Path(argv[1]).is_file()))
    ):
        raise _AgentError("Unsupported Pi CLI command")
    # Resolve script paths before switching to the temporary cwd.
    scripts = [str(Path(arg).absolute()) for arg in argv[1:]]
    return [argv[0], *scripts, *_FLAGS]


def _environment() -> dict[str, str]:
    # Keep Pi's own provider settings/auth, never Pix's launch/bridge state.
    return {k: v for k, v in os.environ.items()
            if not k.upper().startswith(("PIX_", "DSH_"))
            and k.upper() not in {"NODE_OPTIONS", "NODE_PATH", "PWD", "OLDPWD",
                                  "PI_CODING_AGENT_SESSION_DIR"}}


async def _exchange(proc: asyncio.subprocess.Process, data: bytes) -> str:
    assert proc.stdout is not None and proc.stdin is not None
    proc.stdin.write(data)
    proc.stdin.close()
    output = bytearray()
    while chunk := await proc.stdout.read(16384):
        output.extend(chunk)
        if len(output) > _MAX_OUTPUT_BYTES:
            raise _AgentError("Pi response too large")
    if await proc.wait():
        raise _AgentError("Pi request failed")
    text = output.decode("utf-8").strip()
    if not text:
        raise _AgentError("Pi returned no text")
    return text


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    # A full paused stdout pipe can otherwise keep asyncio's wait() pending.
    assert proc.stdout is not None
    while await proc.stdout.read(16384):
        pass
    await proc.wait()


async def _run(prompt: str) -> str:
    command = _command()
    with tempfile.TemporaryDirectory(prefix="dsh-agent-") as cwd:
        proc = await asyncio.create_subprocess_exec(
            *command, cwd=cwd, env=_environment(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            return await _exchange(proc, prompt.encode("utf-8"))
        except BaseException:
            # Also drain pipes when the OS already reported an exit, including
            # a short-lived process that exceeded the output cap.
            await asyncio.wait_for(_stop(proc), timeout=5)
            raise


async def run_agent(prompt: str) -> str:
    """Return Pi's text answer; never expose process diagnostics or partial output."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("A non-empty text prompt is required")
    try:
        return await asyncio.wait_for(_run(prompt), timeout=_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise _AgentError("Pi request timed out") from None
    except _AgentError:
        raise
    except Exception:
        raise _AgentError("Pi request failed") from None
