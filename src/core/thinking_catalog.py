"""Per-model thinking/reasoning level catalog resolver (offline pi registry + China-accessible online mirrors).

Resolution priority for custom/fetched models:
1. Remote `/v1/models` metadata (when gateway exposes `thinkingLevelMap` / `supported_reasoning_levels` / etc.)
2. Local installed `@earendil-works/pi-coding-agent` built-in model registry (100% offline, exact per-model `thinkingLevelMap`)
3. Cached online catalog (`~/.pi/pix/thinking_catalog_cache.json`, 7-day TTL), fetched via Mainland-China-friendly
   mirrors (`cdn/fastly/gcore.jsdelivr.net` + Alibaba `registry.npmmirror.com` tarball fallback + LiteLLM via jsDelivr)
4. Per-family heuristic fallback (replaces the old one-size-fits-all blanket map).
"""

from __future__ import annotations

from functools import lru_cache
import io
import json
import os
import re
import shutil
import ssl
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

import config_store

THINKING_LEVEL_ORDER: tuple[str, ...] = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_VALID_EFFORT_VALUES: set[str] = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}

# Legacy blanket map previously stamped onto all fetched custom models by enrich_model_dict().
LEGACY_BLANKET_THINKING_MAP: dict[str, str | None] = {
    "off": None,
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

CACHE_TTL: float = 7 * 86400  # 7 days

# Mainland-China-accessible CDN mirrors first (jsDelivr multi-CDN + Alibaba npmmirror fallback)
_PI_AI_CDN_BASES: tuple[str, ...] = (
    "https://cdn.jsdelivr.net/npm/@earendil-works/pi-ai@latest/dist/providers/data",
    "https://fastly.jsdelivr.net/npm/@earendil-works/pi-ai@latest/dist/providers/data",
    "https://gcore.jsdelivr.net/npm/@earendil-works/pi-ai@latest/dist/providers/data",
)
_PI_AI_DATA_FILES: tuple[str, ...] = (
    "openrouter.json",
    "openai.json",
    "anthropic.json",
    "google.json",
    "deepseek.json",
    "zai.json",
    "qwen-token-plan.json",
    "kimi-coding.json",
    "minimax.json",
    "xai.json",
    "mistral.json",
)
_NPMMIRROR_LATEST_URL: str = "https://registry.npmmirror.com/@earendil-works/pi-ai/latest"

_LITELLM_SOURCES: tuple[str, ...] = (
    "https://cdn.jsdelivr.net/gh/BerriAI/litellm@main/model_prices_and_context_window.json",
    "https://fastly.jsdelivr.net/gh/BerriAI/litellm@main/model_prices_and_context_window.json",
    "https://gcore.jsdelivr.net/gh/BerriAI/litellm@main/model_prices_and_context_window.json",
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
)

_LOCAL_CATALOG_LOCK = threading.Lock()
_DISCOVERY_TTL = 5.0  # Amortize PATH scans and source enumeration across model batches.
_PI_ROOT_MEM: tuple[tuple, float, Path | None] | None = None
_LOCAL_CATALOG_MEM: tuple[tuple, tuple, float, dict[str, dict], dict[str, str]] | None = None
_REMOTE_CACHE_LOCK = threading.Lock()
_REMOTE_CACHE_MEM: tuple[tuple, float, dict[str, dict], dict[str, str]] | None = None
_REFRESH_LOCK = threading.Lock()
_REFRESH_RUNNING: bool = False


def _file_stamp(path: Path) -> tuple:
    st = path.stat()
    return path, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def cache_path() -> Path:
    return config_store.PIX_DIR / "thinking_catalog_cache.json"


def is_legacy_blanket_map(tmap: object) -> bool:
    return isinstance(tmap, dict) and tmap == LEGACY_BLANKET_THINKING_MAP


def _normalize_thinking_map(raw: dict, *, chatgpt: bool = False) -> dict[str, str | None] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, str | None] = {}
    for k, v in raw.items():
        lk = str(k).strip().lower()
        if lk not in THINKING_LEVEL_ORDER:
            continue
        if v is None:
            out[lk] = None
        else:
            sv = str(v).strip().lower()
            if sv in _VALID_EFFORT_VALUES:
                out[lk] = sv
            elif sv == "ultra":
                out[lk] = None if chatgpt else "max"
    return out or None


