#!/usr/bin/env python3
"""Pix Remote SSH MCP Server (`pix-ssh`, stdio JSON-RPC 2.0, pure stdlib).

Allows the active AI model inside Pix to directly connect to, inspect, sync code with,
and develop on remote Ubuntu/Linux machines via OpenSSH (e.g. `ssh root@192.168.0.101`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent.parent / "src" / "core", _HERE.parent.parent / "src"):
    if (_cand / "ssh_remote_store.py").is_file() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

import config_store  # noqa: E402
import ssh_remote_exec as remote_exec  # noqa: E402
import ssh_remote_store as store  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}


def _ensure_enabled() -> str | None:
    if not config_store.get_market_native_enabled(store.PLUGIN_ID):
        return json.dumps({
            "ok": False,
            "error": "Pix 原生插件 `pix-remote-ssh` 已在插件市场中停用，请先启用后再操作远程主机。",
        }, ensure_ascii=False)
    return None


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def tool_ssh_list_hosts(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    hosts = store.list_hosts()
    default_host = store.get_host("", project_path=str(args.get("project_path") or os.getcwd()))
    return _dumps({
        "ok": True,
        "count": len(hosts),
        "default_host_id": default_host["id"] if default_host else None,
        "ssh_binaries": remote_exec.find_ssh_binaries(),
        "hosts": hosts,
    })


def tool_ssh_add_or_connect_host(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    payload: dict[str, Any] = {}
    for k in ("spec", "name", "host", "user", "port", "auth_mode", "identity_file",
              "default_cwd", "local_project", "tags", "notes", "is_default"):
        if args.get(k) is not None and args.get(k) != "":
            payload[k] = args[k]
    rec = store.upsert_host(payload)
    out: dict[str, Any] = {"ok": True, "host": rec}
    if args.get("inspect", False):
        out["inspect"] = remote_exec.inspect_host(rec["id"], cwd=str(args.get("default_cwd") or ""))
    elif args.get("test", True):
        out["test"] = remote_exec.test_connection(rec["id"])
    return _dumps(out)


def tool_ssh_inspect_dev_env(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    res = remote_exec.inspect_host(
        str(args.get("host") or ""),
        cwd=str(args.get("cwd") or ""),
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_exec(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    res = remote_exec.exec_remote(
        str(args.get("host") or ""),
        str(args.get("command") or ""),
        cwd=str(args.get("cwd") or ""),
        timeout=int(args.get("timeout") or 120),
        source="ai",
        confirm_dangerous=bool(args.get("confirm_dangerous", False)),
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_read_file(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    res = remote_exec.read_remote_file(
        str(args.get("host") or ""),
        str(args.get("path") or ""),
        offset=int(args.get("offset") or 1),
        limit=int(args.get("limit") or 400),
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_write_file(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    res = remote_exec.write_remote_file(
        str(args.get("host") or ""),
        str(args.get("path") or ""),
        str(args.get("content") or ""),
        make_parents=bool(args.get("make_parents", True)),
        source="ai",
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_list_dir(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    res = remote_exec.list_remote_dir(
        str(args.get("host") or ""),
        str(args.get("path") or ""),
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_sync_project(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    excludes = args.get("extra_excludes")
    res = remote_exec.sync_project_to_remote(
        str(args.get("host") or ""),
        local_dir=str(args.get("local_dir") or ""),
        remote_dir=str(args.get("remote_dir") or ""),
        extra_excludes=excludes if isinstance(excludes, list) else None,
        source="ai",
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_transfer_file(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    res = remote_exec.transfer_file(
        str(args.get("host") or ""),
        str(args.get("direction") or ""),
        str(args.get("local_path") or ""),
        str(args.get("remote_path") or ""),
        source="ai",
        project_path=str(args.get("project_path") or os.getcwd()),
    )
    return _dumps(res)


def tool_ssh_command_history(args: dict[str, Any]) -> str:
    blocked = _ensure_enabled()
    if blocked:
        return blocked
    host_ref = str(args.get("host") or "")
    resolved_id = ""
    if host_ref:
        h = store.get_host(host_ref)
        resolved_id = h["id"] if h else host_ref
    items = store.list_history(host_id=resolved_id, limit=int(args.get("limit") or 30))
    return _dumps({"ok": True, "count": len(items), "items": items})


TOOLS: list[dict[str, Any]] = [
    {
        "name": "ssh_list_hosts",
        "description": "List all configured Pix Remote SSH hosts, default target, local project bindings, and last connection status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Optional local project path to resolve its bound remote host."},
            },
        },
    },
    {
        "name": "ssh_add_or_connect_host",
        "description": "Register or update a remote SSH host from a raw command string like 'ssh root@192.168.0.101' or structured fields, and optionally test or inspect it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": "string", "description": "Raw SSH spec such as 'ssh root@192.168.0.101' or 'ssh -p 2222 ubuntu@10.0.0.5'."},
                "name": {"type": "string", "description": "Friendly display name / alias."},
                "host": {"type": "string", "description": "IP address or hostname."},
                "user": {"type": "string", "description": "SSH username (default root)."},
                "port": {"type": "integer", "description": "SSH port (default 22)."},
                "identity_file": {"type": "string", "description": "Optional local SSH private key path."},
                "default_cwd": {"type": "string", "description": "Default remote workspace directory, e.g. '/root/sensor_plus'."},
                "local_project": {"type": "string", "description": "Optional local Windows project path bound to this remote host."},
                "is_default": {"type": "boolean", "description": "Set as default remote host."},
                "test": {"type": "boolean", "description": "Test SSH connectivity after saving (default true)."},
                "inspect": {"type": "boolean", "description": "Run full Ubuntu dev environment inspection after saving."},
            },
        },
    },
    {
        "name": "ssh_inspect_dev_env",
        "description": "Inspect the remote Ubuntu/Linux development environment in one shot: OS, kernel, CPU/load, RAM, disk, NVIDIA GPU, installed toolchain (python3/gcc/cmake/git/docker/ros2/node), workspace Git status & recent commits, active dev processes, tmux sessions, and listening ports.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Host ID, name, IP, or user@host (omit to use default or project-bound host)."},
                "cwd": {"type": "string", "description": "Remote workspace directory to inspect Git status and disk."},
                "project_path": {"type": "string", "description": "Optional local project path to resolve bound host."},
            },
        },
    },
    {
        "name": "ssh_exec",
        "description": "Execute a shell command on the remote Ubuntu/Linux host in the specified remote directory. High-risk destructive commands require confirm_dangerous=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute on the remote machine."},
                "host": {"type": "string", "description": "Host ID, name, IP, or user@host (optional; defaults to active/bound host)."},
                "cwd": {"type": "string", "description": "Remote working directory (defaults to host's default_cwd)."},
                "timeout": {"type": "integer", "description": "Command timeout in seconds (default 120, max 1800)."},
                "confirm_dangerous": {"type": "boolean", "description": "Must be true to allow high-risk destructive commands."},
                "project_path": {"type": "string"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "ssh_read_file",
        "description": "Read a text file from the remote Linux host with optional line offset and limit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Remote file path (supports ~/)."},
                "host": {"type": "string"},
                "offset": {"type": "integer", "description": "1-based start line (default 1)."},
                "limit": {"type": "integer", "description": "Max lines to read (default 400)."},
                "project_path": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "ssh_write_file",
        "description": "Atomically write UTF-8 text content to a file on the remote Linux host.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Remote destination file path."},
                "content": {"type": "string", "description": "Full file content to write."},
                "host": {"type": "string"},
                "make_parents": {"type": "boolean", "description": "Create parent directories if missing (default true)."},
                "project_path": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "ssh_list_dir",
        "description": "List files and subdirectories in a remote directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Remote directory path (default host's default_cwd)."},
                "host": {"type": "string"},
                "project_path": {"type": "string"},
            },
        },
    },
    {
        "name": "ssh_sync_project",
        "description": "Sync a local Windows project directory to a remote Ubuntu workspace via streaming tar.gz over SSH (automatically excluding .git, .venv, __pycache__, node_modules, Build, *.exe).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "local_dir": {"type": "string", "description": "Local source directory (defaults to host's bound local_project or cwd)."},
                "remote_dir": {"type": "string", "description": "Remote destination directory (defaults to host's default_cwd)."},
                "extra_excludes": {"type": "array", "items": {"type": "string"}, "description": "Additional glob patterns to exclude."},
                "project_path": {"type": "string"},
            },
        },
    },
    {
        "name": "ssh_transfer_file",
        "description": "Upload a single file from local PC to remote host, or download a file/artifact from remote host to local PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["upload", "download"]},
                "local_path": {"type": "string"},
                "remote_path": {"type": "string"},
                "host": {"type": "string"},
                "project_path": {"type": "string"},
            },
            "required": ["direction", "local_path", "remote_path"],
        },
    },
    {
        "name": "ssh_command_history",
        "description": "Retrieve recent SSH command history (both user console commands and AI commands) for situational awareness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "limit": {"type": "integer", "description": "Max items to return (default 30)."},
            },
        },
    },
]

_DISPATCH = {
    "ssh_list_hosts": tool_ssh_list_hosts,
    "ssh_add_or_connect_host": tool_ssh_add_or_connect_host,
    "ssh_inspect_dev_env": tool_ssh_inspect_dev_env,
    "ssh_exec": tool_ssh_exec,
    "ssh_read_file": tool_ssh_read_file,
    "ssh_write_file": tool_ssh_write_file,
    "ssh_list_dir": tool_ssh_list_dir,
    "ssh_sync_project": tool_ssh_sync_project,
    "ssh_transfer_file": tool_ssh_transfer_file,
    "ssh_command_history": tool_ssh_command_history,
}


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _on_call(rid: Any, params: dict[str, Any]) -> None:
    name = str(params.get("name") or "")
    args = params.get("arguments") or {}
    handler = _DISPATCH.get(name)
    if handler is None:
        _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool: {name}"}})
        return
    try:
        text = handler(args)
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as exc:  # noqa: BLE001
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}})


def main() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method", "")
        rid = msg.get("id")
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            _send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "pix-ssh", "version": "1.0.0"},
                },
            })
        elif method.startswith("notifications/"):
            continue
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            _on_call(rid, msg.get("params") or {})
        elif method == "resources/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"resources": []}})
        elif rid is not None:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}})


if __name__ == "__main__":
    main()

