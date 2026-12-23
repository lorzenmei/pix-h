"""HTTP routes and Pi launch wiring for round-scoped file change inspect & revert/restore."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import os
from pathlib import Path
from uuid import UUID

from aiohttp import web

import config_store
import turn_changes

_API = "/api/turn-changes"
_EXTENSION = "extensions/turn_changes.mjs"
_MAX_IDS = 64
_MAX_DIFF_BYTES = 400 * 1024
_NO_STORE = {"Cache-Control": "no-store"}
_BUSY_CHECK_KEY = web.AppKey("turn_changes_busy_check", list)


def _workspace_folders(project: str, cwd: str) -> list[str]:
    raw: list[str] = []
    if project and not config_store.is_projectless(project) and not config_store.is_virtual_project(project):
        item = config_store.get_project(project)
        if item is not None:
            raw = [str(folder) for folder in config_store.project_folders(item) if folder]
    if not raw and cwd:
        raw = [str(cwd)]
    return list(dict.fromkeys(raw))


def prepare_turn_changes_launch(args: list[str], env: dict[str, str], *, project: str, cwd: str) -> None:
    """Idempotently attach the turn_changes Pi extension and checkpoint environment variables."""
    extension = config_store.asset_path(_EXTENSION)
    if not Path(extension).is_file():
        env.pop("PIX_TURN_CHANGES_DIR", None)
        env.pop("PIX_WORKSPACE_FOLDERS", None)
        return
    ext_key = os.path.normcase(os.path.normpath(extension))
    if not any(isinstance(arg, str) and os.path.normcase(os.path.normpath(arg)) == ext_key for arg in args):
        args.extend(["--extension", extension])
    env["PIX_TURN_CHANGES_DIR"] = str(turn_changes.store_dir())
    env["PIX_WORKSPACE_FOLDERS"] = json.dumps(_workspace_folders(project, cwd), ensure_ascii=False)


def bind_turn_changes_busy_check(app: web.Application, check: Callable[[list[str]], str]) -> None:
    """Bind host callback that reports whether any active task touches the affected file paths."""
    holder = app.get(_BUSY_CHECK_KEY)
    if holder is not None:
        holder[0] = check
    else:
        app[_BUSY_CHECK_KEY] = [check]


def _parse_ids(raw: object) -> list[str]:
    if not isinstance(raw, list) or not (1 <= len(raw) <= _MAX_IDS):
        raise ValueError(f"ids must be a non-empty list of at most {_MAX_IDS} UUIDs")
    ids: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("Each change id must be a valid UUID string")
        text = item.strip()
        try:
            parsed = str(UUID(text))
        except ValueError as exc:
            raise ValueError(f"Invalid change id: {item!r}") from exc
        if len(text) != 36 or parsed != text.lower():
            raise ValueError(f"Invalid change id: {item!r}")
        if parsed not in seen:
            seen.add(parsed)
            ids.append(parsed)
    return ids


def _clip_diff(text: str) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= _MAX_DIFF_BYTES:
        return text, False
    clipped = encoded[:_MAX_DIFF_BYTES].decode("utf-8", errors="ignore")
    last_nl = clipped.rfind("\n")
    if last_nl > 0:
        clipped = clipped[: last_nl + 1]
    return clipped, True


def _serialize_change_set(change_set: turn_changes.ChangeSet, *, include_diffs: bool) -> dict:
    files: list[dict] = []
    for item in change_set.files:
        entry: dict = {
            "path": item.path,
            "name": Path(item.path).name,
            "status": item.status,
            "additions": item.additions,
            "deletions": item.deletions,
            "binary": item.binary,
        }
        if include_diffs:
            try:
                raw_diff = turn_changes.file_diff(item)
            except (turn_changes.ChangeError, OSError) as exc:
                raw_diff = str(exc)
            diff_text, truncated = _clip_diff(raw_diff)
            entry["diff"] = diff_text
            if truncated:
                entry["diff_truncated"] = True
        files.append(entry)
    return {
        "ids": list(change_set.ids),
        "files": files,
        "additions": change_set.additions,
        "deletions": change_set.deletions,
        "reverted": change_set.reverted,
        "errors": list(change_set.errors),
    }


def _inspect_sync(ids: list[str], *, include_diffs: bool) -> dict:
    change_set = turn_changes.load_changes(ids)
    return _serialize_change_set(change_set, include_diffs=include_diffs)


async def _read_json_object(req: web.Request) -> dict | None:
    try:
        body = await req.json()
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def register_turn_changes_routes(app: web.Application) -> None:
    app.setdefault(_BUSY_CHECK_KEY, [None])

    async def inspect_changes(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        try:
            ids = _parse_ids(body.get("ids"))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        include_diffs = body.get("include_diffs", False)
        if type(include_diffs) is not bool:
            return web.json_response({"error": "Expected include_diffs: boolean"}, status=400, headers=_NO_STORE)
        try:
            payload = await asyncio.to_thread(_inspect_sync, ids, include_diffs=include_diffs)
        except turn_changes.ChangeError as exc:
            return web.json_response({"error": str(exc)}, status=409, headers=_NO_STORE)
        return web.json_response(payload, headers=_NO_STORE)

    async def toggle(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        try:
            ids = _parse_ids(body.get("ids"))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        expected_reverted = body.get("expected_reverted", None)
        if expected_reverted is not None and type(expected_reverted) is not bool:
            return web.json_response({"error": "Expected expected_reverted: boolean"}, status=400, headers=_NO_STORE)
        try:
            current = await asyncio.to_thread(turn_changes.load_changes, ids)
        except turn_changes.ChangeError as exc:
            return web.json_response({"error": str(exc)}, status=409, headers=_NO_STORE)
        holder = app.get(_BUSY_CHECK_KEY)
        busy_check = holder[0] if holder else None
        if callable(busy_check):
            blocked = busy_check([item.path for item in current.files])
            if blocked:
                return web.json_response({"error": str(blocked)}, status=409, headers=_NO_STORE)
        try:
            updated = await asyncio.to_thread(
                turn_changes.toggle_changes, ids, expected_reverted=expected_reverted
            )
        except (turn_changes.ChangeConflict, turn_changes.ChangeError) as exc:
            return web.json_response({"error": str(exc)}, status=409, headers=_NO_STORE)
        return web.json_response(_serialize_change_set(updated, include_diffs=False), headers=_NO_STORE)

    app.router.add_post(_API + "/inspect", inspect_changes)
    app.router.add_post(_API + "/toggle", toggle)