def build_thinking_map_from_levels(levels: list[str] | tuple[str, ...], *, chatgpt: bool = False) -> dict[str, str | None] | None:
    """Convert an explicit supported-level list (e.g. ['low', 'medium', 'high']) into a pi thinkingLevelMap."""
    cleaned: set[str] = set()
    saw_ultra = False
    for item in levels:
        s = str(item or "").strip().lower()
        if s in ("none", "disabled", "false"):
            cleaned.add("off")
        elif s == "ultra":
            saw_ultra = True
            if not chatgpt:
                cleaned.add("max")
        elif s in THINKING_LEVEL_ORDER:
            cleaned.add(s)
    if not cleaned and not saw_ultra:
        return None
    tmap: dict[str, str | None] = {}
    for lvl in THINKING_LEVEL_ORDER:
        if lvl == "off":
            tmap["off"] = "none" if "off" in cleaned else None
        else:
            tmap[lvl] = lvl if lvl in cleaned else None
    return tmap


def load_codex_ultra_efforts(catalog_path: Path | None = None) -> dict[str, str]:
    """Read Codex's Ultra capability and the native effort it uses for inference.

    Ultra is proactive delegation, not a Responses API effort. Keep this
    capability separate from Pi's provider thinkingLevelMap.
    """
    if catalog_path is None:
        home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        catalog_path = home / "models_cache.json"
    try:
        return _codex_efforts(_file_stamp(catalog_path.absolute())).copy()
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=4)
def _codex_efforts(stamp: tuple) -> dict[str, str]:
    raw = json.loads(stamp[0].read_text(encoding="utf-8-sig"))
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, list):
        return {}
    efforts: dict[str, str] = {}
    native = _VALID_EFFORT_VALUES - {"none"}
    for model in models:
        if not isinstance(model, dict):
            continue
        slug = model.get("slug")
        levels = model.get("supported_reasoning_levels")
        if (not isinstance(slug, str) or not isinstance(levels, list)
                or not config_store.is_chatgpt_codex_model("openai-codex", slug)):
            continue
        supported = [level.get("effort") if isinstance(level, dict) else level for level in levels]
        if "ultra" not in supported:
            continue
        permitted = [level for level in supported if isinstance(level, str) and level in native]
        preferred = model.get("multi_agent_reasoning_effort")
        if preferred in permitted:
            efforts[slug] = preferred
        elif "max" in permitted:
            efforts[slug] = "max"
        elif permitted:
            efforts[slug] = permitted[-1]
    return efforts


def canon_lookup_keys(model_id: str) -> list[str]:
    """Generate progressively normalized keys so custom display names (e.g. 'Gemini 4 Neon') match canonical IDs."""
    raw = str(model_id or "").strip().lower()
    if not raw:
        return []
    out: list[str] = []

    def _add(k: str) -> None:
        k = k.strip()
        if k and k not in out:
            out.append(k)

    # Strip leading ~ (pi alias prefix) and trailing :batch / :free / :thinking / :exacto
    base = raw.lstrip("~")
    no_tag = re.sub(r":(?:batch|free|thinking|exacto|extended)$", "", base)
    tail = no_tag.rsplit("/", 1)[-1]
    for cand in (raw, base, no_tag, tail):
        _add(cand)
        hyphen = re.sub(r"[\s_]+", "-", cand)
        hyphen = re.sub(r"-{2,}", "-", hyphen).strip("-")
        _add(hyphen)
        # Swap decimal dots <-> hyphens only between digits (e.g. claude-opus-4-6 <-> claude-opus-4.6)
        _add(re.sub(r"(?<=\d)-(?=\d)", ".", hyphen))
        _add(re.sub(r"(?<=\d)\.(?=\d)", "-", hyphen))
        # Strip trailing YYYYMMDD or YYYY-MM-DD date snapshots
        no_date = re.sub(r"[-_](?:20\d{6}|20\d{2}-\d{2}-\d{2})$", "", hyphen)
        if no_date != hyphen:
            _add(no_date)
            _add(re.sub(r"(?<=\d)-(?=\d)", ".", no_date))
            _add(re.sub(r"(?<=\d)\.(?=\d)", "-", no_date))
        compact = re.sub(r"[^a-z0-9.]+", "", hyphen)
        _add(compact)
    return out


