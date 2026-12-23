"""Pix Embedded Node.js DSH Plugin Host Sidecar manager, npm installer & aiohttp reverse proxy.

Allows installing and running real upstream DSH npm plugins (e.g. `pix plugin --profile web add dsh-pet`)
without rewriting upstream code. Host and client compatibility are reported separately.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
from typing import Any

import aiohttp
from aiohttp import web

import config_store
import dsh_bundle
from dsh_gateway import CapabilityGateway
from dsh_market_discovery import COMMUNITY_MARKET, MARKET_ADAPTER
import pi_backend

log = logging.getLogger(__name__)

_NPM_NAME_RE = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]{0,120}$")
_NPM_VER_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
_NO_STORE = {"Cache-Control": "no-store"}
_HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
})
_SIDECAR_KEY = web.AppKey("dsh_sidecar_manager", object)


def runtime_dir() -> Path:
    custom = os.environ.get("PIX_DSH_RUNTIME_DIR", "").strip()
    root = Path(custom) if custom else (config_store.PIX_DIR / "dsh-runtime")
    root.mkdir(parents=True, exist_ok=True)
    return root


def dsh_home_dir() -> Path:
    custom = os.environ.get("PIX_DSH_HOME", "").strip()
    root = Path(custom) if custom else (config_store.PIX_DIR / "dsh-home")
    root.mkdir(parents=True, exist_ok=True)
    return root


def sidecar_script_path() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / "src" / "dsh_sidecar" / "host.mjs"
            if cand.is_file():
                return cand
    return Path(__file__).resolve().parent.parent / "dsh_sidecar" / "host.mjs"


def _registry_file() -> Path:
    return runtime_dir() / "installed.json"


def _routes_cache_file() -> Path:
    return runtime_dir() / "routes-cache.json"


def _load_cached_routes() -> list[dict[str, str]]:
    """Last known plugin routes, so a request during sidecar startup still reaches the proxy."""
    data = config_store.load_json(_routes_cache_file(), {"routes": []})
    raw = data.get("routes") if isinstance(data, dict) else []
    out: list[dict[str, str]] = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        path = str(r.get("path") or "")[:300]
        if not path.startswith("/"):
            continue
        out.append({
            "kind": "exact" if r.get("kind") == "exact" else "prefix",
            "path": path,
            "pluginId": str(r.get("pluginId") or "")[:200],
        })
    return out


def _save_cached_routes(routes: list[dict[str, str]]) -> None:
    try:
        config_store.save_json(_routes_cache_file(), {"version": 1, "routes": routes})
    except OSError:
        log.debug("Could not persist DSH route cache", exc_info=True)


def list_installed_packages() -> list[dict[str, Any]]:
    data = config_store.load_json(_registry_file(), {"plugins": []})
    items = data.get("plugins") if isinstance(data, dict) else []
    return [x for x in items if isinstance(x, dict) and x.get("id")]


def _is_market_client(row: dict) -> bool:
    return row.get('id') == COMMUNITY_MARKET and row.get('adapter') == MARKET_ADAPTER


def _needs_node() -> bool:
    return any(p.get('enabled') and not _is_market_client(p) for p in list_installed_packages())


def _save_installed_packages(plugins: list[dict[str, Any]]) -> None:
    _registry_file().parent.mkdir(parents=True, exist_ok=True)
    config_store.save_json(_registry_file(), {"version": 1, "plugins": plugins})


def inspect_installed_pkg(npm_name: str, *, rt_dir: Path | None = None) -> dict[str, Any]:
    root = rt_dir or runtime_dir()
    pkg_dir = root / "node_modules" / Path(*npm_name.split("/"))
    pkg_file = pkg_dir / "package.json"
    if not pkg_file.is_file():
        raise FileNotFoundError(f"未找到已安装的 npm 包: {npm_name}")
    pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
    if pkg.get('name') != npm_name:
        raise ValueError('安装的包名与请求不一致')
    host_entry, client_entry = dsh_bundle.entrypoints(pkg_dir, pkg)
    author = pkg.get("author")
    if isinstance(author, dict):
        author = author.get("name") or ""
    dsh_meta = pkg.get("dsh") if isinstance(pkg.get("dsh"), dict) else {}
    return {
        "id": npm_name,
        "npm_name": npm_name,
        "name": str(pkg.get("displayName") or pkg.get("name") or npm_name),
        "version": str(pkg.get("version") or "0.0.0"),
        "description": str(pkg.get("description") or ""),
        "author": str(author or ""),
        "host_entry": host_entry,
        "client_entry": client_entry,
        "has_host": bool(host_entry),
        "has_client": bool(client_entry),
        "dsh": dsh_meta,
    }


def _disable_conflicting_ai_drafts(npm_name: str) -> list[str]:
    """Disable legacy AI-adapted web_plugins clones of `npm_name` so only the real upstream runs."""
    disabled: list[str] = []
    try:
        import dsh_web_plugins
        reg = dsh_web_plugins.WebPluginRegistry()
        for p in reg.list_plugins():
            adapted = p.get("adapted_from")
            if isinstance(adapted, dict) and adapted.get("npm") == npm_name and p.get("enabled"):
                reg.set_enabled(p["id"], False)
                disabled.append(p["id"])
    except Exception:  # noqa: BLE001
        log.debug("skip disabling legacy draft for %s", npm_name, exc_info=True)
    return disabled


def _ensure_runtime_pkg_json(rt_dir: Path) -> None:
    pkg_json = rt_dir / "package.json"
    if not pkg_json.is_file():
        pkg_json.write_text(
            json.dumps({"name": "pix-dsh-runtime", "private": True, "type": "module"}, indent=2),
            encoding="utf-8",
        )


def install_npm_package(
    package_name: str,
    *,
    version: str = "",
    profile: str = "web",
    registry_override: str = "",
    timeout: int = 240,
) -> dict[str, Any]:
    """Install a real upstream DSH npm package into `~/.pi/pix/dsh-runtime/` without AI rewriting."""
    pkg = str(package_name or "").strip()
    if not _NPM_NAME_RE.fullmatch(pkg):
        raise ValueError(f"无效的 npm 包名: {package_name!r}")
    ver = str(version or "").strip()
    if ver and not _NPM_VER_RE.fullmatch(ver):
        raise ValueError(f"无效的版本号: {version!r}")
    if pkg == COMMUNITY_MARKET:
        from dsh_market_adapter import install_client
        return install_client(ver)
    spec = f"{pkg}@{ver}" if ver else pkg

    rt_dir = runtime_dir()
    _ensure_runtime_pkg_json(rt_dir)

    registries = [registry_override] if registry_override else [
        "https://registry.npmmirror.com",
        "https://registry.npmjs.org",
    ]
    last_err = ""
    installed_ok = False
    for reg_url in registries:
        argv = pi_backend.npm_cli_argv([
            "install", "--no-audit", "--no-fund", "--legacy-peer-deps",
            "--registry", reg_url, spec,
        ])
        if not argv:
            raise RuntimeError("未检测到本机 Node.js / npm，请先安装 Node.js 18+。")
        proc = subprocess.run(
            argv,
            cwd=str(rt_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        if proc.returncode == 0:
            installed_ok = True
            break
        last_err = (proc.stderr or proc.stdout or f"npm exit {proc.returncode}").strip()[-800:]

    if not installed_ok:
        raise RuntimeError(f"npm 安装 {spec} 失败: {last_err}")

    info = inspect_installed_pkg(pkg, rt_dir=rt_dir)
    if ver and ver[0].isdigit() and info['version'] != ver:
        raise ValueError('安装版本不匹配，未启用')
    info["enabled"] = True
    info["profile"] = profile or "web"
    info["installed_at"] = time.time()

    previous = next((p for p in list_installed_packages() if p.get("id") == info["id"]), None)
    # A reinstall or upgrade keeps the user's component exclusions on this install record.
    if previous and previous.get("disabled_entries"):
        info["disabled_entries"] = dsh_bundle.normalize_disabled_entries(previous["disabled_entries"])
    existing = [p for p in list_installed_packages() if p.get("id") != info["id"]]
    existing.append(info)
    _save_installed_packages(existing)
    replaced = _disable_conflicting_ai_drafts(pkg)
    return {
        "ok": True,
        "installed": True,
        "plugin": info,
        "version": info["version"],
        "replaced_legacy_drafts": replaced,
        "message": f"已安装原版包 {pkg}@{info['version']}，可用性请查看运行状态。",
    }


def set_entry_enabled(pkg_id: str, entry_id: str, enabled: bool) -> dict[str, Any]:
    """Switch one component of a bundle on or off on the install record; the package files stay intact."""
    items = list_installed_packages()
    found = next((it for it in items if it.get("id") == pkg_id), None)
    if found is None:
        raise ValueError(f"未找到已安装的 DSH 原版插件: {pkg_id}")
    if not isinstance(found.get("dsh"), dict) or 'bundle' not in found['dsh']:
        raise ValueError('该插件不是组合包，没有可单独停用的组件')
    runtime = runtime_dir()
    known = {e['entry_id'] for e in dsh_bundle.expand_record({**found, 'enabled': True}, runtime).get('bundle_entries', [])}
    if entry_id not in known:
        raise ValueError(f'未找到组合包组件: {entry_id}')
    disabled = set(dsh_bundle.normalize_disabled_entries(found.get('disabled_entries')))
    if enabled:
        disabled.discard(entry_id)
    else:
        disabled.add(entry_id)
    if len(disabled) >= len(known):
        raise ValueError('不能停用组合包内的全部组件；如不需要请停用整个插件')
    found['disabled_entries'] = sorted(disabled)
    _save_installed_packages(items)
    return found


def toggle_installed_package(pkg_id: str, enabled: bool) -> dict[str, Any]:
    items = list_installed_packages()
    found = None
    for it in items:
        if it.get("id") == pkg_id:
            if enabled and not it.get("enabled"):
                it["enabled_at"] = time.time()
            it["enabled"] = bool(enabled)
            found = it
            break
    if found is None:
        raise ValueError(f"未找到已安装的 DSH 原版插件: {pkg_id}")
    _save_installed_packages(items)
    if enabled and not _is_market_client(found):
        _disable_conflicting_ai_drafts(found["npm_name"])
    return found


def uninstall_installed_package(pkg_id: str) -> bool:
    items = list_installed_packages()
    kept = [it for it in items if it.get("id") != pkg_id]
    if len(kept) == len(items):
        return False
    _save_installed_packages(kept)
    if any(it['id'] == pkg_id and _is_market_client(it) for it in items):
        from dsh_market_adapter import client_path
        client_path().unlink(missing_ok=True)
        return True
    # A top-level npm package can also be the hoisted dependency of another
    # installed bundle. Remove the registration, not the shared copy on disk.
    for other in kept:
        if not (other.get('dsh') or {}).get('bundle'):
            continue
        plan = dsh_bundle.expand_record({**other, 'enabled': True}, runtime_dir())
        if any(child.get('package_path') == pkg_id for child in plan.get('bundle_entries', [])):
            return True
    pkg_dir = runtime_dir() / "node_modules" / Path(*pkg_id.split("/"))
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir, ignore_errors=True)
    return True


# ====================================================================================
# Node.js DSH Sidecar Process Manager & Streaming aiohttp Reverse Proxy
# ====================================================================================

def _client_revision(pkg: dict[str, Any]) -> str:
    # Also distinguishes same-version reinstalls and disable/re-enable cycles.
    return ":".join(str(pkg.get(k, "")) for k in ("version", "installed_at", "enabled_at"))


def _capabilities(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(x.strip()[:200] for x in raw[:50] if isinstance(x, str) and x.strip()))


class DshSidecarManager:
    """Manages the embedded Node.js DSH Host Sidecar and proxies plugin HTTP routes."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._port: int = 0
        self._lock = asyncio.Lock()
        self._client: aiohttp.ClientSession | None = None
        # Keep the last known routes while the host restarts: /dsh-pet-7340/config must reach
        # proxy_request() (which waits for startup) instead of falling through to the SPA 404.
        self._routes: list[dict[str, str]] = _load_cached_routes()
        self._commands: list[dict[str, str]] = []
        self._plugin_states: dict[str, dict[str, Any]] = {}
        self._client_states: dict[str, dict[str, Any]] = {}
        self._stderr_task: asyncio.Task | None = None
        self._plan: dict[str, dict] = {}
        self._plan_file = runtime_dir() / f'runtime-plan-{secrets.token_hex(8)}.json'
        self.gateway = CapabilityGateway(self._plan_file.parent)

    def _compile_plan(self) -> dict[str, dict]:
        # Do not expose patch configs via installation records or browser status.
        rows = [dsh_bundle.expand_record(p, self._plan_file.parent) for p in list_installed_packages()]
        self.gateway.prepare(rows)
        config_store.save_json(self._plan_file, {'plugins': rows})
        return {row['id']: row for row in rows}

    async def authorize(self, pid, revision, grants):
        async with self._lock:
            rows = [r for r in list_installed_packages() if r['id'] == pid]
            if len(rows) != 1 or _is_market_client(rows[0]):
                raise ValueError('需要唯一的已安装 DSH 后端插件')
            plan = await asyncio.to_thread(dsh_bundle.expand_record, rows[0], self._plan_file.parent)
            self.gateway.authorize(plan, revision, grants)
            # Don't leave old Pi registrations callable if reactivation fails.
            try:
                if self.running:
                    await self._reload_locked()
                    return
            except BaseException:
                await self._terminate_proc()
                raise
        await self.ensure_started(only_if_enabled=True)

    def prepare_pi(self, args, env):
        if not self.running or not any('tools' in g['grants'] for g in self.gateway.plan.values()):
            return
        extension = config_store.asset_path('extensions/dsh_bridge.mjs')
        if Path(extension).is_file():
            args.extend(['--extension', extension])
            env['PIX_DSH_TOOLS_PORT'] = str(self.port)
            env['PIX_DSH_TOOLS_TOKEN'] = self.gateway.tools_token

    def _planned(self, pkg: dict) -> dict:
        plan = self._plan.get(pkg['id'])
        if plan and pkg.get('enabled') and plan.get('enabled') and _client_revision(pkg) == _client_revision(plan):
            return plan
        # Never fall through to a raw client for an unparsed bundle on cold start.
        if pkg.get('enabled') and 'bundle' in (pkg.get('dsh') or {}):
            return {**pkg, 'has_client': False, 'has_host': False}
        return pkg

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None and self._port > 0

    @property
    def port(self) -> int:
        return self._port if self.running else 0

    def _control_headers(self):
        return {'Authorization': f'Bearer {self.gateway.token}'}

    def _get_client(self) -> aiohttp.ClientSession:
        if self._client is None or self._client.closed:
            timeout = aiohttp.ClientTimeout(total=None, connect=5, sock_read=120)
            self._client = aiohttp.ClientSession(timeout=timeout, auto_decompress=False)
        return self._client

    async def ensure_started(self, *, only_if_enabled: bool = False) -> bool:
        if only_if_enabled and not _needs_node():
            return False
        async with self._lock:
            if self.running:
                return True
            node = shutil.which("node")
            script = sidecar_script_path()
            if not node or not script.is_file():
                log.warning("DSH Sidecar unavailable (node=%s, script=%s)", node, script)
                return False
            self._plan = await asyncio.to_thread(self._compile_plan)
            await self.gateway.start()
            self.gateway.publish(self._plan)
            env = {
                **os.environ,
                'PIX_DSH_PLAN_FILE': str(self._plan_file),
                'PIX_DSH_GATEWAY_URL': self.gateway.url,
                'PIX_DSH_GATEWAY_TOKEN': self.gateway.token,
                'PIX_DSH_TOOLS_TOKEN': self.gateway.tools_token,
                "PIX_DSH_RUNTIME_DIR": str(runtime_dir()),
                "PIX_DSH_HOME": str(dsh_home_dir()),
                "PIX_DIR": str(config_store.PIX_DIR),
                "PI_AGENT_DIR": str(config_store.PI_AGENT_DIR),
                "PIX_DSH_SIDECAR_PORT": "0",
            }
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    node, str(script),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except BaseException:
                await self.gateway.close()
                raise
            self._port = 0

            async def _drain_stderr(stream: asyncio.StreamReader | None) -> None:
                if stream is None:
                    return
                while True:
                    line = await stream.readline()
                    if not line:
                        break
                    log.debug("dsh-sidecar: %s", line.decode("utf-8", errors="replace").rstrip())

            self._stderr_task = asyncio.create_task(_drain_stderr(self._proc.stderr))
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if self._proc.returncode is not None or self._proc.stdout is None:
                    break
                try:
                    raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=max(0.2, deadline - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if text.startswith("PIX_DSH_SIDECAR_PORT="):
                    try:
                        self._port = int(text.split("=", 1)[1].strip())
                        break
                    except ValueError:
                        pass

            if not self.running:
                await self._terminate_proc()
                return False
            asyncio.create_task(self._watch_host(self._proc))
            await self._refresh_health_locked()
            return True

    async def _watch_host(self, proc):
        # After the port announcement plugin stdout is only logging. Drain it
        # and retire the private callback endpoint if the host exits unexpectedly.
        while await proc.stdout.read(65536):
            pass
        await proc.wait()
        async with self._lock:
            if self._proc is proc:
                await self._terminate_proc()

    async def _terminate_proc(self) -> None:
        proc = self._proc
        self._proc = None
        self._port = 0
        # Keep self._routes (route cache) so a restart still proxies known plugin paths.
        self._commands = []
        self._plugin_states = {}
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if self._stderr_task is not None and not self._stderr_task.done():
            self._stderr_task.cancel()
        self._stderr_task = None
        await self.gateway.close()

    async def stop(self) -> None:
        async with self._lock:
            await self._terminate_proc()
            self._plan_file.unlink(missing_ok=True)
            self._plan.clear()
            if self._client is not None and not self._client.closed:
                await self._client.close()
                self._client = None

    async def _refresh_health_locked(self) -> dict[str, Any]:
        if not self.running:
            self._commands = []
            self._plugin_states = {}
            return {}
        try:
            async with self._get_client().get(f"http://127.0.0.1:{self._port}/_pix/health",
                                              headers=self._control_headers(), allow_redirects=False) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    routes = list(data.get("routes") or [])
                    if routes != self._routes:
                        self._routes = routes
                        _save_cached_routes(routes)
                    self._commands = list(data.get("commands") or [])
                    self._plugin_states = {
                        str(p.get("id")): p for p in (data.get("plugins") or []) if isinstance(p, dict)
                    }
                    return data
        except Exception as exc:  # noqa: BLE001
            log.debug("dsh-sidecar health check failed: %s", exc)
        self._plugin_states = {}
        return {}

    async def inspect_runtime(self) -> dict[str, Any]:
        """Refresh a live host only; opening the inventory must not start a runtime."""
        if self.running and not self._lock.locked():
            async with self._lock:
                try:
                    await asyncio.wait_for(self._refresh_health_locked(), timeout=2)
                except asyncio.TimeoutError:
                    self._plugin_states.clear()
        return self.snapshot()

    async def reload(self) -> dict[str, Any]:
        has_enabled = _needs_node()
        if not has_enabled:
            # No enabled plugin left: forget cached prefixes so they cannot shadow app routes.
            if self._routes:
                self._routes = []
                _save_cached_routes([])
            self._plugin_states.clear()
            self._commands.clear()
        if not self.running:
            if has_enabled:
                await self.ensure_started()
            return self.snapshot()
        # Serialize plan publication with reload, including the final unload.
        async with self._lock:
            try:
                await self._reload_locked()
            except BaseException:
                await self._terminate_proc()
                raise
            return self.snapshot()

    async def _reload_locked(self):
        self._plan = await asyncio.to_thread(self._compile_plan)
        self.gateway.publish(self._plan)
        try:
            async with self._get_client().post(f"http://127.0.0.1:{self._port}/_pix/reload",
                                               headers=self._control_headers(), allow_redirects=False,
                                               timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
                await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise RuntimeError(f'DSH 重载失败：{exc}') from exc
        await self._refresh_health_locked()

    async def emit_event(self, event: str, data: Any) -> None:
        if not self.running:
            return
        try:
            async with self._get_client().post(
                f"http://127.0.0.1:{self._port}/_pix/event",
                headers=self._control_headers(), allow_redirects=False,
                json={"event": event, "data": data},
            ) as resp:
                await resp.read()
        except Exception:  # noqa: BLE001
            pass

    async def run_command(self, name: str, raw_input: str = "", session_id: str = "", *, plugin_id: str = "") -> dict[str, Any]:
        if not self.running:
            ok = await self.ensure_started(only_if_enabled=True)
            if not ok:
                return {"ok": False, "error": "DSH Sidecar 未运行"}
        async with self._get_client().post(
            f"http://127.0.0.1:{self._port}/_pix/command",
            headers=self._control_headers(), allow_redirects=False,
            json={"name": name, "rawInput": raw_input, "sessionId": session_id, "pluginId": plugin_id},
        ) as resp:
            return await resp.json()

    def match_route(self, req_path: str) -> bool:
        # Cached routes also match while the host is (re)starting; proxy_request waits for it.
        if not self._routes:
            return False
        for r in self._routes:
            rp = str(r.get("path") or "")
            if not rp:
                continue
            if r.get("kind") == "exact":
                if req_path == rp:
                    return True
            else:
                prefix = rp if rp.endswith("/") else (rp + "/")
                if req_path == rp or req_path.startswith(prefix):
                    return True
        return False

    async def proxy_request(self, req: web.Request, *, target_path: str | None = None) -> web.StreamResponse:
        if not self.running:
            # Plugin clients fetch /config immediately after mounting. Wait for the sidecar
            # instead of returning 503 (the upstream client does not retry that first fetch).
            started = await self.ensure_started(only_if_enabled=True)
            if not started and not self.running:
                return web.json_response({"ok": False, "error": "DSH Sidecar not running"}, status=503, headers=_NO_STORE)
        path_and_qs = target_path if target_path is not None else req.rel_url.raw_path_qs
        target_url = f"http://127.0.0.1:{self._port}{path_and_qs}"
        fwd_headers = {k: v for k, v in req.headers.items() if k.lower() not in _HOP_HEADERS}
        # Preserve the browser's Host/Origin pair for upstream same-origin checks.
        # Never present a remote Host as a local one just because this hop is loopback.
        fwd_headers['Host'] = req.host
        body = await req.read() if req.can_read_body else None
        try:
            async with self._get_client().request(
                req.method,
                target_url,
                headers=fwd_headers,
                data=body,
                allow_redirects=False,
            ) as upstream:
                resp = web.StreamResponse(status=upstream.status)
                for k, v in upstream.headers.items():
                    if k.lower() not in _HOP_HEADERS:
                        resp.headers[k] = v
                await resp.prepare(req)
                async for chunk in upstream.content.iter_chunked(32 * 1024):
                    await resp.write(chunk)
                await resp.write_eof()
                return resp
        except (asyncio.CancelledError, ConnectionResetError):
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("dsh-sidecar proxy error %s: %s", path_and_qs, exc)
            return web.json_response({"ok": False, "error": str(exc)}, status=502, headers=_NO_STORE)

    @staticmethod
    def _clients(plan: dict):
        if not plan.get('enabled'):
            return
        for row in plan.get('bundle_entries', [plan]):
            if (row.get('has_client') or _is_market_client(row)) and row.get('enabled') and not row.get('error'):
                revision = _client_revision(plan)
                if row is not plan:
                    revision += f":{row['id']}:{row['version']}"
                yield row, revision

    def lookup_client(self, pid: str) -> tuple[dict | None, str]:
        for pkg in list_installed_packages():
            for row, revision in self._clients(self._planned(pkg)):
                if row['id'] == pid:
                    return row, revision
        return None, ''

    def _bundle_status(self, plan: dict, health: dict, revisions: dict) -> dict:
        reports = {r['id']: r for r in health.get('bundle_entries', [])}
        children, clients = [], []
        for entry in plan['bundle_entries']:
            eid = entry['id']
            runtime = reports.get(eid, {})
            state = runtime.get('status') or ('error' if entry.get('error') else 'unknown')
            client = self._client_states.get(eid, {})
            if eid in revisions and state not in ('error', 'blocked', 'unsupported'):
                clients.append(client.get('status', 'unknown'))
            public = {k: entry[k] for k in ('id', 'entry_id', 'npm_name', 'enabled', 'version',
                      'has_host', 'has_client', 'client_inject') if k in entry}
            children.append({**public, 'runtime_status': state if entry['enabled'] else 'disabled',
                'client_state': client.get('status', 'unknown'), 'client_error': client.get('error', ''),
                'client_revision': revisions.get(eid),
                'client_url': f'/dsh-runtime/client/{eid}' if eid in revisions else None,
                'requires': runtime.get('requires', []), 'provides': runtime.get('provides', []),
                'failures': runtime.get('failures') or ([entry['error']] if entry.get('error') else []),
                'missing_capabilities': _capabilities(runtime.get('missing_capabilities')) +
                                        _capabilities(client.get('missing_capabilities'))})
        states = set(clients)
        if not states:
            client_state = 'unknown'
        elif len(states) == 1:
            client_state = states.pop()
        else:
            client_state = 'partial' if states.intersection({'failed', 'partial'}) else 'unknown'
        return {'bundle_entries': children, 'has_host': plan['has_host'], 'has_client': plan['has_client'],
                'client_url': None, 'client_state': client_state, 'client_revision': _client_revision(plan),
                'missing_capabilities': list(dict.fromkeys(s for r in children for s in r['missing_capabilities'])),
                'failures': health.get('failures') or [s for r in children for s in r['failures']]}

    def snapshot(self) -> dict[str, Any]:
        installed = list_installed_packages()
        revisions = {entry['id']: rev for p in installed for entry, rev in self._clients(self._planned(p))}
        self._client_states = {
            pid: report for pid, report in self._client_states.items()
            if pid in revisions and report.get("client_revision") == revisions[pid]
        }
        enriched = []
        for p in installed:
            active = p.get("enabled") and self.running
            st = self._plugin_states.get(p["id"], {}) if active else {}
            if (any(key in st and st[key] != p.get(key) for key in ("version", "installed_at"))
                    or st.get("enabled_at") != p.get("enabled_at")):
                st = {}
            if _is_market_client(p) and p.get('enabled'):
                st = {'status': 'client-only'}
            client = self._client_states.get(p["id"], {})
            plan = self._planned(p)
            bundle = self._bundle_status(plan, st, revisions) if 'bundle_entries' in plan else {}
            cap = plan.get('gateway') if active and plan is self._plan.get(p['id']) else None
            if cap:
                reported = st.get('gatewayRevision') == cap['revision']
                bundle['gateway'] = {**cap, 'tools': st.get('tools', []) if reported else [],
                                     'available': ['settings', 'storage', *cap['grants']] if reported else []}
            enriched.append({
                **p,
                "runtime_status": st.get("status") or ("unknown" if active else "stopped"),
                "routes": st.get("routes") or [],
                "failures": st.get("failures") or [],
                "client_url": f"/dsh-runtime/client/{p['id']}" if plan.get("has_client") else None,
                # Reported by the browser after __ModuleLoader__ mounts (or fails).
                "client_revision": revisions.get(p["id"]),
                "missing_capabilities": list(dict.fromkeys(
                    _capabilities(st.get("missing_capabilities")) + _capabilities(client.get("missing_capabilities"))
                )),
                "client_state": client.get("status") or "unknown",
                "client_error": client.get("error") or "",
                'requires': st.get('requires', []), 'provides': st.get('provides', []),
                **bundle,
            })
        return {
            "ok": True,
            "running": self.running,
            "port": self.port,
            "node_available": pi_backend.has_node() and pi_backend.has_npm(),
            "plugins": enriched,
            "routes": list(self._routes),
            "commands": list(self._commands),
        }


def create_dsh_proxy_middleware():
    @web.middleware
    async def dsh_proxy_middleware(req: web.Request, handler):
        mgr = req.app.get(_SIDECAR_KEY)
        if req.path.startswith(('/api/plugins/', '/dsh-runtime/client/', '/api/dsh-runtime/')):
            return await handler(req)
        if isinstance(mgr, DshSidecarManager) and mgr.match_route(req.path):
            return await mgr.proxy_request(req)
        return await handler(req)

    return dsh_proxy_middleware


async def install_and_reload(manager: DshSidecarManager, package: str, version: str, profile: str) -> dict:
    result = await asyncio.to_thread(install_npm_package, package, version=version, profile=profile)
    return {**result, "runtime": await manager.reload()}


async def toggle_and_reload(manager: DshSidecarManager, pid: str, enabled: bool) -> dict:
    record = await asyncio.to_thread(toggle_installed_package, pid, enabled)
    return {"ok": True, "plugin": record, "runtime": await manager.reload()}


async def set_entry_enabled_and_reload(manager: DshSidecarManager, pid: str, entry_id: str, enabled: bool) -> dict:
    record = await asyncio.to_thread(set_entry_enabled, pid, entry_id, enabled)
    return {"ok": True, "plugin": record, "runtime": await manager.reload()}


async def uninstall_and_reload(manager: DshSidecarManager, pid: str) -> dict:
    if not await asyncio.to_thread(uninstall_installed_package, pid):
        return {"ok": False, "error": "插件未安装"}
    return {"ok": True, "runtime": await manager.reload()}


def register_dsh_sidecar(app: web.Application) -> DshSidecarManager:
    manager = DshSidecarManager()
    app[_SIDECAR_KEY] = manager
    app.middlewares.append(create_dsh_proxy_middleware())

    async def _on_startup(_app: web.Application) -> None:
        # Start on demand only if at least one upstream DSH plugin is already installed & enabled.
        asyncio.create_task(manager.ensure_started(only_if_enabled=True))

    async def _on_cleanup(_app: web.Application) -> None:
        await manager.stop()

    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)

    async def api_status(_req: web.Request) -> web.Response:
        if not manager.running:
            await manager.ensure_started(only_if_enabled=True)
            return web.json_response(manager.snapshot(), headers=_NO_STORE)
        # Late async providers can release waiting consumers after initial boot.
        return web.json_response(await manager.inspect_runtime(), headers=_NO_STORE)

    async def api_install(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            pkg = str(body.get("package") or body.get("npm_name") or "").strip()
            ver = str(body.get("version") or "").strip()
            profile = str(body.get("profile") or "web").strip() or "web"
            res = await install_and_reload(manager, pkg, ver, profile)
            return web.json_response(res, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError, FileNotFoundError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_toggle(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            pid = str(body.get("id") or "").strip()
            enabled = bool(body.get("enabled"))
            res = await toggle_and_reload(manager, pid, enabled)
            return web.json_response(res, headers=_NO_STORE)
        except (ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_uninstall(req: web.Request) -> web.Response:
        pid = req.match_info["id"]
        res = await uninstall_and_reload(manager, pid)
        return web.json_response(res, status=200 if res["ok"] else 404, headers=_NO_STORE)

    async def api_command(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            res = await manager.run_command(
                str(body.get("name") or ""),
                str(body.get("rawInput") or ""),
                str(body.get("sessionId") or ""),
                plugin_id=str(body.get("pluginId") or ""),
            )
            return web.json_response(res, headers=_NO_STORE)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_client_state(req: web.Request) -> web.Response:
        """Browser reports whether a DSH client bundle actually mounted."""
        try:
            body = await req.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return web.json_response({"ok": False}, status=400, headers=_NO_STORE)
        pid = str(body.get("id") or "").strip()[:200]
        status = str(body.get("status") or "").strip()
        pkg, revision = manager.lookup_client(pid)
        if (not pkg or not pkg.get("enabled") or not pkg.get("has_client")
                or status not in ("mounted", "partial", "failed", "unknown")):
            return web.json_response({"ok": False}, status=400, headers=_NO_STORE)
        # Legacy single-module clients did not report a revision. Children always must.
        if body.get("client_revision", None if 'entry_id' in pkg else revision) != revision:
            return web.json_response({"ok": False}, status=409, headers=_NO_STORE)
        manager._client_states[pid] = {
            "client_revision": revision,
            "status": status,
            "error": str(body.get("error") or body.get("client_error") or "")[:500],
            "missing_capabilities": _capabilities(body.get("missing_capabilities")),
            "at": time.time(),
        }
        return web.json_response({"ok": True}, headers=_NO_STORE)

    async def api_client_config(req: web.Request) -> web.Response:
        """Form schema and effective config for one client entry; writes stay with the plugin."""
        record, _ = manager.lookup_client(req.match_info["id"])
        if not record or not record.get("enabled") or not record.get("client_entry"):
            raise web.HTTPNotFound()
        if not manager.running:
            await manager.ensure_started(only_if_enabled=True)
        if not manager.running:
            return web.json_response({"ok": False, "error": "DSH Sidecar not running"}, status=503, headers=_NO_STORE)
        entry = record.get("entry_id") or record["id"]
        async with manager._get_client().get(
                f"http://127.0.0.1:{manager.port}/_pix/config",
                params={"entry": entry}, headers=manager._control_headers(), allow_redirects=False) as resp:
            return web.json_response(await resp.json(), status=resp.status, headers=_NO_STORE)

    async def api_client_settings(req: web.Request) -> web.Response:
        """Save one entry's form fields through the plugin's own settings service."""
        record, _ = manager.lookup_client(req.match_info["id"])
        if not record or not record.get("enabled") or not record.get("client_entry"):
            raise web.HTTPNotFound()
        try:
            body = await req.json()
            operations = body.get("operations") if isinstance(body, dict) else None
            if (not isinstance(operations, list) or not 1 <= len(operations) <= 64
                    or str(body.get("entry") or "") != str(record.get("entry_id") or record["id"])):
                raise ValueError
            for op in operations:
                path = op.get("path") if isinstance(op, dict) else None
                if (not isinstance(op, dict) or op.get("op") not in ("set", "delete")
                        or not isinstance(path, list) or not 1 <= len(path) <= 8
                        or not all(isinstance(k, str) and 0 < len(k) <= 128 for k in path)):
                    raise ValueError
            operations = [{"op": o["op"], "path": o["path"], **({"value": o["value"]} if "value" in o else {})}
                          for o in operations]
        except ValueError:
            return web.json_response({"ok": False, "error": "Invalid settings operations"}, status=400, headers=_NO_STORE)
        if not manager.running:
            await manager.ensure_started(only_if_enabled=True)
        if not manager.running:
            return web.json_response({"ok": False, "error": "DSH Sidecar not running"}, status=503, headers=_NO_STORE)
        async with manager._get_client().post(
                f"http://127.0.0.1:{manager.port}/_pix/settings",
                json={"entry": record.get("entry_id") or record["id"], "operations": operations},
                headers=manager._control_headers(), allow_redirects=False) as resp:
            return web.json_response(await resp.json(), status=resp.status, headers=_NO_STORE)

    async def serve_client_bundle(req: web.Request) -> web.StreamResponse:
        pid = req.match_info["id"]
        # Serve the client half straight from disk: mounting must never wait for the Node host
        # (a slow cold start used to hit the browser's 15 s mount timeout, leaving no pet at all).
        record, _ = manager.lookup_client(pid)
        if not record:
            raise web.HTTPNotFound()
        if _is_market_client(record):
            from dsh_market_adapter import serve_client
            return serve_client()
        if record.get('client_entry'):
            try:
                base = dsh_bundle.local_path(runtime_dir() / 'node_modules', record.get('package_path') or record['npm_name'])
                target = dsh_bundle.local_path(base, record['client_entry'])
            except (OSError, ValueError):
                target = None
            if target is not None and target.is_file():
                return web.FileResponse(target, headers={
                    "Content-Type": "application/javascript; charset=utf-8",
                    "Cache-Control": "no-cache",
                })
        if not manager.running:
            await manager.ensure_started(only_if_enabled=True)
        return await manager.proxy_request(req, target_path=f"/_pix/client/{pid}")

    app.router.add_get("/api/dsh-runtime/status", api_status)
    app.router.add_post("/api/dsh-runtime/install", api_install)
    app.router.add_post("/api/dsh-runtime/toggle", api_toggle)
    app.router.add_delete("/api/dsh-runtime/{id:.+}", api_uninstall)
    app.router.add_post("/api/dsh-runtime/command", api_command)
    app.router.add_post("/api/dsh-runtime/client-state", api_client_state)
    app.router.add_get("/dsh-runtime/client/{id:.+}", serve_client_bundle)
    app.router.add_get("/api/dsh-runtime/client-config/{id:.+}", api_client_config)
    app.router.add_post("/api/dsh-runtime/settings/{id:.+}", api_client_settings)
    return manager

