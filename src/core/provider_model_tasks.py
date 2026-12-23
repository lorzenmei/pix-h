"""Dedicated ASR task evidence; never infer it from a model name or audio input support."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from http.client import HTTPException
import json
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import config_store

ASR = "speech-to-text"
_MAX_REPLY = 1024 * 1024
_COMPATIBLE = {"openai-completions", "openai-responses"}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_json(req: Request, timeout: float) -> tuple[dict, object, int]:
    end = time.monotonic() + timeout
    with build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
        body = bytearray()
        while len(body) <= _MAX_REPLY:
            if time.monotonic() >= end:
                raise TimeoutError("Provider response timed out")
            chunk = resp.read1(min(65536, _MAX_REPLY + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
        if len(body) > _MAX_REPLY:
            raise ValueError("Provider response exceeds size limit")
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("Invalid provider response")
        return data, resp.headers, resp.status


def endpoint_base(value: object) -> str:
    if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in value):
        return ""
    try:
        parts = urlsplit(value)
        if (not parts.hostname or parts.username is not None or parts.password is not None
                or not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in
                       ("localhost", "127.0.0.1", "::1"))) or parts.port == 0):
            return ""
        # Reject non-ASCII/escaped authority before urllib interprets it.
        if not parts.netloc.isascii() or "%" in parts.netloc:
            return ""
    except ValueError:
        return ""
    return value.rstrip("/")


def _valid_id(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 384 and value == value.strip()
            and not any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF for c in value))


def _declarations(rows: list) -> tuple[set[str], set[str]]:
    """Return unambiguous ASR IDs and other/conflicting IDs from explicit fields."""
    yes, no = set(), set()
    for row in rows:
        if not isinstance(row, dict) or not _valid_id(row.get("id")):
            continue
        for key in ("pixModelTask", "sub_type", "task"):
            raw = row.get(key)
            if not isinstance(raw, str) or not raw.strip():
                continue
            task = raw.strip().casefold().replace("_", "-")
            (yes if task in (ASR, "automatic-speech-recognition", "transcription", "asr") else no).add(row["id"])
    return yes, no


@dataclass(frozen=True)
class _Endpoint:
    base: str
    key: str = field(repr=False)

    @property
    def scope(self) -> str:
        return hashlib.sha256(json.dumps(["pix-asr-v1", self.base, self.key]).encode()).hexdigest()


@dataclass(frozen=True)
class Target:
    provider: str
    model: str
    endpoint: _Endpoint


def _endpoint(provider: str, entry: dict, auth: dict) -> _Endpoint | None:
    defaults = config_store.DEFAULT_PROVIDER_BASE_URLS.get(provider, ("", "openai-responses"))
    base = endpoint_base(entry.get("baseUrl") or defaults[0])
    if not base or str(entry.get("api", defaults[1])) not in _COMPATIBLE:
        return None
    cred = auth.get(provider) if isinstance(auth, dict) else None
    # Only a bearer API key; don't send an OAuth access token to a custom endpoint.
    raw = (cred.get("key") if isinstance(cred, dict) else None) or entry.get("apiKey")
    key = raw.strip() if isinstance(raw, str) else ""
    if not key or key == provider or any(not 33 <= ord(c) <= 126 for c in key):
        return None
    return _Endpoint(base, key)


def _rows(entry: dict) -> list:
    return entry["models"] if isinstance(entry.get("models"), list) else []


def _cache_path():
    return config_store.PIX_DIR / "provider_model_tasks.json"


def _cache() -> dict:
    data = config_store.load_json(_cache_path(), {})
    return data if isinstance(data, dict) else {}


def _recorded(row: object) -> set[str]:
    tasks = row.get("tasks") if isinstance(row, dict) else None
    return {mid for mid, task in tasks.items() if task == ASR and _valid_id(mid)} if isinstance(tasks, dict) else set()


def _task_ids(row: object, field: str) -> set[str]:
    values = row.get(field) if isinstance(row, dict) else None
    return {mid for mid in values if _valid_id(mid)} if isinstance(values, list) else set()


@dataclass
class Inventory:
    targets: dict[tuple[str, str], Target]
    known: set[tuple[str, str]]
    models: set[tuple[str, str]]


def inventory(providers: dict | None = None, auth: dict | None = None) -> Inventory:
    """Local-only snapshot. Stale evidence can block fallback, never authorize uploads."""
    if providers is None:
        providers = config_store.load_custom_providers()
    if auth is None:
        auth = config_store.read_auth()
    disabled = config_store.get_disabled_models()
    cache = _cache()
    result = Inventory({}, set(), set())
    for provider in providers.keys() | cache.keys():
        if not _valid_id(provider) or "/" in provider:
            continue
        entry = providers.get(provider)
        saved = cache.get(provider)
        recorded = _recorded(saved)
        known = recorded | _task_ids(saved, "formerlyVerified")
        if not isinstance(entry, dict):
            result.known.update((provider, mid) for mid in known)
            continue
        rows = _rows(entry)
        declared, other = _declarations(rows)
        ep = _endpoint(provider, entry, auth)
        current_scope = ep and isinstance(saved, dict) and saved.get("scope") == ep.scope
        scoped = recorded if current_scope else set()
        if current_scope:
            other.update(_task_ids(saved, "contradictions"))
        result.models.update((provider, row["id"]) for row in rows
                             if isinstance(row, dict) and _valid_id(row.get("id")))
        result.known.update((provider, mid) for mid in declared | known)
        if ep:
            unsupported = {row["id"] for row in rows if isinstance(row, dict) and _valid_id(row.get("id"))
                           and str(row.get("api", entry.get("api", "openai-responses"))) not in _COMPATIBLE}
            for mid in (declared | scoped) - other - unsupported:
                if (provider, mid) not in disabled:
                    result.targets[provider, mid] = Target(provider, mid, ep)
    return result


def catalog_providers() -> list[str]:
    """Names only, for an explicit user-triggered catalog check in the desktop picker."""
    auth = config_store.read_auth()
    return sorted(provider for provider, entry in config_store.load_custom_providers().items()
                  if _valid_id(provider) and len(provider) <= 128 and "/" not in provider
                  and isinstance(entry, dict) and _endpoint(provider, entry, auth))


def refresh(provider: str) -> None:
    """Explicit metadata-only refresh for saved endpoint/key; never post audio here."""
    entry = config_store.load_custom_providers().get(provider)
    ep = _endpoint(provider, entry, config_store.read_auth()) if isinstance(entry, dict) else None
    if not ep:
        raise ValueError("No compatible ASR endpoint configured")
    deadline = time.monotonic() + 12

    def fetch(task=None):
        url = ep.base + "/models"
        if task:
            url += "?" + urlencode({"sub_type": task})
        try:
            data, _, _ = open_json(Request(url, headers={"Authorization": f"Bearer {ep.key}",
                                                        "Accept": "application/json"}),
                                   max(.001, min(5, deadline - time.monotonic())))
        except HTTPError as exc:
            exc.close()
            raise ValueError("Provider task catalog unavailable") from None
        except (HTTPException, UnicodeError, RecursionError):
            raise ValueError("Invalid provider task catalog") from None
        rows = data.get("data")
        if not isinstance(rows, list):
            raise ValueError("Provider task catalog unavailable")
        return rows

    def ids(rows):
        return {row["id"] for row in rows if isinstance(row, dict) and _valid_id(row.get("id"))}

    try:
        rows = fetch()
        declared, other = _declarations(rows)
        if (urlsplit(ep.base).hostname in ("api.siliconflow.cn", "api.siliconflow.com")
                or entry.get("pixTaskCatalog") == "sub_type"):
            all_ids = ids(rows)
            # Two positively differentiated groups; an ignored filter isn't proof.
            try:
                speech_rows = fetch(ASR)
                speech, chat = ids(speech_rows) & all_ids, ids(fetch("chat")) & all_ids
                _, rejected = _declarations(speech_rows)
                if speech and chat and not speech & chat:
                    other.update(rejected | chat)
                    declared.update(speech - other)
            except (OSError, ValueError):
                pass  # Explicit declarations from the unfiltered catalog still count.
    except (OSError, ValueError):
        raise ValueError("Provider task catalog unavailable") from None
    path = _cache_path()
    with config_store._json_lock(path):
        current = config_store.load_custom_providers().get(provider)
        if not isinstance(current, dict) or _endpoint(provider, current, config_store.read_auth()) != ep:
            raise ValueError("Provider configuration changed during task discovery")
        data = _cache()
        previous = data.get(provider)
        verified = declared - other
        formerly_verified = (_recorded(previous) | _task_ids(previous, "formerlyVerified")) - verified
        data[provider] = {"scope": ep.scope, "tasks": {mid: ASR for mid in sorted(verified)},
                          "formerlyVerified": sorted(formerly_verified)[:10000],
                          "contradictions": sorted(other)}
        config_store.save_json(path, data)


def default_selection() -> tuple[tuple[str, str] | None, dict]:
    """Read the exact existing audio preference and optional persisted ASR intent."""
    for source, field in ((config_store.read_settings(), "modalityDefaultModels"),
                          (config_store.load_pix_config(), "modality_default_models")):
        rows = source.get(field) if isinstance(source, dict) else None
        if not isinstance(rows, dict):
            continue
        for modality, row in reversed(list(rows.items())):
            if config_store.normalize_modality_key(modality) != "audio" or not isinstance(row, dict):
                continue
            provider, model = row.get("provider"), row.get("model") or row.get("id")
            if _valid_id(provider) and _valid_id(model):
                return (provider, model), row
    return None, {}


def save_default(target: Target, thinking: str | None = None) -> None:
    """Reuse the Pi/Pix modality setting; save the pair and intent in one write."""
    with config_store._json_lock(config_store.SETTINGS_FILE):
        settings = config_store.read_settings()
        if not isinstance(settings, dict):
            settings = {}
        rows = settings.get("modalityDefaultModels")
        rows = dict(rows) if isinstance(rows, dict) else {}
        for alias in list(rows):
            if config_store.normalize_modality_key(alias) == "audio":
                rows.pop(alias)
        rows["audio"] = {"provider": target.provider, "model": target.model, "task": ASR,
                         "asrScope": target.endpoint.scope,
                         "thinkingLevel": thinking or config_store.get_modality_default_thinking_level("audio")}
        settings["modalityDefaultModels"] = rows
        config_store.save_json(config_store.SETTINGS_FILE, settings)