def parse_remote_thinking_meta(raw_meta: dict | None, *, chatgpt: bool = False) -> dict | None:
    """Layer 1: extract thinking/reasoning capability hints returned directly by a remote `/models` endpoint."""
    if not isinstance(raw_meta, dict):
        return None
    result: dict = {}

    if isinstance(raw_meta.get("thinkingLevelMap"), dict):
        tmap = _normalize_thinking_map(raw_meta["thinkingLevelMap"], chatgpt=chatgpt)
        if tmap:
            result["thinkingLevelMap"] = tmap
            result["reasoning"] = any(v is not None and k != "off" for k, v in tmap.items())

    for key in (
        "supported_reasoning_levels",
        "supported_thinking_levels",
        "supported_reasoning_efforts",
        "reasoning_levels",
        "thinking_levels",
        "reasoning_efforts",
    ):
        val = raw_meta.get(key)
        if isinstance(val, (list, tuple)) and val:
            tmap = build_thinking_map_from_levels(list(val), chatgpt=chatgpt)
            if tmap:
                result.setdefault("thinkingLevelMap", tmap)
                result.setdefault("reasoning", any(v is not None and k != "off" for k, v in tmap.items()))
                break

    caps = raw_meta.get("capabilities")
    if "reasoning" not in result:
        if isinstance(raw_meta.get("reasoning"), bool):
            result["reasoning"] = raw_meta["reasoning"]
        elif isinstance(raw_meta.get("supports_reasoning"), bool):
            result["reasoning"] = raw_meta["supports_reasoning"]
        elif isinstance(caps, dict) and isinstance(caps.get("reasoning"), bool):
            result["reasoning"] = caps["reasoning"]
        elif isinstance(raw_meta.get("supported_parameters"), list):
            params = {str(p).strip().lower() for p in raw_meta["supported_parameters"]}
            if params & {"reasoning", "reasoning_effort", "include_reasoning", "thinking"}:
                result["reasoning"] = True

    return result or None


# ---------------------------------------------------------------- Helpers & Index

def _ssl_ctx() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _http_get_bytes(url: str, timeout: float = 10.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "pix/1.0", "Accept": "application/json,*/*"})
    if hasattr(config_store, "_open_url_with_system_proxy"):
        with config_store._open_url_with_system_proxy(req, timeout=timeout) as resp:
            return resp.read()
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
        return resp.read()


def _merge_entry(store: dict[str, dict], mid: str, entry: dict) -> None:
    key = str(mid or "").strip().lower()
    if not key or ":batch" in key:
        return
    prev = store.get(key)
    if prev is None:
        store[key] = entry
        return
    # Prefer entries with an explicit thinkingLevelMap, then prefer richer metadata
    if entry.get("thinkingLevelMap") and not prev.get("thinkingLevelMap"):
        merged = dict(prev)
        merged.update({k: v for k, v in entry.items() if v is not None})
        store[key] = merged
        return
    for fld in ("contextWindow", "maxTokens", "input"):
        if prev.get(fld) is None and entry.get(fld) is not None:
            prev[fld] = entry[fld]


