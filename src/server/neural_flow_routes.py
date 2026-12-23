"""Headless Neural Flow: saved turn checkpoints and an on-demand static view.

No project code is imported or executed. Checkpoints are artifacts of the existing
Pi hook, not inferred from the live working tree. The viewer never restores files.
"""
from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timezone
import heapq
import json
import os
from pathlib import Path
import stat
import time
from uuid import UUID

from aiohttp import web

import config_store
from turn_changes import store_dir

_API = "/api/neural-flow"
_EXTENSION = "extensions/turn_changes.mjs"
_OMIT = {"node_modules", "__pycache__", "venv", "vendor", "dist", "build", "site-packages"}
_MAX_ENTRIES = 2000
_MAX_ROUNDS = 64
_MAX_RECORD_BYTES = 2 * 1024 * 1024
_MAX_SCAN_FILES = 80
_MAX_SOURCE_BYTES = 96 * 1024


def _settings(cfg: dict | None = None) -> dict:
    cfg = config_store.load_pix_config() if cfg is None else cfg
    available = config_store._market_native_enabled(cfg, "pix-project-uml")
    # An opt-in on headless installations with no previously saved preference.
    return {"enabled": available and cfg.get("neural_flow_enabled") is True, "available": available}


def _root(project: str, cfg: dict) -> Path | None:
    if not project or config_store.is_projectless(project) or config_store.is_virtual_project(project):
        return None
    item = config_store.get_project(project, cfg)
    if item is None:
        return None
    folders = config_store.project_folders(item)
    main = item.get("main_folder")
    folder = Path(main if main in folders else folders[0])
    if not folder.is_absolute():
        return None
    try:
        root = folder.resolve(strict=True)
        if root != root.parent and root.is_dir():
            return root
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def prepare_neural_flow_launch(args: list[str], env: dict[str, str], *, project: str) -> None:
    """Configure the sole existing foreground checkpoint hook at Pi launch."""
    # A Pix process itself can be launched from a session with these set.
    env.pop("PIX_TURN_CHANGES_DIR", None)
    env.pop("PIX_WORKSPACE_FOLDERS", None)
    cfg = config_store.load_pix_config()
    if not _settings(cfg)["enabled"] or (root := _root(project, cfg)) is None:
        return
    extension = config_store.asset_path(_EXTENSION)
    if not Path(extension).is_file():
        return  # Optional tooling must not prevent chatting.
    if extension not in args:
        args.extend(["--extension", extension])
    env["PIX_TURN_CHANGES_DIR"] = str(store_dir())
    env["PIX_WORKSPACE_FOLDERS"] = json.dumps([str(root)])


def _plain(st: os.stat_result, file_type) -> bool:
    return file_type(st.st_mode) and not (getattr(st, "st_file_attributes", 0) & 0x400)


