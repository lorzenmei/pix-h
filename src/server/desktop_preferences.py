"""Conversation preferences shared with original Pix's local configuration."""
from aiohttp import web
import config_store

_DEFAULTS = {'enter_queues_while_running': False, 'spellcheck_enabled': False, 'thinking_expanded': False}


def register_desktop_preferences(app: web.Application) -> None:
    async def read(_req):
        return web.json_response(snapshot())

    async def update(req):
        patch = await req.json()
        if not isinstance(patch, dict) or not patch or any(
            key not in _DEFAULTS or type(value) is not bool for key, value in patch.items()
        ):
            return web.json_response({'error': 'Invalid conversation preferences.'}, status=400)
        config_store.update_pix_config(lambda cfg: cfg.update(patch))
        return web.json_response(snapshot())

    app.router.add_get('/api/conversation/preferences', read)
    app.router.add_post('/api/conversation/preferences', update)


def snapshot() -> dict[str, bool]:
    cfg = config_store.load_pix_config()
    return {key: bool(cfg.get(key, default)) for key, default in _DEFAULTS.items()}
