"""Pix native cpolar public tunnel supervisor for the authenticated phone bridge."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import re
import subprocess
import time

import config_store
import phone_bridge
import tunnel_providers as providers
from tunnel_routing import SmartRouter

STARTUP_SECONDS = 45.0
EXIT_SECONDS = 2.0
INSPECT_GRACE_SECONDS = 2.0
INSPECT_POLL_SECONDS = 1.5
INSPECT_STEADY_SECONDS = 30.0
DAILY_REFRESH_SECONDS = 86400.0
MAX_RETRIES = 3

_TOKEN = re.compile(r"[A-Za-z0-9_-]{6,128}")
_JOB_HANDLE: int | None = None


def valid_phone_token(token: object) -> bool:
    """Compatible with the persisted random hexadecimal pairing tokens used by Pix."""
    return isinstance(token, str) and _TOKEN.fullmatch(token) is not None


def _validate_target(port: object, token: object) -> tuple[int, str]:
    if type(port) is not int or not 1024 <= port <= 65535 or not valid_phone_token(token):
        raise ValueError("手机监控端必须在有效本地端口上启用配对验证")
    return port, str(token)


def _bind_process_to_job(pid: int) -> None:
    """Attach child process to a Windows Job Object with KILL_ON_JOB_CLOSE so crashes leave no orphan cpolar."""
    global _JOB_HANDLE
    if os.name != "nt" or not pid:
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        if _JOB_HANDLE is None:
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return

            class _Basic(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _Io(ctypes.Structure):
                _fields_ = [(name, ctypes.c_uint64) for name in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
                )]

            class _Ext(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _Basic),
                    ("IoInfo", _Io),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = _Ext()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return
            _JOB_HANDLE = int(job)

        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(0x0100 | 0x0001, False, int(pid))  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if handle:
            try:
                k32.AssignProcessToJobObject(wintypes.HANDLE(_JOB_HANDLE), handle)
            finally:
                k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        pass


def _append_tunnel_log(text: str, *, secrets: list[str] | None = None) -> None:
    """Append redacted cpolar output to ~/.pi/pix/tunnel.log (capped at 256KB)."""
    if not text:
        return
    try:
        path = config_store.PIX_DIR / "tunnel.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        old = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        if len(old) > 262144:
            old = old[-131072:]
        clean = config_store.redact_sensitive_text(text, secrets or [])
        path.write_text(old + clean, encoding="utf-8")
    except OSError:
        pass


def _diagnose_log(log_tail: str, fallback: str) -> str:
    low = log_tail.lower()
    if any(m in low for m in ("no such host", "temporary failure in name resolution", "nodename nor servname")):
        return f"{fallback}（日志显示隧道服务域名 DNS 解析失败，请检查网络或 DNS 设置）"
    if 'unavailable' in low or 'context deadline exceeded' in low:
        return f'{fallback}（远端认证服务不可用或超时）'
    if "i/o timeout" in low:
        return f"{fallback}（日志显示连接隧道服务超时，请检查网络）"
    if "authtoken" in low and ("invalid" in low or "expired" in low or "fail" in low):
        return f"{fallback}（请检查隧道凭据是否有效）"
    return fallback


async def _drain(stream) -> None:
    if stream is None:
        return
    while await stream.read(65536):
        pass


async def _terminate(process) -> None:
    if process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), EXIT_SECONDS)
            return
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    await asyncio.wait_for(process.wait(), EXIT_SECONDS)


class BridgeTunnel:
    """Legacy cpolar host, or owner of a smart router with isolated child processes."""

    def __init__(self, *, on_url: Callable[[str], None] | None = None) -> None:
        self.state = "stopped"
        self.error = ""
        self.detail = ""
        self.url = ""
        self._on_url = on_url
        self.router: SmartRouter | None = None
        self._provider = 'cpolar'
        self._managed = False
        # A renewed static domain is a new daily notification, not a duplicate.
        self.refresh_cycle = 0
        self._refresh_due: float | None = None
        self._task: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None
        self._process = None
        self._log_tail = ""

    def start(self, port: int, token: str) -> None:
        port, token = _validate_target(port, token)
        if self._task and not self._task.done():
            return
        if self._process is not None or (self.router and (self.router.active or self.router.candidate)):
            raise ValueError("请先停止未退出的公网隧道")
        self.router = None
        try:
            opts = providers.settings(config_store.load_pix_config())
        except ValueError as exc:
            self.state, self.error, self.detail = 'error', 'routing-failed', str(exc)
            return
        if opts['smart']:
            self._stop = asyncio.Event()
            self.router = SmartRouter(self, opts, BridgeTunnel)
            self.state, self.error, self.detail, self.url = 'starting', '', '', ''
            self._task = asyncio.create_task(self.router.run(port, token, self._stop))
            return
        exe = phone_bridge.find_cpolar()
        if not exe:
            self.state, self.error, self.detail = "error", "not-installed", ""
            return
        self._stop = asyncio.Event()
        self._refresh_due = None
        self.state, self.error, self.detail, self.url = "starting", "", "", ""
        self._log_tail = ""
        self._task = asyncio.create_task(self._supervise(exe, port, token, self._stop))

    async def stop(self) -> None:
        self.url = ""
        if self._task and not self._task.done():
            self.state = "stopping"
            if self._stop is not None:
                self._stop.set()
            await asyncio.shield(self._task)
        if self.router:
            await self.router.close()
            if self.router.active or self.router.candidate:
                raise RuntimeError('未能停止所有隧道，请重试停止')
            self.router = None
        if not await self._reap():
            raise RuntimeError("无法停止 cpolar，请在系统进程管理器中结束它")
        self.state, self.error, self.detail = "stopped", "", ""

    async def _reap(self) -> bool:
        if self._process is not None:
            drain = asyncio.create_task(_drain(self._process.stdout))
            try:
                await _terminate(self._process)
            except (OSError, asyncio.TimeoutError):
                self.state, self.error = "error", "cleanup-failed"
                return False
            finally:
                drain.cancel()
                await asyncio.gather(drain, return_exceptions=True)
            self._process = None
        return True

    async def _ensure_bound(self, exe: str) -> bool:
        if await asyncio.to_thread(phone_bridge.cpolar_bound):
            return True
        stored = str(config_store.load_pix_config().get("cpolar_authtoken") or "").strip()
        if not stored:
            self.state, self.error, self.detail = "error", "cpolar-notbound", ""
            return False
        ok, msg = await asyncio.to_thread(phone_bridge.bind_cpolar, exe, stored)
        if not ok:
            self.state, self.error = "error", "cpolar-notbound"
            self.detail = config_store.redact_sensitive_text(msg, [stored])
            return False
        return True

    async def run_provider(self, name, port, token, stop):
        """One attempt only: backoff and recovery belong to the router."""
        self._managed = True
        self._provider = name
        cfg = config_store.load_pix_config()
        opts = providers.settings(cfg)
        if name not in opts['order'] or not opts['smart']:
            return '未授权'
        exe = providers.executable(name)
        if not exe:
            return '未检测到客户端'
        if not providers.configured(name, cfg, opts):
            return '请检查隧道凭据和配置'
        if name == 'cpolar' and not await self._ensure_bound(exe):
            return '请检查 cpolar 绑定'
        if name == 'natapp' and port != cfg.get('phone_natapp_port'):
            return '本地端口已变更，请核对 NATAPP 控制台映射'
        result = await self._run_once(exe, port, token, stop)
        fallback = {'startup-timeout': '获取公网地址超时', 'launch-failed': '客户端启动失败',
                    'cleanup-failed': '客户端无法停止'}.get(result, '客户端已退出')
        return _diagnose_log(self._log_tail, fallback)

    async def _supervise(self, exe: str, port: int, token: str, stop: asyncio.Event) -> None:
        if stop.is_set():
            return
        if not await self._ensure_bound(exe):
            return
        retries = 0
        while not stop.is_set():
            outcome = await self._run_once(exe, port, token, stop)
            if stop.is_set():
                break
            if outcome == "refresh":
                retries = 0
                self.state, self.error, self.detail, self.url = "starting", "", "", ""
                continue
            if outcome in ("launch-failed", "cleanup-failed"):
                break
            if retries < MAX_RETRIES:
                retries += 1
                delay = min(20.0, 5.0 * (2 ** (retries - 1)))
                self.state = "starting"
                self.error = ""
                self.detail = f"公网隧道断开，{int(delay)}s 后自动重连（第 {retries}/{MAX_RETRIES} 次）…"
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                    break
                except asyncio.TimeoutError:
                    continue
            self.state = "error"
            self.error = outcome
            self.detail = _diagnose_log(
                self._log_tail,
                "公网隧道启动超时" if outcome == "startup-timeout" else "cpolar 进程意外退出",
            )
            break
        if self._process is None and stop.is_set():
            self.state, self.error, self.detail, self.url = "stopped", "", "", ""

    async def _run_once(self, exe: str, port: int, token: str, stop: asyncio.Event) -> str:
        self._log_tail = ""
        name = self._provider
        inspect_port = await asyncio.to_thread(phone_bridge.free_inspect_port) if name == 'cpolar' else 0
        try:
            if stop.is_set():
                return "stopped"
            with providers.launch_args(name, str(exe), port, inspect_port) as (args, env):
                self._process = await asyncio.create_subprocess_exec(
                    *args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    **({'env': env} if env is not None else {}),
                )
                try:
                    if getattr(self._process, 'pid', None):
                        _bind_process_to_job(int(self._process.pid))
                    _append_tunnel_log(
                        f"\n===== {time.strftime('%m-%d %H:%M:%S')} tunnel_start: {name} port={port} inspect={inspect_port} =====\n",
                        secrets=[token],
                    )
                    return await self._watch(self._process.stdout, inspect_port, token, stop)
                finally:
                    self.url = ''
                    if not await self._reap():
                        return 'cleanup-failed'
        except (OSError, ValueError, RuntimeError):
            if self.error != "cleanup-failed":
                self.state, self.error, self.detail = "error", "launch-failed", ""
            return "launch-failed"

    def _publish_url(self, origin: str) -> None:
        changed = origin != self.url
        self.url = origin
        self.state = "running"
        self.error = ""
        self.detail = ""
        if changed and self._on_url is not None:
            try:
                self._on_url(origin)
            except Exception:  # noqa: BLE001
                pass

    async def _watch(self, stdout, inspect_port: int, token: str, stop: asyncio.Event) -> str:
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        latest_origin = ""
        publishing = False

        def observe(origin: str) -> None:
            nonlocal latest_origin
            if stop.is_set():
                return
            latest_origin = origin
            if publishing:
                if origin != self.url:
                    self._publish_url(origin)
            elif not ready.done():
                ready.set_result(None)

        async def read_output() -> None:
            while line := await stdout.readline():
                chunk = line.decode("utf-8", errors="replace")
                self._log_tail = (self._log_tail + chunk)[-3000:]
                # Provider stdout may contain credentials and request URLs. Never
                # persist raw smart-mode output, even when no known token matches.
                if not self._managed:
                    _append_tunnel_log(chunk, secrets=[token])
                # Only look at the latest line. An old URL in the diagnostic
                # tail must not override a newer URL discovered by inspection.
                if origin := providers.published_origin(self._provider, chunk):
                    observe(origin)

        async def poll_inspector() -> None:
            if self._provider == 'natapp':
                # A configured origin is only a candidate, never proof of readiness.
                observe(providers.settings(config_store.load_pix_config())['natappUrl'])
                return
            if self._provider != 'cpolar':
                return
            try:
                await asyncio.wait_for(stop.wait(), timeout=INSPECT_GRACE_SECONDS)
                return
            except asyncio.TimeoutError:
                pass
            while not stop.is_set():
                urls = await asyncio.to_thread(phone_bridge.query_ngrok_style_tunnels, inspect_port, 1.0)
                if urls:
                    observe(urls[0])
                interval = INSPECT_STEADY_SECONDS if ready.done() else INSPECT_POLL_SECONDS
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval)
                    return
                except asyncio.TimeoutError:
                    pass

        output_task = asyncio.create_task(read_output())
        inspect_task = asyncio.create_task(poll_inspector())
        stop_task = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait(
                (ready, output_task, stop_task),
                timeout=STARTUP_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop.is_set():
                return "stopped"
            if output_task.done():
                return "exited"
            if not ready.done():
                return "startup-timeout"
            if self._managed:
                publishing = True
                self._publish_url(latest_origin)
                await asyncio.wait((output_task, stop_task), return_when=asyncio.FIRST_COMPLETED)
                return 'stopped' if stop.is_set() else 'exited'
            # Anchor to the first successful public connection. Short disconnects
            # must not postpone tomorrow's refresh. A reconnect after a long sleep
            # already refreshed the tunnel: publish once, never replay missed days.
            now = time.monotonic()
            if self._refresh_due is not None and now >= self._refresh_due:
                self.refresh_cycle += 1
                self._refresh_due = None
            if self._refresh_due is None:
                self._refresh_due = now + DAILY_REFRESH_SECONDS
            publishing = True
            self._publish_url(latest_origin)
            while not stop.is_set():
                remaining = self._refresh_due - time.monotonic()
                if remaining <= 0:
                    _append_tunnel_log(f"[{time.strftime('%m-%d %H:%M:%S')}] daily 24h cpolar refresh\n")
                    return "refresh"
                # Re-evaluate the deadline after suspend instead of relying on one
                # Windows wait whose timeout can exclude time spent asleep.
                done, _ = await asyncio.wait((output_task, stop_task), timeout=min(60.0, remaining),
                                             return_when=asyncio.FIRST_COMPLETED)
                if done:
                    return "stopped" if stop.is_set() else "exited"
            return "stopped"
        finally:
            for task in (ready, output_task, inspect_task, stop_task):
                task.cancel()
            await asyncio.gather(output_task, inspect_task, stop_task, return_exceptions=True)
