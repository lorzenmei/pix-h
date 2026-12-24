"""Advisor preferences. Session edits name the file and the layer the UI saw."""
from __future__ import annotations

import asyncio

from aiohttp import web

import config_store

_NO_STORE = {"Cache-Control": "no-store"}
ROUTE = "/api/advisor/settings"


def _save(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError("advisor settings must be an object")
    if "sessionFile" not in body:
        if "override" in body or "expectedOverridden" in body:
            raise ValueError("missing advisor session file")
        return dict(config_store.set_advisor_settings(body), overridden=False, sessionAvailable=False)
    if "override" in body and not isinstance(body["override"], bool):
        raise ValueError("invalid advisor override")
    return config_store.update_session_advisor(
        body["sessionFile"], body, expected=body.get("expectedOverridden"), override=body.get("override"),
    )


def register_advisor_routes(app: web.Application) -> None:
    async def settings(req: web.Request) -> web.Response:
        try:
            if req.method == "POST":
                result = await asyncio.to_thread(_save, await req.json())
            else:
                result = await asyncio.to_thread(config_store.advisor_snapshot, req.query.get("sessionFile"))
        except (ValueError, TypeError) as exc:
            status = 409 if isinstance(exc, config_store.AdvisorScopeChanged) else 400
            return web.json_response({"ok": False, "error": str(exc)}, status=status, headers=_NO_STORE)
        except OSError:
            return web.json_response({"ok": False, "error": "could not access advisor settings"},
                                     status=500, headers=_NO_STORE)
        return web.json_response({"ok": True, **result}, headers=_NO_STORE)

    app.router.add_get(ROUTE, settings)
    app.router.add_post(ROUTE, settings)