def _build_alias_index(entries: dict[str, dict]) -> dict[str, str]:
    alias: dict[str, str] = {}
    # Sort so entries WITH thinkingLevelMap and canonical non-prefixed IDs win ties
    ordered = sorted(
        entries.items(),
        key=lambda kv: (
            0 if kv[1].get("thinkingLevelMap") else 1,
            0 if "/" not in kv[0] else 1,
            len(kv[0]),
        ),
    )
    for canonical_key, _entry in ordered:
        for k in canon_lookup_keys(canonical_key):
            alias.setdefault(k, canonical_key)
    return alias


def _lookup_catalog(entries: dict[str, dict], alias: dict[str, str], model_id: str) -> dict | None:
    if not entries:
        return None
    for k in canon_lookup_keys(model_id):
        if k in entries:
            return entries[k]
        target = alias.get(k)
        if target and target in entries:
            return entries[target]
    return None


def _parse_pi_provider_json(data: object, store: dict[str, dict]) -> None:
    """Parse `@earendil-works/pi-ai` `dist/providers/data/*.json` structure."""
    if not isinstance(data, dict):
        return
    for _api_name, bucket in data.items():
        if not isinstance(bucket, dict):
            continue
        for rec_key, item in bucket.items():
            if not isinstance(item, dict):
                continue
            if item.get("type") not in (None, "chat") and not str(rec_key).startswith("chat:"):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid:
                continue
            tmap = _normalize_thinking_map(item.get("thinkingLevelMap")) if isinstance(item.get("thinkingLevelMap"), dict) else None
            inp = [str(x) for x in item["input"]] if isinstance(item.get("input"), list) and item.get("input") else None
            cw = int(item["contextWindow"]) if isinstance(item.get("contextWindow"), (int, float)) and item["contextWindow"] >= 4096 else None
            mt = int(item["maxTokens"]) if isinstance(item.get("maxTokens"), (int, float)) and item["maxTokens"] >= 256 else None
            _merge_entry(store, mid, {
                "id": mid,
                "reasoning": bool(item.get("reasoning")) if isinstance(item.get("reasoning"), bool) else (tmap is not None),
                "thinkingLevelMap": tmap,
                "contextWindow": cw,
                "maxTokens": mt,
                "input": inp,
            })


# ---------------------------------------------------------------- Layer 2: Local pi registry

def _locate_local_pi_root() -> Path | None:
    pi_root = (
        Path.home()
        / "AppData"
        / "Roaming"
        / "npm"
        / "node_modules"
        / "@earendil-works"
        / "pi-coding-agent"
    )
    if pi_root.is_dir():
        return pi_root
    for bin_name in ("pi", "node"):
        w_bin = shutil.which(bin_name)
        if w_bin:
            cand = Path(w_bin).resolve().parent / "node_modules" / "@earendil-works" / "pi-coding-agent"
            if cand.is_dir():
                return cand
    return None


def _parse_pi_bundle_chunk_text(text: str, store: dict[str, dict]) -> None:
    if "contextWindow:" not in text or '"chat:' not in text:
        return
    for seg in text.split('"chat:'):
        if "contextWindow:" not in seg:
            continue
        seg = seg[:1600]
        m_id = re.search(r'id:"([^"]+)"', seg)
        m_r = re.search(r"reasoning:(!0|!1|true|false)", seg)
        if not m_id or not m_r:
            continue
        mid = m_id.group(1)
        reasoning = m_r.group(1) in ("!0", "true")
        tmap: dict[str, str | None] | None = None
        m_t = re.search(r"thinkingLevelMap:\{([^}]*)\}", seg)
        if m_t:
            raw_map: dict[str, str | None] = {}
            for kv in m_t.group(1).split(","):
                if ":" not in kv:
                    continue
                k, v = kv.split(":", 1)
                k = k.strip().strip("\"'")
                v = v.strip()
                if v == "null":
                    raw_map[k] = None
                elif v.startswith('"') and v.endswith('"'):
                    raw_map[k] = v[1:-1]
            tmap = _normalize_thinking_map(raw_map)
        m_cw = re.search(r"contextWindow:([0-9e.+]+)", seg)
        m_mt = re.search(r"maxTokens:([0-9e.+]+)", seg)
        m_in = re.search(r"input:\[([^\]]*)\]", seg)
        inp = [x.strip().strip('"') for x in m_in.group(1).split(",") if x.strip()] if m_in else None
        try:
            cw = int(float(m_cw.group(1))) if m_cw else None
        except ValueError:
            cw = None
        try:
            mt = int(float(m_mt.group(1))) if m_mt else None
        except ValueError:
            mt = None
        _merge_entry(store, mid, {
            "id": mid,
            "reasoning": reasoning,
            "thinkingLevelMap": tmap,
            "contextWindow": cw,
            "maxTokens": mt,
            "input": inp,
        })


