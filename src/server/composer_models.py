"""Composer preferences and pre-prompt model choice for the Pix web host."""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from pathlib import Path
import tempfile
from threading import RLock

from aiohttp import web

import config_store
import model_capabilities
import pi_backend
import provider_model_tasks
from model_settings_routes import _pair, _text

COMPOSER_MODELS_ROUTE = "/api/settings/composer-models"
THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh")
ModelPair = tuple[str, str]
_PREFERENCES_LOCK = RLock()


def _model_pair(row: object) -> ModelPair | None:
    if isinstance(row, dict):
        try:
            return _pair(row.get("provider"), row.get("id"))
        except ValueError:
            pass
    return None


def _reference(model: ModelPair | None) -> dict | None:
    return {"provider": model[0], "id": model[1]} if model else None


def _stars() -> tuple[ModelPair | None, ModelPair | None]:
    with config_store._json_lock(config_store.SETTINGS_FILE):
        primary = config_store.get_default_model()
        secondary = _model_pair(config_store.read_settings().get(config_store.COMPOSER_SECONDARY_KEY))
        return primary, secondary if secondary != primary else None


def _set_star(slot: str, model: ModelPair | None) -> None:
    with config_store._json_lock(config_store.SETTINGS_FILE):
        primary, secondary = _stars()
        if slot == "primary":
            primary = model
            if primary == secondary:
                secondary = None
        else:
            secondary = model
            if secondary == primary:
                primary = None
        if primary:
            config_store.set_default_model(*primary, composer_secondary=secondary)
        else:
            config_store.clear_default_model(composer_secondary=secondary)


def choose_default_model(available_models: Iterable[dict], *, resuming: bool = False,
                         explicit: ModelPair | None = None, pi_model: dict | None = None) -> ModelPair | None:
    """Return a local selection to apply before a prompt, or leave Pi's model alone.

    Availability is Pi's authenticated RPC snapshot, never model metadata or a
    provider request. Explicit selection doesn't silently pick a substitute.
    Resuming without an explicit selection keeps the history's model. If Pi's
    new-session default is itself Pix-disabled, use the first enabled RPC row
    rather than reselecting that disabled model when both stars are unavailable.
    """
    if resuming and explicit is None:
        return None
    disabled = config_store.get_disabled_models()
    eligible = dict.fromkeys(pair for row in available_models
                             if (pair := _model_pair(row)) and pair not in disabled)
    if explicit is not None:
        return explicit if explicit in eligible else None
    for model in _stars():
        if model in eligible:
            return model
    if _model_pair(pi_model) in disabled:
        return next(iter(eligible), None)
    return None


def _analyzer_models() -> list[dict]:
    """Use the existing analyzer catalog; never serialize its credentials or URLs."""
    disabled = config_store.get_disabled_models()
    rows = {}
    for entry in model_capabilities.list_available_analyzer_models():
        pair = _model_pair(entry)
        if not pair or pair in disabled or not entry.get("baseUrl") or not entry.get("apiKey"):
            continue
        caps = entry["capabilities"]
        # Pix can analyze PDFs/videos through rendering/keyframes with vision.
        vision = caps.get("image")
        modalities = [key for key, eligible in (
            ("image", vision), ("pdf", vision or caps.get("pdf_native")),
            ("audio", caps.get("audio_native")), ("video", vision or caps.get("video_native")),
        ) if eligible]
        if not modalities:
            continue
        try:
            name = _text(entry.get("name"), 384) or pair[1]
        except ValueError:
            name = pair[1]
        rows[pair] = {**_reference(pair), "name": name, "modalities": modalities}
    for pair in provider_model_tasks.inventory().targets:
        # A specialist is only offered in the Audio default picker, never as a
        # chat analyzer and never with endpoint, credentials, or evidence hashes.
        rows[pair] = {**_reference(pair), "name": f"{pair[1]} · ASR", "modalities": ["audio"], "task": "asr"}
    return [rows[key] for key in sorted(rows)]


def snapshot() -> dict:
    with _PREFERENCES_LOCK:
        primary, secondary = _stars()
        prefs = config_store.get_modality_default_models()
        modalities = {}
        for key in config_store.MODALITY_DEFAULT_KEYS:
            thinking = config_store.get_modality_default_thinking_level(key)
            modalities[key] = {"model": _reference(prefs.get(key)),
                               "thinking": thinking if thinking in THINKING_LEVELS else "low"}
        return {"primary": _reference(primary), "secondary": _reference(secondary),
                "modalities": modalities, "models": _analyzer_models(),
                "asrProviders": provider_model_tasks.catalog_providers()}


