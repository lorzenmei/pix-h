"""pix 配置存取。

负责三类数据:
1. pix 自身的应用配置  -> ~/.pi/pix/config.json      (工程注册表、上次激活工程、主题、pi 路径)
2. pi 的凭据           -> ~/.pi/agent/auth.json      (登录功能写 API Key)
3. pi 的用户设置       -> ~/.pi/agent/settings.json  (默认模型 defaultModel/defaultProvider)
"""

from __future__ import annotations

import atexit
import copy
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from typing import Callable


def _detect_test_mode() -> bool:
    if os.environ.get("PIX_ALLOW_REAL_ENV") == "1":
        return False
    if os.environ.get("PIX_TEST_MODE") == "1":
        return True
    argv0 = Path(sys.argv[0]).name.lower() if sys.argv else ""
    if argv0.startswith("test_") or "unittest" in sys.modules or "pytest" in sys.modules:
        return True
    return False


HOME = Path.home()
PI_AGENT_DIR = Path(os.environ.get("PI_CODING_AGENT_DIR", HOME / ".pi" / "agent"))
IS_TEST_MODE = _detect_test_mode()

if IS_TEST_MODE:
    _TEST_SANDBOX_DIR = Path(tempfile.mkdtemp(prefix="pix_test_sandbox_"))
    atexit.register(lambda: shutil.rmtree(_TEST_SANDBOX_DIR, ignore_errors=True))
    PIX_DIR = _TEST_SANDBOX_DIR / "pix"
    SESSIONS_DIR = _TEST_SANDBOX_DIR / "sessions"
    PIX_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
else:
    _TEST_SANDBOX_DIR = None
    PIX_DIR = HOME / ".pi" / "pix"
    SESSIONS_DIR = PI_AGENT_DIR / "sessions"

MODELS_FILE = PI_AGENT_DIR / "models.json"
AUTH_FILE = PI_AGENT_DIR / "auth.json"
SETTINGS_FILE = PI_AGENT_DIR / "settings.json"
PIX_CONFIG_FILE = PIX_DIR / "config.json"

PROJECTLESS_KEY = "__projectless__"
SUPERAGENT_KEY = "__superagent__"
DEFAULT_PROJECTLESS_DIR = HOME / "Documents" / "Codex"

# 登录对话框展示的常见内置 provider(id -> 显示名)。
# OAuth 类 provider(github-copilot 等)需要 pi 终端交互登录, 此处仅覆盖 API Key 型。
KNOWN_PROVIDERS: dict[str, str] = {
    "custom": "Custom Endpoint (自定义 OpenAI / Responses / Claude 接入点)",
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI",
    "google": "Google (Gemini)",
    "openrouter": "OpenRouter",
    "deepseek": "DeepSeek",
    "siliconflow": "SiliconFlow (硅基流动)",
    "xai": "xAI (Grok)",
    "groq": "Groq",
    "moonshot": "Moonshot (Kimi)",
    "zai": "Z.ai (GLM)",
    "qwen": "阿里云通义 (Qwen)",
    "mistral": "Mistral",
    "together": "Together AI",
    "fireworks": "Fireworks AI",
    "azure": "Azure OpenAI",
    "agent-plan": "Agent Plan",
    "tencent-tokenplan": "腾讯云通用 TokenPlan",
    "tencent-hy": "腾讯混元专用 HyTokenPlan",
}

DEFAULT_PROVIDER_BASE_URLS: dict[str, tuple[str, str]] = {
    "openrouter": ("https://openrouter.ai/api/v1", "openai-completions"),
    "deepseek": ("https://api.deepseek.com/v1", "openai-completions"),
    "siliconflow": ("https://api.siliconflow.cn/v1", "openai-completions"),
    "moonshot": ("https://api.moonshot.cn/v1", "openai-completions"),
    "xai": ("https://api.x.ai/v1", "openai-completions"),
    "groq": ("https://api.groq.com/openai/v1", "openai-completions"),
    "mistral": ("https://api.mistral.ai/v1", "openai-completions"),
    "together": ("https://api.together.xyz/v1", "openai-completions"),
    "fireworks": ("https://api.fireworks.ai/inference/v1", "openai-completions"),
    "tencent-tokenplan": ("https://api.lkeap.cloud.tencent.com/plan/v3", "openai-completions"),
    "tencent-hy": ("https://api.lkeap.cloud.tencent.com/v1", "openai-completions"),
    "agent-plan": ("https://ark.cn-beijing.volces.com/api/plan/v3", "openai-completions"),
    "qwen-token-plan": ("https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "openai-completions"),
}


# ---------------------------------------------------------------- 通用 JSON 读写

_JSON_LOCKS_GUARD = threading.Lock()
_JSON_LOCKS = weakref.WeakValueDictionary()


def _json_lock(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(path))
    with _JSON_LOCKS_GUARD:
        lock = _JSON_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _JSON_LOCKS[key] = lock
        return lock


def load_json(path: Path, default):
    with _json_lock(path):
        return _load_json_locked(path, default)


def _load_json_locked(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    with _json_lock(path):
        _save_json_locked(path, data)


def _save_json_locked(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        for attempt in range(8):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                # Windows readers/AV can hold a brief non-delete-shared handle.
                time.sleep(min(.002 * (2 ** attempt), .1))
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- 资源路径(兼容 PyInstaller)


_ASSETS_SYNCED = False


def sync_persistent_assets() -> None:
    """在冻结态启动瞬间将 _MEIPASS/assets 增量镜像到 ~/.pi/pix/assets_cache,
    彻底免疫 Windows Storage Sense / 电脑管家在长时运行期间清理 %TEMP%\\_MEI* 未加锁静态文件!
    """
    global _ASSETS_SYNCED
    if _ASSETS_SYNCED or not getattr(sys, "frozen", False):
        return
    _ASSETS_SYNCED = True
    try:
        import shutil
        mei_root = Path(getattr(sys, "_MEIPASS", ""))
        src_assets = mei_root / "assets"
        dst_root = PIX_DIR / "assets_cache"
        if src_assets.is_dir():
            for sp in src_assets.rglob("*"):
                if not sp.is_file():
                    continue
                rel = sp.relative_to(src_assets)
                if rel.parts and rel.parts[0] == "pix-gitlens":
                    continue
                dp = dst_root / rel
                try:
                    if not dp.is_file() or dp.stat().st_size != sp.stat().st_size:
                        dp.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(sp, dp)
                except OSError:
                    pass
        cat_src = mei_root / "skills_catalog.json"
        cat_dst = dst_root / "skills_catalog.json"
        if cat_src.is_file() and (not cat_dst.is_file() or cat_dst.stat().st_size != cat_src.stat().st_size):
            cat_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cat_src, cat_dst)
    except Exception:
        pass


def asset_path(name: str) -> str:
    """定位打包内资源 (含 %TEMP%\\_MEI* 被系统清理后的持久化缓存自动兜底)。

    开发态: 本文件位于 <项目根>/src/, assets 在其上一级;
    冻结态(PyInstaller): 优先 _MEIPASS/assets, 若被临时目录清理器误删则自动回退 ~/.pi/pix/assets_cache。
    """
    if getattr(sys, "frozen", False):
        sync_persistent_assets()
        primary = Path(sys._MEIPASS) / "assets" / name  # noqa: SLF001
        if primary.exists():
            return str(primary)
        cached = PIX_DIR / "assets_cache" / name
        if cached.exists():
            return str(cached)
        exe_sibling = Path(sys.executable).resolve().parent.parent / "assets" / name
        if exe_sibling.exists():
            return str(exe_sibling)
        return str(primary)
    base = Path(__file__).resolve().parent.parent.parent
    return str(base / "assets" / name)


# ---------------------------------------------------------------- pix 工程注册表

_PIX_CFG_CACHE: tuple[str, int, dict] | None = None
_PIX_CFG_LOCK = threading.RLock()


def load_pix_config() -> dict:
    with _PIX_CFG_LOCK:
        return _load_pix_config_locked()


def _load_pix_config_locked() -> dict:
    global _PIX_CFG_CACHE
    p_str = str(PIX_CONFIG_FILE)
    try:
        mtime_ns = os.stat(p_str).st_mtime_ns
    except OSError:
        mtime_ns = 0
    if _PIX_CFG_CACHE is not None and _PIX_CFG_CACHE[0] == p_str and _PIX_CFG_CACHE[1] == mtime_ns:
        return _PIX_CFG_CACHE[2]
    cfg = load_json(PIX_CONFIG_FILE, {})
    if not isinstance(cfg, dict):
        cfg = {}
    cfg.setdefault("projects", [])
    cfg.setdefault("active_project", None)
    _PIX_CFG_CACHE = (p_str, mtime_ns, cfg)
    return cfg


def save_pix_config(cfg: dict) -> None:
    global _PIX_CFG_CACHE
    with _PIX_CFG_LOCK:
        save_json(PIX_CONFIG_FILE, cfg)
        p_str = str(PIX_CONFIG_FILE)
        try:
            mtime_ns = os.stat(p_str).st_mtime_ns
        except OSError:
            mtime_ns = 0
        _PIX_CFG_CACHE = (p_str, mtime_ns, cfg)


def update_pix_config(mutator: Callable[[dict], None]) -> dict:
    """Atomic in-process read/modify/save for background writers and preferences."""
    with _PIX_CFG_LOCK:
        cfg = copy.deepcopy(load_pix_config())
        mutator(cfg)
        save_pix_config(cfg)
        return cfg


# Local scheduling preferences only, never inferred provider/server quotas.
EXECUTION_RESOURCE_DEFAULTS = {
    "account_concurrency": 4,
    "background_concurrency": 1,
    "global_concurrency": 8,
    # Several chats sharing one (slow) model routinely wait > 90 s for a slot; timing out there
    # aborted running turns with "Request admission failed". Admissions are cheap to wait for.
    "queue_timeout_seconds": 300,
    "max_queue": 128,
    "rpm": 0,
    "tpm": 0,
    "retry_max_attempts": 3,
    "retry_base_seconds": 2,
    "retry_max_seconds": 60,
    "background_workers": 2,
}
EXECUTION_RESOURCE_BOUNDS = {
    "account_concurrency": (1, 256),
    "background_concurrency": (1, 256),
    "global_concurrency": (1, 1024),
    "queue_timeout_seconds": (1, 3600),
    "max_queue": (1, 10000),
    "rpm": (0, 2_147_483_647),
    "tpm": (0, 2_147_483_647),
    "retry_max_attempts": (1, 10),
    "retry_base_seconds": (0.001, 300),
    "retry_max_seconds": (0.001, 300),
    "background_workers": (1, 32),
}


SUPERAGENT_MAX_WORKERS_DEFAULT = 4
SUPERAGENT_MAX_WORKERS_BOUNDS = (1, 8)
_SUPERAGENT_MAX_WORKERS_KEY = "superagent_max_workers"


_EXECUTION_RETRY_FIELDS = {
    "retry_max_attempts": "maxRetries",
    "retry_base_seconds": "baseDelayMs",
    "retry_max_seconds": "maxAgentDelayMs",
}


def _execution_resource_defaults() -> dict[str, int | float]:
    """Inherit native Pi retries without invoking startup ensure/migration helpers."""
    defaults: dict[str, int | float] = dict(EXECUTION_RESOURCE_DEFAULTS)
    settings = read_settings()
    retry = settings.get("retry") if isinstance(settings, dict) else None
    if isinstance(retry, dict):
        for local, native in _EXECUTION_RETRY_FIELDS.items():
            value = retry.get(native)
            if local == "retry_max_attempts":
                if type(value) is int and value >= 0:
                    defaults[local] = value + 1
            elif (type(value) is int or (type(value) is float and math.isfinite(value))) and value > 0:
                defaults[local] = min(value, 300_000) / 1000
        if retry.get("enabled") is False:
            defaults["retry_max_attempts"] = 1
    return defaults


def _validate_execution_resource_value(
    value: object, default: int | float, bounds: tuple[int | float, int | float],
    *, fractional: bool = False,
) -> int | float:
    valid = type(value) is int or (fractional and type(value) is float and math.isfinite(value))
    lo, hi = bounds
    return max(lo, min(hi, value if valid else default))


def _validate_execution_resource_settings(
    values: object, defaults: dict | None = None,
) -> dict[str, int | float]:
    """Reject bool/non-numbers, allow fractional retry seconds, clamp bounds."""
    raw = values if isinstance(values, dict) else {}
    result = {}
    for name, default in (defaults or EXECUTION_RESOURCE_DEFAULTS).items():
        fractional = name in ("retry_base_seconds", "retry_max_seconds")
        value = _validate_execution_resource_value(
            raw.get(name), default, EXECUTION_RESOURCE_BOUNDS[name], fractional=fractional,
        )
        result[name] = round(value, 3) if fractional else value
    result["account_concurrency"] = min(result["account_concurrency"], result["global_concurrency"])
    result["background_concurrency"] = min(
        result["background_concurrency"], result["account_concurrency"], result["global_concurrency"]
    )
    result["retry_base_seconds"] = min(result["retry_base_seconds"], result["retry_max_seconds"])
    return result


def get_execution_resource_settings() -> dict[str, int | float]:
    """Read validated local limits without writing or migrating any file.

    The same per-account defaults apply to every account; RPM/TPM zero means
    unconfigured/disabled, not an inferred allowance (in particular not 3M TPM).
    Missing retry overrides inherit native Pi retry settings. Returned dictionaries
    are detached from the config cache; nothing is written during reads.
    """
    defaults = _execution_resource_defaults()
    result = _validate_execution_resource_settings(load_pix_config().get("execution_resources"), defaults)
    if defaults["retry_max_attempts"] == 1:
        result["retry_max_attempts"] = 1  # Native retry disable/zero remains authoritative.
    return result


def _validate_superagent_max_workers(value: object) -> int:
    return int(_validate_execution_resource_value(
        value, SUPERAGENT_MAX_WORKERS_DEFAULT, SUPERAGENT_MAX_WORKERS_BOUNDS,
    ))


def get_superagent_max_workers() -> int:
    """Read the local Worker slot limit without extending the request policy mapping."""
    raw = load_pix_config().get("execution_resources")
    return _validate_superagent_max_workers(raw.get(_SUPERAGENT_MAX_WORKERS_KEY) if isinstance(raw, dict) else None)


def set_execution_resource_settings(values: dict) -> dict[str, int | float]:
    """Save resource preferences, including an optional SuperAgent Worker limit.

    The returned request/background policy excludes SuperAgent's separate limit.
    """
    with _PIX_CFG_LOCK:
        return _save_execution_resource_settings(values)


def _save_execution_resource_settings(values: dict) -> dict[str, int | float]:
    """Persist ON EXPLICIT USER SAVE ONLY; write each affected file once.

    Concurrency-only saves touch PIX_CONFIG_FILE only and keep inherited retries
    inherited. Explicit retry controls also update Pi's native retry fields,
    preserving unrelated settings, provider timeouts and unknown retry fields.
    """
    if not isinstance(values, dict):
        raise TypeError("execution resource settings must be a dict")
    cfg = dict(load_pix_config())
    raw = cfg.get("execution_resources")
    raw = raw if isinstance(raw, dict) else {}
    defaults = _execution_resource_defaults()
    merged = _validate_execution_resource_settings(raw, defaults)
    merged.update({k: v for k, v in values.items() if k in EXECUTION_RESOURCE_DEFAULTS})
    result = _validate_execution_resource_settings(merged, defaults)
    if "retry_max_attempts" not in values and defaults["retry_max_attempts"] == 1:
        result["retry_max_attempts"] = 1
    retry_requested = any(key in values for key in _EXECUTION_RETRY_FIELDS)
    resources = {
        key: value for key, value in result.items()
        if key not in _EXECUTION_RETRY_FIELDS or key in raw or retry_requested
    }
    if _SUPERAGENT_MAX_WORKERS_KEY in values or _SUPERAGENT_MAX_WORKERS_KEY in raw:
        resources[_SUPERAGENT_MAX_WORKERS_KEY] = _validate_superagent_max_workers(
            values.get(_SUPERAGENT_MAX_WORKERS_KEY, raw.get(_SUPERAGENT_MAX_WORKERS_KEY)),
        )
    cfg["execution_resources"] = resources
    if retry_requested:
        settings = read_settings()
        settings = dict(settings) if isinstance(settings, dict) else {}
        retry = settings.get("retry")
        retry = dict(retry) if isinstance(retry, dict) else {}
        if "retry_max_attempts" in values:
            enabled = result["retry_max_attempts"] > 1
            if retry.get("enabled", True) != enabled:
                retry["enabled"] = enabled
        retry.update({
            "maxRetries": result["retry_max_attempts"] - 1,
            "baseDelayMs": round(result["retry_base_seconds"] * 1000),
            "maxAgentDelayMs": round(result["retry_max_seconds"] * 1000),
        })
        settings["retry"] = retry
        save_json(SETTINGS_FILE, settings)
    save_pix_config(cfg)
    return result


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path)) if path else ""