def _discover_pi_root() -> Path | None:
    # Called under _LOCAL_CATALOG_LOCK. Cache misses too, but allow new installs.
    global _PI_ROOT_MEM
    key = (Path.home(), os.environ.get("PATH"), os.environ.get("PATHEXT"), Path.cwd())
    now = time.monotonic()
    if _PI_ROOT_MEM is not None and _PI_ROOT_MEM[0] == key and now < _PI_ROOT_MEM[1]:
        root = _PI_ROOT_MEM[2]
        if root is None or root.is_dir():
            return root
    root = _locate_local_pi_root()
    _PI_ROOT_MEM = (key, now + _DISCOVERY_TTL, root)
    return root


def load_local_pi_catalog(pi_root_override: Path | None = None) -> tuple[dict[str, dict], dict[str, str]]:
    """Layer 2: parse built-in curated model registry from installed `@earendil-works/pi-coding-agent`."""
    global _LOCAL_CATALOG_MEM
    with _LOCAL_CATALOG_LOCK:
        if pi_root_override is None:
            root = _discover_pi_root()
            if root is None:
                return {}, {}
        else:
            root = Path(pi_root_override).absolute()
            if not root.is_dir():
                return {}, {}
        try:
            package = _file_stamp(root / "package.json")
        except OSError:
            package = (root,)
        now = time.monotonic()
        cached = _LOCAL_CATALOG_MEM
        if cached and cached[0] == package and pi_root_override is None and now < cached[2]:
            return cached[3], cached[4]

        # Package versions need not change when provider data or chunks are replaced.
        data = Path("dist/providers/data")
        sources = [
            (root / "node_modules/@earendil-works/pi-ai" / data, "*.json"),
            (root / data, "*.json"),
            (root / "dist/bundle/chunks", "*.js"),
        ]
        stamps = []
        for directory, pattern in sources:
            for path in sorted(directory.glob(pattern)):
                try:
                    stamps.append(_file_stamp(path))
                except OSError:
                    continue
        signature = tuple(stamps)
        if cached and cached[:2] == (package, signature):
            entries, alias = cached[3:]
        else:
            entries = {}
            for stamp in stamps:
                path = stamp[0]
                try:
                    text = path.read_text(encoding="utf-8", errors="ignore")
                    if path.suffix.lower() == ".json":
                        _parse_pi_provider_json(json.loads(text), entries)
                    else:
                        _parse_pi_bundle_chunk_text(text, entries)
                except Exception:
                    continue
            alias = _build_alias_index(entries)
        _LOCAL_CATALOG_MEM = (package, signature, now + _DISCOVERY_TTL, entries, alias)
        return entries, alias


# ---------------------------------------------------------------- Layer 3: China-friendly Online Catalog

def _fetch_pi_ai_via_jsdelivr(timeout: float = 8.0) -> tuple[dict[str, dict], str] | None:
    """Fetch `@earendil-works/pi-ai` curated provider JSONs via Mainland-China-accessible jsDelivr mirrors."""
    for base in _PI_AI_CDN_BASES:
        entries: dict[str, dict] = {}
        ok_files = 0
        for fn in _PI_AI_DATA_FILES:
            url = f"{base}/{fn}"
            try:
                raw = _http_get_bytes(url, timeout=timeout)
                _parse_pi_provider_json(json.loads(raw.decode("utf-8", "replace")), entries)
                ok_files += 1
            except Exception:
                if ok_files == 0:
                    # First file failed on this mirror -> switch immediately to next mirror
                    break
        if ok_files >= 3 and entries:
            return entries, base
    return None


