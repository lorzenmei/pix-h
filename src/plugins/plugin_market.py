"""Pix plugin lifecycle and LAN catalog. Discovery imports data, never executes it.

LAN author tags are labels, not authenticated identities. Only publish material intended
for everyone on the LAN. Supported Pix payload keys: skill_md, prompt_md, python_code, mcp
(one Pi server entry). Use lan_peer_ips (IPv4 or IPv4:port), lan_shared_dir, or both when
broadcast is unavailable. UI callers must marshal background events to the GUI thread.
"""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import count, islice
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import config_store
import dsh_auto_adapt
import dsh_market_discovery as dsh_discovery
import dsh_package_source
import plugin_bus

log = logging.getLogger(__name__)
_PORTS = range(19785, 19793)
_API = "/pix-market/v1/"
_LIMIT = 512 * 1024
_MAX_CATALOG = 64
_DSH_BUILTINS = ("dsh-context", "dsh-market")
_DSH_SOURCE_TTL = 15 * 60
_DSH_EXACT_LIMIT = 128
_DSH_INDEX_LIMIT = 8192
_DSH_PLAN_TTL = 120
_DSH_PLAN_LIMIT = 64
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z", re.ASCII)
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])\Z")
_PRIVATE = tuple(map(ipaddress.IPv4Network, ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")))
_NATIVE = {
    "pix-feishu-bridge": ("飞书远程桥", "飞书机器人远程操控与消息桥接", "bridge"),
    "pix-phone-monitor": ("手机监控端", "移动端实时监控与远程对话", "bridge"),
    "pix-remote-ssh": ("SSH 远程开发", "SSH 远程主机管理、实时终端、Ubuntu 开发看板与 AI 远程操控 MCP", "bridge"),
    "pix-cad-3d": ("3D 建模工具", "FreeCAD / Blender / OpenSCAD MCP 与技能", "tools"),
    "pix-game-engines": ("游戏引擎", "Unity / Unreal Engine 5 MCP 与技能", "tools"),
    "pix-project-uml": ("工程架构图", "工程 UML 与架构可视化", "project"),
    "pix-shared-memory": ("工程共享记忆", "跨对话共享记忆沉淀与检索", "project"),
    "pix-blueprint": ("蓝图", "在任务中心编排草案、复用工作流模板、预约执行，查看 SuperAgent 进度与验收证据", "project"),
    "pix-task-log": ("工程任务日志", "会话完成后追加 TASK_LOG.md", "project"),
}


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and not _RESERVED.fullmatch(value)


def _builtin_dsh(record: dict) -> bool:
    return (record.get("id") in _DSH_BUILTINS and record.get("name") == record["id"]
            and record.get("source_type") == "dsh-market" and record.get("dsh_origin") == "curated")


def _community_dsh(record: dict, plugin_id: str = "") -> bool:
    if plugin_id in _DSH_BUILTINS or record.get("id") in _DSH_BUILTINS:
        return not (plugin_id in ("", record.get("id")) and _builtin_dsh(record))
    return (record.get("source_type") == "dsh-market" or "dsh_origin" in record
            or any(isinstance(value, str) and value.startswith("dsh-")
                   for value in (plugin_id, record.get("id")))
            or (isinstance(record.get("adapted_from"), str) and record["adapted_from"].startswith("dsh-")
                and record["adapted_from"] not in _DSH_BUILTINS))


def _dsh_identity(record: dict) -> tuple:
    return tuple(record.get(key) for key in ("id", "npm_name", "version", "dist_integrity"))


def _dsh_digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _private_ip(value: str, *, loopback: bool = True) -> bool:
    try:
        addr = ipaddress.IPv4Address(value)
    except (ValueError, TypeError):
        return False
    return (loopback and addr == ipaddress.IPv4Address("127.0.0.1")) or any(addr in net for net in _PRIVATE)


def get_local_lan_ip() -> str:
    """Prefer the LAN IP of the routed interface; no packet is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            ip = sock.getsockname()[0]
            if _private_ip(ip, loopback=False):
                return ip
    except OSError:
        pass
    try:
        candidates = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        candidates = []
    return next((ip for ip in candidates if _private_ip(ip, loopback=False)), "127.0.0.1")


def get_author_profile() -> dict:
    saved = config_store.load_pix_config().get("plugin_market_author")
    nickname = str(saved.get("nickname") or "Pix") if isinstance(saved, dict) else "Pix"
    ip = get_local_lan_ip()
    return {"nickname": nickname, "ip": ip, "author_tag": f"{nickname}@{ip}"}


def set_author_nickname(nickname: str) -> dict:
    nickname = " ".join(nickname.split()).strip()[:64]
    if not nickname or "@" in nickname or not nickname.isprintable():
        raise ValueError("作者昵称不能为空或包含 @ / 控制字符")
    ip = get_local_lan_ip()
    profile = {"nickname": nickname, "ip": ip, "author_tag": f"{nickname}@{ip}"}

    def update(cfg: dict) -> None:
        cfg["plugin_market_author"] = profile
        bindings = cfg.get("lan_ip_bindings")
        cfg["lan_ip_bindings"] = {**(bindings if isinstance(bindings, dict) else {}), ip: profile}

    config_store.update_pix_config(update)
    return profile


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _read_bounded(stream) -> object:
    data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("插件市场数据超过大小限制")
    return json.loads(data)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _peer(value: str) -> tuple[str, list[int]]:
    ip, sep, tail = str(value).partition(":")
    if not _private_ip(ip):
        raise ValueError("仅支持局域网 IPv4 或 127.0.0.1")
    if not sep:
        return ip, list(_PORTS)
    port = int(tail)
    if port not in _PORTS:
        raise ValueError("Pix 市场端口不在允许范围")
    return ip, [port]


class _MarketHTTPServer(HTTPServer):
    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class LanPluginMarketServer:
    """Best-effort IPv4 discovery and read-only package transport; all I/O is off the GUI."""

    def __init__(self, manager: PluginMarketManager) -> None:
        self.manager = manager
        self.port = 0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._announce = threading.Event()
        self._http_announce = threading.Event()
        self._peers: dict[str, float] = {}
        self._peer_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="pix-market-lan", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def announce(self) -> None:
        self._announce.set()
        self._http_announce.set()
        self._wake.set()

    def remember(self, ip: str, port: object) -> None:
        if isinstance(port, int) and port in _PORTS and _private_ip(ip):
            if ip == "127.0.0.1" and port == self.port:
                return
            with self._peer_lock:
                key = f"{ip}:{port}"
                if key not in self._peers and len(self._peers) >= _MAX_CATALOG:
                    del self._peers[min(self._peers, key=self._peers.__getitem__)]
                self._peers[key] = time.monotonic()
            self._wake.set()

    def peers(self) -> list[str]:
        with self._peer_lock:
            cutoff = time.monotonic() - 180
            self._peers = {key: seen for key, seen in self._peers.items() if seen > cutoff}
            return list(self._peers)

    def _http(self) -> HTTPServer | None:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self) -> None:
                self.request.settimeout(1)
                super().setup()

            def log_message(self, fmt: str, *args: object) -> None:
                pass

            def reply(self, status: int, data: object) -> None:
                body = _json_bytes(data)
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                path = self.path.partition("?")[0]
                if not _private_ip(self.client_address[0]):
                    self.reply(403, {})
                elif path == _API + "catalog":
                    items = owner.manager.shared_catalog()
                    self.reply(200, {"plugins": [
                        {**{k: v for k, v in item.items() if k != "payload"},
                         "digest": hashlib.sha256(_json_bytes(item)).hexdigest()} for item in items]})
                elif path.startswith(_API + "package/"):
                    item = owner.manager.shared_package(path.removeprefix(_API + "package/"))
                    self.reply(200 if item else 404, item or {})
                else:
                    self.reply(404, {})

            def do_POST(self) -> None:
                if self.path != _API + "announce" or not _private_ip(self.client_address[0]):
                    self.reply(404, {})
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    data = json.loads(self.rfile.read(size)) if 0 < size <= 256 else None
                    if not isinstance(data, dict) or data.get("port") not in _PORTS:
                        raise ValueError("invalid announcement")
                except (ValueError, RecursionError, OSError):
                    self.reply(400, {})
                    return
                owner.remember(self.client_address[0], data["port"])
                self.reply(202, {})

        for port in _PORTS:
            try:
                server = _MarketHTTPServer(("0.0.0.0", port), Handler)
            except OSError:
                continue
            self.port = port
            return server
        return None

    def _udp(self) -> None:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind(("0.0.0.0", self.port))
                sock.settimeout(.25)
                last = 0.0
                while not self._stop.is_set():
                    now = time.monotonic()
                    if self._announce.is_set() or now - last >= 45:
                        self._announce.clear()
                        last = now
                        packet = _json_bytes({"pix_market": 1, "port": self.port, "discover": True})
                        for address in ("255.255.255.255", "127.0.0.1"):
                            for port in _PORTS:
                                try:
                                    sock.sendto(packet, (address, port))
                                except OSError:
                                    pass
                    try:
                        raw, addr = sock.recvfrom(256)
                        msg = json.loads(raw)
                        if (not _private_ip(addr[0]) or not isinstance(msg, dict)
                                or msg.get("pix_market") != 1 or msg.get("port") != addr[1]
                                or addr[1] not in _PORTS):
                            continue
                        if addr[1] == self.port and addr[0] in ("127.0.0.1", get_local_lan_ip()):
                            continue
                        self.remember(addr[0], addr[1])
                        if msg.get("discover") is True:
                            sock.sendto(_json_bytes({"pix_market": 1, "port": self.port}), addr)
                    except (OSError, ValueError, RecursionError):
                        continue
        except OSError:
            log.debug("Pix market UDP unavailable; manual peers/shared directory remain usable")

    def _run(self) -> None:
        server = self._http()
        if server is not None:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .25},
                             name="pix-market-http", daemon=True).start()
            threading.Thread(target=self._udp, name="pix-market-discovery", daemon=True).start()
        try:
            while not self._stop.is_set():
                self._wake.clear()
                try:
                    self.manager.sync_lan_market(timeout=2.5)
                except Exception:
                    log.exception("Pix market background sync failed")
                # Debounce bursts of announcements and also poll configured fallbacks.
                if self._stop.wait(.35):
                    break
                self._wake.wait(20)
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()


_LAN_OPENER = None


def _get_lan_opener():
    global _LAN_OPENER
    if _LAN_OPENER is None:
        _LAN_OPENER = build_opener(ProxyHandler({}), _NoRedirect())
    return _LAN_OPENER


def _fetch(ip: str, port: int, route: str, deadline: float, *, announce_port: int = 0) -> object:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Pix market sync deadline")
    opener = _get_lan_opener()
    body = _json_bytes({"port": announce_port}) if announce_port else None
    request = Request(f"http://{ip}:{port}{_API}{route}", data=body, headers={"Content-Type": "application/json"})
    with opener.open(request, timeout=min(.55, remaining)) as response:
        return _read_bounded(response)


def _lan_record(data: dict, author: dict) -> dict:
    plugin_id = str(data.get("id") or data.get("name") or "").strip().lower()
    if not _valid_id(plugin_id) or plugin_id.startswith(("pix-", "dsh-")):
        raise ValueError("插件 ID 不合法或使用了保留前缀 pix- / dsh-")
    payload = data.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是字典")
    clean = {k: payload[k] for k in ("skill_md", "prompt_md", "python_code", "mcp") if k in payload}
    if not clean or any(not isinstance(v, dict if k == "mcp" else str) or not v for k, v in clean.items()):
        raise ValueError("payload 必须包含有效的 skill_md、prompt_md、python_code 或 mcp")
    tags = data.get("tags")
    rec = {
        "id": plugin_id, "name": str(data.get("name") or plugin_id)[:100],
        "title": str(data.get("title") or plugin_id)[:150], "version": str(data.get("version") or "1.0.0")[:40],
        "description": str(data.get("description") or "")[:1000], "category": str(data.get("category") or "community")[:64],
        "source_type": "pix-lan", "author_nickname": author["nickname"], "author_ip": author["ip"],
        "author_tag": author["author_tag"], "installed": False, "enabled": False,
        "compatible_status": "native", "tags": [str(t)[:50] for t in tags[:16]] if isinstance(tags, list) else [],
        "payload": clean,
    }
    if isinstance(data.get("adapted_from"), str) and _valid_id(data["adapted_from"]):
        if data["adapted_from"].startswith("dsh-") and data["adapted_from"] not in _DSH_BUILTINS:
            raise ValueError("社区 DSH 插件不能通过局域网插件安装")
        rec["adapted_from"] = data["adapted_from"]
    if isinstance(data.get("custom_patch"), str) and data["custom_patch"].strip():
        rec["custom_patch"] = data["custom_patch"][:128_000]
    for meta_key in ("adapted_by_model", "last_instruction"):
        if isinstance(data.get(meta_key), str) and data[meta_key].strip():
            rec[meta_key] = data[meta_key].strip()[:240]
    if len(_json_bytes(rec)) > _LIMIT // 2:
        raise ValueError("插件包超过大小限制")
    return rec


def _remote_record(data: object, verified_ip: str = "") -> dict:
    if not isinstance(data, dict):
        raise ValueError("无效的插件包")
    nickname = str(data.get("author_nickname") or "Pix")[:64]
    ip = verified_ip or str(data.get("author_ip") or "")
    if not _private_ip(ip) or not nickname.isprintable() or "@" in nickname:
        raise ValueError("无效的局域网作者标签")
    record = _lan_record(data, {"nickname": nickname, "ip": ip, "author_tag": f"{nickname}@{ip}"})
    record["_digest"] = hashlib.sha256(_json_bytes(data)).hexdigest()
    return record


class PluginMarketManager:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else config_store.PIX_DIR / "plugin_market"
        self.registry = self.root / "local_registry.json"
        self.peers_file = self.root / "lan_peers.json"
        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()
        self._remote: dict[str, tuple[float, dict[str, dict]]] = {}
        self._dsh_lookups = count(1)
        self._dsh_index: tuple[float, dict[str, dict], int] = (0, {}, 0)
        self._dsh_exact: OrderedDict[tuple[str, str], tuple[float, dict, int]] = OrderedDict()
        self._dsh_latest: dict[str, tuple[float, str, int]] = {}
        self._dsh_plans: OrderedDict[str, dict] = OrderedDict()
        self._active: dict[str, Callable[[], None]] = {}
        self.bus = plugin_bus.PluginBus()
        self.ctx = plugin_bus.PluginContext(None)
        self.server = LanPluginMarketServer(self)
        self._share_key = hashlib.sha256(f"{socket.gethostname()}:{self.root}".encode()).hexdigest()[:24]

    def bind_bus(self, bus: plugin_bus.PluginBus, ctx: plugin_bus.PluginContext, *, start_lan: bool = False) -> None:
        refresh_catalog = False
        with self._lock:
            if bus is not self.bus:
                for dispose in self._active.values():
                    dispose()
                self._active.clear()
                self.bus, self.ctx = bus, ctx
                for plugin_id, record in self._records().items():
                    try:
                        if _community_dsh(record, plugin_id):
                            try:
                                self._validated_dsh_payload(record, plugin_id)
                            except ValueError:
                                # Pi discovers owned skills/MCP config directly, even without a bus.
                                self._remove_legacy_dsh_assets(plugin_id, record)
                                continue
                        if record.get("installed") and record.get("enabled"):
                            self._activate(record)
                    except Exception:
                        log.exception("Could not restore market plugin %s", plugin_id)
                refresh_catalog = "dsh-market" in self._active
            if (start_lan and not config_store.IS_TEST_MODE
                    and not config_store.load_pix_config().get("plugin_market_lan_disabled")
                    and self.server._thread.ident is None):
                self.server.start()
        if refresh_catalog:
            bus.emit("plugin_market_catalog_changed", {"source_type": "dsh-market"})

    def _records(self) -> dict[str, dict]:
        data = config_store.load_json(self.registry, {})
        return {key: value for key, value in data.items() if _valid_id(key) and isinstance(value, dict)} if isinstance(data, dict) else {}

    @staticmethod
    def _public(record: dict) -> dict:
        row = {k: v for k, v in record.items() if not k.startswith("_")}
        if record.get("_digest"):
            row["package_digest"] = record["_digest"]
        return copy.deepcopy(row)

    def _save(self, records: dict[str, dict], record: dict) -> None:
        plugin_id = record["id"]
        if not _valid_id(plugin_id):
            raise ValueError("无效的插件 ID")
        bundle = self._public(record)
        bundle.update(installed=False, enabled=False)
        package_path = self.root / "packages" / plugin_id / "package.json"
        if config_store.load_json(package_path, None) != bundle:
            config_store.save_json(package_path, bundle)
        config_store.save_json(self.registry, {**records, plugin_id: record})

    @staticmethod
    def _native(plugin_id: str) -> dict:
        title, desc, category = _NATIVE[plugin_id]
        enabled = config_store.get_market_native_enabled(plugin_id)
        return {"id": plugin_id, "name": plugin_id, "title": title, "version": "1.0.0",
                "description": desc, "category": category, "source_type": "pix-native",
                "author_nickname": "Pix", "author_ip": "", "author_tag": "Pix",
                "installed": enabled, "enabled": enabled, "compatible_status": "native",
                "tags": ["builtin"], "payload": {}}

    def _catalog(self) -> dict[str, dict]:
        from dsh_compat import list_dsh_plugins
        items = {r["id"]: r for r in list_dsh_plugins() if _valid_id(r.get("id"))
                 and (r["id"] not in _DSH_BUILTINS or _builtin_dsh(r))}
        self._prune_dsh(time.monotonic())
        for record in self._dsh_discovery_rows():
            items[record["id"]] = record
        for peer in sorted(self._remote):
            for plugin_id, record in self._remote[peer][1].items():
                items.setdefault(plugin_id, record)
        for plugin_id, record in self._records().items():
            if plugin_id in _DSH_BUILTINS:
                if not _builtin_dsh(record) or not record.get("installed"):
                    continue  # Never overlay the native adapter with a community declaration.
                items[plugin_id] = {**items[plugin_id], "installed": True, "enabled": plugin_id in self._active}
                continue
            if _community_dsh(record, plugin_id):
                try:
                    self._validated_dsh_payload(record, plugin_id)
                except ValueError:
                    continue  # Legacy records are neither installable nor reported as installed.
            base = items.get(plugin_id, {})
            merged = {**base, **record} if base.get("source_type") == record.get("source_type") else dict(record)
            items[plugin_id] = {**merged, "installed": bool(record.get("installed")), "enabled": plugin_id in self._active}
        items.update({plugin_id: self._native(plugin_id) for plugin_id in _NATIVE})
        return items

    def list_market_plugins(self, source_filter: str = "all", query: str = "") -> list[dict]:
        query = query.strip().casefold()
        with self._lock:
            items = self._catalog()
            return [self._public(r) for r in sorted(items.values(), key=lambda r: (r["source_type"], r["id"]))
                    if (source_filter == "all" or r["source_type"] == source_filter
                        or (source_filter == "installed" and r["installed"]))
                    and query in " ".join(str(r.get(k, "")) for k in (
                        "id", "name", "npm_name", "title", "category", "description", "author_tag", "tags")).casefold()]

    def _prune_dsh(self, now: float) -> None:
        if self._dsh_index[0] <= now:
            self._dsh_index = (0, {}, self._dsh_index[2])
        for key, (expires, _, _) in list(self._dsh_exact.items()):
            if expires <= now:
                del self._dsh_exact[key]
        for key, (expires, version, _) in list(self._dsh_latest.items()):
            if expires <= now or (key, version) not in self._dsh_exact:
                del self._dsh_latest[key]
        for token, plan in list(self._dsh_plans.items()):
            if plan["expires"] <= now:
                del self._dsh_plans[token]

    @staticmethod
    def _discovery_record(record: dict, origin: str) -> bool:
        plugin_id = record.get("id")
        return (_valid_id(plugin_id) and plugin_id.startswith("dsh-npm-")
                and record.get("source_type") == "dsh-market" and record.get("dsh_origin") == origin
                and isinstance(record.get("npm_name"), str) and record.get("name") == record["npm_name"])

    def _cached_dsh(self, ref: dsh_discovery.DshPluginRef) -> dict:
        index = self._dsh_index[1].get(ref.package_name, {})
        version = ref.version or self._dsh_latest.get(ref.package_name, (0, None))[1] or index.get("version")
        if version is None:
            version = next((v for n, v in reversed(self._dsh_exact) if n == ref.package_name), None)
        entry = self._dsh_exact.get((ref.package_name, version))
        if entry:
            return entry[1]
        if any(v["version"] == version for v in index.get("versions", ())):
            return {**index, "version": version}
        return {}

    def resolve_dsh_plugin(self, text: str, *, allow_online: bool = False) -> dict:
        """Resolve an npm reference; offline hits use only unexpired discovery data."""
        ref = dsh_discovery.parse_dsh_plugin_ref(text)
        if not allow_online:
            with self._lock:
                self._prune_dsh(time.monotonic())
                return self._public(self._cached_dsh(ref))
        with self._lock:
            request = next(self._dsh_lookups)
            expires = time.monotonic() + _DSH_SOURCE_TTL
        try:
            manifest = dsh_discovery.fetch_npm_manifest(ref)
        except HTTPException:
            raise ValueError("无法读取 npm 注册表元数据") from None
        record = dsh_discovery.community_market_record(manifest)
        if (not self._discovery_record(record, "npm-exact") or record["npm_name"] != ref.package_name
                or (ref.version is not None and record.get("version") != ref.version)):
            raise ValueError("npm 注册表插件标识或版本不匹配")
        with self._lock:
            now = time.monotonic()
            key = (ref.package_name, record["version"])
            previous = self._dsh_exact.get(key)
            if previous is None or previous[2] < request:
                self._dsh_exact[key] = (expires, record, request)
                self._dsh_exact.move_to_end(key)
            else:
                record = previous[1]  # A slower request must not undo a fresher observation.
            latest = self._dsh_latest.get(ref.package_name)
            if ref.version is None and (latest is None or latest[2] < request):
                self._dsh_latest[ref.package_name] = (expires, key[1], request)
            while len(self._dsh_exact) > _DSH_EXACT_LIMIT:
                self._dsh_exact.popitem(last=False)
            self._prune_dsh(now)
            return self._public(record)

    def _dsh_discovery_rows(self) -> list[dict]:
        # Present one card per package. An index row and each exact version remain
        # separately addressable, even when the card displays a different version.
        names = dict.fromkeys([*self._dsh_index[1], *(name for name, _ in self._dsh_exact)])
        return [self._cached_dsh(dsh_discovery.DshPluginRef(name)) for name in names]

    def search_dsh_market(self, query: str, *, allow_online: bool = False, limit: int = 50) -> list[dict]:
        if allow_online:
            self.refresh_dsh_market()
        query = query.strip().casefold()

        def matches(record: dict) -> bool:
            return query in " ".join(str(record.get(key, "")) for key in (
                "id", "npm_name", "title", "description", "title_i18n", "description_i18n",
                "catalog_category", "catalog_labels", "catalog_keywords")).casefold()

        with self._lock:
            self._prune_dsh(time.monotonic())
            index = self._dsh_index[1]
            rows = (r for r in self._dsh_discovery_rows() if matches(r) or matches(index.get(r["npm_name"], {})))
            return [self._public(r) for r in islice(rows, max(0, min(limit, _DSH_INDEX_LIMIT)))]

    def refresh_dsh_market(self, metadata_url: str | None = None, *, notify: bool = True) -> int:
        """Refresh the fixed discovery index; web browse may suppress snapshot events."""
        if metadata_url is not None:
            raise ValueError("DSH 社区索引只支持内置的公开目录地址")
        with self._lock:
            request = next(self._dsh_lookups)
            expires = time.monotonic() + _DSH_SOURCE_TTL
        found = {r["npm_name"]: r for r in islice(dsh_discovery.fetch_dsh_community_index(), _DSH_INDEX_LIMIT)
                 if self._discovery_record(r, "community-index")}
        with self._lock:
            if self._dsh_index[2] > request:
                return len(self._dsh_index[1])
            changed = self._dsh_index[1] != found
            self._dsh_index = (expires, found, request)
        if changed and notify:
            self.bus.emit("plugin_market_catalog_changed", {"source_type": "dsh-market"})
        return len(found)

    @staticmethod
    def _dsh_result(status: str, message: str, **fields) -> dict:
        return {"status": status, "message": message, "ok": status in ("ready", "installed"),
                "installed": status == "installed", "enabled": status == "installed", **fields}

    def _invalidate_dsh_plans(self, plugin_id: str, package_name: str | None = None) -> None:
        for token, plan in list(self._dsh_plans.items()):
            if plan.get("identity", (None,))[0] == plugin_id or plan["package_name"] == package_name:
                del self._dsh_plans[token]

    @staticmethod
    def _check_dsh_candidate(record: dict, candidate: dict) -> dict:
        canonical = dsh_auto_adapt.validate_candidate(record, candidate)
        payload = canonical["payload"]
        if (not payload or set(payload) - {"skill_md", "prompt_md"}
                or any(not isinstance(value, str) or not value.strip() or "\0" in value
                       for value in payload.values())):
            raise ValueError("该插件需要 Pix 无法约束的权限，不能安装")
        return canonical

    @classmethod
    def _validated_dsh_payload(cls, record: dict, plugin_id: str) -> dict:
        candidate = record.get("_dsh_candidate")
        if (record.get("id") != plugin_id or not cls._discovery_record(record, "npm-exact")
                or type(candidate) is not dict or record.get("_trusted") or record.get("_shared")
                or record.get("custom_patch") or _dsh_digest(candidate) != record.get("_dsh_candidate_digest")):
            raise ValueError("没有通过校验的社区 DSH 安装记录")
        payload = cls._check_dsh_candidate(record, candidate)["payload"]
        if record.get("payload") != payload:
            raise ValueError("已安装的 DSH 资产与审核候选不匹配")
        return payload

    @staticmethod
    def _dsh_install_record(source: dict, candidate: dict, digest: str, proof: dict | None) -> dict:
        record = {**source, "installed": True, "enabled": True, "compatible_status": "adapted",
                  "payload": candidate["payload"], "_dsh_candidate": candidate,
                  "_dsh_candidate_digest": digest}
        if proof is not None:
            record[dsh_auto_adapt._EVIDENCE_KEY] = proof
        return record

    def cancel_dsh_install(self, token: str) -> bool:
        """Discard an unconsumed install token; never undo a completed commit."""
        with self._lock:
            self._prune_dsh(time.monotonic())
            return isinstance(token, str) and self._dsh_plans.pop(token, None) is not None

    def prepare_dsh_install(self, reference: str, *, allow_online: bool = False) -> dict:
        """Prepare a single-use plan; only explicit online installs may read package evidence."""
        def result(status: str, message: str, **fields) -> dict:
            return self._dsh_result(status, message, **{"token": None, "capabilities": {},
                                                       "limitations": [], **fields})

        try:
            ref = dsh_discovery.parse_dsh_plugin_ref(reference)
        except ValueError as exc:
            return result("unresolved", str(exc))
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = time.monotonic()
            self._prune_dsh(now)
            for previous, pending in list(self._dsh_plans.items()):
                if pending["package_name"] == ref.package_name:
                    del self._dsh_plans[previous]
            # Reserve before I/O. An older request must not publish its result
            # after a newer request has already prepared or committed.
            plan = {"package_name": ref.package_name, "expires": now + _DSH_PLAN_TTL}
            prior_records = self._records()
            self._dsh_plans[token] = plan
            while len(self._dsh_plans) > _DSH_PLAN_LIMIT:
                self._dsh_plans.popitem(last=False)

        def current() -> bool:  # Called under the lock, including before starting the next I/O phase.
            self._prune_dsh(time.monotonic())
            if token not in self._dsh_plans:
                return False
            if "identity" not in plan:
                return True
            plugin_id, name, version, _ = plan["identity"]
            exact = self._dsh_exact.get((name, version))
            try:
                return bool(exact and _dsh_digest(exact[1]) == plan["source_digest"]
                            and _dsh_digest(self._records().get(plugin_id)) == plan["prior"])
            except (ValueError, TypeError, RecursionError):
                return False  # A corrupt record cannot authorize a write.

        stale = "准备请求、安装来源或本地插件状态已过期或变化，请重新准备"
        status = "unresolved"
        try:
            record = self.resolve_dsh_plugin(reference, allow_online=allow_online)
            if (not self._discovery_record(record, "npm-exact") or record.get("source") != {"type": "npm"}
                    or record["npm_name"] != ref.package_name or not isinstance(record.get("version"), str)
                    or (ref.version is not None and record["version"] != ref.version)):
                raise ValueError("请显式联网解析官方 npm 包及精确版本；社区目录不能作为安装依据。")
            source = record
            identity = _dsh_identity(source)
            plugin_id = identity[0]
            with self._lock:
                plan.update(identity=identity, source_digest=_dsh_digest(source),
                            prior=_dsh_digest(prior_records.get(plugin_id)))
                if not current():
                    self._dsh_plans.pop(token, None)
                    return result("stale", stale)
            del prior_records
            status = "unsupported"
            # The evidence adapter writes its private proof onto this copy. Keep
            # official metadata separate so adapter changes cannot authorize a plan.
            record = copy.deepcopy(source)
            proof = None
            if ref.package_name == dsh_auto_adapt._ARCHIFY_PACKAGE:
                # Never fall back to evidence/model classification for an unpinned Archify.
                if not allow_online:
                    _, policy = dsh_auto_adapt._policy_for(record)
                    if len(policy.handlers) != 1:
                        raise ValueError("此兼容方案需要显式在线改造。")
                draft = dsh_auto_adapt.prepare_candidate(record)
            else:
                if ref.package_name in _DSH_BUILTINS:
                    raise ValueError("内置 DSH 插件请通过 Pix 内置入口安装。")
                if not allow_online:
                    raise ValueError("此 DSH 包需要显式在线读取公开资料并改造。")
                status = "source_unavailable"
                evidence = dsh_package_source.read_package_evidence(record)
                with self._lock:
                    if not current():
                        self._dsh_plans.pop(token, None)
                        return result("stale", stale)
                status = "unsupported"
                draft = dsh_auto_adapt.prepare_evidence_candidate(record, evidence)
                # Persist only the adapter's filtered proof, never the full archive.
                proof = record.get(dsh_auto_adapt._EVIDENCE_KEY)
                if type(proof) is not dict:
                    raise ValueError("兼容候选缺少可离线复验的证据")
            if type(draft) is not dict or type(draft.get("payload")) is not dict:
                raise ValueError("兼容候选缺少声明式 Pix 资产")
            # Preflight the exact persisted shape through the same check used on reload.
            digest = _dsh_digest(draft)
            saved = self._dsh_install_record(source, draft, digest, proof)
            saved = json.loads(json.dumps(saved, allow_nan=False))
            self._validated_dsh_payload(saved, plugin_id)
            candidate = saved["_dsh_candidate"]
            proof = saved.get(dsh_auto_adapt._EVIDENCE_KEY)
            proof_digest = _dsh_digest(proof)
        except (OSError, ValueError, RuntimeError, HTTPException, TypeError) as exc:
            with self._lock:
                still_current = current()
                self._dsh_plans.pop(token, None)
            if not still_current:
                return result("stale", stale)
            if isinstance(exc, dsh_auto_adapt.ModelUnavailableError):
                status = "model_unavailable"
            return result(status, str(exc))
        with self._lock:
            if not current():
                self._dsh_plans.pop(token, None)
                return result("stale", stale)
            plan.update(candidate=candidate, digest=digest, proof=proof, proof_digest=proof_digest)
        return result("ready", "已准备声明式 Pix 兼容方案", token=token, id=plugin_id,
                      package_name=identity[1], version=identity[2],
                      capabilities={k: list(candidate[k]) for k in ("available", "unsupported")},
                      limitations=list(candidate["limitations"]))

    def commit_dsh_install(self, token: str) -> dict:
        """Consume a plan and verify its source, policy and local state before writing."""
        try:
            with self._lock:
                self._prune_dsh(time.monotonic())
                plan = self._dsh_plans.pop(token, None) if isinstance(token, str) else None
                if not plan or "candidate" not in plan:
                    return self._dsh_result("stale", "安装令牌无效、已过期或已使用")
                plugin_id, name, version, _ = plan["identity"]
                exact = self._dsh_exact.get((name, version))
                candidate, proof = plan["candidate"], plan["proof"]
                # Keep the reviewed Archify transaction's existing mismatch result.
                mismatch = "install_failed" if name == dsh_auto_adapt._ARCHIFY_PACKAGE else "stale"
                if (not exact or _dsh_digest(exact[1]) != plan["source_digest"]
                        or _dsh_digest(candidate) != plan["digest"]
                        or _dsh_digest(proof) != plan["proof_digest"]):
                    return self._dsh_result(mismatch, "安装来源、候选或证据已变化，请重新准备")
                records = self._records()
                prior = records.get(plugin_id)
                if _dsh_digest(prior) != plan["prior"]:
                    return self._dsh_result(mismatch, "本地插件状态已变化，请重新准备")
                record = self._dsh_install_record(exact[1], candidate, plan["digest"], proof)
                payload = self._validated_dsh_payload(record, plugin_id)
                if time.monotonic() >= min(plan["expires"], exact[0]):
                    return self._dsh_result("stale", "安装令牌或来源已过期")
                if prior and prior.get("installed") and prior.get("enabled"):
                    try:
                        self._validated_dsh_payload(prior, plugin_id)
                    except ValueError:
                        pass  # An unreviewed legacy record is not a successful installation.
                    else:
                        if _dsh_identity(prior) == plan["identity"] and prior["_dsh_candidate"] == candidate:
                            return self._dsh_result("already_installed", "此兼容方案已安装")
                self._install_dsh(records, record, payload)
        except Exception as exc:
            return self._dsh_result("install_failed", str(exc))
        self._emit_state(record)
        return self._dsh_result("installed", "已安装并启用 Pix 兼容方案", id=plugin_id,
                                package_name=name, version=version, plugin=self._public(record))

    def shared_catalog(self) -> list[dict]:
        with self._lock:
            return [self._wire(r) for key, r in self._records().items()
                    if r.get("_shared") and not _community_dsh(r, key) and key not in _DSH_BUILTINS][:_MAX_CATALOG]

    def shared_package(self, plugin_id: str) -> dict | None:
        with self._lock:
            record = self._records().get(plugin_id) if _valid_id(plugin_id) else None
            return (self._wire(record) if record and record.get("_shared")
                    and not _community_dsh(record, plugin_id) and plugin_id not in _DSH_BUILTINS else None)

    def _wire(self, record: dict) -> dict:
        data = self._public(record)
        data.update(installed=False, enabled=False)
        return data

    def _emit_state(self, record: dict, change: str = "lifecycle") -> None:
        value = self._public(record)
        self.bus.emit("plugin_state_changed", {**value, "plugin_id": value["id"], "plugin": value, "change": change})

    @classmethod
    def _activation_payload(cls, record: dict) -> dict:
        plugin_id = record["id"]
        if _community_dsh(record):
            return cls._validated_dsh_payload(record, plugin_id)
        if plugin_id == "dsh-context":
            from dsh_compat import DSH_CONTEXT_SKILL
            return {"skill_md": DSH_CONTEXT_SKILL}
        if plugin_id == "dsh-market":
            from dsh_compat import DSH_MARKET_SKILL
            return {"skill_md": DSH_MARKET_SKILL}
        return dict(record["payload"])

    @staticmethod
    def _remove_legacy_dsh_assets(plugin_id: str, record: dict) -> None:
        from ext_store import remove_market_assets
        payload = record.get("payload")
        if isinstance(payload, dict):
            # Never install from this payload, even during rollback. Removal is
            # scoped to Pix-owned artifacts with matching registered content.
            for key in ("skill_md", "prompt_md", "mcp"):
                if key in payload:
                    try:
                        remove_market_assets(plugin_id, {key: payload[key]})
                    except ValueError:
                        log.warning("Could not remove legacy DSH asset %s/%s", plugin_id, key)

    def _activate(self, record: dict) -> None:
        from ext_store import install_market_assets, remove_market_assets
        plugin_id = record["id"]
        if plugin_id in self._active:
            return
        payload = self._activation_payload(record)
        if any(k in payload for k in ("python_code", "mcp")) and not record.get("_trusted"):
            raise ValueError("Python/MCP 插件必须先审阅并明确授权")
        install_market_assets(plugin_id, payload)
        cleanups: list[Callable[[], None]] = []

        def dispose() -> None:
            while cleanups:
                try:
                    cleanups.pop()()
                except Exception:
                    log.exception("Market plugin %s cleanup failed", plugin_id)

        try:
            if plugin_id == "dsh-context":
                from dsh_compat import register_dsh_context
                cleanups.append(register_dsh_context(self.bus))
            elif plugin_id == "dsh-market":
                from dsh_compat import register_dsh_market
                cleanups.append(register_dsh_market(self.bus, catalog_status=self.get_dsh_market_status))
            if payload.get("python_code"):
                cleanups.append(plugin_bus.install_trusted_code(payload["python_code"], plugin_id, self.ctx, self.bus))
            self._active[plugin_id] = dispose
        except Exception:
            dispose()
            remove_market_assets(plugin_id, payload)
            raise

    def _dispose(self, plugin_id: str) -> None:
        cleanup = self._active.pop(plugin_id, None)
        if cleanup is not None:
            cleanup()

    def _install(self, records: dict[str, dict], record: dict) -> None:
        from ext_store import remove_market_assets
        plugin_id = record["id"]
        if _community_dsh(record):
            raise ValueError("社区 DSH 插件必须使用安全安装事务")
        previous = records.get(plugin_id, {})
        was_active = plugin_id in self._active
        legacy = bool(previous and _community_dsh(previous, plugin_id))
        if was_active or previous.get("installed"):
            self._dispose(plugin_id)
            if legacy:
                self._remove_legacy_dsh_assets(plugin_id, previous)
            elif isinstance(previous.get("payload"), dict) and previous.get("payload"):
                remove_market_assets(plugin_id, self._activation_payload(previous))
        self._activate(record)
        try:
            self._save(records, record)
        except Exception:
            self._dispose(plugin_id)
            remove_market_assets(plugin_id, self._activation_payload(record))
            if was_active and previous.get("installed") and not legacy:
                try:
                    self._activate(previous)
                except Exception:
                    log.exception("Could not roll back market plugin %s", plugin_id)
            raise

    def _save_dsh(self, records: dict[str, dict], record: dict) -> None:
        # _save writes the package before the atomic registry update. Undo any
        # completed writes if the second write fails.
        package = self.root / "packages" / record["id"] / "package.json"
        previous = config_store.load_json(package, None)
        had_registry = self.registry.exists()
        try:
            self._save(records, record)
        except Exception:
            if self._records() != records:
                if had_registry:
                    config_store.save_json(self.registry, records)
                else:
                    self.registry.unlink(missing_ok=True)
            if config_store.load_json(package, None) != previous:
                if previous is None:
                    package.unlink(missing_ok=True)
                else:
                    config_store.save_json(package, previous)
            raise

    def _install_dsh(self, records: dict[str, dict], record: dict, payload: dict) -> None:
        """Apply a commit that has already passed the reload validator under the lock."""
        from ext_store import install_market_assets, remove_market_assets
        plugin_id = record["id"]
        previous = records.get(plugin_id, {})
        prior_payload = None
        if previous:
            try:
                prior_payload = self._validated_dsh_payload(previous, plugin_id)
            except ValueError:
                self._dispose(plugin_id)
                self._remove_legacy_dsh_assets(plugin_id, previous)
        was_active = plugin_id in self._active
        keep_payload = bool(previous.get("installed") and previous.get("enabled") and prior_payload == payload)
        if not keep_payload:
            if prior_payload is not None and previous.get("installed"):
                remove_market_assets(plugin_id, prior_payload)
            self._dispose(plugin_id)
        try:
            self._activate(record)
            self._save_dsh(records, record)
        except Exception:
            if not (keep_payload and was_active):
                self._dispose(plugin_id)
            if not keep_payload:
                try:
                    remove_market_assets(plugin_id, payload)
                finally:
                    if prior_payload and previous.get("installed") and previous.get("enabled"):
                        if was_active:
                            self._activate(previous)
                        else:
                            install_market_assets(plugin_id, prior_payload)
            raise

    def publish_plugin_to_market(self, plugin_data: dict, share_to_lan: bool = True,
                                 *, allow_overwrite_local: bool = False) -> tuple[bool, str, dict]:
        """Local publishing is an explicit action; LAN imports must go through subscription."""
        from ext_store import remove_market_assets
        try:
            record = _lan_record(plugin_data, get_author_profile())
            with self._lock:
                records = self._records()
                previous = records.get(record["id"], {})
                if previous.get("installed") and (
                    not previous.get("_local")
                    or (not allow_overwrite_local and previous.get("payload") != record["payload"])
                ):
                    raise ValueError("该 ID 已安装；卸载后才能替换插件包")
                if share_to_lan and not previous.get("_shared") and sum(bool(r.get("_shared")) for r in records.values()) >= _MAX_CATALOG:
                    raise ValueError("局域网共享目录已达到容量限制")
                if previous.get("installed"):
                    self._dispose(record["id"])
                    remove_market_assets(record["id"], self._activation_payload(previous))
                for meta_key in ("adapted_from", "custom_patch", "adapted_by_model", "last_instruction"):
                    if meta_key not in record and meta_key in previous:
                        record[meta_key] = previous[meta_key]
                record.update(installed=True, enabled=True, _local=True, _shared=bool(share_to_lan), _trusted=True)
                self._install(records, record)
        except Exception as exc:
            return False, str(exc), {}
        self.server.announce()
        self._emit_state(record)
        return True, "已发布并启用", self._public(record)

    def subscribe_or_install_plugin(self, plugin_id: str, auto_adapt_dsh: bool = True,
                                    *, trusted: bool = False,
                                    expected_digest: str | None = None) -> tuple[bool, str, dict]:
        try:
            with self._lock:
                record = self._catalog().get(plugin_id)
                if record is None:
                    raise ValueError("未找到插件")
                if _community_dsh(record, plugin_id):
                    raise ValueError("社区 DSH 插件必须使用安全安装事务")
                if expected_digest is not None and record.get("_digest") != expected_digest:
                    raise ValueError("插件包已变化，请重新审阅")
                if plugin_id in _NATIVE:
                    config_store.set_market_native_enabled(plugin_id, True)
                    record = self._native(plugin_id)
                else:
                    if record["compatible_status"] == "needs_adaptation":
                        if not auto_adapt_dsh:
                            raise ValueError("该插件需要兼容改造")
                        from dsh_compat import adapt_dsh_plugin_to_pix
                        record = adapt_dsh_plugin_to_pix(record)
                    if record.get("adaptation_report", {}).get("manual_review_required"):
                        return False, "仍有无法自动移植的能力；请审阅改造报告", self._public(record)
                    record = {**record, "installed": True, "enabled": True,
                              "_trusted": bool(trusted or record.get("_trusted"))}
                    self._install(self._records(), record)
        except Exception as exc:
            return False, str(exc), {}
        self._emit_state(record)
        return True, "已订阅并启用", self._public(record)

    def uninstall_plugin(self, plugin_id: str) -> tuple[bool, str]:
        from ext_store import install_market_assets, remove_market_assets
        try:
            with self._lock:
                if plugin_id in _NATIVE:
                    config_store.set_market_native_enabled(plugin_id, False)
                    record = self._native(plugin_id)
                else:
                    records = self._records()
                    previous = records.get(plugin_id)
                    self._invalidate_dsh_plans(plugin_id, (previous or {}).get("npm_name"))
                    if previous is None or not previous.get("installed"):
                        return False, "该插件未安装"
                    record = {**previous, "id": plugin_id, "installed": False, "enabled": False, "_trusted": False}
                    is_dsh = _community_dsh(previous, plugin_id)
                    try:
                        payload = (self._validated_dsh_payload(previous, plugin_id) if is_dsh
                                   else self._activation_payload(previous))
                    except ValueError:
                        if not is_dsh:
                            raise
                        self._remove_legacy_dsh_assets(plugin_id, previous)
                        self._dispose(plugin_id)
                        config_store.save_json(self.registry, {k: v for k, v in records.items() if k != plugin_id})
                        record = {"id": plugin_id, "source_type": "dsh-market", "installed": False, "enabled": False}
                    else:
                        remove_market_assets(plugin_id, payload)
                        try:
                            if is_dsh:
                                self._save_dsh(records, record)
                            elif record["source_type"] == "pix-lan" and not record.get("_local"):
                                config_store.save_json(self.registry, {k: v for k, v in records.items() if k != plugin_id})
                            else:
                                self._save(records, record)
                        except Exception:
                            install_market_assets(plugin_id, payload)
                            raise
                        self._dispose(plugin_id)
        except Exception as exc:
            return False, str(exc)
        self._emit_state(record)
        return True, "已卸载"

    def adapt_dsh_plugin(self, plugin_id: str, custom_patch: str | None = None,
                         *, allow_installed: bool = True, trusted: bool = False,
                         adapted_by_model: str = "", last_instruction: str = "") -> tuple[bool, str, dict]:
        from dsh_compat import adapt_dsh_plugin_to_pix
        from ext_store import remove_market_assets
        try:
            with self._lock:
                record = self._catalog().get(plugin_id)
                if record is None or record["source_type"] != "dsh-market":
                    raise ValueError("未找到 DSH 插件")
                if not _builtin_dsh(record):
                    raise ValueError("社区 DSH 插件不支持旧版改造补丁；请使用安全安装事务")
                was_installed = bool(record.get("installed"))
                if was_installed and not allow_installed:
                    raise ValueError("请先卸载再改造插件")
                base = {k: v for k, v in record.items() if k != "payload"}
                adapted = adapt_dsh_plugin_to_pix(base, custom_patch)
                if custom_patch is not None and custom_patch.strip():
                    adapted["custom_patch"] = custom_patch
                for key, value in (("adapted_by_model", adapted_by_model or record.get("adapted_by_model", "")),
                                   ("last_instruction", last_instruction or record.get("last_instruction", ""))):
                    if isinstance(value, str) and value.strip():
                        adapted[key] = value.strip()
                        if isinstance(adapted.get("adaptation_report"), dict):
                            adapted["adaptation_report"][key] = value.strip()
                records = self._records()
                if was_installed:
                    self._dispose(plugin_id)
                    if isinstance(record.get("payload"), dict) and record.get("payload"):
                        remove_market_assets(plugin_id, self._activation_payload(record))
                    payload = adapted.get("payload", {})
                    needs_trust = any(k in payload for k in ("python_code", "mcp"))
                    can_reactivate = (
                        bool(payload)
                        and not adapted.get("adaptation_report", {}).get("manual_review_required")
                        and (not needs_trust or trusted or bool(record.get("_trusted")))
                    )
                    if can_reactivate:
                        adapted = {**adapted, "installed": True, "enabled": True,
                                   "_trusted": bool(trusted or record.get("_trusted"))}
                        self._install(records, adapted)
                    else:
                        adapted = {**adapted, "installed": False, "enabled": False, "_trusted": False}
                        self._save(records, adapted)
                else:
                    self._save(records, adapted)
        except Exception as exc:
            return False, str(exc), {}
        self._emit_state(adapted, "adaptation")
        return True, "已生成兼容改造报告", self._public(adapted)

    def update_installed_plugin_adaptation(self, plugin_id: str, custom_patch: str | None = None,
                                           *, trusted: bool = False,
                                           adapted_by_model: str = "",
                                           last_instruction: str = "") -> tuple[bool, str, dict]:
        return self.adapt_dsh_plugin(
            plugin_id, custom_patch, allow_installed=True, trusted=trusted,
            adapted_by_model=adapted_by_model, last_instruction=last_instruction,
        )

    def build_lan_plugin_candidate_from_adapted(self, record: dict | str, *, custom_id: str = "") -> dict:
        if isinstance(record, str):
            with self._lock:
                found = self._catalog().get(record)
            if found is None:
                raise ValueError("未找到插件")
            record = found
        return build_lan_plugin_candidate_from_adapted(record, custom_id=custom_id)

    def _sync_share(self, folder: str) -> dict[str, dict]:
        if not folder:
            return {}
        root = Path(folder).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        outgoing = {f"{self._share_key}-{r['id']}.json": r for r in self.shared_catalog()}
        for name, package in outgoing.items():
            path = root / name
            try:
                with path.open("rb") as stream:
                    same = _read_bounded(stream) == package
            except (OSError, ValueError, RecursionError):
                same = False
            if not same:
                config_store.save_json(path, package)
        items: dict[str, dict] = {}
        for path in islice(root.glob("*.json"), _MAX_CATALOG * 4):
            if path.is_symlink() or not re.fullmatch(r"[0-9a-f]{24}-[a-z0-9_-]{1,64}\.json", path.name):
                continue
            if path.name.startswith(self._share_key + "-"):
                if path.name not in outgoing:
                    path.unlink(missing_ok=True)
                continue
            if len(items) >= _MAX_CATALOG:
                continue
            try:
                with path.open("rb") as stream:
                    record = _remote_record(_read_bounded(stream))
                if path.name[25:-5] == record["id"]:
                    items.setdefault(record["id"], record)
            except (OSError, ValueError, RecursionError):
                continue
        return items

    def _pull(self, ip: str, port: int, deadline: float, previous: dict[str, dict]) -> dict[str, dict]:
        if time.monotonic() >= deadline:
            raise TimeoutError()
        data = _fetch(ip, port, "catalog", deadline)
        if not isinstance(data, dict) or not isinstance(data.get("plugins"), list):
            raise ValueError("无效的局域网插件清单")
        items: dict[str, dict] = {}
        for meta in data["plugins"][:_MAX_CATALOG]:
            if not isinstance(meta, dict) or not _valid_id(meta.get("id")):
                continue
            plugin_id = meta["id"]
            old = previous.get(plugin_id)
            try:
                if old and meta.get("digest") == old.get("_digest"):
                    items[plugin_id] = old
                    continue
                raw = _fetch(ip, port, f"package/{plugin_id}", deadline)
                record = _remote_record(raw, ip)
                if record["id"] == plugin_id:
                    if isinstance(meta.get("digest"), str) and meta["digest"] != record["_digest"]:
                        raise ValueError("插件包在同步期间发生变化")
                    items[plugin_id] = record
            except (OSError, HTTPException, ValueError, RecursionError):
                if old is not None:
                    items[plugin_id] = old
        return items

    def sync_lan_market(self, peer_ips: list[str] | None = None, timeout: float = 2.5) -> tuple[int, str]:
        """Refresh catalogs only. Explicit callers should run this on a worker thread."""
        if not self._sync_lock.acquire(blocking=False):
            return 0, "局域网插件市场正在同步"
        try:
            return self._sync(peer_ips, time.monotonic() + max(.1, min(float(timeout), 30)))
        except (OSError, ValueError, TypeError) as exc:
            return 0, f"局域网市场同步不可用: {exc}"
        finally:
            self._sync_lock.release()

    def _sync(self, peer_ips: list[str] | None, deadline: float) -> tuple[int, str]:
        cfg = config_store.load_pix_config()
        cached = config_store.load_json(self.peers_file, [])
        with self._lock:
            old = dict(self._remote)
        updates: dict[str, tuple[float, dict[str, dict]]] = {}
        settings = cfg.get("lan_peer_ips")
        candidates = [*(peer_ips or []), *self.server.peers(),
                      *(settings if isinstance(settings, list) else []),
                      *(cached if isinstance(cached, list) else [])][:128]
        good: list[str] = []
        failed: set[str] = set()
        seen: set[str] = set()
        local_ip = get_local_lan_ip() if self.server.port else ""
        announce = self.server._http_announce.is_set()
        self.server._http_announce.clear()
        for candidate in candidates:
            if time.monotonic() >= deadline:
                break
            try:
                ip, ports = _peer(candidate)
            except (ValueError, TypeError):
                continue
            for port in ports:
                address = f"{ip}:{port}"
                if address in seen or (port == self.server.port and ip in (local_ip, "127.0.0.1")):
                    continue
                seen.add(address)
                try:
                    packages = self._pull(ip, port, deadline, old.get(address, (0.0, {}))[1])
                except (OSError, HTTPException, ValueError, RecursionError):
                    failed.add(address)
                    if time.monotonic() >= deadline:
                        break
                    continue
                updates[address] = (time.monotonic(), packages)
                good.append(address)
                if self.server.port and (announce or address not in old):
                    try:
                        _fetch(ip, port, "announce", deadline, announce_port=self.server.port)
                    except (OSError, HTTPException, ValueError, RecursionError):
                        pass
        warnings = []
        try:
            remembered = list(dict.fromkeys([*good, *(p for p in cached if isinstance(p, str) and p not in failed)]))[:_MAX_CATALOG] if isinstance(cached, list) else good[:_MAX_CATALOG]
            if remembered != cached:
                config_store.save_json(self.peers_file, remembered)
        except OSError:
            warnings.append("无法写入同伴缓存")
        folder = cfg.get("lan_shared_dir")
        try:
            if isinstance(folder, str) and folder:
                updates["~shared"] = (time.monotonic(), self._sync_share(folder))
            else:
                old.pop("~shared", None)
        except OSError:
            warnings.append("共享目录不可用")
        cutoff = time.monotonic() - 180
        merged = {key: val for key, val in {**old, **updates}.items() if val[0] > cutoff}
        with self._lock:
            before = {key: val[1] for key, val in self._remote.items()}
            self._remote = dict(sorted(merged.items(), key=lambda kv: kv[1][0], reverse=True)[:_MAX_CATALOG])
            after = {key: val[1] for key, val in self._remote.items()}
        if before != after:
            self.bus.emit("plugin_market_catalog_changed", {"source_type": "pix-lan"})
        count = len({pid for _seen, packages in updates.values() for pid in packages})
        msg = f"已同步 {count} 个局域网插件" if updates else "未发现可访问的局域网市场"
        return count, "；".join([msg, *warnings])

    def get_dsh_market_status(self, query: str = "", *, allow_online: bool = False) -> dict:
        """Return catalog metadata with local subscription state; online lookup is opt-in."""
        from dsh_compat import summarize_dsh_market
        if allow_online:
            self.refresh_dsh_market()
        with self._lock:
            catalog = self._catalog()
            installed = bool(catalog.get("dsh-market", {}).get("installed"))
            enabled = "dsh-market" in self._active
        status = summarize_dsh_market((r for r in catalog.values() if r["source_type"] == "dsh-market"), query)
        return {**status, "installed": installed, "enabled": enabled}

    def get_dsh_context_status(self, project_path: str = "", session_file: str = "") -> dict:
        with self._lock:
            record = self._records().get("dsh-context", {})
            installed = _builtin_dsh(record) and bool(record.get("installed"))
            enabled = "dsh-context" in self._active
        state = {"id": "dsh-context", "installed": installed, "enabled": enabled}
        if not enabled:
            return state
        from dsh_compat import build_dsh_context_pack, get_dsh_context_snapshot
        snapshot = get_dsh_context_snapshot(project_path, session_file)
        if project_path or session_file:
            snapshot["context_pack"] = build_dsh_context_pack(snapshot)
        return {**snapshot, **state}


_MANAGER: PluginMarketManager | None = None
_MANAGER_LOCK = threading.Lock()


def get_market_manager() -> PluginMarketManager:
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = PluginMarketManager()
        return _MANAGER


def list_market_plugins(source_filter: str = "all", query: str = "") -> list[dict]:
    return get_market_manager().list_market_plugins(source_filter, query)


def publish_plugin_to_market(plugin_data: dict, share_to_lan: bool = True,
                             *, allow_overwrite_local: bool = False) -> tuple[bool, str, dict]:
    return get_market_manager().publish_plugin_to_market(
        plugin_data, share_to_lan, allow_overwrite_local=allow_overwrite_local)


def subscribe_or_install_plugin(plugin_id: str, auto_adapt_dsh: bool = True,
                                *, trusted: bool = False,
                                expected_digest: str | None = None) -> tuple[bool, str, dict]:
    """Approve reviewed Python/MCP only; pass package_digest to pin the reviewed LAN bytes."""
    return get_market_manager().subscribe_or_install_plugin(
        plugin_id, auto_adapt_dsh, trusted=trusted, expected_digest=expected_digest)


def uninstall_plugin(plugin_id: str) -> tuple[bool, str]:
    return get_market_manager().uninstall_plugin(plugin_id)


def adapt_dsh_plugin(plugin_id: str, custom_patch: str | None = None,
                     *, allow_installed: bool = True, trusted: bool = False,
                     adapted_by_model: str = "", last_instruction: str = "") -> tuple[bool, str, dict]:
    return get_market_manager().adapt_dsh_plugin(
        plugin_id, custom_patch, allow_installed=allow_installed, trusted=trusted,
        adapted_by_model=adapted_by_model, last_instruction=last_instruction,
    )


def update_installed_plugin_adaptation(plugin_id: str, custom_patch: str | None = None,
                                       *, trusted: bool = False,
                                       adapted_by_model: str = "",
                                       last_instruction: str = "") -> tuple[bool, str, dict]:
    return get_market_manager().update_installed_plugin_adaptation(
        plugin_id, custom_patch, trusted=trusted,
        adapted_by_model=adapted_by_model, last_instruction=last_instruction,
    )


def build_lan_plugin_candidate_from_adapted(record: dict | str, *, custom_id: str = "") -> dict:
    """Convert an adapted DSH/local plugin record into a LAN-publishable Pix plugin candidate."""
    if isinstance(record, str):
        return get_market_manager().build_lan_plugin_candidate_from_adapted(record, custom_id=custom_id)
    if not isinstance(record, dict):
        raise ValueError("无效的插件记录")
    if _community_dsh(record):
        raise ValueError("社区 DSH 插件不能转换为局域网插件")
    payload = record.get("payload")
    if (not isinstance(payload, dict) or not payload) and record.get("source_type") == "dsh-market":
        from dsh_compat import adapt_dsh_plugin_to_pix
        record = adapt_dsh_plugin_to_pix(record, record.get("custom_patch"))
        payload = record.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("该插件尚未完成兼容改造或没有可发布的 Pix 载荷")
    clean_payload = {
        k: payload[k] for k in ("skill_md", "prompt_md", "python_code", "mcp")
        if k in payload and isinstance(payload[k], dict if k == "mcp" else str)
        and (payload[k] if k == "mcp" else payload[k].strip())
    }
    if not clean_payload and isinstance(payload.get("python_adapter"), str) and payload["python_adapter"].strip():
        clean_payload["python_code"] = payload["python_adapter"]
    if not clean_payload:
        raise ValueError("该插件尚未完成兼容改造或没有可发布的 Pix 载荷")

    cid = str(custom_id or "").strip().lower()
    if cid and _valid_id(cid) and not cid.startswith(("pix-", "dsh-")):
        new_id = cid
    else:
        raw_id = str(record.get("id") or record.get("name") or "").strip().lower()
        if raw_id.startswith("dsh-"):
            stem = raw_id.removeprefix("dsh-")
            new_id = f"adapted-{stem}"[:64].rstrip("-_")
        elif raw_id.startswith("pix-"):
            stem = raw_id.removeprefix("pix-")
            new_id = f"adapted-{stem}"[:64].rstrip("-_")
        elif _valid_id(raw_id):
            new_id = raw_id
        else:
            slug = re.sub(r"[^a-z0-9_-]+", "-", raw_id).strip("-_")
            new_id = f"adapted-{slug}"[:64].rstrip("-_") if slug else "adapted-plugin"
        if not _valid_id(new_id) or new_id.startswith(("pix-", "dsh-")):
            new_id = "adapted-plugin"

    if "python_code" in clean_payload:
        category = "hooks"
        code_or_md = clean_payload["python_code"]
    elif "skill_md" in clean_payload:
        category = "skill"
        code_or_md = clean_payload["skill_md"]
    elif "prompt_md" in clean_payload:
        category = "tools"
        code_or_md = clean_payload["prompt_md"]
    else:
        category = "tools"
        code_or_md = json.dumps(clean_payload["mcp"], ensure_ascii=False, indent=2)

    raw_title = str(record.get("title") or record.get("name") or new_id).strip()
    if record.get("source_type") == "dsh-market" and "Pix 兼容版" not in raw_title:
        title = f"{raw_title} (Pix 兼容版)"[:150]
    else:
        title = (raw_title or new_id)[:150]
    description = str(record.get("description") or "").strip()[:1000]
    candidate = {
        "id": new_id,
        "name": new_id,
        "title": title,
        "description": description,
        "category": category,
        "code_or_md": code_or_md,
        "payload": copy.deepcopy(clean_payload),
        "share_to_lan": True,
        "adapted_from": str(record.get("adapted_from") or record.get("id") or "").strip(),
        "custom_patch": str(record.get("custom_patch") or ""),
    }
    for meta_key in ("adapted_by_model", "last_instruction"):
        if isinstance(record.get(meta_key), str) and record[meta_key].strip():
            candidate[meta_key] = record[meta_key].strip()
    return candidate


def sync_lan_market(peer_ips: list[str] | None = None, timeout: float = 2.5) -> tuple[int, str]:
    return get_market_manager().sync_lan_market(peer_ips, timeout)


def refresh_dsh_market(metadata_url: str | None = None) -> int:
    return get_market_manager().refresh_dsh_market(metadata_url)


def get_dsh_market_status(query: str = "", *, allow_online: bool = False) -> dict:
    return get_market_manager().get_dsh_market_status(query, allow_online=allow_online)


def get_dsh_context_status(project_path: str = "", session_file: str = "") -> dict:
    return get_market_manager().get_dsh_context_status(project_path, session_file)


def is_feature_plugin_enabled(plugin_id: str) -> bool:
    if plugin_id in _NATIVE:
        return config_store.get_market_native_enabled(plugin_id)
    manager = get_market_manager()
    with manager._lock:
        return plugin_id in manager._active


_FENCES = re.compile(r"^```(?:python|py|markdown|md)?[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.S | re.M | re.I)
_SKILL = re.compile(r"\A---\s*\nname:\s*([\w-]+)[ \t]*\r?\n", re.ASCII)
_CODE = re.compile(r"(?m)^\s*@(?:plugin_bus\.)?plugin_api\s*\(|^def setup\(\s*ctx\s*,\s*bus")
_INTENT = re.compile(
    r"(?:新增|制作|创建|开发|打包|实现).{0,12}(?:pix\s*插件|插件|技能|skill)"
    r"|\b(?:create|build|make|package|publish|implement)\s+(?:(?:a|an|the|new)\s+){0,2}(?:pix\s+)?(?:plugin|skill)\b",
    re.I,
)


def detect_new_feature_candidate(task_text: str, assistant_text: str,
                                 changed_files: list[str] | None = None) -> dict | None:
    files = [str(item) for item in (changed_files or [])][:64]
    assistant_text = (assistant_text or "")[:256_000].strip()
    blocks = [m.group(1).strip() for m in _FENCES.finditer(assistant_text)]
    if not blocks and (_SKILL.match(assistant_text) or _CODE.search(assistant_text)):
        blocks.append(assistant_text)
    for body in blocks:
        skill = _SKILL.match(body)
        if skill:
            name = skill.group(1).lower()
            category = "skill"
        elif _CODE.search(body):
            try:
                compile(body, "<feature-candidate>", "exec")
            except (SyntaxError, ValueError, RecursionError):
                continue
            decorator = re.search(r"plugin_api\s*\(\s*['\"]([a-zA-Z0-9_-]+)", body)
            name = decorator.group(1).lower() if decorator else "feature-plugin"
            category = "hooks"
        else:
            continue
        if not _valid_id(name) or name.startswith(("pix-", "dsh-")):
            name = "feature-plugin"
        return {"id": name, "name": name, "title": name, "description": task_text[:240],
                "category": category, "code_or_md": body, "changed_files": files}
    relevant = [p for p in files if p.replace("\\", "/").rsplit("/", 1)[-1].lower() == "skill.md"
                or _INTENT.search(task_text) and Path(p).suffix.lower() in (".py", ".js", ".ts", ".ps1")]
    if relevant:
        leaf = relevant[0].replace("\\", "/").rsplit("/", 1)[-1]
        name = re.sub(r"[^a-z0-9_-]", "-", Path(leaf).stem.lower())[:64]
        if not _valid_id(name) or name.startswith(("pix-", "dsh-")):
            name = "feature-plugin"
        return {"id": name, "name": name, "title": name, "description": task_text[:240],
                "category": "tools", "code_or_md": "", "changed_files": relevant, "requires_review": True}
    return None


def create_and_share_plugin_from_feature(name: str, title: str, description: str, author_nickname: str,
                                         code_or_md: str, category: str,
                                         share_to_lan: bool = True) -> tuple[bool, str, dict]:
    body = code_or_md.strip()
    if not body:
        return False, "请先审阅并填入插件内容", {}
    key = "python_code" if (category == "hooks" or _CODE.search(body)) and not _SKILL.match(body) else "skill_md"
    if key == "skill_md" and not _SKILL.match(body):
        skill_id = name.strip().lower()
        if not _valid_id(skill_id):
            return False, "插件 ID 不合法", {}
        summary = json.dumps(" ".join(description.split())[:160] or skill_id, ensure_ascii=False)
        body = f"---\nname: {skill_id}\ndescription: {summary}\n---\n\n{body}\n"
    try:
        if author_nickname.strip():
            set_author_nickname(author_nickname)
    except (ValueError, OSError) as exc:
        return False, str(exc), {}
    return publish_plugin_to_market({"id": name, "name": name, "title": title, "description": description,
                                     "category": category, "payload": {key: body}}, share_to_lan)