def get_project(path: str, cfg: dict | None = None) -> dict | None:
    cfg = cfg if cfg is not None else load_pix_config()
    return next((p for p in cfg["projects"] if _path_key(p.get("path", "")) == _path_key(path)), None)


def project_folders(project: dict) -> list[str]:
    """Legacy path-only records remain single-folder projects; path is a stable ID."""
    return list(project.get("folders") or [project["path"]])


def get_project_folders(path: str) -> list[str]:
    project = get_project(path)
    return project_folders(project) if project else [path]


def get_project_main_folder(path: str) -> str:
    project = get_project(path)
    if not project:
        return path
    folders = project_folders(project)
    main = project.get("main_folder") or folders[0]
    return main if main in folders else folders[0]


def project_folder_map(cfg: dict | None = None) -> dict[str, str]:
    """Map every root (and legacy identity) to its stable project key."""
    cfg = cfg if cfg is not None else load_pix_config()
    result = {}
    for project in cfg["projects"]:
        for folder in [project["path"], *project_folders(project)]:
            result.setdefault(_path_key(folder), project["path"])
    return result


def project_session_folder_map(cfg: dict | None = None) -> dict[str, str]:
    """Keep previous-root chats in their project after a root is removed, replaced, or moved on disk."""
    cfg = cfg if cfg is not None else load_pix_config()
    projects = [p for p in cfg["projects"] if p.get("path")]
    result = {}
    for project in projects:
        for folder in project.get("session_folders", []):
            result.setdefault(_path_key(folder), project["path"])
    # Current membership wins if a removed folder is later added to another project.
    result.update(project_folder_map({"projects": projects}))
    return result


def is_project_folder_missing(path: str | None) -> bool:
    """Return True if the project's main folder (or all of its folders) no longer exists on disk."""
    if not path or is_projectless(path):
        return False
    main_f = get_project_main_folder(path)
    return not Path(main_f).is_dir()


def relocate_project_folder(path: str, new_folder: str, old_folder: str | None = None) -> str:
    """Update a moved/missing project folder path while keeping all historical session folders grouped under the project."""
    resolved_new = str(Path(new_folder).resolve())
    if not Path(resolved_new).is_dir():
        raise ValueError(f"Folder does not exist: {new_folder}")
    cfg = load_pix_config()
    project = get_project(path, cfg)
    if project is None:
        raise ValueError("Project not found")
    cur_folders = project_folders(project)
    cur_main = get_project_main_folder(path)
    target_old = old_folder or (cur_main if not Path(cur_main).is_dir() else next((f for f in cur_folders if not Path(f).is_dir()), cur_main))
    target_old_key = _path_key(target_old)
    updated_folders: list[str] = []
    replaced = False
    for f in cur_folders:
        if _path_key(f) == target_old_key:
            if not any(_path_key(x) == _path_key(resolved_new) for x in updated_folders):
                updated_folders.append(resolved_new)
            replaced = True
        elif Path(f).is_dir() and not any(_path_key(x) == _path_key(f) for x in updated_folders):
            updated_folders.append(f)
    if not replaced and not any(_path_key(x) == _path_key(resolved_new) for x in updated_folders):
        updated_folders.append(resolved_new)
    new_main = resolved_new if (_path_key(cur_main) == target_old_key or not Path(cur_main).is_dir()) else cur_main
    set_project_folders(path, updated_folders, new_main)
    # 同步更新属于该旧目录的历史会话文件首行 header 中的 cwd, 防止 pi 因旧 cwd 不存在报错退出
    try:
        sess_root = PI_AGENT_DIR / "sessions"
        if sess_root.is_dir():
            old_keys = {target_old_key, _path_key(path)}
            for sf in sess_root.rglob("*.jsonl"):
                try:
                    with open(sf, "r", encoding="utf-8") as fh:
                        first_line = fh.readline()
                        if not first_line:
                            continue
                        hdr = json.loads(first_line)
                        if not isinstance(hdr, dict) or hdr.get("type") != "session":
                            continue
                        if _path_key(str(hdr.get("cwd") or "")) not in old_keys:
                            continue
                        rest_lines = fh.readlines()
                    hdr["cwd"] = resolved_new
                    with open(sf, "w", encoding="utf-8") as fh:
                        fh.write(json.dumps(hdr, ensure_ascii=False) + "\n")
                        fh.writelines(rest_lines)
                except Exception:
                    continue
    except Exception:
        pass
    return resolved_new


def set_project_folders(path: str, folders: list[str], main_folder: str) -> None:
    cfg = load_pix_config()
    project = get_project(path, cfg)
    if project is None:
        raise ValueError("Project not found")
    unique = {_path_key(str(Path(f).resolve())): str(Path(f).resolve()) for f in folders}
    main_key = _path_key(str(Path(main_folder).resolve()))
    if not unique or main_key not in unique:
        raise ValueError("Choose a main folder from the project folders")
    owners = project_folder_map(cfg)
    for key, folder in unique.items():
        if not Path(folder).is_dir():
            raise ValueError(f"Folder does not exist: {folder}")
        owner = owners.get(key)
        if owner and _path_key(owner) != _path_key(path):
            raise ValueError(f"Folder already belongs to another project: {folder}")
    history = project.get("session_folders", []) + project_folders(project) + list(unique.values())
    project["session_folders"] = list({_path_key(f): f for f in history}.values())
    project["folders"] = list(unique.values())
    project["main_folder"] = unique[main_key]
    save_pix_config(cfg)


def list_projects() -> list[dict]:
    return [p for p in load_pix_config()["projects"] if p.get("path")]


def add_project(path: str, name: str | None = None) -> None:
    path = str(Path(path).resolve())
    cfg = load_pix_config()
    if _path_key(path) in project_folder_map(cfg):
        return
    cfg["projects"].append(
        {"name": name or Path(path).name, "path": path, "added_at": path and __import__("time").time()}
    )
    save_pix_config(cfg)



def is_superagent(path: str | None) -> bool:
    """SuperAgent 工程: Router 前台 + 多 Worker 跨会话编排模式。

    同时支持虚拟键 SUPERAGENT_KEY 与用户创建的名为 SuperAgent 的工程目录。
    """
    if not path:
        return False
    s = str(path).strip()
    if s == SUPERAGENT_KEY:
        return True
    name = Path(s).name.lower().replace("-", "").replace("_", "").replace(" ", "")
    return name == "superagent"


def is_virtual_project(path: str | None) -> bool:
    """虚拟工程键 (非真实磁盘目录): __superagent__ 等。启动 pi 进程时需回退真实目录。"""
    return bool(path) and str(path).strip() == SUPERAGENT_KEY


def get_superagent_session_norm_set() -> set[str]:
    """返回所有由 SuperAgent 工程生成的会话文件规范化路径集合。"""
    raw = load_pix_config().get("superagent_sessions") or []
    return {os.path.normcase(os.path.normpath(str(x))) for x in raw if x}


def get_superagent_session_owners() -> dict[str, str]:
    """会话文件规范化路径 → 负责该会话的 SuperAgent 工程键。"""
    return {
        _norm_path(file): owner
        for file, owner in (load_pix_config().get("superagent_session_owners") or {}).items()
        if file and is_superagent(owner)
    }


def mark_superagent_session(file_path: str | None, owner: str = "") -> None:
    """标记 SuperAgent 会话并保留其所属代理, 不把目标工作目录当作代理身份。"""
    if not file_path or str(file_path).startswith("__live__:"):
        return
    norm = os.path.normcase(os.path.normpath(str(file_path)))
    cfg = load_pix_config()
    cur = list(cfg.get("superagent_sessions") or [])
    norms = {os.path.normcase(os.path.normpath(str(x))) for x in cur if x}
    owners = get_superagent_session_owners()
    owner = owner if is_superagent(owner) else owners.get(norm, SUPERAGENT_KEY)
    if norm not in norms or owners.get(norm) != owner:
        if norm not in norms:
            cur.append(str(file_path))
        cfg["superagent_sessions"] = cur[-500:]
        owners[norm] = owner
        kept = {_norm_path(file) for file in cfg["superagent_sessions"]}
        cfg["superagent_session_owners"] = {file: key for file, key in owners.items() if file in kept}
        save_pix_config(cfg)


def is_superagent_session(file_path: str | None) -> bool:
    """判断会话文件是否由 SuperAgent 工程生成。"""
    if not file_path:
        return False
    s = str(file_path).strip()
    if s.startswith(f"__live__:{SUPERAGENT_KEY}"):
        return True
    norm = os.path.normcase(os.path.normpath(s))
    return norm in get_superagent_session_norm_set()


def remove_project(path: str) -> None:
    cfg = load_pix_config()
    cfg["projects"] = [p for p in cfg["projects"] if p["path"] != path]
    if cfg.get("active_project") == path:
        cfg["active_project"] = None
    save_pix_config(cfg)


def is_projectless(path: str | None) -> bool:
    if not path:
        return True
    s = str(path).strip()
    if not s or s == PROJECTLESS_KEY:
        return True
    try:
        p_norm = os.path.normcase(os.path.normpath(s))
        def_norm = os.path.normcase(os.path.normpath(str(DEFAULT_PROJECTLESS_DIR)))
        if p_norm == def_norm:
            return True
        custom = load_pix_config().get("projectless_dir")
        if custom and p_norm == os.path.normcase(os.path.normpath(str(custom))):
            return True
    except Exception:
        pass
    return False


def get_projectless_dir() -> Path:
    cfg = load_pix_config()
    custom = cfg.get("projectless_dir")
    d = Path(custom) if custom else DEFAULT_PROJECTLESS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_active_project() -> str | None:
    cfg = load_pix_config()
    path = cfg.get("active_project")
    if path == PROJECTLESS_KEY:
        return PROJECTLESS_KEY
    project = get_project(path, cfg) if path else None
    return path if project else PROJECTLESS_KEY


def set_active_project(path: str | None) -> None:
    cfg = load_pix_config()
    if cfg.get("active_project") == path:
        return
    cfg["active_project"] = path
    save_pix_config(cfg)


# ---------------------------------------------------------------- 按工程记忆模型


def get_project_model(path: str) -> dict | None:
    """返回该工程上次使用的模型 {"provider", "id"}, 未记录过则 None。"""
    if not path:
        return None
    cfg = load_pix_config()
    mbp = cfg.get("model_by_project") or {}
    if str(path) in mbp:
        return mbp[str(path)]
    pkey = _path_key(path)
    for k, v in mbp.items():
        if _path_key(k) == pkey:
            return v
    return None


def disable_model_thinking(provider: str, model_id: str) -> bool:
    """为某个模型关闭思考模式(写 models.json), 使其请求不再携带任何思考参数。

    用于不支持 thinking/reasoning_effort 的端点/模型(如部分腾讯云 MaaS 模型),
    遇到 400 类思考参数错误时自动降级。返回是否成功修改。
    """
    if not provider or not model_id:
        return False
    cfg = load_json(MODELS_FILE, {})
    prov = (cfg.get("providers") or {}).get(provider)
    if not isinstance(prov, dict):
        return False
    for model in prov.get("models") or []:
        if not isinstance(model, dict) or model.get("id") != model_id:
            continue
        changed = False
        if model.get("reasoning") is not False:
            model["reasoning"] = False
            changed = True
        compat = model.get("compat")
        compat = dict(compat) if isinstance(compat, dict) else {}
        if compat.get("supportsReasoningEffort") is not False:
            compat["supportsReasoningEffort"] = False
            model["compat"] = compat
            changed = True
        model.pop("thinkingLevelMap", None)
        if changed:
            save_json(MODELS_FILE, cfg)
        return True
    return False


def set_project_model(path: str, provider: str, model_id: str) -> None:
    if not path or not provider or not model_id:
        return
    cfg = load_pix_config()
    mbp = cfg.setdefault("model_by_project", {})
    pkey = _path_key(path)
    for k in list(mbp.keys()):
        if _path_key(k) == pkey and k != str(path):
            del mbp[k]
    mbp[str(path)] = {"provider": provider, "id": model_id}
    save_pix_config(cfg)


# ---------------------------------------------------------------- 会话名字映射
# 当前会话改名走 pi 的 set_session_name(持久化 session_info);
# 非当前会话改名存 pix 映射, 列表展示时优先级: pix 映射 > 文件内 session_info。


def get_session_name(file_path: str) -> str | None:
    names = load_pix_config().get("session_names") or {}
    s = str(file_path)
    if s in names:
        return names[s]
    norm = os.path.normcase(os.path.normpath(s))
    for k, v in names.items():
        if os.path.normcase(os.path.normpath(k)) == norm:
            return v
    return None


def is_session_name_manual(file_path: str) -> bool:
    """Legacy saved names are custom; only explicitly tracked automatic names may change."""
    name = get_session_name(file_path)
    if not name:
        return False
    norm = _norm_path(file_path)
    automatic = load_pix_config().get("session_auto_titles") or {}
    return not any(_norm_path(k) == norm and v == name for k, v in automatic.items())


def set_session_name(file_path: str, name: str, *, automatic: bool = False) -> None:
    cfg = load_pix_config()
    norm = _norm_path(file_path)
    for key in ("session_names", "session_auto_titles"):
        mapping = cfg.setdefault(key, {})
        for path in list(mapping):
            if _norm_path(path) == norm:
                del mapping[path]
    cfg["session_names"][str(file_path)] = name
    if automatic:
        cfg["session_auto_titles"][str(file_path)] = name
    save_pix_config(cfg)


