"""Local engine preferences and Pi launch settings. Never connect to tools for inventory."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

from aiohttp import web

import config_store
import i18n
from ext_store import (
    _MARKET_ASSETS_LOCK,
    _market_agent_dir,
    _market_commit,
    _market_json_bytes,
    _market_object,
    _market_read,
)


TRANSPORTS = ("auto", "websocket", "sse")
# Packaged tool names are static metadata, not live schemas or data from an MCP process.
_NATIVE_TOOLS = {
    "pix-artifacts": ("memory_save", "memory_search", "analyze_media", "load_workspace_dependencies",
                      "artifact_run_python", "render_artifact_pages", "image_gen", "visualize_render",
                      "pix_list_threads", "pix_read_thread", "pix_send_to_thread"),
    "pix-computer-use": ("cua_list_windows", "cua_get_window_state", "cua_activate_window", "cua_launch_app",
                         "cua_click", "cua_move", "cua_drag", "cua_scroll", "cua_type_text", "cua_press_key"),
    "pix-scheduler": ("automation_update", "schedule_task_create", "schedule_task_list", "schedule_task_update",
                      "schedule_task_delete", "schedule_task_run_now"),
    "pix-subagent": ("dispatch_subagent", "list_subagents", "list_subagent_experts"),
    "pix-superagent": ("submit_plan", "spawn_worker", "list_workers", "send_to_worker"),
    "cad": ("cad_convert", "cad_run_script", "cad_inspect", "cad_formats", "cad_check_env"),
    "game-engines": ("game_check_env", "unity_batch", "unity_projects", "ue_python", "ue_cmdlet", "game_scaffold"),
}
_NATIVE_MARKET_IDS = {"cad": "pix-cad-3d", "game-engines": "pix-game-engines"}
# Deployment reconciles these entries with bundled versions. Toggling them here would not persist.
_DEPLOYMENT_MANAGED = set(_NATIVE_TOOLS) - set(_NATIVE_MARKET_IDS) | {"node_repl"}
_SERVER_ID = re.compile(r"[a-zA-Z0-9_-]{1,96}\Z")


def _add_extension(args: list[str], name: str) -> None:
    extension = config_store.asset_path(f"extensions/{name}.mjs")
    if not Path(extension).is_file():
        raise OSError(f"Pix extension is missing: {name}")
    if not any(arg in ("--extension", "-e") and value == extension
               for arg, value in zip(args, args[1:])):
        args.extend(["--extension", extension])


def prepare_engine_launch(args: list[str], env: dict[str, str], *, skills_mode: str,
                          foreground: bool = False, advanced: bool = False) -> None:
    """Finish launch argv; repeat calls for the same launch do not duplicate hooks.

    Pi reads settings.json for upstream transport. Foreground chats also use
    the live Pix config and share a lazy loopback request coordinator. Isolated
    Workers can opt in to privacy/coordination without gaining subagent tools.
    """
    agent = config_store.PI_AGENT_DIR
    env["PI_CODING_AGENT_DIR"] = str(agent)
    env["PIX_EXECUTION_TRANSPORT"] = config_store.get_transport_mode()
    env["PIX_SKILLS_GATE_MODE"] = skills_mode
    if skills_mode == "ask":
        _add_extension(args, "skills_gate")
        env["PIX_SKILLS_GATE_LANG"] = i18n.current()
    if not (foreground or advanced):
        return
    env.update(PIX_CONFIG_FILE=str(config_store.PIX_CONFIG_FILE),
               PIX_SUBAGENT_UI_DIR=str(config_store.PIX_DIR / "subagent"),
               PI_AUTH_FILE=str(agent / "auth.json"), PI_MODELS_FILE=str(agent / "models.json"))
    _add_extension(args, "privacy_filter")  # Must also load while off so that enabling is live.
    if foreground:
        _add_extension(args, "task_plan")
        for index in range(1, len(args)):
            if args[index - 1] == "--tools" and args[index] == "+codemode":
                args[index] = "+codemode,+pix_update_plan"
        # The advisor extension stays loaded while off so the composer can toggle it
        # without restarting Pi; it reads config on every turn and activates its tool
        # only for on-demand mode.
        try:
            _add_extension(args, "advisor")
        except OSError:
            logging.getLogger(__name__).warning("Advisor extension is unavailable")
    if foreground and config_store.get_subagents_enabled():
        _add_extension(args, "subagents")
    for key in ("PIX_REQUEST_COORDINATOR_URL", "PIX_REQUEST_COORDINATOR_TOKEN",
                "PIX_EXECUTION_RESOURCE_SETTINGS", "PIX_EXECUTION_RESOURCE_SETTINGS_FILE"):
        env.pop(key, None)
    try:
        from request_coordinator import ensure_request_coordinator
        _add_extension(args, "request_coordinator")
        resource_settings = config_store.get_execution_resource_settings()
        connection = ensure_request_coordinator()
        env.update(PIX_REQUEST_COORDINATOR_URL=connection["url"],
                   PIX_REQUEST_COORDINATOR_TOKEN=connection["token"],
                   PIX_EXECUTION_RESOURCE_SETTINGS=json.dumps(resource_settings))
        if connection.get("settings_file"):
            env["PIX_EXECUTION_RESOURCE_SETTINGS_FILE"] = connection["settings_file"]
    except (OSError, RuntimeError, ValueError):
        # A diagnostic/optional control cannot prevent a chat from launching.
        logging.getLogger(__name__).warning("Local request coordination unavailable")


def _read_mcp(path: Path) -> tuple[bytes | None, dict, dict]:
    raw = _market_read(path)
    config = _market_object(raw)
    servers = config.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("Invalid MCP server registry")
    return raw, config, servers


def _configured(entry: object) -> bool:
    if not isinstance(entry, dict) or type(entry.get("enabled", True)) is not bool:
        return False
    targets = [entry[key] for key in ("command", "url") if key in entry]
    return len(targets) == 1 and isinstance(targets[0], str) and bool(targets[0].strip()) and "\0" not in targets[0]


def _managed(agent: Path, name: str) -> bool:
    if name in _DEPLOYMENT_MANAGED:
        return True
    try:
        manifest = _market_object(_market_read(agent / ".pix-market-assets" / f"{name}.json"))
        marker = _NATIVE_MARKET_IDS.get(name)
        return "mcp" in manifest or bool(marker and _market_read(agent / ".pix-market-native" / f"{marker}.json") is not None)
    except (OSError, ValueError):
        # Do not override marketplace ownership if it cannot be determined.
        return True


def _inventory(agent: Path, servers: dict) -> list[dict]:
    ids = set(_NATIVE_TOOLS) | {name for name in servers if _SERVER_ID.fullmatch(name)}
    result = []
    for name in sorted(ids, key=lambda name: (name not in _NATIVE_TOOLS, name.casefold(), name)):
        entry = servers.get(name)
        configured = _configured(entry)
        managed = configured and _managed(agent, name)
        result.append({
            "id": name,
            "kind": "native" if name in _NATIVE_TOOLS else "external",
            "configured": configured,
            "enabled": configured and entry.get("enabled", True),
            "managed": managed,
            "tools": list(_NATIVE_TOOLS.get(name, ())),
        })
    return result


def mcp_inventory() -> dict:
    agent = _market_agent_dir()
    with _MARKET_ASSETS_LOCK:
        try:
            _, _, servers = _read_mcp(agent / "mcp.json")
        except (OSError, ValueError):
            return {"servers": [], "mcp_available": False}
        return {"servers": _inventory(agent, servers), "mcp_available": True}


async def _json_object(req: web.Request) -> dict:
    try:
        body = await req.json()
    except (ValueError, RecursionError):
        raise web.HTTPBadRequest(text="Expected a JSON object") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Expected a JSON object")
    return body


def _engine_settings() -> dict:
    return {"transport": config_store.get_transport_mode(),
            "lite_system_prompt": config_store.get_lite_system_prompt()}


async def _get_engine(_req: web.Request) -> web.Response:
    return web.json_response({**_engine_settings(), **await asyncio.to_thread(mcp_inventory)})


async def _set_engine(req: web.Request) -> web.Response:
    body = await _json_object(req)
    if (len(body) != 1 or not set(body) <= {"transport", "lite_system_prompt"}
            or ("transport" in body and body["transport"] not in TRANSPORTS)
            or ("lite_system_prompt" in body and type(body["lite_system_prompt"]) is not bool)):
        raise web.HTTPBadRequest(text="Invalid engine preference")
    try:
        if "transport" in body:
            config_store.set_transport_mode(body["transport"])
        else:
            config_store.set_lite_system_prompt(body["lite_system_prompt"])
        return web.json_response(_engine_settings())
    except (OSError, ValueError):
        raise web.HTTPConflict(text="Could not save Pi settings") from None


def _toggle_server(name: str, enabled: bool) -> dict:
    agent = _market_agent_dir()
    path = agent / "mcp.json"
    with _MARKET_ASSETS_LOCK:
        try:
            before, config, servers = _read_mcp(path)
            entry = servers.get(name)
            if not _configured(entry):
                raise web.HTTPNotFound(text="MCP server not configured")
            if _managed(agent, name):
                raise web.HTTPConflict(text="MCP server is managed by Pix or the plugin market")
            if entry.get("enabled", True) != enabled:
                entry["enabled"] = enabled
                _market_commit([(path, before, _market_json_bytes(config, indent=2))])
            return {"servers": _inventory(agent, servers), "mcp_available": True}
        except (OSError, ValueError):
            # Exception text can include config content or paths; never return it.
            raise web.HTTPConflict(text="Could not update MCP configuration") from None


async def _set_mcp_server(req: web.Request) -> web.Response:
    body = await _json_object(req)
    name, enabled = body.get("id"), body.get("enabled")
    if (set(body) - {"id", "enabled", "confirm_enable"} or not isinstance(name, str)
            or not _SERVER_ID.fullmatch(name) or type(enabled) is not bool):
        raise web.HTTPBadRequest(text="Expected an existing MCP server ID and Boolean state")
    if enabled and body.get("confirm_enable") is not True:
        raise web.HTTPBadRequest(text="Enabling an MCP server requires explicit confirmation")
    return web.json_response(await asyncio.to_thread(_toggle_server, name, enabled))


def register_engine_routes(app: web.Application) -> None:
    from advanced_routes import register_advanced_routes

    register_advanced_routes(app)
    app.router.add_get("/api/settings/engine", _get_engine)
    app.router.add_post("/api/settings/engine", _set_engine)
    app.router.add_post("/api/settings/engine/mcp", _set_mcp_server)
