"""Per-conversation persistent composer drafts (reusing Pix's ~/.pi/pix/drafts.json)."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import threading

from aiohttp import web

import config_store

_DRAFT_LOCK = threading.Lock()
_NO_STORE = {"Cache-Control": "no-store"}
_MAX_TEXT = 128_000
_MAX_ATTACHMENTS = 12


def normalize_draft_key(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or text == "__void__" or len(text) > 4096 or "\x00" in text:
        return ""
    if text.startswith("__new_proj__:"):
        proj = text[len("__new_proj__:"):].strip()
        if not proj:
            return ""
        if config_store.is_projectless(proj) or config_store.is_virtual_project(proj):
            return f"__new_proj__:{proj}"
        return f"__new_proj__:{os.path.normcase(os.path.normpath(proj))}"
    if text.startswith("__"):
        return text
    return os.path.normcase(os.path.normpath(text))


def _clean_attachments(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw[:_MAX_ATTACHMENTS]:
        if isinstance(item, str):
            p_str = item.strip()
            entry = {"path": p_str}
        elif isinstance(item, dict) and isinstance(item.get("path"), str):
            p_str = item["path"].strip()
            entry = {
                "path": p_str,
                "name": str(item.get("name") or Path(p_str).name),
                "is_image": bool(item.get("is_image", False)),
                "mime": str(item.get("mime") or "application/octet-stream"),
            }
        else:
            continue
        if not p_str or len(p_str) > 4096 or "\x00" in p_str:
            continue
        norm = os.path.normcase(os.path.normpath(p_str))
        if norm in seen:
            continue
        seen.add(norm)
        out.append(entry)
    return out


def _load_all() -> dict[str, dict]:
    with _DRAFT_LOCK:
        return config_store.load_session_drafts()


def _save_one(key: str, text: str, attachments: list[dict]) -> bool:
    with _DRAFT_LOCK:
        drafts = config_store.load_session_drafts()
        if text or attachments:
            drafts[key] = {"text": text, "attachments": attachments}
            saved = True
        else:
            drafts.pop(key, None)
            saved = False
        config_store.save_session_drafts(drafts)
        return saved


def forget_purged_drafts(files: list[str]) -> None:
    """Forget composer metadata only, never delete the user's attached files."""
    keys = {normalize_draft_key(file) for file in files}
    with _DRAFT_LOCK:
        drafts = config_store.load_session_drafts()
        kept = {k: v for k, v in drafts.items() if normalize_draft_key(k) not in keys}
        if len(kept) != len(drafts):
            config_store.save_session_drafts(kept)


def register_draft_routes(app: web.Application) -> None:
    async def get_drafts(_req: web.Request) -> web.Response:
        drafts = await asyncio.to_thread(_load_all)
        return web.json_response({"drafts": drafts}, headers=_NO_STORE)

    async def save_draft(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except (ValueError, RecursionError):
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        if not isinstance(body, dict):
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        key = normalize_draft_key(body.get("key"))
        if not key:
            return web.json_response({"error": "Invalid draft key"}, status=400, headers=_NO_STORE)
        raw_text = body.get("text", "")
        if not isinstance(raw_text, str) or len(raw_text) > _MAX_TEXT:
            return web.json_response({"error": "Invalid draft text"}, status=400, headers=_NO_STORE)
        attachments = _clean_attachments(body.get("attachments"))
        saved = await asyncio.to_thread(_save_one, key, raw_text, attachments)
        return web.json_response({"ok": True, "key": key, "saved": saved}, headers=_NO_STORE)

    app.router.add_get("/api/drafts", get_drafts)
    app.router.add_post("/api/drafts", save_draft)
