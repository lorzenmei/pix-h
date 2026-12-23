"""Advisor-mode preferences. The Pi extension reads the persisted `advisor` config."""
from __future__ import annotations

import asyncio

from aiohttp import web

import config_store

_NO_STORE = {"Cache-Control": "no-store"}
ROUTE = "/api/advisor/settings"


def register_advisor_routes(app: web.Application) -> None:
    async def get_settings(_req: web.Request) -> web.Response:
        return web.json_response({"ok": True, **config_store.get_advisor_settings()}, headers=_NO_STORE)

    async def set_settings(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError("advisor settings must be an object")
            settings = await asyncio.to_thread(config_store.set_advisor_settings, body)
        except (ValueError, TypeError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)
        except OSError:
            return web.json_response({"ok": False, "error": "could not save advisor settings"},
                                     status=500, headers=_NO_STORE)
        return web.json_response({"ok": True, **settings}, headers=_NO_STORE)

    app.router.add_get(ROUTE, get_settings)
    app.router.add_post(ROUTE, set_settings)