def forget_session_name(file_path: str) -> None:
    cfg = load_pix_config()
    norm = _norm_path(file_path)
    changed = False
    for key in ("session_names", "session_auto_titles"):
        mapping = cfg.get(key) or {}
        for path in list(mapping):
            if _norm_path(path) == norm:
                del mapping[path]
                changed = True
    if changed:
        save_pix_config(cfg)


# ---------------------------------------------------------------- 本地单价表
# pi 模型目录未收录的模型(如部分国产/接入点模型)花费恒为 $0;
# 用户按官方定价页填单价(美元/百万 token), pix 用官方公式本地估算。
# 表结构: {"模型ID 或 provider/模型ID": {"input": x, "output": y,
#         "cacheRead": z, "cacheWrite": w}}


def get_price_table() -> dict:
    return load_pix_config().get("price_by_model") or {}


def set_price_table(table: dict) -> None:
    cfg = load_pix_config()
    cfg["price_by_model"] = table
    save_pix_config(cfg)


def get_price_currency() -> str:
    return load_pix_config().get("price_currency") or "$"


def set_price_currency(symbol: str) -> None:
    cfg = load_pix_config()
    cfg["price_currency"] = (symbol or "$").strip() or "$"
    save_pix_config(cfg)


# ---------------------------------------------------------------- 自定义接入点 (models.json)
# pi 官方机制: providers.<id> = {baseUrl, api, apiKey, models: [{id, name?, ...}]}
# 可新增兼容端点(中转/私有部署), 也可覆盖内置 provider 的 baseUrl。
# pix 只管理 baseUrl/api/apiKey/models 四个字段, 其余字段(如 compatibility)保留。

def load_custom_providers() -> dict:
    """读取 models.json 的 providers 段。"""
    data = load_json(MODELS_FILE, {})
    providers = data.get("providers") if isinstance(data, dict) else None
    return providers if isinstance(providers, dict) else {}