def _read(path: Path, maximum: int) -> bytes:
    before = path.lstat()
    if not _plain(before, stat.S_ISREG) or before.st_size > maximum:
        raise ValueError("Not a bounded regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not _plain(opened, stat.S_ISREG) or not os.path.samestat(before, opened):
            raise ValueError("File replaced")
        data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError("File exceeded limit")
        return data


def _relative(value: object, root: Path) -> str | None:
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    path = Path(os.path.normpath(value))
    # Historical removed paths cannot be resolved strictly. Never open a path
    # supplied by a checkpoint; only display safe, bounded relative names.
    if not path.is_absolute() or not path.is_relative_to(root):
        return None
    rel = path.relative_to(root)
    if not rel.parts or len(rel.as_posix()) > 500 or any(p.casefold() in {".git", ".hg", ".svn"} for p in rel.parts):
        return None
    return rel.as_posix()


def _checkpoint_file(item: object, root: Path) -> dict | None:
    if not isinstance(item, dict) or not {"before", "after"} <= item.keys():
        return None
    path = _relative(item.get("path"), root)
    before, after = item["before"], item["after"]
    if not path or before == after:
        return None
    for state in (before, after):
        if state is None:
            continue
        if not isinstance(state, dict) or state.get("kind") not in ("file", "symlink"):
            return None
        digest = state.get("blob")
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return None
    return {"path": path, "before": before and before["kind"], "after": after and after["kind"],
            "content_changed": before is None or after is None or before["blob"] != after["blob"]}


def _recent_checkpoints(root: Path) -> dict:
    result = {"rounds": [], "limited": False}
    folder = store_dir() / "rounds"
    deadline = time.monotonic() + 0.9
    candidates = []
    try:
        if not _plain(folder.lstat(), stat.S_ISDIR):
            return result
        with os.scandir(folder) as entries:
            for i, entry in enumerate(entries):
                if i >= _MAX_ENTRIES or time.monotonic() >= deadline:
                    result["limited"] = True
                    break
                if not entry.name.endswith(".json"):
                    continue
                try:
                    change_id = str(UUID(entry.name[:-5]))
                    info = entry.stat(follow_symlinks=False)
                    if entry.name == change_id + ".json" and _plain(info, stat.S_ISREG):
                        candidates.append((info.st_mtime, change_id, Path(entry.path)))
                except (OSError, ValueError):
                    continue
    except FileNotFoundError:
        return result
    except OSError:
        return {**result, "limited": True}
    if len(candidates) > _MAX_ROUNDS:
        result["limited"] = True
    elapsed_bytes = 0
    for saved_at, change_id, path in heapq.nlargest(_MAX_ROUNDS, candidates):
        if time.monotonic() >= deadline or elapsed_bytes >= 8 * _MAX_RECORD_BYTES:
            result["limited"] = True
            break
        try:
            data = _read(path, _MAX_RECORD_BYTES)
            elapsed_bytes += len(data)
            row = json.loads(data)
            if not isinstance(row, dict) or row.get("version") != 1 or row.get("id") != change_id:
                continue
            files = row.get("files")
            if not isinstance(files, list):
                continue
            changed = []
            for entry in files:
                file = _checkpoint_file(entry, root)
                if file is not None:
                    changed.append(file)
            if not changed:
                continue
            coverage = row.get("coverage")
            partial = bool(row.get("errors")) or (isinstance(coverage, dict) and coverage.get("complete") is False)
            complete = False if partial else True if isinstance(coverage, dict) and coverage.get("complete") is True else None
            result["rounds"].append({"id": change_id, "saved_at": datetime.fromtimestamp(saved_at, timezone.utc).isoformat(),
                                     "complete": complete, "files": sorted(changed, key=lambda f: f["path"])[:40],
                                     "file_count": len(changed)})
            if len(result["rounds"]) >= 8:
                break
        except (OSError, ValueError, OverflowError, RecursionError):
            result["limited"] = True
    return result


def _static_structure(root: Path) -> dict:
    """Read a bounded sample of Python modules; retain names, not source text."""
    result = {"modules": [], "skipped": 0, "limited": False}
    pending = [(root, 0)]
    seen = 0
    deadline = time.monotonic() + 0.9
    while pending:
        folder, depth = pending.pop()
        try:
            if not _plain(folder.lstat(), stat.S_ISDIR) or folder.resolve() != folder:
                continue
            with os.scandir(folder) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _MAX_ENTRIES or len(result["modules"]) >= _MAX_SCAN_FILES or time.monotonic() >= deadline:
                        result["limited"] = True
                        return result
                    if entry.name.startswith(".") or entry.name.casefold() in _OMIT:
                        continue
                    path = Path(entry.path)
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if _plain(info, stat.S_ISDIR):
                            if depth < 12:
                                pending.append((path, depth + 1))
                            else:
                                result["limited"] = True
                        elif path.suffix == ".py" and _plain(info, stat.S_ISREG):
                            if path.resolve() != path:
                                continue
                            tree = ast.parse(_read(path, _MAX_SOURCE_BYTES))
                            symbols, imports = [], []
                            for node in tree.body:
                                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                                    symbols.append(node.name[:96])
                                elif isinstance(node, ast.Import):
                                    imports.extend(alias.name[:96] for alias in node.names)
                                elif isinstance(node, ast.ImportFrom):
                                    source = "." * node.level + (node.module or "")
                                    imports.append(source[:96])
                            result["modules"].append({"path": path.relative_to(root).as_posix(), "symbols": symbols[:24],
                                                      "imports": list(dict.fromkeys(imports))[:24],
                                                      "limited": len(symbols) > 24 or len(set(imports)) > 24})
                    except (OSError, ValueError, SyntaxError, RecursionError, RuntimeError):
                        result["skipped"] += 1
        except (OSError, RuntimeError):
            result["skipped"] += 1
    return result


def _project_view(project: str, *, structure: bool) -> dict:
    cfg = config_store.load_pix_config()
    root = _root(project, cfg)
    payload = {**_settings(cfg), "project_available": root is not None}
    if root is None:
        return payload
    if structure:
        payload.update(_static_structure(root))
        payload["modules"].sort(key=lambda module: module["path"])
    else:
        payload.update(_recent_checkpoints(root))
    return payload


def register_neural_flow_routes(app: web.Application) -> None:
    # Limit concurrent filesystem work, including when the browser refreshes.
    lock = asyncio.Lock()

    async def get_settings(_req: web.Request) -> web.Response:
        return web.json_response(_settings())

    async def set_settings(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except (ValueError, RecursionError):
            raise web.HTTPBadRequest(text="Expected JSON object") from None
        if not isinstance(body, dict) or set(body) != {"enabled"} or type(body["enabled"]) is not bool:
            raise web.HTTPBadRequest(text="Expected enabled: boolean")
        if body["enabled"] and not _settings()["available"]:
            raise web.HTTPConflict(text="Neural Flow is disabled in Plugin Market")
        await asyncio.to_thread(config_store.set_neural_flow_enabled, body["enabled"])
        return web.json_response(_settings())

    async def view(req: web.Request, *, structure: bool = False) -> web.Response:
        project = req.query.get("project", "")
        if len(project) > 4096 or "\0" in project:
            raise web.HTTPBadRequest(text="Invalid project key")
        if lock.locked():
            raise web.HTTPTooManyRequests(text="Neural Flow view is busy")
        async with lock:
            data = await asyncio.to_thread(_project_view, project, structure=structure)
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def structure(req: web.Request) -> web.Response:
        return await view(req, structure=True)

    app.router.add_get(_API + "/settings", get_settings)
    app.router.add_post(_API + "/settings", set_settings)
    app.router.add_get(_API + "/project", view)
    app.router.add_get(_API + "/structure", structure)