def _read_reference(value: object) -> ModelPair | None:
    if value is None:
        return None
    if isinstance(value, dict) and set(value) == {"provider", "id"} and (pair := _model_pair(value)):
        return pair
    raise ValueError


def _apply_preference(body: dict) -> None:
    if set(body) == {"slot", "model"} and body["slot"] in ("primary", "secondary"):
        model = _read_reference(body["model"])
        if model and model in provider_model_tasks.inventory().known:
            raise ValueError
        _set_star(body["slot"], model)
    elif (body.get("modality") in config_store.MODALITY_DEFAULT_KEYS
          and set(body) <= {"modality", "model", "thinking"} and len(body) > 1):
        modality = body["modality"]
        thinking = body.get("thinking")
        if "thinking" in body and thinking not in THINKING_LEVELS:
            raise ValueError
        model = _read_reference(body.get("model"))
        if model is not None:
            catalog = provider_model_tasks.inventory()
            target = catalog.targets.get(model) if modality == "audio" else None
            if target:
                provider_model_tasks.save_default(target, thinking)
            elif model in catalog.known or (modality == "audio" and not any(
                    _model_pair(row) == model and "audio" in row["modalities"] for row in _analyzer_models())):
                raise ValueError
            else:
                config_store.set_modality_default_model(modality, *model, thinking_level=thinking)
        else:
            if "model" in body:
                config_store.clear_modality_default_model(modality)
            if thinking is not None:
                config_store.set_modality_default_thinking_level(modality, thinking)
    else:
        raise ValueError


def _save(body: object) -> dict:
    if not isinstance(body, dict):
        raise ValueError
    if set(body) == {"verify_asr"}:
        provider, _ = _pair(body["verify_asr"], "catalog")
        provider_model_tasks.refresh(provider)
        return snapshot()
    with _PREFERENCES_LOCK:
        _apply_preference(body)
        return snapshot()


async def _get(_req: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(snapshot))


async def _post(req: web.Request) -> web.Response:
    try:
        return web.json_response(await asyncio.to_thread(_save, await req.json()))
    except (ValueError, RecursionError):
        return web.json_response({"error": "Invalid composer model preference"}, status=400)
    except OSError:
        return web.json_response({"error": "Could not save composer model preference"}, status=500)


def register_composer_model_routes(app: web.Application) -> None:
    app.router.add_get(COMPOSER_MODELS_ROUTE, _get)
    app.router.add_post(COMPOSER_MODELS_ROUTE, _post)


class SessionBoost:
    """Per-process state consumed by the existing GPT Boost request extension."""

    def __init__(self) -> None:
        self._directory: tempfile.TemporaryDirectory | None = None
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def supported(self, model: object) -> bool:
        if self._directory is None or not isinstance(model, dict) or not isinstance(model.get("api"), str):
            return False
        model_id = model.get("id")
        # Match JavaScript's ASCII digit semantics in the original extension.
        return isinstance(model_id, str) and model_id[4:5].isascii() and pi_backend.supports_gpt_boost(model)

    def prepare_launch(self, args: list[str], env: dict[str, str]) -> bool:
        """Only call at launch, after stopping any process that used this helper."""
        self.close()
        env.pop("PIX_GPT_BOOST_FILE", None)  # Never use the parent's state file.
        try:
            extension = config_store.asset_path("extensions/gpt_boost.mjs")
            if not Path(extension).is_file():
                return False
            self._directory = tempfile.TemporaryDirectory(prefix="pix-boost-")
            path = Path(self._directory.name) / "boost.json"
            config_store.save_json(path, {"enabled": False})
        except OSError:
            self.close()
            return False
        args.extend(["--extension", extension])
        env["PIX_GPT_BOOST_FILE"] = str(path)
        return True

    def set_enabled(self, enabled: bool, model: object = None) -> bool:
        """Apply without restarting Pi; enabling is allowed only on a supported model."""
        directory = self._directory
        if directory is None or type(enabled) is not bool or (enabled and not self.supported(model)):
            return False
        try:
            config_store.save_json(Path(directory.name) / "boost.json", {"enabled": enabled})
        except OSError:
            return False
        self._enabled = enabled
        return True

    def close(self) -> None:
        directory, self._directory = self._directory, None
        self._enabled = False
        if directory is not None:
            try:
                directory.cleanup()
            except OSError:
                pass
