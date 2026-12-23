"""Offline Extension Center and opt-in registration of Pix's bundled MCP adapters."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys

from aiohttp import web

import config_store
import ext_store
import gameengines_helper


@dataclass(frozen=True)
class Adapter:
    script: str
    config: str
    config_env: str
    plugin: str
    apps: tuple[str, ...]


_ADAPTERS = {
    "cad": Adapter("cad_mcp_server.py", "cad_tools.json", "PIX_CAD_TOOLS", "pix-cad-3d",
                   tuple(config_store.EXTERNAL_APPS)),
    "game-engines": Adapter("gameengines_mcp_server.py", "game_tools.json", "PIX_GAME_TOOLS",
                            "pix-game-engines", ("unity", "ue_editor", "ue_cmd")),
}
_APP_NAMES = {
    "cad_assistant": ("cadassistant", "cad assistant", "cad_assistant"), "freecad": ("freecadcmd", "freecad-cmd"),
    "blender": ("blender",), "openscad": ("openscad",), "unity": ("unity",),
    "ue_editor": ("unrealeditor",), "ue_cmd": ("unrealeditor-cmd",),
}


def _local_exe(value: object, names: tuple[str, ...]) -> Path | None:
    if not isinstance(value, str) or not value or any(c in value for c in ('\0', '"', '\n', '\r')):
        return None
    path = Path(value)
    name = path.name.casefold()
    valid_names = tuple(f"{item}.exe" for item in names) if os.name == "nt" else names
    if (not path.is_absolute() or path.as_posix().startswith("//") or name not in valid_names
            or "windowsapps" in {part.casefold() for part in path.parts}):
        return None
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _registered_pythons():
    """PEP 514 CPython installs; do not launch PATH shims, the Store alias or the Pix host."""
    if os.name != "nt":
        return
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r"Software\Python\PythonCore", 0, winreg.KEY_READ | view) as root:
                    tags = [winreg.EnumKey(root, i) for i in range(winreg.QueryInfoKey(root)[0])]
                    versions = []
                    for tag in tags:
                        match = re.fullmatch(r"3\.(\d+)(?:-\d+)?", tag)
                        if match and int(match[1]) >= 10:
                            versions.append((int(match[1]), tag))
                    for _, tag in sorted(versions, reverse=True):
                        try:
                            with winreg.OpenKey(root, tag + r"\InstallPath") as install:
                                try:
                                    exe, _ = winreg.QueryValueEx(install, "ExecutablePath")
                                except FileNotFoundError:
                                    exe = str(Path(winreg.QueryValue(install, None)) / "python.exe")
                                yield exe
                        except (OSError, TypeError):
                            continue
            except OSError:
                continue


def _python_executable() -> Path | None:
    if not getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        return exe if exe.is_absolute() and exe.is_file() else None
    host = Path(sys.executable).resolve()
    for candidate in _registered_pythons():
        exe = _local_exe(candidate, ("python",))
        if exe is not None and exe.resolve() != host:
            return exe
    return None


def _stock_asset_roots() -> tuple[Path, ...]:
    # Avoid asset_path's lazy cache writes on a GET.
    if getattr(sys, "frozen", False):
        return (Path(sys._MEIPASS) / "assets", config_store.PIX_DIR / "assets_cache")
    return (Path(__file__).resolve().parents[2] / "assets",)


def _stock_adapter(adapter: Adapter) -> bytes | None:
    for root in _stock_asset_roots():
        raw = ext_store._market_read(root / "mcp" / adapter.script)
        if raw:
            return raw
    return None


def _discover(id_: str) -> dict[str, list[str]]:
    if id_ == "cad":
        return {name: [path] for name, path in config_store.get_external_tools().items()}
    try:
        # Both helpers are filesystem-only. Use all candidates, not just the first editor.
        return {"unity": [item["exe"] for item in gameengines_helper.detect_unity()["editors"]],
                "ue_editor": [item["exe"] for item in gameengines_helper.detect_ue()["editors"]]}
    except (OSError, ValueError, AttributeError):
        # The helper also reads the conventional local game_tools.json; it may be malformed.
        return {}


def _entry(python: Path, script: Path, settings: Path, adapter: Adapter) -> dict:
    # Like other Pix stdio servers, use an absolute executable and an argv array, not shell quoting.
    return {"command": python.as_posix(), "args": [script.as_posix()],
            "env": {adapter.config_env: settings.as_posix(), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}}


def _plan(id_: str, python: Path | None) -> tuple[dict, list]:
    adapter = _ADAPTERS[id_]
    agent = ext_store._market_agent_dir()
    directory = (config_store.PIX_DIR / "mcp").absolute()
    script, settings = directory / adapter.script, directory / adapter.config
    registry = agent / "mcp.json"
    stock = _stock_adapter(adapter)
    raw_mcp = ext_store._market_read(registry)
    config = ext_store._market_object(raw_mcp)
    servers = config.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("Invalid MCP server registry")
    raw_tools = ext_store._market_read(settings)
    tool_config = ext_store._market_object(raw_tools)
    tools = tool_config.setdefault("tools", {})
    if not isinstance(tools, dict):
        raise ValueError("Invalid adapter configuration")

    old_tools = tools.copy()
    discovered = _discover(id_)
    usable = {}
    for name in adapter.apps:
        if name == "ue_cmd" and usable.get("ue_editor"):
            discovered[name] = [str(usable["ue_editor"].with_name("UnrealEditor-Cmd.exe"))]
        candidates = [tools[name]] if tools.get(name) else discovered.get(name, [])
        for candidate in candidates:
            path = _local_exe(candidate, _APP_NAMES[name])
            if path is not None:
                usable[name] = path
                if not tools.get(name):
                    tools[name] = str(path)
                break

    desired = _entry(python, script, settings, adapter) if python else None
    current = servers.get(id_)
    registered = (desired is not None and isinstance(current, dict)
                  and type(current.get("enabled", True)) is bool
                  and {key: value for key, value in current.items() if key != "enabled"} == desired)
    state = {"id": id_, "registered": registered, "enabled": registered and current.get("enabled", True),
             "apps": [{"id": name, "state": "saved" if name in usable and old_tools.get(name)
                       else "detected" if name in usable else "invalid" if old_tools.get(name) else "missing"}
                      for name in adapter.apps]}
    before_script = ext_store._market_read(script)
    managed = (ext_store._market_read(agent / ".pix-market-native" / f"{adapter.plugin}.json") is not None
               or "mcp" in ext_store._market_object(ext_store._market_read(
                   agent / ".pix-market-assets" / f"{id_}.json")))
    collision = any(name != id_ and name.casefold().replace("_", "-") == id_ for name in servers)
    if not stock:
        status = "missing_adapter"
    elif not python:
        status = "missing_python"
    elif not config_store.get_market_native_enabled(adapter.plugin):
        status = "market_disabled"
    elif managed or collision or (id_ in servers and not registered) or before_script not in (None, stock):
        status = "conflict"
    elif any(app["state"] == "invalid" for app in state["apps"]):
        status = "invalid_tools"
    elif not usable.keys() - {"ue_cmd"}:
        status = "no_tools"
    else:
        status = "ready"
    state["status"] = status
    changes = []
    if status == "ready":
        if before_script is None:
            changes.append((script, None, stock))
        if tools != old_tools:
            changes.append((settings, raw_tools, ext_store._market_json_bytes(tool_config, indent=2)))
        if not registered:
            servers[id_] = desired
            changes.append((registry, raw_mcp, ext_store._market_json_bytes(config, indent=2)))
    state["can_apply"] = bool(changes)
    return state, changes


def _health(id_: str, python: Path | None) -> dict:
    try:
        return _plan(id_, python)[0]
    except (OSError, ValueError):
        return {"id": id_, "registered": False, "enabled": False, "status": "config_error",
                "apps": [], "can_apply": False}


def _catalog() -> dict:
    bundled, bundled_available, _ = ext_store.bundled_catalog()

    def listing(installed, items, *, with_enabled: bool = False):
        names = {item["name"] for item in installed}
        state = {item["name"]: bool(item.get("enabled", True)) for item in installed}
        records = {item["name"]: {key: item[key] for key in ("name", "title", "desc")}
                   for item in items}
        for name in sorted(names - records.keys()):
            records[name] = {"name": name, "title": name, "desc": ""}
        out = [dict(data, installed=name in names) for name, data in records.items()]
        if with_enabled:
            for row in out:
                row["enabled"] = state.get(row["name"], True) if row["installed"] else False
        return out

    packages = ext_store.installed_packages()
    # Recognize local GitLens registrations lexically, without resolving possible network paths
    # or triggering ext_store.is_gitlens_package's frozen cache initialization.
    def local_key(path: Path) -> str:
        return os.path.normcase(os.path.abspath(path))

    gitlens_locations = {local_key(ext_store.gitlens_package_dir()),
                         *(local_key(root / "pix-gitlens") for root in _stock_asset_roots())}
    gitlens_installed = any(local_key(ext_store.settings_file().parent / source) in gitlens_locations
                            for source in packages if source and not source.startswith(("npm:", "git:", "http:", "https:")))
    return {"bundled_available": bundled_available,
            "skills": listing(ext_store.installed_skills(), [*bundled, *ext_store.CATALOG_SKILLS], with_enabled=True),
            "prompts": listing(ext_store.installed_prompts(), ext_store.CATALOG_PROMPTS),
            # Package sources may include auth, local paths, or private repository names.
            "packages_count": len(packages), "gitlens_installed": gitlens_installed}


def _inventory() -> dict:
    catalog = _catalog()
    # Match config_store.set_market_native_enabled's lock order to avoid deadlocks.
    with config_store._PIX_CFG_LOCK, ext_store._MARKET_ASSETS_LOCK:
        python = _python_executable()
        return {**catalog, "adapters": [_health(id_, python) for id_ in _ADAPTERS]}


def _apply(id_: str) -> dict:
    with config_store._PIX_CFG_LOCK, ext_store._MARKET_ASSETS_LOCK:
        python = _python_executable()
        state, changes = _plan(id_, python)
        if state["status"] != "ready":
            return state
        ext_store._market_commit(changes)
        # The write succeeded. Do not re-probe the filesystem and report a false failure.
        for app in state["apps"]:
            if app["state"] == "detected":
                app["state"] = "saved"
        if not state["registered"]:
            state.update(registered=True, enabled=True)
        state["can_apply"] = False
        return state


async def _get_extensions(_req: web.Request) -> web.Response:
    try:
        return web.json_response(await asyncio.to_thread(_inventory), headers={"Cache-Control": "no-store"})
    except (OSError, ValueError, TypeError):
        raise web.HTTPConflict(text="Could not read the local extension inventory") from None


async def _apply_mcp(req: web.Request) -> web.Response:
    try:
        body = await req.json()
    except (ValueError, RecursionError):
        body = None
    if (not isinstance(body, dict) or set(body) != {"id", "confirm"}
            or body["confirm"] is not True or not isinstance(body["id"], str) or body["id"] not in _ADAPTERS):
        raise web.HTTPBadRequest(text="Select a bundled adapter and explicitly confirm Apply")
    try:
        state = await asyncio.to_thread(_apply, body["id"])
        return web.json_response(state, status=200 if state["status"] == "ready" else 409)
    except (OSError, ValueError):
        raise web.HTTPConflict(text="Could not apply the local MCP configuration") from None


def register_extension_routes(app: web.Application) -> None:
    app.router.add_get("/api/extensions", _get_extensions)
    app.router.add_post("/api/extensions/mcp/apply", _apply_mcp)