def _fetch_pi_ai_via_npmmirror(timeout: float = 12.0) -> tuple[dict[str, dict], str] | None:
    """Fallback for Mainland China: download `@earendil-works/pi-ai` tarball directly from Alibaba npmmirror."""
    try:
        meta = json.loads(_http_get_bytes(_NPMMIRROR_LATEST_URL, timeout=timeout).decode("utf-8", "replace"))
        tarball_url = str((meta.get("dist") or {}).get("tarball") or "").strip()
        if not tarball_url:
            return None
        tgz_bytes = _http_get_bytes(tarball_url, timeout=max(timeout, 15.0))
        entries: dict[str, dict] = {}
        with tarfile.open(fileobj=io.BytesIO(tgz_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if member.isfile() and member.name.startswith("package/dist/providers/data/") and member.name.endswith(".json"):
                    f = tf.extractfile(member)
                    if f is None:
                        continue
                    try:
                        _parse_pi_provider_json(json.loads(f.read().decode("utf-8", "replace")), entries)
                    except Exception:
                        pass
        if entries:
            return entries, tarball_url
    except Exception:
        pass
    return None


def _merge_litellm_reasoning(entries: dict[str, dict], timeout: float = 10.0) -> str:
    """Supplement with LiteLLM model metadata (supports_reasoning / context / output / vision) via jsDelivr mirrors."""
    for url in _LITELLM_SOURCES:
        try:
            data = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8", "replace"))
            if not isinstance(data, dict):
                continue
            for key, m in data.items():
                if not isinstance(m, dict):
                    continue
                if m.get("mode") not in (None, "chat", "responses"):
                    continue
                has_r = m.get("supports_reasoning")
                params = m.get("supported_openai_params")
                if not isinstance(has_r, bool):
                    if isinstance(params, list) and any(
                        str(p).lower() in ("reasoning_effort", "thinking") for p in params
                    ):
                        has_r = True
                    else:
                        continue
                cw = m.get("max_input_tokens") or m.get("max_tokens")
                mt = m.get("max_output_tokens")
                vis = m.get("supports_vision")
                inp = ["text", "image"] if vis is True else (["text"] if vis is False else None)
                _merge_entry(entries, str(key), {
                    "id": str(key),
                    "reasoning": bool(has_r),
                    "thinkingLevelMap": None,
                    "contextWindow": int(cw) if isinstance(cw, (int, float)) and cw >= 4096 else None,
                    "maxTokens": int(mt) if isinstance(mt, (int, float)) and mt >= 256 else None,
                    "input": inp,
                })
            return url
        except Exception:
            continue
    return ""


def fetch_remote_catalog(timeout: float = 10.0) -> tuple[dict[str, dict], str] | None:
    """Fetch online model thinking catalog using China-accessible mirrors (jsDelivr -> Alibaba npmmirror -> LiteLLM)."""
    res = _fetch_pi_ai_via_jsdelivr(timeout=timeout) or _fetch_pi_ai_via_npmmirror(timeout=timeout)
    entries: dict[str, dict] = dict(res[0]) if res else {}
    sources: list[str] = [res[1]] if res else []
    llm_src = _merge_litellm_reasoning(entries, timeout=timeout)
    if llm_src:
        sources.append(llm_src)
    if not entries:
        return None
    return entries, " + ".join(sources)


def save_remote_catalog_cache(entries: dict[str, dict], source: str) -> None:
    global _REMOTE_CACHE_MEM
    with _REMOTE_CACHE_LOCK:
        config_store.save_json(cache_path(), {
            "fetched_at": time.time(),
            "source": source,
            "count": len(entries),
            "models": entries,
        })
        _REMOTE_CACHE_MEM = None


def load_cached_remote_catalog(max_age: float = CACHE_TTL) -> tuple[dict[str, dict], dict[str, str]]:
    global _REMOTE_CACHE_MEM
    with _REMOTE_CACHE_LOCK:
        cp = cache_path().absolute()
        try:
            stamp = _file_stamp(cp)
        except OSError:
            return {}, {}
        if _REMOTE_CACHE_MEM is None or _REMOTE_CACHE_MEM[0] != stamp:
            data = config_store.load_json(cp, None)
            if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
                return {}, {}
            try:
                fetched_at = float(data.get("fetched_at") or 0)
            except (TypeError, ValueError):
                return {}, {}
            entries = {k: v for k, v in data["models"].items() if isinstance(v, dict)}
            _REMOTE_CACHE_MEM = (stamp, fetched_at, entries, _build_alias_index(entries))
        _, fetched_at, entries, alias = _REMOTE_CACHE_MEM
        # Offline resolution permits stale data; freshness probes must still expire it.
        if max_age > 0 and time.time() - fetched_at > max_age:
            return {}, {}
        return entries, alias


def cache_fresh() -> bool:
    entries, _ = load_cached_remote_catalog(max_age=CACHE_TTL)
    return bool(entries)


def ensure_cache_fresh(timeout: float = 8.0) -> bool:
    """Synchronous refresh when cache is missing/stale (intended for background worker threads)."""
    if getattr(config_store, "IS_TEST_MODE", False):
        return False
    if cache_fresh():
        return True
    res = fetch_remote_catalog(timeout=timeout)
    if res is None:
        return False
    save_remote_catalog_cache(res[0], res[1])
    return True


def maybe_refresh_async(on_updated=None, timeout: float = 10.0) -> None:
    """Refresh remote thinking catalog in a background daemon thread if missing or older than 7 days."""
    global _REFRESH_RUNNING
    if getattr(config_store, "IS_TEST_MODE", False) or cache_fresh():
        return
    with _REFRESH_LOCK:
        if _REFRESH_RUNNING:
            return
        _REFRESH_RUNNING = True

    def _work() -> None:
        global _REFRESH_RUNNING
        try:
            res = fetch_remote_catalog(timeout=timeout)
            if res is not None:
                save_remote_catalog_cache(res[0], res[1])
                if callable(on_updated):
                    on_updated(res[0], res[1])
        finally:
            with _REFRESH_LOCK:
                _REFRESH_RUNNING = False

    threading.Thread(target=_work, daemon=True, name="pix-thinking-catalog").start()


# ---------------------------------------------------------------- Layer 4: Per-family fallback & unified resolver

def infer_family_thinking_map(model_id: str) -> dict[str, str | None]:
    """Per-family fallback thinkingLevelMap when a model is absent from remote `/models`, local `pi`, and online cache."""
    low = str(model_id or "").strip().lower()
    compact = re.sub(r"[\s_\-]+", "", low)
    if any(k in low for k in ("gemini-4-neon", "gemini 4 neon", "gemini-4-hydrogen", "gemini 4 hydrogen")):
        return {"off": None, "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": None}
    if any(k in low for k in ("gemini", "argon", "carbon", "gemma")):
        return {"off": None, "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": None, "max": None}
    if any(k in compact for k in ("gpt6.2", "gpt6.1sol", "gpt6astra")):
        return {"off": None, "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    if any(k in low for k in ("gpt-6", "gpt-5", "codex", "o1", "o3", "o4")):
        return {"off": "none", "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    if "claude" in low:
        return {"off": "none", "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    if "deepseek" in low:
        return {"off": "none", "minimal": None, "low": "low", "medium": None, "high": "high", "xhigh": None, "max": "max"}
    if "glm-5" in low or "glm-4.5" in low:
        return {"minimal": None, "low": None, "medium": None, "high": "high", "xhigh": None, "max": "max"}
    if "kimi" in low:
        return {"off": None, "minimal": None, "low": "low", "medium": None, "high": "high", "xhigh": None, "max": "max"}
    return {"off": None, "minimal": None, "low": "low", "medium": "medium", "high": "high", "xhigh": None, "max": None}


def resolve_model_thinking_spec(
    provider: str,
    model_id: str,
    raw_meta: dict | None = None,
    *,
    api: str | None = None,
    pi_root_override: Path | None = None,
    use_remote_cache: bool = True,
) -> dict:
    """Resolve `{reasoning, thinkingLevelMap, contextWindow, maxTokens, input, source}` across all 4 layers."""
    spec: dict = {
        "reasoning": None,
        "thinkingLevelMap": None,
        "contextWindow": None,
        "maxTokens": None,
        "input": None,
        "source": "heuristic",
    }

    # Layer 1: direct remote `/v1/models` metadata
    if api is None and isinstance(raw_meta, dict):
        api = raw_meta.get("api")
    chatgpt = config_store.is_chatgpt_codex_model(provider, model_id, api)
    remote_hint = parse_remote_thinking_meta(raw_meta, chatgpt=chatgpt)
    if remote_hint:
        if "reasoning" in remote_hint:
            spec["reasoning"] = remote_hint["reasoning"]
            spec["source"] = "remote_models"
        if remote_hint.get("thinkingLevelMap"):
            spec["thinkingLevelMap"] = dict(remote_hint["thinkingLevelMap"])
            spec["source"] = "remote_models"

    # Layer 2: local installed `pi-coding-agent` built-in registry (offline, exact)
    local_entries, local_alias = load_local_pi_catalog(pi_root_override=pi_root_override)
    local_hit = _lookup_catalog(local_entries, local_alias, model_id)
    if local_hit:
        if spec["reasoning"] is None and isinstance(local_hit.get("reasoning"), bool):
            spec["reasoning"] = local_hit["reasoning"]
            spec["source"] = "local_pi"
        if spec["thinkingLevelMap"] is None and local_hit.get("thinkingLevelMap"):
            spec["thinkingLevelMap"] = dict(local_hit["thinkingLevelMap"])
            if spec["source"] == "heuristic":
                spec["source"] = "local_pi"
        for fld in ("contextWindow", "maxTokens", "input"):
            if spec[fld] is None and local_hit.get(fld) is not None:
                spec[fld] = list(local_hit[fld]) if fld == "input" else local_hit[fld]

    # Layer 3: cached China-accessible online catalog (pi-ai@latest via jsDelivr/npmmirror + LiteLLM)
    if use_remote_cache and (spec["thinkingLevelMap"] is None or spec["reasoning"] is None or spec["contextWindow"] is None):
        rem_entries, rem_alias = load_cached_remote_catalog(max_age=0)
        rem_hit = _lookup_catalog(rem_entries, rem_alias, model_id)
        if rem_hit:
            if spec["reasoning"] is None and isinstance(rem_hit.get("reasoning"), bool):
                spec["reasoning"] = rem_hit["reasoning"]
                spec["source"] = "online_catalog"
            if spec["thinkingLevelMap"] is None and rem_hit.get("thinkingLevelMap"):
                spec["thinkingLevelMap"] = dict(rem_hit["thinkingLevelMap"])
                if spec["source"] in ("heuristic", "remote_models"):
                    spec["source"] = "online_catalog"
            for fld in ("contextWindow", "maxTokens", "input"):
                if spec[fld] is None and rem_hit.get(fld) is not None:
                    spec[fld] = list(rem_hit[fld]) if fld == "input" else rem_hit[fld]

    # Layer 4: per-family fallback when reasoning is True (or explicitly inferred) without an exact map
    if spec["reasoning"] is True and spec["thinkingLevelMap"] is None:
        spec["thinkingLevelMap"] = infer_family_thinking_map(model_id)

    return spec


