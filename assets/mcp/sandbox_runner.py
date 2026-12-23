#!/usr/bin/env python3
"""artifact_run_python 的沙盒子进程执行器 (阶段3).

由 artifacts_mcp_server 以子进程方式调用:
    python sandbox_runner.py <script_path> <result_path> [cwd]

- 在独立进程中 exec 用户/模型代码: 崩溃/OOM 不影响 MCP server 本体,
  sys.argv / sys.stdout / sys.stderr 不再被父进程劫持。
- 环境变量白名单: 仅放行 Python 运行必需项, 所有凭证类变量 (*KEY*/*TOKEN*/
  *SECRET*/*PASSWORD*/AUTH) 一律剥离 — 即使脚本读取 os.environ 也拿不到密钥。
- 执行结果 (ok/stdout/stderr/elapsed) 写入 result_path JSON, 由父进程读取回传。
- 全局硬超时由父进程 wait(timeout) 控制, 本进程超时自杀兜底。
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path

# Python/文档库运行必需的最小环境白名单 (键名大写比较, 支持前缀通配)
_ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
    "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONHOME", "PYTHONPATH",
    "LANG", "LC_ALL",
)

# 凭证类键名片段: 命中即强制剥离 (即使同时被白名单命中)
_SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "AUTH", "CREDENTIAL")

# 脚本运行硬超时兜底 (略大于父进程的 wait 超时)
SELF_TIMEOUT_S = 360


def build_sanitized_env(extra: dict | None = None) -> dict:
    """构造沙盒子进程环境: 白名单放行 − 凭证剥离 + 可选覆盖项。"""
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if any(m in ku for m in _SECRET_MARKERS):
            continue  # 凭证类一律剥离
        if ku in _ENV_ALLOWLIST:
            env[k] = v
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    # 保证子进程 stdout/stderr 不依赖外部控制台
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


def _watchdog(script_path: str) -> None:
    """自杀兜底: 超过 SELF_TIMEOUT_S 仍未退出则强杀 (父进程 wait 超时是第一道)。"""
    deadline = time.monotonic() + SELF_TIMEOUT_S
    while time.monotonic() < deadline:
        time.sleep(1.0)
    os._exit(124)


def run_script(script_path: str, result_path: str, cwd: str = "") -> int:
    started = time.monotonic()
    result: dict = {"ok": False, "stdout": "", "stderr": "", "elapsed": 0.0}
    import contextlib
    import io

    import threading

    def _wd():
        _watchdog(script_path)

    threading.Thread(target=_wd, daemon=True).start()

    if cwd and Path(cwd).is_dir():
        os.chdir(cwd)

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    ok = True
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            code = Path(script_path).read_text(encoding="utf-8")
            ns = {"__name__": "__main__", "__file__": script_path}
            exec(compile(code, script_path, "exec"), ns)  # noqa: S102 — 沙盒边界在进程隔离
    except SystemExit as se:
        if se.code not in (None, 0):
            ok = False
            err_buf.write(f"SystemExit({se.code})")
    except BaseException:  # noqa: BLE001 — 完整 traceback 回传
        ok = False
        err_buf.write(traceback.format_exc())

    # 输出封顶 (防止海量输出撑爆 JSON 回传): 各保留头尾 64KB
    def _clip(s: str, limit: int = 65536) -> str:
        if len(s) <= limit:
            return s
        return s[: limit // 2] + f"\n...[truncated {len(s) - limit} chars]...\n" + s[-limit // 2:]

    result.update({
        "ok": ok,
        "stdout": _clip(out_buf.getvalue()),
        "stderr": _clip(err_buf.getvalue()),
        "elapsed": round(time.monotonic() - started, 3),
    })
    try:
        Path(result_path).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return 3
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: sandbox_runner.py <script> <result_json> [cwd]", file=sys.stderr)
        sys.exit(2)
    sys.exit(run_script(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else ""))