def save_custom_providers(providers: dict) -> None:
    """整体写回 providers 段, 保留 models.json 其它顶层键。"""
    data = load_json(MODELS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    data["providers"] = providers
    save_json(MODELS_FILE, data)


# ---------------------------------------------------------------- Provider 一键接入

# 已知「自定义协议接入点」模板: 在登录密钥中保存密钥时自动写入 models.json, 免手动编辑。
# 同一厂商多把密钥的正解 = 每个 Provider 条目一把 key(如 tencent-tokenplan / tencent-hy)。
PROVIDER_SETUP: dict[str, dict] = {
    "tencent-tokenplan": {
        "baseUrl": "https://api.lkeap.cloud.tencent.com/plan/v3",
        "api": "openai-completions",
        "models": [
            {"id": "hy4-preview", "name": "腾讯混元 Hy4 Preview"},
            {"id": "hy3", "name": "腾讯混元 Hy3"},
        ],
    },
    "tencent-hy": {
        "baseUrl": "https://api.lkeap.cloud.tencent.com/v1",
        "api": "openai-completions",
        "models": [
            {"id": "hunyuan-turbos-latest", "name": "混元 Turbo S"},
            {"id": "hunyuan-t1-latest", "name": "混元 T1"},
            {"id": "deepseek-v3", "name": "DeepSeek V3"},
        ],
    },
    "agent-plan": {
        "baseUrl": "https://ark.cn-beijing.volces.com/api/plan/v3",
        "api": "openai-completions",
        "models": [{"id": "ark-code-latest"}],
    },
    "qwen-token-plan": {
        "baseUrl": "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "api": "openai-completions",
        "models": [{"id": "qwen3.8-max", "name": "通义千问 3.8 Max"}],
    },
}


def ensure_provider_setup(pid: str, api_key: str | None = None) -> bool:
    """为已知自定义 Provider 自动写入/同步 models.json 接入配置。

    - 条目缺失 → 按 PROVIDER_SETUP 模板创建(带 apiKey)
    - 条目已存在 → 仅同步 apiKey(不碰用户自定义的 models 列表)
    返回 models.json 是否发生变更。内置 Provider(anthropic/openai 等)无需接入配置。
    """
    tpl = PROVIDER_SETUP.get(pid)
    if tpl is None:
        # 免费模型中心目录(懒加载, 避免循环导入)
        try:
            import ext_store
            tpl = next((f["setup"] for f in ext_store.FREE_PROVIDER_CATALOG
                        if f["id"] == pid), None)
        except Exception:
            tpl = None
    if tpl is None:
        return False
    providers = load_custom_providers()
    entry = providers.get(pid)
    if not isinstance(entry, dict):
        entry = {"baseUrl": tpl["baseUrl"], "api": tpl["api"],
                 "models": [dict(m) for m in tpl["models"]]}
        changed = True
    else:
        changed = False
    if api_key and entry.get("apiKey") != api_key:
        entry["apiKey"] = api_key
        changed = True
    if changed:
        providers[pid] = entry
        save_custom_providers(providers)
    return changed


def legacy_tencent_key() -> str | None:
    """旧版迁移检测: anthropic 名下的腾讯云 TokenPlan 密钥(sk-tp- 前缀)。

    已迁移到 tencent-hy(两处 key 相同)时返回 None —— 不再提示重复迁移。
    """
    auth = read_auth()
    key = (auth.get("anthropic") or {}).get("key", "") or ""
    if not key.startswith("sk-tp-"):
        return None
    hy = (auth.get("tencent-hy") or {}).get("key", "")
    return None if key == hy else key


_LAST_FETCHED_MODELS_META: dict[str, dict] = {}

_NON_CHAT_MODEL_KEYWORDS = (
    "embedding",
    "imagen",
    "veo ",
    "veo-",
    "lyria",
    "tts",
    "whisper",
    "moderation",
    "rerank",
    "bge-",
    "attributed question answering",
    "live translate",
)


def normalize_base_url(base_url: str) -> str:
    """规范化用户输入的 Base URL: 剥离误粘贴的 `/chat/completions`, `/responses`, `/messages`, `/models` 后缀,
    若仅为根域名 `https://host` 则自动补齐 `/v1`。
    """
    from urllib.parse import urlsplit

    s = (base_url or "").strip().rstrip("/")
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    for suf in ("/chat/completions", "/responses", "/messages", "/models"):
        if s.lower().endswith(suf):
            s = s[: -len(suf)].rstrip("/")
    try:
        sp = urlsplit(s)
        if sp.netloc and (not sp.path or sp.path == "/"):
            s = f"{sp.scheme}://{sp.netloc}/v1"
    except Exception:
        pass
    return s


def _open_url_with_system_proxy(req, timeout: float = 15.0):
    """兼容 Windows 系统代理设置的 urlopen 封装 (避免直连超时或 Python 默认 User-Agent 被 Cloudflare/WAF 403 拦截)。"""
    import urllib.request

    proxies: dict[str, str] = {}
    env_p = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if env_p:
        proxies = {"http": env_p, "https": env_p}
    elif os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
                enabled, _ = winreg.QueryValueEx(k, "ProxyEnable")
                server, _ = winreg.QueryValueEx(k, "ProxyServer")
                if enabled and server:
                    srv = str(server).strip()
                    if "://" not in srv:
                        srv = f"http://{srv}"
                    proxies = {"http": srv, "https": srv}
        except Exception:
            pass
    if proxies:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


# 已知模型家族的 (contextWindow, maxTokens) 兑底值 (来自 pi 内置目录实测值)。
# enrich_model_dict 在端点未报告窗口时使用, 避免把 1M 模型当 128K。
def _family_window_fallback(low: str) -> tuple[int, int] | None:
    if "glm-5" in low:
        if any(v in low for v in ("glm-5.2", "glm-5.3", "glm-5-2", "glm-5-3", "glm-5.4", "glm-5-4")):
            return 1_000_000, 131_072
        return 202_752, 128_000  # glm-5 / glm-5.1
    if "deepseek-v4" in low:
        return 1_000_000, 384_000
    if "deepseek" in low:
        return 131_072, 65_536
    if "qwen3" in low:
        return 1_000_000, 131_072
    if "kimi-k2.6" in low or "kimi-k2-6" in low or "kimi-k2.7" in low or "kimi-k2-7" in low or "kimi-k3" in low:
        return 262_144, 262_144
    if "kimi" in low:
        return 262_144, 98_304
    if "minimax" in low:
        return 196_608, 32_768
    if "hy4" in low or "hy3" in low:
        return 262_144, 32_768
    return None


def is_chatgpt_codex_model(provider: str, model_id: str, api: str | None = None) -> bool:
    """The ChatGPT/Codex connection, not the direct OpenAI API or gateways."""
    mid = model_id.lower()
    return (provider == "openai-codex" and api in (None, "openai-codex-responses")
            and mid.startswith("gpt-") and "0" <= mid[4:5] <= "9")


def _supports_legacy_max(model_id: str) -> bool:
    mid = model_id.rsplit("/", 1)[-1].lower()
    compact = mid.replace("-", "").replace("_", "").replace(" ", "")
    return compact in {"gpt6.1sol", "gpt6.1terra"}


def _repair_legacy_ultra_mapping(model: dict, replacement: str | None = None) -> bool:
    levels = model.get("thinkingLevelMap")
    if not isinstance(levels, dict) or ("ultra" not in levels and "ultra" not in levels.values()):
        return False
    model["thinkingLevelMap"] = {
        key: replacement if value == "ultra" else value
        for key, value in levels.items() if key != "ultra"
    }
    return True


def ensure_ultra_thinking(model: dict, provider: str = "", provider_api: str | None = None) -> bool:
    """Keep legacy compatibility outside ChatGPT; never synthesize its max level."""
    mid = str(model.get("id") or "")
    if is_chatgpt_codex_model(provider, mid, model.get("api") or provider_api):
        return _repair_legacy_ultra_mapping(model)
    if not _supports_legacy_max(mid) or model.get("reasoning") is False:
        return False
    changed = model.get("reasoning") is not True
    model["reasoning"] = True
    levels = model.get("thinkingLevelMap")
    levels = dict(levels) if isinstance(levels, dict) else {}
    if levels.get("max") in (None, "ultra"):
        levels["max"] = "max"
        model["thinkingLevelMap"] = levels
        changed = True
    return changed


def enrich_model_dict(
    provider: str, raw_item: str | dict, existing: dict | None = None, *, provider_api: str | None = None,
) -> dict:
    """为写入 `models.json` 的模型条目自动补齐 `reasoning`, `input` (text/image), `contextWindow`, `maxTokens`, `thinkingLevelMap`,
    确保自定义 API Key 加载的模型在 pi 中原生拥有完整的思考深度切换与图片/多模态输入能力!
    """
    base: dict = dict(existing) if isinstance(existing, dict) else {}
    raw_d: dict = raw_item if isinstance(raw_item, dict) else {}
    raw_id_str = str(raw_d.get("id") if isinstance(raw_item, dict) else raw_item).strip()
    if "|" in raw_id_str and not isinstance(raw_item, dict):
        mid, mname = [x.strip() for x in raw_id_str.split("|", 1)]
    else:
        mid = raw_id_str
        mname = str(raw_d.get("name") or base.get("name") or mid).strip()

    base["id"] = mid
    if mname:
        base["name"] = mname

    low = mid.lower()
    prov_info = {}
    try:
        stored = (read_models().get("providers") or {}).get(provider)
        if isinstance(stored, dict):
            prov_info = stored
    except Exception:
        pass
    api = base.get("api") or raw_d.get("api") or provider_api or prov_info.get("api")
    thinking_spec: dict = {}
    try:
        import thinking_catalog

        thinking_spec = thinking_catalog.resolve_model_thinking_spec(provider, mid, raw_d or None, api=api)
    except Exception:
        thinking_spec = {}

    try:
        import model_capabilities

        caps = model_capabilities.get_model_capabilities(provider, mid, raw_d or base)
        has_img = bool(caps.get("image", True))
    except Exception:
        has_img = not any(x in low for x in ("deepseek-r1", "deepseek-v3", "deepseek-v4-pro", "qwen-coder", "codestral"))

    if "input" not in base:
        if isinstance(thinking_spec.get("input"), list) and thinking_spec["input"]:
            base["input"] = list(thinking_spec["input"])
        else:
            base["input"] = ["text", "image"] if has_img else ["text"]

    is_reasoning = _supports_legacy_max(mid) or any(
        k in low
        for k in (
            "gpt-5", "gpt-6", "o1", "o3", "o4", "codex", "gemini", "argon",
            "gemma 4", "gemma-4", "deep research", "antigravity", "thinking",
            "claude-3-7", "claude-3.7", "claude-sonnet-4", "claude-opus-4", "claude-haiku-4", "claude-4",
            "deepseek-r1", "deepseek-v3.2", "deepseek-v4", "reasoner",
            "qwen3", "qwq", "glm-4.5", "glm-5", "kimi", "minimax",
            "grok-3", "grok-4", "doubao", "hy4", "hy3", "hunyuan-t1", "ark-code",
            "step", "seed",
        )
    )
    if "reasoning" not in base:
        if isinstance(thinking_spec.get("reasoning"), bool):
            base["reasoning"] = thinking_spec["reasoning"]
        else:
            base["reasoning"] = is_reasoning
    try:
        import thinking_catalog as _tc
        _is_legacy_map = _tc.is_legacy_blanket_map(base.get("thinkingLevelMap"))
    except Exception:
        _is_legacy_map = False
    if base.get("reasoning") and ("thinkingLevelMap" not in base or _is_legacy_map):
        resolved_map = thinking_spec.get("thinkingLevelMap")
        if isinstance(resolved_map, dict) and resolved_map:
            base["thinkingLevelMap"] = dict(resolved_map)
        else:
            try:
                import thinking_catalog as _tc
                base["thinkingLevelMap"] = _tc.infer_family_thinking_map(mid)
            except Exception:
                base["thinkingLevelMap"] = {
                    "off": None, "minimal": None, "low": "low",
                    "medium": "medium", "high": "high", "xhigh": None, "max": None,
                }
    ensure_ultra_thinking(base, provider, api)
    if isinstance(raw_d.get("compat"), dict) and "compat" not in base:
        base["compat"] = dict(raw_d["compat"])
    base_url = str(prov_info.get("baseUrl") or "").lower()
    is_official_zai = ("zai" in provider.lower() or "zhipu" in provider.lower()
                       or "bigmodel" in provider.lower()
                       or "api.z.ai" in base_url or "bigmodel.cn" in base_url)
    if "glm" in low and not is_official_zai:
        # GLM 家族在第三方端点的兼容 (腾讯 LKEAP / SiliconFlow 等实测):
        # 1) 拒绝 OpenAI 风格 reasoning_effort, 也拒绝 zai 风格 thinking:{type:"disabled"};
        #    但接受 qwen 风格 enable_thinking。
        # 2) 部分端点 (如 SiliconFlow) 的 GLM 模板拒绝 developer 角色 (400 code 20015),
        #    强制回退 system 角色。
        # 官方 z.ai / bigmodel.cn 由 pi 原生 detectCompat 处理 (zai 格式), 不覆盖。
        compat = base.setdefault("compat", {})
        compat.setdefault("thinkingFormat", "qwen")
        compat.setdefault("supportsReasoningEffort", False)
        compat.setdefault("supportsDeveloperRole", False)
    if "siliconflow" in provider.lower() or "siliconflow" in base_url:
        # SiliconFlow 按模型模板严格校验角色: developer 普遍被拒, 全线回退 system。
        compat = base.setdefault("compat", {})
        compat.setdefault("supportsDeveloperRole", False)

    if "contextWindow" not in base:
        cw = (
            raw_d.get("context_length")
            or raw_d.get("contextWindow")
            or raw_d.get("max_input_tokens")
        )
        if isinstance(cw, (int, float)) and cw >= 4096:
            base["contextWindow"] = int(cw)
        elif "gemini" in low or "argon" in low:
            base["contextWindow"] = 1_000_000
        elif "gpt-6" in low:
            base["contextWindow"] = 872_000
        elif "gpt-5" in low or "codex" in low:
            base["contextWindow"] = 272_000
        elif "claude" in low:
            base["contextWindow"] = 200_000
        else:
            fam = _family_window_fallback(low)
            if fam is not None:
                base["contextWindow"], base["maxTokens"] = fam
            elif isinstance(thinking_spec.get("contextWindow"), (int, float)) and thinking_spec["contextWindow"] >= 4096:
                base["contextWindow"] = int(thinking_spec["contextWindow"])
            else:
                base["contextWindow"] = 128_000

    if "maxTokens" not in base:
        mt = (
            raw_d.get("max_completion_tokens")
            or raw_d.get("maxTokens")
            or raw_d.get("max_output_tokens")
            or thinking_spec.get("maxTokens")
        )
        if isinstance(mt, (int, float)) and mt >= 1024:
            base["maxTokens"] = int(mt)
        elif "gpt-5" in low or "gpt-6" in low or "o3" in low or "o4" in low:
            base["maxTokens"] = 128_000
        else:
            base["maxTokens"] = 64_000

    return base


def fetch_openai_models(base_url: str, api_key: str, timeout: float = 15.0) -> tuple[bool, list[str], str]:
    """拉取 OpenAI / Responses / Anthropic 兼容端点的可用模型列表 (GET {base}/models)。

    自动携带 `User-Agent: pix/1.0` 与系统代理, 并在 404 时自动尝试 `/v1/models`, 同时过滤非对话模型 (Embedding/TTS/Imagen/Veo)。
    返回 `(ok, [model_id], err)`。
    """
    import urllib.request

    norm_base = normalize_base_url(base_url)
    if not norm_base:
        return False, [], "Base URL 不能为空"

    candidate_urls = [norm_base.rstrip("/") + "/models"]
    raw_clean = base_url.strip().rstrip("/")
    if not norm_base.endswith("/v1") and (norm_base + "/v1/models") not in candidate_urls:
        candidate_urls.append(norm_base.rstrip("/") + "/v1/models")
    if raw_clean and (raw_clean + "/models") not in candidate_urls:
        candidate_urls.append(raw_clean + "/models")

    headers = {
        "User-Agent": "pix/1.0",
        "Accept": "application/json",
    }
    data = None
    last_err = ""
    for url in candidate_urls:
        req = urllib.request.Request(url, headers=headers)
        if api_key:
            # Never forward provider credentials to a redirect target.
            req.add_unredirected_header("Authorization", f"Bearer {api_key}")
            req.add_unredirected_header("x-api-key", api_key)
        try:
            with _open_url_with_system_proxy(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
                break
        except Exception as e:
            detail = ""
            if hasattr(e, "read"):
                try:
                    detail = e.read().decode("utf-8", "replace")[:160]
                except Exception:
                    pass
            last_err = f"{type(e).__name__}: {e} {detail}".strip()

    if data is None:
        return False, [], last_err or "请求失败"

    raw_list = data
    if isinstance(data, dict):
        raw_list = data.get("data")
        if not isinstance(raw_list, list):
            raw_list = data.get("models")
    if not isinstance(raw_list, list):
        return False, [], "接入点未返回有效的模型目录，请检查 Base URL 和 API Key"

    ids: list[str] = []
    all_ids: list[str] = []
    for m in raw_list:
        if isinstance(m, dict) and m.get("id"):
            mid = str(m["id"]).strip()
            if not mid:
                continue
            _LAST_FETCHED_MODELS_META[mid] = m
            all_ids.append(mid)
            low_id = mid.lower()
            if not any(kw in low_id for kw in _NON_CHAT_MODEL_KEYWORDS):
                ids.append(mid)
        elif isinstance(m, str) and m.strip():
            mid = m.strip()
            all_ids.append(mid)
            ids.append(mid)

    final_ids = ids if ids else all_ids
    return True, final_ids, ""


def sync_provider_models(
    pid: str,
    ids: list[str],
    base_url: str = "",
    api_key: str = "",
    api_type: str = "",
    *,
    force_refresh_thinking: bool = False,
) -> tuple[bool, int, int]:
    """把端点返回的模型 id 合并进 `models.json` 条目 (若条目尚未创建则自动初始化, 并补齐多模态与思考能力元数据)。

    返回 `(是否变更, 端点模型总数, 新增数)`。
    """
    providers = load_custom_providers()
    entry = providers.get(pid)
    changed = False
    if not isinstance(entry, dict):
        tpl = PROVIDER_SETUP.get(pid) or {}
        def_burl, def_api = DEFAULT_PROVIDER_BASE_URLS.get(pid, ("", "openai-completions"))
        eff_burl = normalize_base_url(base_url or str(tpl.get("baseUrl") or def_burl))
        eff_api = api_type or str(tpl.get("api") or ("openai-responses" if "cpa." in eff_burl.lower() else def_api))
        entry = {
            "baseUrl": eff_burl,
            "api": eff_api,
            "models": [dict(m) for m in (tpl.get("models") or [])],
        }
        changed = True

    if base_url:
        nb = normalize_base_url(base_url)
        if nb and entry.get("baseUrl") != nb:
            entry["baseUrl"] = nb
            changed = True
    if api_type and api_type in ("openai-completions", "openai-responses", "anthropic-messages"):
        if entry.get("api") != api_type:
            entry["api"] = api_type
            changed = True
    eff_key = api_key or str((read_auth().get(pid) or {}).get("key") or "")
    if eff_key and entry.get("apiKey") != eff_key:
        entry["apiKey"] = eff_key
        changed = True

    models = [dict(m) for m in (entry.get("models") or []) if isinstance(m, dict)]
    try:
        import thinking_catalog as _tc
    except Exception:
        _tc = None
    for i, em in enumerate(models):
        em_id = str(em.get("id") or "").strip()
        if not em_id:
            continue
        raw_meta = _LAST_FETCHED_MODELS_META.get(em_id, em_id)
        if force_refresh_thinking and _tc is not None:
            meta = raw_meta if isinstance(raw_meta, dict) else {}
            api = em.get("api") or meta.get("api") or entry.get("api")
            spec = _tc.resolve_model_thinking_spec(pid, em_id, meta, api=api)
            if spec.get("source") in ("remote_meta", "local_pi", "online_catalog"):
                updated_em = dict(em)
                if isinstance(spec.get("reasoning"), bool):
                    updated_em["reasoning"] = spec["reasoning"]
                if updated_em.get("reasoning"):
                    if isinstance(spec.get("thinkingLevelMap"), dict) and spec["thinkingLevelMap"]:
                        updated_em["thinkingLevelMap"] = dict(spec["thinkingLevelMap"])
                else:
                    updated_em.pop("thinkingLevelMap", None)
                ensure_ultra_thinking(updated_em, pid, api)
                if updated_em != em:
                    models[i] = updated_em
                    changed = True
                continue
        needs_enrich = (
            "reasoning" not in em
            or (em.get("reasoning") and (
                "thinkingLevelMap" not in em
                or (_tc is not None and _tc.is_legacy_blanket_map(em.get("thinkingLevelMap")))
            ))
        )
        if needs_enrich:
            enriched_em = enrich_model_dict(pid, raw_meta, existing=em, provider_api=entry.get("api"))
            if enriched_em != em:
                models[i] = enriched_em
                changed = True
    have = {str(m.get("id")) for m in models}
    added = 0
    for mid in ids:
        mid_s = str(mid).strip()
        if mid_s and mid_s not in have:
            raw_meta = _LAST_FETCHED_MODELS_META.get(mid_s, mid_s)
            models.append(enrich_model_dict(pid, raw_meta, provider_api=entry.get("api")))
            have.add(mid_s)
            added += 1
            changed = True
    save_provider_fetched_catalog(pid, [str(m.get("id")) for m in models if isinstance(m, dict) and m.get("id")])
    if not changed:
        return False, len(models), 0
    entry["models"] = models
    providers[pid] = entry
    save_custom_providers(providers)
    return True, len(models), added


def refresh_legacy_custom_thinking_maps(*, include_authoritative: bool = False) -> int:
    """Upgrade custom-provider models in models.json that still carry legacy blanket/migrated thinkingLevelMaps."""
    try:
        import thinking_catalog
    except Exception:
        return 0
    providers = load_custom_providers()
    updated = 0
    changed_any = False
    for pid, entry in list(providers.items()):
        if not isinstance(entry, dict) or not isinstance(entry.get("models"), list):
            continue
        models = [dict(m) for m in entry["models"] if isinstance(m, dict)]
        prov_changed = False
        for i, m in enumerate(models):
            mid = str(m.get("id") or "").strip()
            if not mid:
                continue
            cur_tmap = m.get("thinkingLevelMap")
            is_codex_minimal_artifact = isinstance(cur_tmap, dict) and cur_tmap.get("minimal") == "low"
            if include_authoritative or is_codex_minimal_artifact:
                spec = thinking_catalog.resolve_model_thinking_spec(pid, mid, api=m.get("api") or entry.get("api"))
                if spec.get("source") in ("local_pi", "online_catalog"):
                    cand = dict(m)
                    if isinstance(spec.get("reasoning"), bool):
                        cand["reasoning"] = spec["reasoning"]
                    if cand.get("reasoning") and isinstance(spec.get("thinkingLevelMap"), dict):
                        cand["thinkingLevelMap"] = dict(spec["thinkingLevelMap"])
                    elif not cand.get("reasoning"):
                        cand.pop("thinkingLevelMap", None)
                    ensure_ultra_thinking(cand, pid, entry.get("api"))
                    if cand != m:
                        models[i] = cand
                        prov_changed = True
                        updated += 1
                    continue
            if not m.get("reasoning"):
                continue
            if "thinkingLevelMap" not in m or thinking_catalog.is_legacy_blanket_map(cur_tmap):
                enriched = enrich_model_dict(pid, mid, existing=m, provider_api=entry.get("api"))
                if enriched != m:
                    models[i] = enriched
                    prov_changed = True
                    updated += 1
        if prov_changed:
            entry = dict(entry)
            entry["models"] = models
            providers[pid] = entry
            changed_any = True
    if changed_any:
        save_custom_providers(providers)
    return updated


def get_disabled_models() -> set[tuple[str, str]]:
    """返回用户在 Pix 中勾选禁用的模型集合 `{(provider, model_id), ...}`。"""
    cfg = load_pix_config()
    raw = cfg.get("disabled_models")
    if not isinstance(raw, list):
        return set()
    out: set[tuple[str, str]] = set()
    for item in raw:
        s = str(item or "").strip()
        if "/" in s:
            p, m = s.split("/", 1)
            if p.strip() and m.strip():
                out.add((p.strip(), m.strip()))
    return out


def is_model_disabled(provider: str, model_id: str) -> bool:
    """判断指定的 `(provider, model_id)` 是否已被用户禁用。"""
    p = (provider or "").strip()
    m = (model_id or "").strip()
    if not p or not m:
        return False
    return (p, m) in get_disabled_models()


def set_models_enabled_batch(changes: dict[tuple[str, str], bool]) -> None:
    """批量更新模型的启用/禁用状态: `changes[(provider, model_id)] = True (启用) | False (禁用)`。"""
    cur = get_disabled_models()
    for (prov, mid), enabled in (changes or {}).items():
        p = (prov or "").strip()
        m = (mid or "").strip()
        if not p or not m:
            continue
        if enabled:
            cur.discard((p, m))
        else:
            cur.add((p, m))
    cfg = load_pix_config()
    cfg["disabled_models"] = sorted(f"{p}/{m}" for p, m in cur)
    save_pix_config(cfg)


def get_ignore_models_enabled() -> bool:
    """是否开启「忽略模型」功能 (开启时 get_ignored_models() 中的模型将在选择模型菜单中隐藏)。"""
    return bool(load_pix_config().get("ignore_models_enabled", False))


def set_ignore_models_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["ignore_models_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_ignored_models() -> set[tuple[str, str]]:
    """返回用户选中的忽略模型集合 `{(provider, model_id), ...}`。"""
    cfg = load_pix_config()
    raw = cfg.get("ignored_models")
    if not isinstance(raw, list):
        return set()
    out: set[tuple[str, str]] = set()
    for item in raw:
        s = str(item or "").strip()
        if "/" in s:
            p, m = s.split("/", 1)
            if p.strip() and m.strip():
                out.add((p.strip(), m.strip()))
    return out


def set_ignored_models(ignored: set[tuple[str, str]] | list[tuple[str, str]]) -> None:
    """保存用户选中的忽略模型集合。"""
    clean: set[tuple[str, str]] = set()
    for prov, mid in (ignored or []):
        p = str(prov or "").strip()
        m = str(mid or "").strip()
        if p and m:
            clean.add((p, m))
    cfg = load_pix_config()
    cfg["ignored_models"] = sorted(f"{p}/{m}" for p, m in clean)
    save_pix_config(cfg)


def save_provider_fetched_catalog(provider: str, model_ids: list[str]) -> None:
    """持久化记录某 Provider 从接口拉取或配置过的全量模型 ID 列表, 以便用户禁用部分模型后仍可随时在勾选面板中重新启用。"""
    pid = (provider or "").strip()
    if not pid or not model_ids:
        return
    cfg = load_pix_config()
    cat = cfg.get("provider_fetched_catalog")
    if not isinstance(cat, dict):
        cat = {}
    existing = [str(x).strip() for x in (cat.get(pid) or []) if str(x).strip()]
    seen = set(existing)
    for m in model_ids:
        ms = str(m or "").strip()
        if ms and ms not in seen:
            seen.add(ms)
            existing.append(ms)
    cat[pid] = existing
    cfg["provider_fetched_catalog"] = cat
    save_pix_config(cfg)


def get_provider_known_models(provider: str) -> list[str]:
    """获取某 Provider 已知的全部模型 ID (合并 models.json + 历史拉取缓存 + 内置模板, 保持顺序去重)。"""
    pid = (provider or "").strip()
    if not pid:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _add(mid_raw: str) -> None:
        ms = (mid_raw or "").strip()
        if ms and ms not in seen:
            seen.add(ms)
            out.append(ms)

    custom_provs = load_custom_providers()
    pcfg = custom_provs.get(pid) if isinstance(custom_provs, dict) else None
    if isinstance(pcfg, dict):
        for m in (pcfg.get("models") or []):
            if isinstance(m, dict) and m.get("id"):
                _add(str(m["id"]))
    cfg = load_pix_config()
    cat = cfg.get("provider_fetched_catalog")
    if isinstance(cat, dict):
        for m in (cat.get(pid) or []):
            _add(str(m))
    tpl = PROVIDER_SETUP.get(pid)
    if isinstance(tpl, dict):
        for m in (tpl.get("models") or []):
            if isinstance(m, dict) and m.get("id"):
                _add(str(m["id"]))
    return out


def upsert_provider_and_key(
    provider: str,
    api_key: str,
    base_url: str = "",
    api_type: str = "",
    manual_models_str: str = "",
) -> tuple[str, bool, int]:
    """一站式保存任意内置或自定义 Provider 的 API Key、Base URL、API 协议及手动模型列表:
    - 自动写入 `~/.pi/agent/auth.json`
    - 若填写了 `base_url` / `manual_models_str` 或属于自定义/模板 Provider, 自动创建或更新 `~/.pi/agent/models.json`!
    返回 `(resolved_provider_id, models_json_changed, total_models_in_provider)`。
    """
    from urllib.parse import urlsplit

    pid = (provider or "").strip()
    norm_burl = normalize_base_url(base_url)
    if not pid or pid == "__custom__":
        if norm_burl:
            host = (urlsplit(norm_burl).hostname or "").lower()
            if "openrouter" in host:
                pid = "openrouter"
            elif "deepseek" in host:
                pid = "deepseek"
            elif "siliconflow" in host:
                pid = "siliconflow"
            else:
                pid = "custom"
        else:
            pid = "custom"

    if api_key.strip():
        save_api_key(pid, api_key.strip())

    setup_changed = ensure_provider_setup(pid, api_key.strip() or None)
    providers = load_custom_providers()
    existing_entry = providers.get(pid) if isinstance(providers.get(pid), dict) else None

    if not norm_burl and existing_entry and existing_entry.get("baseUrl"):
        norm_burl = str(existing_entry.get("baseUrl"))
    if not norm_burl and pid in DEFAULT_PROVIDER_BASE_URLS and (manual_models_str.strip() or pid not in ("openai", "anthropic", "google")):
        norm_burl = DEFAULT_PROVIDER_BASE_URLS[pid][0]

    need_models_json = bool(norm_burl or manual_models_str.strip() or existing_entry is not None or pid in PROVIDER_SETUP or pid not in KNOWN_PROVIDERS or pid == "custom")
    if not need_models_json:
        return pid, setup_changed, 0

    entry = dict(existing_entry) if existing_entry else {}
    if norm_burl:
        entry["baseUrl"] = norm_burl
    eff_api = (api_type or "").strip()
    if eff_api not in ("openai-completions", "openai-responses", "anthropic-messages"):
        if entry.get("api") and (not eff_api or eff_api == entry["api"]):
            # A key rotation must preserve protocols supplied by Pi extensions.
            eff_api = str(entry["api"])
        elif "anthropic" in norm_burl.lower():
            eff_api = "anthropic-messages"
        elif "cpa." in norm_burl.lower() or pid == "custom":
            eff_api = "openai-responses"
        else:
            eff_api = DEFAULT_PROVIDER_BASE_URLS.get(pid, ("", "openai-completions"))[1]
    entry["api"] = eff_api
    if api_key.strip():
        entry["apiKey"] = api_key.strip()

    orig_models = [dict(m) for m in (entry.get("models") or []) if isinstance(m, dict) and m.get("id")]
    by_id = {str(m["id"]): m for m in orig_models}

    if manual_models_str.strip():
        new_models: list[dict] = []
        seen_ids: set[str] = set()
        raw_parts = [p.strip() for chunk in manual_models_str.splitlines() for p in chunk.split(",") if p.strip()]
        for part in raw_parts:
            if part.lower().endswith(".json") and Path(part).exists():
                import codex_migrator
                for cm in codex_migrator.convert_codex_catalog_file(Path(part)):
                    cid = str(cm.get("id") or "").strip()
                    if cid and cid not in seen_ids:
                        seen_ids.add(cid)
                        new_models.append(cm)
                continue
            mid_key = part.split("|", 1)[0].strip()
            if mid_key and mid_key not in seen_ids:
                seen_ids.add(mid_key)
                new_models.append(enrich_model_dict(pid, part, existing=by_id.get(mid_key)))
        if new_models:
            save_provider_fetched_catalog(
                pid,
                [str(m.get("id")) for m in orig_models if m.get("id")]
                + [str(m.get("id")) for m in new_models if m.get("id")],
            )
            entry["models"] = new_models
    elif "models" not in entry:
        tpl_models = (PROVIDER_SETUP.get(pid) or {}).get("models") or []
        entry["models"] = [enrich_model_dict(pid, m) for m in tpl_models]

    providers[pid] = entry
    save_custom_providers(providers)
    return pid, True, len(entry.get("models") or [])


def migrate_legacy_tencent_key() -> tuple[bool, str]:
    """把 anthropic 名下的腾讯混元专用密钥迁移为 tencent-hy Provider(原条目保留)。"""
    key = legacy_tencent_key()
    if not key:
        return False, "未检测到可迁移的腾讯云密钥"
    auth = read_auth()
    if (auth.get("tencent-hy") or {}).get("key") == key:
        return True, "密钥已迁移，无需重复操作"
    save_api_key("tencent-hy", key)
    ensure_provider_setup("tencent-hy", key)
    return True, "已将混元专用密钥迁移到 tencent-hy Provider(anthropic 原条目保留，可手动删除)"


# ---------------------------------------------------------------- CAD 工具(MCP)

EXTERNAL_APPS = {
    "cad_assistant": "CAD Assistant",
    "freecad": "FreeCAD (FreeCADCmd)",
    "blender": "Blender",
    "openscad": "OpenSCAD",
}


def get_external_tools() -> dict:
    """外部建模软件路径配置 {"cad_assistant": path, ...}; 未配置的软件自动探测。"""
    cfg = load_pix_config()
    saved = cfg.get("external_tools") if isinstance(cfg.get("external_tools"), dict) else {}
    out = {}
    for name in EXTERNAL_APPS:
        p = str(saved.get(name) or "")
        if p and Path(p).exists():
            out[name] = p
        else:
            out[name] = _detect_external_tool(name) or ""
    # 兼容旧配置键 cad_assistant_exe
    if not out.get("cad_assistant"):
        legacy = cfg.get("cad_assistant_exe")
        if legacy and Path(legacy).exists():
            out["cad_assistant"] = legacy
    return out


def _detect_external_tool(name: str) -> str:
    import glob
    import shutil
    cands = {
        "cad_assistant": [r"C:\Program Files\CAD Assistant\CADAssistant.exe"],
        "freecad": (glob.glob(r"C:\Program Files\FreeCAD*\bin\FreeCADCmd.exe")
                    + [shutil.which("FreeCADCmd") or "", shutil.which("freecadcmd") or ""]),
        "blender": (glob.glob(r"C:\Program Files\Blender Foundation\Blender *\blender.exe")
                    + [shutil.which("blender") or ""]),
        "openscad": [r"C:\Program Files\OpenSCAD\openscad.exe", shutil.which("openscad") or ""],
    }.get(name, [])
    for c in cands:
        if c and Path(c).exists():
            return c
    return ""


def set_external_tools(tools: dict) -> None:
    cfg = load_pix_config()
    cfg["external_tools"] = {k: str(v) for k, v in tools.items() if v}
    save_pix_config(cfg)


def get_cad_assistant_exe() -> str:
    """CAD Assistant 可执行文件路径: 配置优先, 否则探测默认安装位; 找不到返回空。"""
    cfg = load_pix_config()
    p = cfg.get("cad_assistant_exe")
    if p and Path(p).exists():
        return p
    default = r"C:\Program Files\CAD Assistant\CADAssistant.exe"
    return default if Path(default).exists() else ""


# ---------------------------------------------------------------- auth.json (登录)

def read_auth() -> dict:
    return load_json(AUTH_FILE, {})


def saved_providers() -> dict[str, dict]:
    """返回所有已保存的 Provider 详情 (合并 `auth.json` 与 `models.json`):
    `{provider: {"type": ..., "key_preview": ..., "base_url": ..., "api": ..., "model_count": ...}}`。
    """
    result: dict[str, dict] = {}
    auth_map = read_auth()
    custom_map = load_custom_providers()
    all_pids = list(dict.fromkeys([*auth_map.keys(), *custom_map.keys()]))
    for provider in all_pids:
        cred = auth_map.get(provider) if isinstance(auth_map.get(provider), dict) else {}
        pcfg = custom_map.get(provider) if isinstance(custom_map.get(provider), dict) else {}
        ctype = str(cred.get("type") or ("custom" if pcfg else "api_key"))
        key = str(cred.get("key") or cred.get("access") or pcfg.get("apiKey") or "")
        if key == provider:
            key = ""
        preview = (key[:6] + "…" + key[-4:]) if len(key) > 12 else ("已配置" if key else "未设密钥")
        burl = str(pcfg.get("baseUrl") or (PROVIDER_SETUP.get(provider) or {}).get("baseUrl") or "")
        api = str(pcfg.get("api") or (PROVIDER_SETUP.get(provider) or {}).get("api") or "")
        models_list = pcfg.get("models") if isinstance(pcfg.get("models"), list) else []
        result[provider] = {
            "type": ctype,
            "key_preview": preview,
            "base_url": burl,
            "api": api,
            "model_count": len(models_list),
        }
    return result


def save_api_key(provider: str, key: str) -> None:
    provider = provider.strip()
    if not provider:
        raise ValueError("provider 不能为空")
    auth = read_auth()
    auth[provider] = {"type": "api_key", "key": key.strip()}
    save_json(AUTH_FILE, auth)


def remove_provider(provider: str, remove_models_entry: bool = False) -> None:
    auth = read_auth()
    auth.pop(provider, None)
    save_json(AUTH_FILE, auth)
    if remove_models_entry:
        provs = load_custom_providers()
        if provider in provs:
            provs.pop(provider, None)
            save_custom_providers(provs)


# ---------------------------------------------------------------- settings.json (默认模型)

def settings_path() -> Path:
    """Pi's settings.json. Read through the module attribute so tests can patch `SETTINGS_FILE`."""
    return Path(SETTINGS_FILE)


def read_settings() -> dict:
    settings = load_json(settings_path(), {})
    return settings if isinstance(settings, dict) else {}


def read_models() -> dict:
    return load_json(MODELS_FILE, {})


_KEEP_COMPOSER_SECONDARY = object()
COMPOSER_SECONDARY_KEY = "pixComposerSecondaryModel"


def get_default_model() -> tuple[str, str] | None:
    s = read_settings()
    provider, model = s.get("defaultProvider"), s.get("defaultModel")
    if isinstance(provider, str) and isinstance(model, str) and provider and model:
        return provider, model
    return None


def _write_default_model(model, thinking_level, composer_secondary) -> None:
    # The primary and secondary slots may change together. Commit to the same
    # file atomically; legacy callers still use defaultProvider/defaultModel.
    with _json_lock(SETTINGS_FILE):
        s = read_settings()
        if model is None:
            s.pop("defaultProvider", None)
            s.pop("defaultModel", None)
        else:
            s["defaultProvider"], s["defaultModel"] = model
        if thinking_level:
            s["defaultThinkingLevel"] = str(thinking_level).strip().lower()
        if composer_secondary is not _KEEP_COMPOSER_SECONDARY:
            if composer_secondary is None:
                s.pop(COMPOSER_SECONDARY_KEY, None)
            else:
                p, m = composer_secondary
                s[COMPOSER_SECONDARY_KEY] = {"provider": p, "id": m}
        if model and s.get(COMPOSER_SECONDARY_KEY) == {"provider": model[0], "id": model[1]}:
            s.pop(COMPOSER_SECONDARY_KEY, None)
        save_json(SETTINGS_FILE, s)


def set_default_model(provider: str, model_id: str, thinking_level: str | None = None, *,
                      composer_secondary=_KEEP_COMPOSER_SECONDARY) -> None:
    _write_default_model((provider, model_id), thinking_level, composer_secondary)


def clear_default_model(*, composer_secondary=_KEEP_COMPOSER_SECONDARY) -> None:
    _write_default_model(None, None, composer_secondary)


def get_default_thinking_level() -> str:
    """获取全局默认思考级别 (优先读取 ~/.pi/agent/settings.json 的 defaultThinkingLevel)。"""
    s = read_settings()
    lvl = s.get("defaultThinkingLevel")
    if lvl and isinstance(lvl, str):
        return lvl.strip().lower()
    cfg = load_pix_config()
    return str(cfg.get("default_thinking_level") or "high").strip().lower()


def set_default_thinking_level(level: str) -> None:
    """保存全局默认思考级别到 ~/.pi/agent/settings.json 及 pix 配置。"""
    lvl = (level or "off").strip().lower()
    s = read_settings()
    s["defaultThinkingLevel"] = lvl
    save_json(SETTINGS_FILE, s)
    cfg = load_pix_config()
    cfg["default_thinking_level"] = lvl
    save_pix_config(cfg)


def get_model_default_thinking_level(provider: str, model_id: str) -> str:
    """获取指定模型的默认思考级别 (优先命中用户为该模型独立保存的级别, 否则继承全局默认思考级别)。"""
    if not provider or not model_id:
        return get_default_thinking_level()
    cfg = load_pix_config()
    k = f"{provider}/{model_id}"
    m_levels = cfg.get("model_thinking_levels") or {}
    if k in m_levels:
        return str(m_levels[k]).strip().lower()
    if model_id in m_levels:
        return str(m_levels[model_id]).strip().lower()
    return get_default_thinking_level()


def set_model_default_thinking_level(provider: str, model_id: str, level: str) -> None:
    """为指定模型保存独立的默认思考级别。"""
    if not provider or not model_id:
        return
    lvl = (level or "off").strip().lower()
    cfg = load_pix_config()
    m_levels = cfg.setdefault("model_thinking_levels", {})
    m_levels[f"{provider}/{model_id}"] = lvl
    save_pix_config(cfg)


MODALITY_DEFAULT_KEYS = ("image", "pdf", "audio", "video")

_MODALITY_KEY_ALIASES = {
    "image": "image",
    "vision": "image",
    "img": "image",
    "pdf": "pdf",
    "pdf_native": "pdf",
    "document": "pdf",
    "audio": "audio",
    "audio_native": "audio",
    "voice": "audio",
    "video": "video",
    "video_native": "video",
}


def normalize_modality_key(modality: str) -> str:
    k = str(modality or "").strip().lower()
    return _MODALITY_KEY_ALIASES.get(k, k)


def get_modality_default_models() -> dict[str, tuple[str, str]]:
    """读取各模态 (`image`, `pdf`, `audio`, `video`) 的用户自定义默认分析模型 `{(modality): (provider, model_id)}`。"""
    out: dict[str, tuple[str, str]] = {}
    cfg = load_pix_config()
    raw_pix = cfg.get("modality_default_models")
    if isinstance(raw_pix, dict):
        for k, v in raw_pix.items():
            nk = normalize_modality_key(k)
            if nk in MODALITY_DEFAULT_KEYS and isinstance(v, dict):
                p = str(v.get("provider") or "").strip()
                m = str(v.get("model") or v.get("id") or "").strip()
                if p and m:
                    out[nk] = (p, m)
    s = read_settings()
    raw_st = s.get("modalityDefaultModels")
    if isinstance(raw_st, dict):
        for k, v in raw_st.items():
            nk = normalize_modality_key(k)
            if nk in MODALITY_DEFAULT_KEYS and isinstance(v, dict):
                p = str(v.get("provider") or "").strip()
                m = str(v.get("model") or v.get("id") or "").strip()
                if p and m:
                    out[nk] = (p, m)
    return out


def get_modality_default_model(modality: str) -> tuple[str, str] | None:
    """获取指定模态 (`image`, `pdf`, `audio`, `video`) 的默认分析模型 `(provider, model_id)`; 未显式设置时返回 None (自动择优)。"""
    nk = normalize_modality_key(modality)
    return get_modality_default_models().get(nk)


def get_modality_default_thinking_level(modality: str) -> str:
    """获取指定模态分析模型 (Subagent) 的默认思考级别 (默认 'low' 保证分析 2-4s 极速返回)。"""
    nk = normalize_modality_key(modality)
    s = read_settings()
    st_map = s.get("modalityDefaultModels")
    if isinstance(st_map, dict) and isinstance(st_map.get(nk), dict):
        lvl = st_map[nk].get("thinkingLevel")
        if lvl and isinstance(lvl, str):
            return lvl.strip().lower()
    cfg = load_pix_config()
    px_map = cfg.get("modality_default_models")
    if isinstance(px_map, dict) and isinstance(px_map.get(nk), dict):
        lvl = px_map[nk].get("thinkingLevel")
        if lvl and isinstance(lvl, str):
            return lvl.strip().lower()
    px_levels = cfg.get("modality_thinking_levels")
    if isinstance(px_levels, dict) and px_levels.get(nk):
        return str(px_levels[nk]).strip().lower()
    return "low"


def set_modality_default_thinking_level(modality: str, level: str) -> None:
    """设置指定模态分析模型 (Subagent) 的默认思考级别。"""
    nk = normalize_modality_key(modality)
    if nk not in MODALITY_DEFAULT_KEYS:
        return
    lvl = (level or "low").strip().lower()
    s = read_settings()
    st_map = s.get("modalityDefaultModels")
    if isinstance(st_map, dict) and isinstance(st_map.get(nk), dict):
        st_map[nk]["thinkingLevel"] = lvl
        s["modalityDefaultModels"] = st_map
        save_json(SETTINGS_FILE, s)
    cfg = load_pix_config()
    px_map = cfg.get("modality_default_models")
    if isinstance(px_map, dict) and isinstance(px_map.get(nk), dict):
        px_map[nk]["thinkingLevel"] = lvl
        cfg["modality_default_models"] = px_map
    cfg.setdefault("modality_thinking_levels", {})[nk] = lvl
    save_pix_config(cfg)


def set_modality_default_model(modality: str, provider: str, model_id: str, thinking_level: str | None = None) -> None:
    """设置指定模态 (`image`, `pdf`, `audio`, `video`) 的默认分析模型 `(provider, model_id)` 及默认思考级别。"""
    nk = normalize_modality_key(modality)
    if nk not in MODALITY_DEFAULT_KEYS:
        return
    p = str(provider or "").strip()
    m = str(model_id or "").strip()
    if not p or not m:
        clear_modality_default_model(nk)
        return
    lvl = str(thinking_level).strip().lower() if thinking_level else get_modality_default_thinking_level(nk)
    s = read_settings()
    st_map = s.get("modalityDefaultModels")
    if not isinstance(st_map, dict):
        st_map = {}
    st_map[nk] = {"provider": p, "model": m, "thinkingLevel": lvl}
    s["modalityDefaultModels"] = st_map
    save_json(SETTINGS_FILE, s)

    cfg = load_pix_config()
    px_map = cfg.get("modality_default_models")
    if not isinstance(px_map, dict):
        px_map = {}
    px_map[nk] = {"provider": p, "model": m, "thinkingLevel": lvl}
    cfg["modality_default_models"] = px_map
    cfg.setdefault("modality_thinking_levels", {})[nk] = lvl
    save_pix_config(cfg)


def clear_modality_default_model(modality: str) -> None:
    """清除指定模态的显式默认分析模型配置 (恢复为自动选择最佳多模态模型)。"""
    nk = normalize_modality_key(modality)
    s = read_settings()
    st_map = s.get("modalityDefaultModels")
    if isinstance(st_map, dict) and nk in st_map:
        st_map.pop(nk, None)
        if st_map:
            s["modalityDefaultModels"] = st_map
        else:
            s.pop("modalityDefaultModels", None)
        save_json(SETTINGS_FILE, s)

    cfg = load_pix_config()
    px_map = cfg.get("modality_default_models")
    if isinstance(px_map, dict) and nk in px_map:
        px_map.pop(nk, None)
        if px_map:
            cfg["modality_default_models"] = px_map
        else:
            cfg.pop("modality_default_models", None)
        save_pix_config(cfg)


RETRY_SETTINGS = {
    "enabled": True,
    "maxRetries": 6,
    "baseDelayMs": 5000,
    "maxAgentDelayMs": 90_000,
}


def ensure_retry_settings() -> None:
    """确保 pi settings.json 中有足够的 agent 级重试预算。

    默认 3 次 (2/4/8s, 共 ~14s) 熬不过腾讯云 TPM 限流的 1 分钟窗口;
    提升到 6 次、5s 起步、单次上限 90s (总等待 ~4 分钟), 429 自动恢复。
    幂等: 用户已自定义时以用户为准。
    """
    s = read_settings()
    retry = s.get("retry")
    if isinstance(retry, dict):
        return
    s["retry"] = dict(RETRY_SETTINGS)
    save_json(SETTINGS_FILE, s)


def ensure_model_compat() -> None:
    """启动时为现有 models.json 补齐第三方端点的模型兼容字段 (幂等, 不覆盖已有值)。

    - GLM 家族 + 非官方 z.ai 端点: qwen 思考格式 + 禁 reasoning_effort + 禁 developer 角色
      (腾讯 LKEAP / SiliconFlow 等实测 400)
    - SiliconFlow 端点全部模型: 强制 system 角色 (developer 被拒, 400 code 20015)
    - GPT-6.1 Sol/Terra: 将最高档 max 映射为 ultra

    让新版本 exe 在老用户的 models.json 上也自动生效, 无需重新保存密钥。
    """
    cfg = read_models()
    changed = False
    for prov, pinfo in (cfg.get("providers") or {}).items():
        if not isinstance(pinfo, dict):
            continue
        base_url = str(pinfo.get("baseUrl") or "").lower()
        is_zai = ("zai" in prov.lower() or "zhipu" in prov.lower() or "bigmodel" in prov.lower()
                  or "api.z.ai" in base_url or "bigmodel.cn" in base_url)
        is_sf = "siliconflow" in prov.lower() or "siliconflow" in base_url
        provider_api = pinfo.get("api")
        overrides = pinfo.get("modelOverrides")
        if isinstance(overrides, dict):
            for mid, override in overrides.items():
                if (isinstance(override, dict)
                        and is_chatgpt_codex_model(prov, mid, override.get("api") or provider_api)
                        and _repair_legacy_ultra_mapping(override)):
                    changed = True
        for model in pinfo.get("models") or []:
            if not isinstance(model, dict):
                continue
            if ensure_ultra_thinking(model, prov, provider_api):
                changed = True
            if (not is_chatgpt_codex_model(prov, str(model.get("id") or ""), model.get("api") or provider_api)
                    and _repair_legacy_ultra_mapping(model, "max")):
                changed = True
            compat = model.get("compat")
            compat = dict(compat) if isinstance(compat, dict) else {}
            touched = False
            if "glm" in str(model.get("id", "")).lower() and not is_zai:
                for key, value in (("thinkingFormat", "qwen"),
                                   ("supportsReasoningEffort", False),
                                   ("supportsDeveloperRole", False)):
                    if compat.get(key) is None:
                        compat[key] = value
                        touched = True
            if is_sf and compat.get("supportsDeveloperRole") is not False:
                compat["supportsDeveloperRole"] = False
                touched = True
            if touched:
                model["compat"] = compat
                changed = True
            # 已知家族卡在旧兕底 128K/64K 时升级 (enrich_model_dict 旧版本写入的)
            fam = _family_window_fallback(str(model.get("id", "")).lower())
            if fam is not None:
                cw, mt = model.get("contextWindow"), model.get("maxTokens")
                if (cw is None or (isinstance(cw, int) and cw < fam[0])) and \
                        (mt is None or mt == 64_000 or mt < fam[1]):
                    model["contextWindow"], model["maxTokens"] = fam
                    changed = True
    if changed:
        save_json(MODELS_FILE, cfg)


def get_transport_mode() -> str:
    """获取 pi settings.json 中的传输协议模式: 'auto' (默认) | 'websocket' (强制 WS) | 'sse' (强制 SSE)。"""
    t = str(read_settings().get("transport") or "auto").strip().lower()
    if t in ("websocket", "websocket-cached", "ws"):
        return "websocket"
    if t == "sse":
        return "sse"
    return "auto"


def set_transport_mode(mode: str) -> str:
    """设置 pi settings.json 中的传输协议模式 ('auto' | 'websocket' | 'sse')。"""
    m = (mode or "auto").strip().lower()
    if m in ("ws", "websocket", "websocket-cached"):
        norm = "websocket"
    elif m == "sse":
        norm = "sse"
    else:
        norm = "auto"
    s = read_settings()
    s["transport"] = norm
    save_json(SETTINGS_FILE, s)
    return norm


def _apply_codemode_only_settings() -> None:
    """'only' 模式需要写 pi settings.json 的 codemode.mode（无对应 CLI 参数）；
    离开 'only' 时移除该键，避免影响用户在 pi TUI 中的独立设置。"""
    s = read_settings()
    if get_codemode_mode() == "only":
        s["codemode"] = {**(s.get("codemode") or {}), "mode": "only"}
    else:
        cm = s.get("codemode")
        if isinstance(cm, dict) and "mode" in cm:
            cm.pop("mode", None)
            if not cm:
                s.pop("codemode", None)
            else:
                s["codemode"] = cm
    save_json(SETTINGS_FILE, s)


# ---------------------------------------------------------------- 侧栏折叠与置顶会话 (Codex 风格侧栏)


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def get_enter_queues_while_running() -> bool:
    return bool(load_pix_config().get("enter_queues_while_running", False))


def set_enter_queues_while_running(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["enter_queues_while_running"] = bool(enabled)
    save_pix_config(cfg)


def get_spellcheck_enabled() -> bool:
    return bool(load_pix_config().get("spellcheck_enabled", False))


def set_spellcheck_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["spellcheck_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_lite_system_prompt() -> bool:
    """精简模式: 使用压缩版桌面系统提示词以减少每请求 token。"""
    return bool(load_pix_config().get("lite_system_prompt", False))


def set_lite_system_prompt(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["lite_system_prompt"] = bool(enabled)
    save_pix_config(cfg)


def get_title_llm_enabled() -> bool:
    """对话标题是否允许调用模型生成 (False = 仅本地推导)。"""
    return bool(load_pix_config().get("title_llm_enabled", True))


def set_title_llm_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["title_llm_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_mcp_enabled() -> bool:
    """是否为 pix 启动的 RPC 会话启用 MCP 工具 (False = 启动时加 --no-mcp)。"""
    return bool(load_pix_config().get("mcp_enabled", True))


def set_mcp_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["mcp_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_codemode_mode() -> str:
    """PTC 模式 (codemode): 'off' 关闭 | 'on' 启用 | 'only' 仅经 codemode 调工具。

    'only' 模式下已声明工具对模型隐藏, 全部经 codemode 脚本编程式调用,
    显著节省多工具场景 token 并支持并行调用 (pi 内置 QuickJS 沙盒执行)。
    """
    v = str(load_pix_config().get("codemode_mode") or "")
    return v if v in ("off", "on", "only") else "off"


def set_codemode_mode(mode: str) -> None:
    cfg = load_pix_config()
    cfg["codemode_mode"] = mode if mode in ("off", "on", "only") else "off"
    save_pix_config(cfg)
    try:
        _apply_codemode_only_settings()
    except Exception:  # noqa: BLE001 — settings.json 写入失败不阻塞设置保存
        pass


def get_sensitive_filter_enabled() -> bool:
    """是否自动过滤并脱敏工具输出与发往模型请求中的敏感凭据 (默认 True)。"""
    return bool(load_pix_config().get("sensitive_filter_enabled", True))


def set_sensitive_filter_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["sensitive_filter_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_subagents_enabled() -> bool:
    """是否为会话启用进程内子智能体工具集 (subagent_run / spawn / send / wait / close, 默认 True)。"""
    return bool(load_pix_config().get("subagents_enabled", True))


def set_subagents_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["subagents_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_superagent_enabled() -> bool:
    """是否启用 SuperAgent (独立后台 Worker 统筹看板与 mcp__pix_superagent__* 工具, 默认 True)。"""
    return bool(load_pix_config().get("superagent_enabled", True))


def set_superagent_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["superagent_enabled"] = bool(enabled)
    save_pix_config(cfg)


# ---------------------------------------------------------------- SuperAgent board settings

_SUPERAGENT_ROLES = ("router", "worker", "manager", "summary", "assessment")
_SUPERAGENT_PROMPT_ROLES = ("router", "worker", "manager", "summary")


def get_superagent_paused() -> bool:
    """Pause new dispatch/launches and held input delivery; running turns keep going."""
    return bool(load_pix_config().get("superagent_paused", False))


def set_superagent_paused(paused: bool) -> None:
    cfg = load_pix_config()
    cfg["superagent_paused"] = bool(paused)
    save_pix_config(cfg)


def _clean_role_model(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    provider = str(value.get("provider") or "").strip()[:128]
    model_id = str(value.get("id") or value.get("model") or "").strip()[:384]
    if not provider or not model_id:
        return None
    fallback = []
    raw = value.get("fallback")
    if isinstance(raw, list):
        for item in raw[:4]:
            clean = _clean_role_model(item)
            if clean is not None:
                fallback.append({"provider": clean["provider"], "id": clean["id"]})
    entry = {"provider": provider, "id": model_id}
    if fallback:
        entry["fallback"] = fallback
    return entry


def get_superagent_role_models() -> dict:
    """Per-role model overrides: router / worker / manager / summary / assessment."""
    raw = load_pix_config().get("superagent_role_models")
    out: dict = {}
    if isinstance(raw, dict):
        for role in _SUPERAGENT_ROLES:
            clean = _clean_role_model(raw.get(role))
            if clean is not None:
                out[role] = clean
    return out


def set_superagent_role_models(models: dict) -> dict:
    if not isinstance(models, dict):
        raise ValueError("invalid role models")
    cleaned: dict = {}
    for role in _SUPERAGENT_ROLES:
        clean = _clean_role_model(models.get(role))
        if clean is not None:
            cleaned[role] = clean
    cfg = load_pix_config()
    cfg["superagent_role_models"] = cleaned
    save_pix_config(cfg)
    return cleaned


def _clean_prompt_store(raw: object) -> dict:
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    for role in _SUPERAGENT_PROMPT_ROLES:
        item = raw.get(role)
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")[:12000]
        history = []
        for entry in (item.get("history") or [])[-10:]:
            if isinstance(entry, dict) and str(entry.get("text") or "").strip():
                history.append({"text": str(entry.get("text"))[:12000], "at": float(entry.get("at") or 0.0)})
        out[role] = {"text": text, "history": history[-10:]}
    return out


def get_superagent_prompts() -> dict:
    return _clean_prompt_store(load_pix_config().get("superagent_prompts"))


def get_superagent_prompt(role: str) -> str:
    if role not in _SUPERAGENT_PROMPT_ROLES:
        return ""
    item = get_superagent_prompts().get(role) or {}
    return str(item.get("text") or "")


def set_superagent_prompt(role: str, text: str) -> dict:
    if role not in _SUPERAGENT_PROMPT_ROLES:
        raise ValueError("invalid prompt role")
    value = str(text or "")[:12000]
    store = get_superagent_prompts()
    item = store.get(role) or {"text": "", "history": []}
    previous = str(item.get("text") or "")
    history = list(item.get("history") or [])
    if previous and previous != value:
        history.append({"text": previous, "at": time.time()})
    store[role] = {"text": value, "history": history[-10:]}
    cfg = load_pix_config()
    cfg["superagent_prompts"] = store
    save_pix_config(cfg)
    return store


def reset_superagent_prompt(role: str) -> dict:
    return set_superagent_prompt(role, "")


def get_constitution_enabled() -> bool:
    """是否向系统提示词注入 Pix 宪法规则 (默认 True; 关闭后主会话/子智能体/SuperAgent 均不注入宪法前缀)。"""
    return bool(load_pix_config().get("constitution_enabled", True))


def set_constitution_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["constitution_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_plugin_offer_enabled() -> bool:
    """是否在回合结束后自动检测可打包为 Pix 插件的功能并显示提示条 (默认 False，避免常规编码任务频繁误弹)。"""
    return bool(load_pix_config().get("plugin_offer_enabled", False))


def set_plugin_offer_enabled(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["plugin_offer_enabled"] = bool(enabled)
    save_pix_config(cfg)


def get_minimal_ui() -> bool:
    """简约模式：主界面省略大部分图标与装饰，只保留核心功能与输入框（默认关闭，实验性）。"""
    return bool(load_pix_config().get("minimal_ui", False))


def set_minimal_ui(enabled: bool) -> None:
    cfg = load_pix_config()
    cfg["minimal_ui"] = bool(enabled)
    save_pix_config(cfg)


def get_subagent_max_agents() -> int:
    """单对话允许同时存活的最大子智能体数量 (默认 6)。"""
    try:
        v = int(load_pix_config().get("subagent_max_agents", 6))
    except (TypeError, ValueError):
        v = 6
    return max(1, min(32, v))


def set_subagent_max_agents(val: int) -> int:
    v = max(1, min(32, int(val)))
    cfg = load_pix_config()
    cfg["subagent_max_agents"] = v
    save_pix_config(cfg)
    return v


def get_subagent_max_depth() -> int:
    """子智能体最大递归创建深度 (1 = 仅主智能体可创建子智能体; 2 = 子智能体可再创建一级子智能体; 默认 1)。"""
    try:
        v = int(load_pix_config().get("subagent_max_depth", 1))
    except (TypeError, ValueError):
        v = 1
    return max(1, min(5, v))


def set_subagent_max_depth(val: int) -> int:
    v = max(1, min(5, int(val)))
    cfg = load_pix_config()
    cfg["subagent_max_depth"] = v
    save_pix_config(cfg)
    return v


def get_subagent_max_turns() -> int:
    """子智能体单次运行的最大工具调用轮数 (0 = 无限制仅防死循环保护, 默认 60)。"""
    try:
        v = int(load_pix_config().get("subagent_max_turns", 60))
    except (TypeError, ValueError):
        v = 60
    if v <= 0:
        return 0
    return max(5, min(500, v))


def set_subagent_max_turns(val: int) -> int:
    iv = int(val)
    v = 0 if iv <= 0 else max(5, min(500, iv))
    cfg = load_pix_config()
    cfg["subagent_max_turns"] = v
    save_pix_config(cfg)
    return v


def get_subagent_idle_ttl_minutes() -> int:
    """已完成子智能体的空闲自动回收时间(分钟, 0 = 仅手动 subagent_close 回收, 默认 10 分钟)。"""
    try:
        v = int(load_pix_config().get("subagent_idle_ttl_minutes", 10))
    except (TypeError, ValueError):
        v = 10
    return max(0, min(240, v))


def set_subagent_idle_ttl_minutes(val: int) -> int:
    v = max(0, min(240, int(val)))
    cfg = load_pix_config()
    cfg["subagent_idle_ttl_minutes"] = v
    save_pix_config(cfg)
    return v


_SAFE_SECRET_PLACEHOLDERS = {
    "unused", "none", "null", "undefined", "true", "false",
    "your-api-key", "your_api_key", "ollama", "local",
}


def load_known_local_secrets() -> list[str]:
    """收集本机配置文件 (~/.pi/agent/auth.json, models.json, ~/.pi/pix/config.json) 中的真实敏感密钥列表 (按长度降序)。"""
    import re
    secrets: set[str] = set()

    def _add(val) -> None:
        if not isinstance(val, str):
            return
        s = val.strip()
        if len(s) < 8 or s.startswith(("$", "!", "[REDACTED", "http://", "https://", "/")):
            return
        if s.lower() in _SAFE_SECRET_PLACEHOLDERS or re.match(r"^[A-Za-z]:[/\\]", s):
            return
        if not all(0x20 <= ord(ch) <= 0x7E for ch in s):
            return
        secrets.add(s)

    auth_data = read_auth()
    for entry in auth_data.values():
        if isinstance(entry, str):
            _add(entry)
        elif isinstance(entry, dict):
            for k in ("key", "apiKey", "access", "refresh", "token", "secret", "password"):
                _add(entry.get(k))

    for prov in load_custom_providers().values():
        if isinstance(prov, dict):
            _add(prov.get("apiKey"))
            hdrs = prov.get("headers")
            if isinstance(hdrs, dict):
                for hk, hv in hdrs.items():
                    if isinstance(hv, str) and re.search(r"auth|key|token|secret", str(hk), re.I):
                        _add(re.sub(r"^Bearer\s+", "", hv, flags=re.I))

    pix_cfg = load_pix_config()
    for k in ("phone_bridge_token", "cpolar_authtoken", "ngrok_authtoken", "natapp_authtoken", "feishu_app_secret"):
        _add(pix_cfg.get(k))
    feishu_cfg = pix_cfg.get("feishu")
    if isinstance(feishu_cfg, dict):
        for k in ("app_secret", "encrypt_key", "verification_token"):
            _add(feishu_cfg.get(k))

    return sorted(secrets, key=len, reverse=True)


def redact_sensitive_text(text: str, known_secrets: list[str] | None = None) -> str:
    """对文本中的本机已知密钥与常见 API Key / Token / 私钥格式进行脱敏替换。"""
    import re
    if not isinstance(text, str) or len(text) < 8:
        return text
    if not get_sensitive_filter_enabled():
        return text
    out = text
    for sec in (known_secrets if known_secrets is not None else load_known_local_secrets()):
        if sec and sec in out:
            out = out.replace(sec, "[REDACTED_SECRET]")
    out = re.sub(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        "[REDACTED_PRIVATE_KEY]",
        out,
    )
    out = re.sub(r"\bsk-(?:ant-|proj-|svcacct-|live-|test-)?[A-Za-z0-9_-]{16,}\b", "[REDACTED_API_KEY]", out)
    out = re.sub(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b", "[REDACTED_GITHUB_TOKEN]", out)
    out = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "[REDACTED_GITHUB_TOKEN]", out)
    out = re.sub(r"\bAIza[0-9A-Za-z_-]{35}\b", "[REDACTED_GOOGLE_KEY]", out)
    out = re.sub(r"\bAKIA[0-9A-Z]{16}\b", "[REDACTED_AWS_KEY]", out)
    out = re.sub(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b", "[REDACTED_SLACK_TOKEN]", out)
    out = re.sub(
        r'((?<!\\)["\'](?:apiKey|api_key|app_secret|client_secret|access_token|refresh_token|id_token|cpolar_authtoken|ngrok_authtoken|natapp_authtoken|ngrokToken|natappToken|phone_bridge_token|private_key|secret_key|password|passwd)(?<!\\)["\']\s*:\s*(?<!\\)["\'])([A-Za-z0-9._~+/=-]{8,})((?<!\\)["\'])',
        lambda m: m.group(0) if m.group(2).strip().startswith(("$", "!", "[REDACTED")) else f"{m.group(1)}[REDACTED_SECRET]{m.group(3)}",
        out,
        flags=re.I,
    )
    return out


def _a2a_waiters_file() -> Path:
    return PIX_DIR / "a2a_waiters.json"


def register_a2a_waiter(target_sf: str, sender_sf: str, sender_proj: str, sender_title: str) -> None:
    """持久化记录跨线程 A2A 完成回调订阅 (支持 Pix 重启后手动恢复目标线程继续执行并在完成时自动唤醒原发起方线程)。"""
    if not target_sf or not sender_sf:
        return
    t_key = _path_key(target_sf)
    s_key = _path_key(sender_sf)
    if not t_key or not s_key or t_key == s_key:
        return
    f = _a2a_waiters_file()
    data = load_json(f, {})
    if not isinstance(data, dict):
        data = {}
    lst = [w for w in (data.get(t_key) or []) if isinstance(w, dict) and _path_key(w.get("sender_sf", "")) != s_key]
    lst.append({
        "sender_sf": str(sender_sf),
        "sender_proj": str(sender_proj or PROJECTLESS_KEY),
        "sender_title": str(sender_title or "Agent"),
        "target_sf": str(target_sf),
    })
    data[t_key] = lst
    save_json(f, data)


def clear_a2a_waiter(target_sf: str, sender_sf: str) -> None:
    """移除指定的 A2A 回调订阅 (当目标线程已显式通过 pix_send_to_thread 回复发起方时避免重复回调)。"""
    if not target_sf or not sender_sf:
        return
    t_key = _path_key(target_sf)
    s_key = _path_key(sender_sf)
    f = _a2a_waiters_file()
    data = load_json(f, {})
    if not isinstance(data, dict) or t_key not in data:
        return
    lst = [w for w in (data.get(t_key) or []) if isinstance(w, dict) and _path_key(w.get("sender_sf", "")) != s_key]
    if lst:
        data[t_key] = lst
    else:
        data.pop(t_key, None)
    save_json(f, data)


def pop_a2a_waiters(target_sf: str) -> list[dict]:
    """取出并清空目标线程在磁盘上持久化的所有 A2A 完成回调等待项。"""
    if not target_sf:
        return []
    t_key = _path_key(target_sf)
    f = _a2a_waiters_file()
    data = load_json(f, {})
    if not isinstance(data, dict) or t_key not in data:
        return []
    waiters = [w for w in (data.pop(t_key, None) or []) if isinstance(w, dict)]
    save_json(f, data)
    return waiters


ADVISOR_MODES = ("off", "on_demand", "periodic", "guided")
ADVISOR_STRATEGIES = ("economy", "balanced", "strict")
_ADVISOR_LIMITS = {"maxCalls": 50, "maxTokens": 1_000_000}


def _normalize_advisor(raw: object) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    mode = str(raw.get("mode") or "off").strip()
    if mode not in ADVISOR_MODES:
        mode = "off"
    provider = str(raw.get("provider") or "").strip()[:160]
    model = str(raw.get("model") or "").strip()[:200]
    if not (provider and model):
        provider = model = ""
    try:
        interval = int(raw.get("interval", 10))
    except (TypeError, ValueError, OverflowError):
        interval = 10
    scope = "selected" if raw.get("scope") == "selected" else "all"
    projects_raw = raw.get("projects")
    projects: list[str] = []
    if isinstance(projects_raw, list):
        for item in projects_raw[:500]:
            value = str(item or "").strip()[:500]
            if value and value not in projects:
                projects.append(value)
    strategy = raw.get("strategy")
    # Keep existing guided sessions supervised unless the user opts in.
    style = raw.get("style", "supervised" if mode == "guided" else "autonomous")
    return {"mode": mode, "provider": provider, "model": model,
            "style": "autonomous" if style == "autonomous" else "supervised",
            "interval": max(2, min(50, interval)), "scope": scope, "projects": projects,
            "strategy": strategy if strategy in ADVISOR_STRATEGIES else "balanced",
            "allowCrossProvider": raw.get("allowCrossProvider") is True,
            **{key: min(limit, raw[key]) if type(raw.get(key)) is int and raw[key] > 0 else 0
               for key, limit in _ADVISOR_LIMITS.items()}}


def get_advisor_settings() -> dict:
    return _normalize_advisor(load_pix_config().get("advisor"))


def _patch_advisor(current: dict, patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ValueError("advisor settings must be an object")
    next_value = dict(current)
    if "style" in patch:
        if patch["style"] not in ("autonomous", "supervised"):
            raise ValueError("invalid advisor style")
        next_value["style"] = patch["style"]
    if "strategy" in patch:
        if patch["strategy"] not in ADVISOR_STRATEGIES:
            raise ValueError("invalid advisor strategy")
        next_value["strategy"] = patch["strategy"]
    if "allowCrossProvider" in patch:
        if not isinstance(patch["allowCrossProvider"], bool):
            raise ValueError("invalid advisor allowCrossProvider")
        next_value["allowCrossProvider"] = patch["allowCrossProvider"]
    for key, limit in _ADVISOR_LIMITS.items():
        if key in patch:
            if type(patch[key]) is not int or not 0 <= patch[key] <= limit:
                raise ValueError(f"invalid advisor {key}")
            next_value[key] = patch[key]
    if "mode" in patch:
        mode = str(patch.get("mode") or "").strip()
        if mode not in ADVISOR_MODES:
            raise ValueError("invalid advisor mode")
        next_value["mode"] = mode
    if "provider" in patch or "model" in patch:
        if not isinstance(patch.get("provider", ""), str) or not isinstance(patch.get("model", ""), str):
            raise ValueError("invalid advisor model")
        provider = patch.get("provider", "").strip()[:160]
        model = patch.get("model", "").strip()[:200]
        next_value["provider"], next_value["model"] = (provider, model) if provider and model else ("", "")
    if "interval" in patch:
        if isinstance(patch.get("interval"), bool):
            raise ValueError("invalid advisor interval")
        try:
            interval = int(patch.get("interval"))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid advisor interval") from exc
        if interval < 2 or interval > 50:
            raise ValueError("invalid advisor interval")
        next_value["interval"] = interval
    if "scope" in patch:
        scope = str(patch.get("scope") or "")
        if scope not in ("all", "selected"):
            raise ValueError("invalid advisor scope")
        next_value["scope"] = scope
    if "projects" in patch:
        projects = patch.get("projects")
        if not isinstance(projects, list) or not all(isinstance(item, str) for item in projects):
            raise ValueError("invalid advisor projects")
        cleaned: list[str] = []
        for item in projects[:500]:
            value = item.strip()[:500]
            if value and value not in cleaned:
                cleaned.append(value)
        next_value["projects"] = cleaned
    return next_value


def set_advisor_settings(patch: dict) -> dict:
    def mutate(cfg: dict) -> None:
        cfg["advisor"] = _patch_advisor(_normalize_advisor(cfg.get("advisor")), patch)

    return _normalize_advisor(update_pix_config(mutate)["advisor"])


class AdvisorScopeChanged(ValueError):
    """A concurrent toggle changed the target layer of a pending edit."""


def _advisor_session_key(file: str, *, allow_missing: bool = False) -> str:
    # Match Node path.resolve (lexical, not realpath). Check containment both
    # before touching the filesystem and after following links/junctions.
    error = "invalid advisor session file"
    if not isinstance(file, str) or "\0" in file or not Path(file).is_absolute():
        raise ValueError(error)
    path = Path(os.path.normpath(file))
    if path.suffix.lower() != ".jsonl" or not path.is_relative_to(SESSIONS_DIR.absolute()):
        raise ValueError(error)
    try:
        if not path.resolve().is_relative_to(SESSIONS_DIR.resolve()):
            raise ValueError(error)
        if not path.is_file():
            # Pi can expose a newly allocated path before writing the first turn.
            if allow_missing and not path.exists():
                return ""
            raise ValueError(error)
        with path.open("rb") as stream:
            header = json.loads(stream.readline(65536))
        if (not isinstance(header, dict) or header.get("type") != "session" or
                not isinstance(header.get("id"), str) or not header["id"].strip()):
            raise ValueError(error)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(error) from exc
    return str(path).lower() if os.name == "nt" else str(path)


def _advisor_snapshot(cfg: dict, key: str) -> dict:
    sessions = cfg.get("advisorSessions")
    local = sessions.get(key) if key and isinstance(sessions, dict) else None
    overridden = isinstance(local, dict)
    settings = _normalize_advisor(local if overridden else cfg.get("advisor"))
    if overridden:
        settings.update(scope="all", projects=[])
    return dict(settings, overridden=overridden, sessionAvailable=bool(key))


def advisor_snapshot(file: str | None = None) -> dict:
    key = _advisor_session_key(file, allow_missing=True) if file is not None else ""
    return _advisor_snapshot(load_pix_config(), key)


def update_session_advisor(file: str, patch: dict, *, expected: bool, override: bool | None) -> dict:
    if type(expected) is not bool or (override is not None and type(override) is not bool):
        raise ValueError("invalid advisor override")
    key = ""

    def mutate(cfg: dict) -> None:
        # Validate inside the same lock as purge cleanup, so a queued edit
        # cannot resurrect an override after its journal has been deleted.
        nonlocal key
        key = _advisor_session_key(file)
        sessions = cfg.get("advisorSessions")
        if not isinstance(sessions, dict):
            sessions = {}
        local = sessions.get(key)
        if isinstance(local, dict) != expected:
            raise AdvisorScopeChanged("advisor scope changed; refresh and retry")
        if override is False:
            sessions.pop(key, None)
            if not sessions:
                cfg.pop("advisorSessions", None)
            return
        current = _normalize_advisor(local if expected else cfg.get("advisor"))
        updated = _patch_advisor(current, patch)
        if expected or override is True:
            sessions[key] = dict(updated, scope="all", projects=[])
            cfg["advisorSessions"] = sessions
        else:
            cfg["advisor"] = updated

    return _advisor_snapshot(update_pix_config(mutate), key)


def get_skills_mode() -> str:
    """Skills 自动启用模式: 'auto' 自动 | 'ask' 每次询问 | 'off' 关闭。

    兼容旧布尔配置 skills_auto_enabled (True→auto, False→off)。
    """
    cfg = load_pix_config()
    v = str(cfg.get("skills_mode") or "")
    if v in ("auto", "ask", "off"):
        return v
    return "auto" if cfg.get("skills_auto_enabled", True) else "off"


def set_skills_mode(mode: str) -> None:
    cfg = load_pix_config()
    cfg["skills_mode"] = mode if mode in ("auto", "ask", "off") else "auto"
    save_pix_config(cfg)


def get_task_list_view() -> str:
    view = load_pix_config().get("task_list_view")
    return view if view in ("project", "time") else "project"


def set_task_list_view(view: str) -> None:
    if view not in ("project", "time"):
        raise ValueError(f"Unknown task list view: {view}")
    cfg = load_pix_config()
    cfg["task_list_view"] = view
    save_pix_config(cfg)


def get_pinned_sessions() -> list[str]:
    cfg = load_pix_config()
    return [str(x) for x in (cfg.get("pinned_sessions") or []) if x]


def is_session_pinned(file_path: str) -> bool:
    target = _norm_path(file_path)
    return any(_norm_path(x) == target for x in get_pinned_sessions())


def toggle_session_pinned(file_path: str) -> bool:
    cfg = load_pix_config()
    pins = [str(x) for x in (cfg.get("pinned_sessions") or []) if x]
    target = _norm_path(file_path)
    kept = [x for x in pins if _norm_path(x) != target]
    if len(kept) < len(pins):
        cfg["pinned_sessions"] = kept
        save_pix_config(cfg)
        return False
    kept.insert(0, str(file_path))
    cfg["pinned_sessions"] = kept
    save_pix_config(cfg)
    return True


def get_expanded_projects() -> set[str] | None:
    cfg = load_pix_config()
    raw = cfg.get("expanded_projects")
    if not isinstance(raw, list):
        return None
    return {_norm_path(x) for x in raw if x}


def set_project_expanded(path: str, expanded: bool) -> None:
    cfg = load_pix_config()
    raw = cfg.get("expanded_projects")
    cur = [str(x) for x in raw if x] if isinstance(raw, list) else []
    target = _norm_path(path)
    already = any(_norm_path(x) == target for x in cur)
    if already == bool(expanded):
        return
    cur = [x for x in cur if _norm_path(x) != target]
    if expanded:
        cur.append(str(path))
    cfg["expanded_projects"] = cur
    save_pix_config(cfg)


def set_all_projects_expanded(expanded: bool) -> None:
    cfg = load_pix_config()
    cfg["expanded_projects"] = [p["path"] for p in list_projects()] if expanded else []
    save_pix_config(cfg)


# ---------------------------------------------------------------- 归档会话 (Codex 风格 Archive)


def get_archived_sessions() -> list[str]:
    cfg = load_pix_config()
    return [str(x) for x in (cfg.get("archived_sessions") or []) if x]


def get_archived_norm_set() -> set[str]:
    return {_norm_path(x) for x in get_archived_sessions()}


def is_session_archived(file_path: str) -> bool:
    return _norm_path(file_path) in get_archived_norm_set()


def set_session_archived(file_path: str, archived: bool = True) -> None:
    cfg = load_pix_config()
    cur = [str(x) for x in (cfg.get("archived_sessions") or []) if x]
    target = _norm_path(file_path)
    cur = [x for x in cur if _norm_path(x) != target]
    if archived:
        cur.insert(0, str(file_path))
        # 归档时自动取消置顶
        pins = [str(x) for x in (cfg.get("pinned_sessions") or []) if _norm_path(x) != target]
        cfg["pinned_sessions"] = pins
    cfg["archived_sessions"] = cur
    save_pix_config(cfg)


# ---------------------------------------------------------------- 未读会话 (Codex 风格 Task Unread Dot)


def get_unread_sessions() -> list[str]:
    cfg = load_pix_config()
    return [str(x) for x in (cfg.get("unread_sessions") or []) if x]


def get_unread_norm_set() -> set[str]:
    sa_norms = get_superagent_session_norm_set() if not get_superagent_enabled() else set()
    arch_norms = get_archived_norm_set()
    return {
        _norm_path(x)
        for x in get_unread_sessions()
        if _norm_path(x) not in sa_norms and _norm_path(x) not in arch_norms
    }


def is_session_unread(file_path: str | None) -> bool:
    if not file_path:
        return False
    return _norm_path(file_path) in get_unread_norm_set()


def set_session_unread(file_path: str | None, unread: bool = True) -> None:
    if not file_path or str(file_path).startswith("__live__:"):
        return
    cfg = load_pix_config()
    cur = [str(x) for x in (cfg.get("unread_sessions") or []) if x]
    target = _norm_path(file_path)
    kept = [x for x in cur if _norm_path(x) != target]
    if unread:
        kept.insert(0, str(file_path))
    if kept != cur:
        cfg["unread_sessions"] = kept
        save_pix_config(cfg)


# ---------------------------------------------------------------- 已删除会话墓碑记录 (防止 Codex 增量同步将用户已删除的对话重新复活)


def record_deleted_session(file_path: str, session_id: str = "") -> None:
    cfg = load_pix_config()
    target_norm = _norm_path(file_path)
    del_files = [str(x) for x in (cfg.get("deleted_sessions") or []) if x]
    if not any(_norm_path(x) == target_norm for x in del_files):
        del_files.append(str(file_path))
    cfg["deleted_sessions"] = del_files

    sid = (session_id or "").strip()
    if not sid:
        stem = Path(file_path).stem
        if "_" in stem:
            sid = stem.rsplit("_", 1)[-1].strip()
    if sid:
        del_ids = [str(x) for x in (cfg.get("deleted_session_ids") or []) if x]
        if sid not in del_ids:
            del_ids.append(sid)
        cfg["deleted_session_ids"] = del_ids

    # 同步清理置顶/归档/未读列表中的残留项
    for k in ("pinned_sessions", "favorite_sessions", "archived_sessions", "unread_sessions"):
        cur = [str(x) for x in (cfg.get(k) or []) if x and _norm_path(x) != target_norm]
        cfg[k] = cur
    save_pix_config(cfg)


def get_deleted_sessions() -> tuple[set[str], set[str]]:
    """返回 (已删除文件路径 norm 集合, 已删除会话 UUID 集合)。"""
    cfg = load_pix_config()
    f_norms = {_norm_path(x) for x in (cfg.get("deleted_sessions") or []) if x}
    s_ids = {str(x).strip() for x in (cfg.get("deleted_session_ids") or []) if x}
    for f in (cfg.get("deleted_sessions") or []):
        stem = Path(str(f)).stem
        if "_" in stem:
            s_ids.add(stem.rsplit("_", 1)[-1].strip())
    return f_norms, s_ids


# ---------------------------------------------------------------- 会话专属草稿持久化 (drafts.json: 完全退出重启后仍保留各对话草稿与附件)

DRAFTS_FILE = PIX_DIR / "drafts.json"


def load_session_drafts() -> dict[str, dict]:
    raw = load_json(DRAFTS_FILE, {})
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for k, val in raw.items():
        if not isinstance(val, dict):
            continue
        txt = str(val.get("text") or "")
        atts = []
        for a in (val.get("attachments") or []):
            if isinstance(a, dict) and a.get("path") and Path(str(a["path"])).is_file():
                atts.append(a)
        if txt or atts:
            out[_norm_path(k) if not str(k).startswith("__") else str(k)] = {
                "text": txt,
                "attachments": atts,
            }
    return out


def save_session_drafts(drafts: dict[str, dict]) -> None:
    clean: dict[str, dict] = {}
    for k, val in (drafts or {}).items():
        if not k or k == "__void__" or not isinstance(val, dict):
            continue
        txt = str(val.get("text") or "")
        atts = [a for a in (val.get("attachments") or []) if isinstance(a, dict) and a.get("path")]
        if txt or atts:
            clean[str(k)] = {"text": txt, "attachments": atts}
    save_json(DRAFTS_FILE, clean)


def get_project_memory_enabled() -> bool:
    """Master gate for project memory and cross-session context injection (default on)."""
    cfg = load_pix_config()
    return bool(cfg.get("project_memory_enabled", True)) and _market_native_enabled(cfg, "pix-shared-memory")


def get_memory_auto_extract() -> bool:
    """Saved extraction preference, independent of the effective master/market gate."""
    return load_pix_config().get("memory_auto_extract", True) is not False


def get_memory_global_default() -> bool:
    """新增记忆默认作用于“所有工程”(全局) 还是当前工程; 需持久化以免重启后丢失。"""
    return bool(load_pix_config().get("memory_default_global", False))


def set_memory_global_default(enabled: bool) -> None:
    update_pix_config(lambda cfg: cfg.update(memory_default_global=bool(enabled)))


def set_project_memory_enabled(enabled: bool) -> None:
    update_pix_config(lambda cfg: cfg.update(project_memory_enabled=bool(enabled)))


def set_memory_auto_extract(enabled: bool) -> None:
    update_pix_config(lambda cfg: cfg.update(memory_auto_extract=bool(enabled)))


def get_neural_flow_enabled() -> bool:
    """是否启用「工程 2D 神经流程图」(含任务前后自动快照与架构 Diff 对比, 默认 True)。"""
    cfg = load_pix_config()
    return bool(cfg.get("neural_flow_enabled", True)) and _market_native_enabled(cfg, "pix-project-uml")


def set_neural_flow_enabled(enabled: bool) -> None:
    update_pix_config(lambda cfg: cfg.update(neural_flow_enabled=bool(enabled)))


def _market_native_enabled(cfg: dict, plugin_id: str) -> bool:
    states = cfg.get("market_native_enabled")
    enabled = states.get(plugin_id) if isinstance(states, dict) else None
    return enabled if isinstance(enabled, bool) else True


def get_market_native_enabled(plugin_id: str) -> bool:
    """Read marketplace state (default true), independent of feature opt-in or readiness."""
    return _market_native_enabled(load_pix_config(), plugin_id)


def set_market_native_enabled(plugin_id: str, enabled: bool) -> None:
    """Update the market gate without opting into or resetting feature preferences."""
    enabled = bool(enabled)

    def update(cfg: dict) -> None:
        if (plugin_id in ("pix-phone-monitor", "pix-feishu-bridge")
                and _market_native_enabled(cfg, plugin_id) != enabled):
            _apply_market_bridge_preference(cfg, plugin_id, enabled)
        states = cfg.get("market_native_enabled")
        cfg["market_native_enabled"] = {**(states if isinstance(states, dict) else {}), plugin_id: enabled}

    with _PIX_CFG_LOCK:
        if plugin_id in ("pix-cad-3d", "pix-game-engines"):
            from plugin_runtime import set_market_native_mcp_enabled

            set_market_native_mcp_enabled(plugin_id, enabled)
        elif plugin_id == "pix-remote-ssh":
            from plugin_runtime import sync_ssh_mcp_registration

            sync_ssh_mcp_registration(enabled)
        update_pix_config(update)


def _apply_market_bridge_preference(cfg: dict, plugin_id: str, enabled: bool) -> None:
    """Suppress legacy startup preferences while a bridge is disabled in the market."""
    saved_key = "market_native_prior_bridge_enabled"
    saved = cfg.get(saved_key)
    saved = saved.copy() if isinstance(saved, dict) else {}
    if plugin_id == "pix-phone-monitor":
        bridge, key, default = cfg, "phone_bridge_enabled", True
    else:
        feishu = cfg.get("feishu")
        bridge = feishu.copy() if isinstance(feishu, dict) else {}
        key, default = "enabled", False
    if enabled:
        prior = saved.pop(plugin_id, None)
        if isinstance(prior, bool):
            bridge[key] = prior
    else:
        saved[plugin_id] = bool(bridge.get(key, default))
        bridge[key] = False
    if plugin_id == "pix-feishu-bridge":
        cfg["feishu"] = bridge
    if saved:
        cfg[saved_key] = saved
    else:
        cfg.pop(saved_key, None)




