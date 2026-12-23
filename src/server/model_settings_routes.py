"""Local model visibility and manual token prices for the Pix web host."""
from __future__ import annotations

import asyncio
import math

from aiohttp import web

import config_store

MODEL_ROUTE = "/api/settings/models"
PRICING_ROUTE = "/api/settings/pricing"
PRICE_FIELDS = ("input", "output", "cacheRead", "cacheWrite")
_MAX_ROWS = 10_000


def _text(value: object, max_length: int) -> str:
    if not isinstance(value, str) or len(value) > max_length:
        raise ValueError
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError
    return value.strip()


def _pair(provider: object, model_id: object) -> tuple[str, str]:
    provider, model_id = _text(provider, 128), _text(model_id, 384)
    if not provider or "/" in provider or not model_id:
        raise ValueError
    return provider, model_id


def disabled_models_payload() -> list[dict]:
    """Public snapshot suitable for bootstrap; model IDs may contain slashes."""
    return [{"provider": p, "id": m} for p, m in sorted(config_store.get_disabled_models())]


def model_catalog() -> dict:
    """Read local metadata only; the UI separately merges the live, unfiltered Pi list."""
    disabled = disabled_models_payload()
    rows: dict[tuple[str, str], dict] = {}

    def add(p: object, m: object, name: object = None) -> None:
        try:
            key = _pair(p, m)
        except ValueError:
            return
        row = rows.setdefault(key, {"provider": key[0], "id": key[1]})
        try:
            label = _text(name, 384)
            if label and label != key[1]:
                row["name"] = label
        except ValueError:
            pass

    for row in disabled:
        add(row["provider"], row["id"])
    default = config_store.get_default_model()
    if default:
        add(*default)
    fetched = config_store.load_pix_config().get("provider_fetched_catalog")
    if isinstance(fetched, dict):
        for provider, ids in fetched.items():
            if isinstance(ids, list):
                for model_id in ids:
                    add(provider, model_id)
    for provider, entry in config_store.load_custom_providers().items():
        models = entry.get("models") if isinstance(entry, dict) else None
        if isinstance(models, list):
            for model in models:
                if isinstance(model, dict):
                    add(provider, model.get("id"), model.get("name"))
    return {"models": [rows[key] for key in sorted(rows)], "disabled_models": disabled}


def _save_visibility(changes: dict[tuple[str, str], bool]) -> dict:
    # The existing setter mutates the cached config before saving. Keep the cache
    # unchanged if the disk write fails and serialize against atomic config writers.
    with config_store._PIX_CFG_LOCK:
        cfg = config_store.load_pix_config()
        missing = object()
        previous = cfg.get("disabled_models", missing)
        try:
            if changes:
                config_store.set_models_enabled_batch(changes)
        except OSError:
            if previous is missing:
                cfg.pop("disabled_models", None)
            else:
                cfg["disabled_models"] = previous
            raise
        return {"disabled_models": disabled_models_payload()}


def _rate(value: object, *, legacy: bool = False) -> float:
    if type(value) not in (int, float) and not (legacy and isinstance(value, str)):
        raise ValueError
    try:
        number = float(value)
    except OverflowError:
        raise ValueError from None
    if not math.isfinite(number) or number < 0:
        raise ValueError
    return number


def _pricing() -> dict:
    try:
        currency = _text(config_store.get_price_currency(), 16) or "$"
    except ValueError:
        currency = "$"
    rows = []
    table = config_store.get_price_table()
    if isinstance(table, dict):
        for key, entry in table.items():
            if not isinstance(entry, dict):
                continue
            try:
                model = _text(key, 513)
            except ValueError:
                continue
            row = {"model": model}
            for field in PRICE_FIELDS:
                try:
                    row[field] = _rate(entry.get(field), legacy=True)
                except ValueError:
                    pass  # Preserve the row so invalid legacy prices can be edited.
            rows.append(row)
    return {"currency": currency, "rows": rows}


def _save_pricing(currency: str, table: dict) -> dict:
    # Set both existing config keys in one atomic write, so currency and rates
    # cannot disagree after a failed save. No remote catalog lookup or refresh.
    config_store.update_pix_config(lambda cfg: cfg.update(price_currency=currency, price_by_model=table))
    return {"currency": currency, "rows": [{"model": key, **rates} for key, rates in table.items()]}


async def _get_models(_req: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(model_catalog))


async def _get_pricing(_req: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(_pricing))


def _error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def _post_models(req: web.Request) -> web.Response:
    try:
        body = await req.json()
        if not isinstance(body, dict) or set(body) != {"changes"}:
            raise ValueError
        rows = body["changes"]
        if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
            raise ValueError
        changes = {}
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {"provider", "id", "enabled"}
                    or type(row["enabled"]) is not bool):
                raise ValueError
            key = _pair(row["provider"], row["id"])
            if key in changes:
                raise ValueError
            changes[key] = row["enabled"]
    except (ValueError, RecursionError):
        return _error("Invalid model visibility changes")
    try:
        return web.json_response(await asyncio.to_thread(_save_visibility, changes))
    except OSError:
        return _error("Could not save model visibility", 500)


async def _post_pricing(req: web.Request) -> web.Response:
    try:
        body = await req.json()
        if not isinstance(body, dict) or set(body) != {"currency", "rows"}:
            raise ValueError
        currency = _text(body["currency"], 16) or "$"
        rows = body["rows"]
        if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
            raise ValueError
        table = {}
        for row in rows:
            if not isinstance(row, dict) or "model" not in row or set(row) - {"model", *PRICE_FIELDS}:
                raise ValueError
            key = _text(row["model"], 513)
            if not key or key in table:
                raise ValueError
            table[key] = {field: _rate(row.get(field, 0)) for field in PRICE_FIELDS}
    except (ValueError, RecursionError):
        return _error("Expected unique model keys and finite, nonnegative token prices")
    try:
        return web.json_response(await asyncio.to_thread(_save_pricing, currency, table))
    except OSError:
        return _error("Could not save local token prices", 500)


def register_model_settings_routes(app: web.Application) -> None:
    app.router.add_get(MODEL_ROUTE, _get_models)
    app.router.add_post(MODEL_ROUTE, _post_models)
    app.router.add_get(PRICING_ROUTE, _get_pricing)
    app.router.add_post(PRICING_ROUTE, _post_pricing)
