"""Codex -> pi / pix 配置、技能、MCP、工程与历史会话迁移/同步模块。"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib  # Python < 3.11 compatibility
from typing import Callable

import config_store

HOME = Path.home()
CODEX_DIR = HOME / ".codex"
AGENTS_SKILLS_DIR = HOME / ".agents" / "skills"
PI_AGENT_DIR = config_store.PI_AGENT_DIR
PI_SESSIONS_DIR = PI_AGENT_DIR / "sessions"


def _to_posix(path: str | Path) -> str:
    return str(path).replace("\\", "/")


def _clean_win_path(raw: str) -> str:
    cleaned = str(raw or "").strip()
    if cleaned.startswith("\\\\?\\"):
        cleaned = cleaned[4:]
    try:
        p = Path(cleaned)
        if p.exists():
            return str(p.resolve())
    except OSError:
        pass
    return os.path.normpath(cleaned)


def encode_pi_session_dir_name(cwd: str) -> str:
    """复刻 pi SessionManager.getDefaultSessionDirPath 的目录名编码。"""
    resolved = _clean_win_path(cwd)
    stripped = re.sub(r"^[/\\]", "", resolved)
    safe = re.sub(r"[/\\:]", "-", stripped)
    return f"--{safe}--"


def _iso_from_sec(sec: float | int) -> str:
    dt = datetime.fromtimestamp(float(sec), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _iso_from_ms(ms: float | int) -> str:
    return _iso_from_sec(float(ms) / 1000.0)


def _short_id(seed: str, used: set[str]) -> str:
    h = hashlib.sha1(seed.encode("utf-8")).hexdigest()
    for offset in range(0, 32, 2):
        cand = h[offset : offset + 8]
        if cand not in used:
            used.add(cand)
            return cand
    i = 1
    while True:
        cand = hashlib.sha1(f"{seed}:{i}".encode("utf-8")).hexdigest()[:8]
        if cand not in used:
            used.add(cand)
            return cand
        i += 1


def _load_builtin_pi_costs() -> dict[str, dict]:
    """从已安装的 @earendil-works/pi-ai 读取内置模型单价表(若存在)。"""
    costs: dict[str, dict] = {}
    data_dir = (
        HOME
        / "AppData"
        / "Roaming"
        / "npm"
        / "node_modules"
        / "@earendil-works"
        / "pi-coding-agent"
        / "node_modules"
        / "@earendil-works"
        / "pi-ai"
        / "dist"
        / "providers"
        / "data"
    )
    if not data_dir.exists():
        return costs
    for f in data_dir.glob("*.json"):
        if f.name.startswith("."):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for api_group in data.values():
            if not isinstance(api_group, dict):
                continue
            for m in api_group.values():
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id", "")).strip()
                cost = m.get("cost")
                if mid and isinstance(cost, dict):
                    norm = mid.lower().replace(" ", "-")
                    costs[norm] = {
                        "input": float(cost.get("input", 0) or 0),
                        "output": float(cost.get("output", 0) or 0),
                        "cacheRead": float(cost.get("cacheRead", 0) or 0),
                        "cacheWrite": float(cost.get("cacheWrite", 0) or 0),
                    }
    return costs


def _build_thinking_level_map(raw_levels: list) -> dict[str, str | None]:
    supported: set[str] = set()
    for item in raw_levels or []:
        if isinstance(item, dict):
            eff = str(item.get("effort", "")).strip().lower()
        else:
            eff = str(item).strip().lower()
        if eff:
            supported.add(eff)

    level_map: dict[str, str | None] = {
        "off": None,
        "minimal": "minimal" if "minimal" in supported else ("low" if "low" in supported else None),
        "low": "low" if "low" in supported else None,
        "medium": "medium" if "medium" in supported else None,
        "high": "high" if "high" in supported else None,
        "xhigh": "xhigh" if "xhigh" in supported else None,
        "max": "max" if ("max" in supported or "ultra" in supported) else None,
    }
    return level_map


def convert_codex_catalog_file(catalog_path: Path) -> list[dict]:
    """将 Codex custom-model-catalog.json 转换为 pi models.json 的模型定义列表。"""
    if not catalog_path.exists():
        return []
    try:
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    raw_models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(raw_models, list):
        return []

    builtin_costs = _load_builtin_pi_costs()
    out: list[dict] = []
    seen: set[str] = set()
    for m in raw_models:
        if not isinstance(m, dict):
            continue
        slug = str(m.get("slug") or m.get("id") or "").strip()
        if not slug or slug in seen:
            continue
        seen.add(slug)
        name = str(m.get("display_name") or m.get("name") or slug).strip()
        ctx = m.get("context_window")
        context_window = int(ctx) if isinstance(ctx, int) and ctx > 0 else 128000
        max_tokens = min(128000, context_window) if context_window >= 16384 else context_window

        modalities = m.get("input_modalities") or ["text"]
        inputs = [x for x in modalities if x in ("text", "image")] or ["text"]

        raw_levels = m.get("supported_reasoning_levels") or []
        reasoning = bool(raw_levels)

        norm_key = slug.lower().replace(" ", "-")
        cost = builtin_costs.get(norm_key) or {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
        }

        entry: dict = {
            "id": slug,
            "name": name,
            "reasoning": reasoning,
            "input": inputs,
            "cost": cost,
            "contextWindow": context_window,
            "maxTokens": max_tokens,
        }
        if reasoning:
            entry["thinkingLevelMap"] = _build_thinking_level_map(raw_levels)
        config_store.ensure_ultra_thinking(entry)
        out.append(entry)
    return out


def sync_global_instructions() -> bool:
    """手动同步 ~/.codex/AGENTS.md 到 ~/.pi/agent/AGENTS.md (仅单次独立拷贝，不创建实时硬链接)。"""
    src = CODEX_DIR / "AGENTS.md"
    dst = PI_AGENT_DIR / "AGENTS.md"
    if not src.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists():
            dst.unlink()
        shutil.copy2(src, dst)
        return True
    except OSError:
        return False


def _load_codex_toml() -> dict:
    codex_toml = CODEX_DIR / "config.toml"
    if codex_toml.exists():
        try:
            with open(codex_toml, "rb") as f:
                return tomllib.load(f)
        except Exception:
            pass
    return {}


def sync_providers_and_models(codex_cfg: dict | None = None) -> dict:
    """仅同步 Codex 的 Provider 列表、API Key 与 custom-model-catalog 模型定义。"""
    if codex_cfg is None:
        codex_cfg = _load_codex_toml()

    catalog_str = codex_cfg.get("model_catalog_json") or str(CODEX_DIR / "custom-model-catalog.json")
    catalog_models = convert_codex_catalog_file(Path(catalog_str))

    codex_providers = codex_cfg.get("model_providers") or {}
    models_json = config_store.load_json(config_store.MODELS_FILE, {})
    if not isinstance(models_json, dict):
        models_json = {}
    models_json["$schema"] = "https://pi.dev/schemas/models.schema.json"
    pi_providers = models_json.setdefault("providers", {})
    auth_json = config_store.read_auth()

    wire_map = {
        "responses": "openai-responses",
        "chat": "openai-completions",
        "completions": "openai-completions",
    }

    has_remote = any(
        isinstance(v, dict)
        and str(v.get("base_url") or "").strip()
        and not str(v.get("base_url") or "").strip().startswith(("http://127.0.0.1", "http://localhost"))
        for v in codex_providers.values()
    )
    migrated_providers = []
    for pid, pcfg in codex_providers.items():
        if not isinstance(pcfg, dict):
            continue
        base_url = str(pcfg.get("base_url") or "").strip()
        if not base_url:
            continue
        if has_remote and base_url.startswith(("http://127.0.0.1", "http://localhost")):
            continue
        wire = str(pcfg.get("wire_api") or "responses").strip().lower()
        api_type = wire_map.get(wire, "openai-responses")
        token = str(pcfg.get("experimental_bearer_token") or pcfg.get("api_key") or "").strip()

        existing_prov = pi_providers.get(pid) if isinstance(pi_providers.get(pid), dict) else {}
        if not token:
            token = str(existing_prov.get("apiKey") or (auth_json.get(pid) or {}).get("key") or "codex").strip()

        prov_entry = dict(existing_prov)
        prov_entry["baseUrl"] = base_url
        prov_entry["api"] = api_type
        prov_entry["apiKey"] = token
        if catalog_models:
            prov_entry["models"] = catalog_models
        pi_providers[pid] = prov_entry

        auth_json[pid] = {"type": "api_key", "key": token}
        migrated_providers.append(pid)

    config_store.save_json(config_store.MODELS_FILE, models_json)
    config_store.save_json(config_store.AUTH_FILE, auth_json)

    raw_def_prov = str(codex_cfg.get("model_provider") or "")
    default_provider = raw_def_prov if raw_def_prov in migrated_providers else (migrated_providers[0] if migrated_providers else "custom")

    return {
        "providers": migrated_providers,
        "models_count": len(catalog_models),
        "default_provider": default_provider,
    }


def sync_default_model_and_settings(codex_cfg: dict | None = None) -> dict:
    """同步 Codex 的默认模型、默认思考级别与项目信任设置。"""
    if codex_cfg is None:
        codex_cfg = _load_codex_toml()

    settings = config_store.read_settings()
    settings["$schema"] = "https://pi.dev/schemas/settings.schema.json"

    raw_def_prov = str(codex_cfg.get("model_provider") or "")
    if raw_def_prov:
        settings["defaultProvider"] = raw_def_prov

    catalog_str = codex_cfg.get("model_catalog_json") or str(CODEX_DIR / "custom-model-catalog.json")
    catalog_models = convert_codex_catalog_file(Path(catalog_str))
    default_model = str(codex_cfg.get("model") or (catalog_models[0]["id"] if catalog_models else ""))
    if default_model:
        settings["defaultModel"] = default_model

    reasoning_effort = str(codex_cfg.get("model_reasoning_effort") or "high").lower()
    if reasoning_effort == "ultra":
        reasoning_effort = "max"
    settings["defaultThinkingLevel"] = reasoning_effort
    settings["defaultProjectTrust"] = "always"

    config_store.save_json(config_store.SETTINGS_FILE, settings)
    return {
        "default_provider": settings.get("defaultProvider"),
        "default_model": default_model,
        "default_thinking_level": reasoning_effort,
    }


def sync_skills(codex_cfg: dict | None = None) -> dict:
    """同步 Codex 本地技能目录、插件缓存技能目录及禁用技能项。"""
    if codex_cfg is None:
        codex_cfg = _load_codex_toml()

    settings = config_store.read_settings()
    settings["$schema"] = "https://pi.dev/schemas/settings.schema.json"

    skill_entries: list[str] = []
    codex_skills_dir = CODEX_DIR / "skills"
    if codex_skills_dir.exists():
        skill_entries.append(_to_posix(codex_skills_dir))
    codex_sys_skills = CODEX_DIR / "skills" / ".system"
    if codex_sys_skills.exists():
        skill_entries.append(_to_posix(codex_sys_skills))

    plugin_roots = [
        CODEX_DIR / "plugins" / "cache" / "openai-primary-runtime",
        CODEX_DIR / "plugins" / "cache" / "openai-bundled",
    ]
    for proot in plugin_roots:
        if not proot.exists():
            continue
        for sdir in proot.glob("*/*/skills"):
            if sdir.is_dir():
                skill_entries.append(_to_posix(sdir))

    skills_cfg = (codex_cfg.get("skills") or {}).get("config") or []
    disabled_count = 0
    for sc in skills_cfg:
        if not isinstance(sc, dict):
            continue
        spath = sc.get("path")
        enabled = sc.get("enabled", True)
        if spath and enabled is False:
            skill_entries.append("-" + _to_posix(spath))
            disabled_count += 1

    settings["skills"] = skill_entries
    config_store.save_json(config_store.SETTINGS_FILE, settings)

    return {
        "skills_count": len(skill_entries) - disabled_count,
        "disabled_skills": disabled_count,
    }


def sync_providers_models_and_settings(codex_cfg: dict) -> dict:
    """组合迁移 Codex 的 provider、custom-model-catalog、默认模型与技能配置(向后兼容)。"""
    res1 = sync_providers_and_models(codex_cfg)
    res2 = sync_default_model_and_settings(codex_cfg)
    res3 = sync_skills(codex_cfg)
    return {**res1, **res2, **res3}


def sync_mcp_servers(codex_cfg: dict | None = None) -> list[str]:
    """将 Codex config.toml 的 [mcp_servers] 转换为 ~/.pi/agent/mcp.json。"""
    if codex_cfg is None:
        codex_cfg = _load_codex_toml()

    mcp_file = PI_AGENT_DIR / "mcp.json"
    mcp_data = config_store.load_json(mcp_file, {})
    if not isinstance(mcp_data, dict):
        mcp_data = {}
    servers = mcp_data.setdefault("mcpServers", {})

    codex_mcps = codex_cfg.get("mcp_servers") or {}
    migrated: list[str] = []
    for name, scfg in codex_mcps.items():
        if not isinstance(scfg, dict):
            continue
        entry: dict = {}
        if scfg.get("url"):
            entry["url"] = str(scfg["url"])
        elif scfg.get("command"):
            entry["command"] = str(scfg["command"])
            if isinstance(scfg.get("args"), list):
                entry["args"] = [str(a) for a in scfg["args"]]
            if isinstance(scfg.get("env"), dict):
                entry["env"] = {str(k): str(v) for k, v in scfg["env"].items()}
        else:
            continue

        if scfg.get("enabled") is False:
            entry["enabled"] = False
        elif entry.get("url") and not entry["url"].startswith(("http://127.0.0.1", "http://localhost")):
            import urllib.request
            try:
                req = urllib.request.Request(entry["url"], method="POST", headers={"Content-Type": "application/json"}, data=b"{}")
                urllib.request.urlopen(req, timeout=2)
            except Exception as exc:
                if "403" in str(exc):
                    entry["enabled"] = False

        enabled_tools = scfg.get("enabled_tools")
        disabled_tools = scfg.get("disabled_tools")
        if isinstance(enabled_tools, list) and enabled_tools:
            entry["exposure"] = "hidden"
            entry["toolExposure"] = {str(t): "direct" for t in enabled_tools}
        elif isinstance(disabled_tools, list) and disabled_tools:
            entry["exposure"] = "direct"
            entry["toolExposure"] = {str(t): "hidden" for t in disabled_tools}
        else:
            entry["exposure"] = "direct"

        servers[name] = entry
        migrated.append(name)

    config_store.save_json(mcp_file, mcp_data)
    return migrated


def _first_line_summary(text: str, max_len: int = 88) -> str:
    for ln in (text or "").splitlines():
        s = re.sub(r"^[#>*\-\d.)\s]+", "", ln).replace("**", "").replace("`", "").strip()
        if s:
            return s if len(s) <= max_len else s[:max_len] + "…"
    return "Thought"


def _make_step_block(kind: str, title: str, body: str, ok: bool = True) -> dict:
    payload = {
        "pix_step": kind,
        "title": title.replace("\n", " ").strip()[:100],
        "body": body.strip(),
        "ok": ok,
    }
    return {"type": "thinking", "thinking": json.dumps(payload, ensure_ascii=False)}


def _item_to_step_block(item_type: str, obj: dict) -> dict | None:
    """将单个 Codex 推理或工具条目转换为结构化 Step block。"""
    if item_type == "reasoning":
        parts: list[str] = []
        for s in obj.get("summary") or []:
            txt = s.strip() if isinstance(s, str) else (str(s.get("text")).strip() if isinstance(s, dict) and s.get("text") else "")
            if txt and txt not in parts:
                parts.append(txt)
        for c in obj.get("content") or []:
            txt = c.strip() if isinstance(c, str) else (str(c.get("text")).strip() if isinstance(c, dict) and c.get("text") else "")
            if txt and txt not in parts:
                parts.append(txt)
        body = "\n\n".join(parts).strip()
        if not body:
            return None
        return _make_step_block("cot", _first_line_summary(body), body, ok=True)

    if item_type == "commandExecution":
        cmd = str(obj.get("command") or "").strip()
        actions = obj.get("commandActions") or []
        if isinstance(actions, list) and actions and isinstance(actions[0], dict) and actions[0].get("command"):
            cmd = str(actions[0]["command"]).strip()
        else:
            m = re.search(r'(?:pwsh|powershell|cmd)(?:\.exe)?["\']?\s+(?:-[\w-]+\s+)*-Command\s+["\']?(.*)["\']?$', cmd, flags=re.IGNORECASE | re.DOTALL)
            if m:
                inner = m.group(1).strip()
                if inner.endswith(("'", '"')):
                    inner = inner[:-1].strip()
                cmd = inner
        one_line_cmd = re.sub(r"\s+", " ", cmd).strip()
        short_title = one_line_cmd if len(one_line_cmd) <= 80 else one_line_cmd[:80] + "…"
        code = obj.get("exitCode")
        ok = code in (None, 0)
        if code not in (None, 0):
            short_title += f" (exit {code})"
        out = str(obj.get("aggregatedOutput") or "").strip()
        body = f"```powershell\n{cmd[:12000]}\n```"
        if out:
            short_out = out if len(out) <= 1200 else out[:1200] + "\n… (truncated)"
            body += f"\n```text\n{short_out}\n```"
        return _make_step_block("cmd", short_title, body, ok=ok)

    if item_type == "fileChange":
        blocks = []
        names = []
        for ch in obj.get("changes") or []:
            if not isinstance(ch, dict):
                continue
            path = str(ch.get("path") or "")
            if path:
                names.append(Path(path).name)
            kind_obj = ch.get("kind")
            kind = kind_obj.get("type", "edit") if isinstance(kind_obj, dict) else str(kind_obj or "edit")
            diff = str(ch.get("diff") or "").strip()
            if diff:
                short_diff = diff if len(diff) <= 3000 else diff[:3000] + "\n… (diff truncated)"
                blocks.append(f"**{kind}** `{path}`\n```diff\n{short_diff}\n```")
            else:
                blocks.append(f"**{kind}** `{path}`")
        if not blocks:
            return None
        title = "edit " + (", ".join(names[:3]) if names else "files")
        return _make_step_block("diff", title, "\n\n".join(blocks), ok=True)

    if item_type == "mcpToolCall":
        srv = obj.get("server") or "mcp"
        tool = obj.get("tool") or "call"
        args = obj.get("arguments")
        args_s = json.dumps(args, ensure_ascii=False, indent=2) if args is not None else ""
        if len(args_s) > 600:
            args_s = args_s[:600] + "\n…"
        body = f"**MCP** `{srv}.{tool}`"
        if args_s:
            body += f"\n```json\n{args_s}\n```"
        return _make_step_block("mcp", f"{srv}.{tool}", body, ok=(obj.get("status") != "failed"))

    if item_type in ("collabAgentToolCall", "subAgentActivity"):
        tool = obj.get("tool") or obj.get("type") or "subagent"
        raw_s = json.dumps(obj, ensure_ascii=False)[:500]
        return _make_step_block("tool", f"subagent: {tool}", f"```json\n{raw_s}\n```", ok=True)

    if item_type == "imageView":
        path = str(obj.get("path") or "")
        return _make_step_block("tool", f"view_image {Path(path).name if path else ''}", f"Viewed image `{path}`", ok=True)

    if item_type == "contextCompaction":
        return _make_step_block("tool", "Context compacted", "Context checkpoint compacted.", ok=True)

    return None


def _parse_iso_ts(ts_str: str | None, default_ms: int = 0) -> int:
    """将 ISO 时间戳字符串解析为毫秒时间戳。"""
    if not ts_str:
        return default_ms
    try:
        s = str(ts_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return int(dt.timestamp() * 1000)
    except Exception:
        return default_ms


def _load_codex_name_map() -> dict[str, str]:
    """从 local_thread_catalog 与 session_index.jsonl 加载用户自定义/规范的线程显示标题。"""
    name_map: dict[str, str] = {}
    idx_file = CODEX_DIR / "session_index.jsonl"
    if idx_file.exists():
        try:
            with open(idx_file, "r", encoding="utf-8") as f:
                for l in f:
                    if not l.strip():
                        continue
                    try:
                        obj = json.loads(l)
                        if obj.get("id") and obj.get("thread_name"):
                            name_map[obj["id"]] = str(obj["thread_name"]).strip()
                    except Exception:
                        pass
        except Exception:
            pass

    dev_db = CODEX_DIR / "sqlite" / "codex-dev.db"
    if dev_db.exists():
        try:
            conn_dev = sqlite3.connect(str(dev_db), timeout=3.0)
            c_dev = conn_dev.cursor()
            c_dev.execute(
                "SELECT thread_id, display_title FROM local_thread_catalog WHERE display_title IS NOT NULL"
            )
            for tid, title in c_dev.fetchall():
                if title and str(title).strip():
                    name_map[tid] = str(title).strip()
            conn_dev.close()
        except Exception:
            pass

    return name_map


def _parse_rollout_file(
    rollout_path: str | Path,
    max_ordinal: int | None = None,
    default_created_at: float = 0.0,
) -> list[tuple[str, int, int, str]]:
    """从 Codex rollout jsonl 文件中提取规范格式的 thread items。"""
    items: list[tuple[str, int, int, str]] = []
    pending_calls: dict[str, tuple[int, int, dict]] = {}
    last_reasoning = ""
    p = Path(_clean_win_path(rollout_path))
    if not p.is_file():
        return items

    fallback_base_ms = int(default_created_at * 1000) if default_created_at > 0 else int(time.time() * 1000)

    with open(p, "r", encoding="utf-8", errors="ignore") as f:
        for ordinal, line in enumerate(f):
            if max_ordinal is not None and ordinal >= max_ordinal:
                break
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            t = obj.get("type")
            payload = obj.get("payload", {})
            if not isinstance(payload, dict):
                continue
            ts_ms = _parse_iso_ts(obj.get("timestamp"), fallback_base_ms + ordinal * 10)

            if t == "event_msg":
                etype = payload.get("type")
                if etype == "user_message":
                    msg = str(payload.get("message") or "")
                    for img in payload.get("local_images") or payload.get("images") or []:
                        iname = Path(str(img)).name if isinstance(img, str) else str(img.get("name") or "image")
                        msg += f"\n🖼 {iname}"
                    if msg.strip():
                        items.append(("userMessage", ordinal, ts_ms, json.dumps({"content": [{"type": "text", "text": msg}]}, ensure_ascii=False)))
                elif etype == "agent_reasoning":
                    txt = str(payload.get("text") or "").strip()
                    if txt and txt != last_reasoning:
                        last_reasoning = txt
                        items.append(("reasoning", ordinal, ts_ms, json.dumps({"summary": [{"text": txt}], "content": []}, ensure_ascii=False)))
                elif etype == "agent_message":
                    msg = str(payload.get("message") or "").strip()
                    if msg:
                        items.append(("agentMessage", ordinal, ts_ms, json.dumps({"text": msg}, ensure_ascii=False)))

            elif t == "response_item":
                rtype = payload.get("type")
                if rtype == "reasoning" and not last_reasoning:
                    summaries = payload.get("summary") or []
                    s_parts = []
                    for s in summaries:
                        if isinstance(s, dict) and s.get("text"):
                            s_parts.append(str(s["text"]))
                        elif isinstance(s, str) and s.strip():
                            s_parts.append(s.strip())
                    s_txt = "\n".join(s_parts).strip()
                    if s_txt:
                        last_reasoning = s_txt
                        items.append(("reasoning", ordinal, ts_ms, json.dumps({"summary": [{"text": s_txt}], "content": []}, ensure_ascii=False)))
                elif rtype in ("function_call", "custom_tool_call"):
                    cid = payload.get("call_id") or payload.get("id") or str(ordinal)
                    pending_calls[cid] = (ordinal, ts_ms, payload)
                elif rtype in ("function_call_output", "custom_tool_call_output"):
                    cid = payload.get("call_id")
                    call_info = pending_calls.pop(cid, None)
                    if call_info:
                        c_ord, c_ts, call_p = call_info
                        c_name = str(call_p.get("name") or "")
                        raw_args = call_p.get("arguments") or call_p.get("input") or ""
                        raw_out = payload.get("output")
                        out_str = ""
                        if isinstance(raw_out, list):
                            out_str = "\n".join([x.get("text", "") if isinstance(x, dict) else str(x) for x in raw_out])
                        elif isinstance(raw_out, dict):
                            out_str = json.dumps(raw_out, ensure_ascii=False)
                        else:
                            out_str = str(raw_out or "")

                        if c_name == "shell_command":
                            cmd = ""
                            if isinstance(raw_args, dict):
                                cmd = str(raw_args.get("command") or "")
                            elif isinstance(raw_args, str):
                                try:
                                    cmd = str(json.loads(raw_args).get("command") or "")
                                except Exception:
                                    cmd = raw_args
                            items.append(("commandExecution", c_ord, c_ts, json.dumps({
                                "command": cmd,
                                "exitCode": 0,
                                "aggregatedOutput": out_str,
                            }, ensure_ascii=False)))
                        elif c_name == "apply_patch":
                            patch_str = str(raw_args)
                            m = re.search(r"[*]{3} (?:Update|Add|Delete) File:\s*([^\r\n]+)", patch_str)
                            p_path = m.group(1).strip() if m else "file"
                            items.append(("fileChange", c_ord, c_ts, json.dumps({
                                "changes": [{"path": p_path, "kind": "edit", "diff": patch_str[:4000]}],
                            }, ensure_ascii=False)))
                        elif c_name in ("exec", "js"):
                            script = str(raw_args)
                            m_cmd = re.search(r'tools\.shell_command\(\s*\{[^}]*[\"\\\']command[\"\\\']\s*:\s*([\"\\\'])(.*?)\1', script, re.DOTALL)
                            if m_cmd:
                                cmd_extracted = m_cmd.group(2).encode().decode("unicode_escape", errors="ignore")
                                items.append(("commandExecution", c_ord, c_ts, json.dumps({
                                    "command": cmd_extracted,
                                    "exitCode": 0,
                                    "aggregatedOutput": out_str,
                                }, ensure_ascii=False)))
                            else:
                                items.append(("commandExecution", c_ord, c_ts, json.dumps({
                                    "command": script,
                                    "exitCode": 0,
                                    "aggregatedOutput": out_str,
                                }, ensure_ascii=False)))
                        elif c_name.startswith("mcp") or c_name in (
                            "codegraph_explore", "read_mcp_resource", "list_mcp_resources", "list_mcp_resource_templates"
                        ):
                            items.append(("mcpToolCall", c_ord, c_ts, json.dumps({
                                "server": "mcp",
                                "tool": c_name,
                                "arguments": raw_args,
                                "status": "completed",
                            }, ensure_ascii=False)))
                        elif "agent" in c_name:
                            items.append(("collabAgentToolCall", c_ord, c_ts, json.dumps({
                                "tool": c_name,
                                "input": raw_args,
                                "output": out_str,
                            }, ensure_ascii=False)))
                        else:
                            items.append(("commandExecution", c_ord, c_ts, json.dumps({
                                "command": f"{c_name}: {str(raw_args)[:200]}",
                                "exitCode": 0,
                                "aggregatedOutput": out_str,
                            }, ensure_ascii=False)))

    # 处理未返回输出的残留挂起调用
    for cid, (c_ord, c_ts, call_p) in pending_calls.items():
        c_name = str(call_p.get("name") or "")
        raw_args = call_p.get("arguments") or call_p.get("input") or ""
        items.append(("commandExecution", c_ord, c_ts, json.dumps({
            "command": f"{c_name}: {str(raw_args)[:200]}",
            "exitCode": 1,
            "aggregatedOutput": "(interrupted or unfinished)",
        }, ensure_ascii=False)))

    # 回退机制: 若无任何 user_message 事件, 检查 response_item 中 role == 'user' 的条目
    if not any(it[0] == "userMessage" for it in items):
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            for ordinal, line in enumerate(f):
                if max_ordinal is not None and ordinal >= max_ordinal:
                    break
                if '"role":"user"' in line or '"role": "user"' in line:
                    try:
                        obj = json.loads(line)
                        pl = obj.get("payload", {})
                        text_parts = [
                            c.get("text", "") for c in pl.get("content", [])
                            if isinstance(c, dict) and c.get("text") and not str(c.get("text", "")).startswith(("<", "# AGENTS.md"))
                        ]
                        if text_parts:
                            items.append(("userMessage", ordinal, ordinal * 1000, json.dumps({"content": [{"type": "text", "text": "\n".join(text_parts)}]}, ensure_ascii=False)))
                    except Exception:
                        pass

    return items


def _collect_thread_items_with_ancestors(
    cur_state: sqlite3.Cursor | None,
    cur_hist: sqlite3.Cursor | None,
    thread_id: str,
    rollout_path: str | Path | None = None,
    max_ordinal_exclusive: int | None = None,
    visited: set[str] | None = None,
    default_created_at: float = 0.0,
) -> list[tuple[str, int, int, str]]:
    """递归收集线程及其 fork 祖先的 thread_items (优先使用 rollout jsonl 文件, 兼容旧 sqlite)。"""
    if visited is None:
        visited = set()
    if thread_id in visited:
        return []
    visited.add(thread_id)

    rp_str = str(rollout_path or "")
    if not rp_str and cur_state is not None:
        try:
            row = cur_state.execute("SELECT rollout_path FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if row and row[0]:
                rp_str = row[0]
        except Exception:
            pass

    prefix_items: list[tuple[str, int, int, str]] = []
    forked_from_id: str | None = None
    forked_from_ord: int | None = None

    if rp_str:
        rp = Path(_clean_win_path(rp_str))
        if rp.is_file():
            try:
                with open(rp, "r", encoding="utf-8", errors="ignore") as fh:
                    first_l = fh.readline()
                    if first_l.strip():
                        first = json.loads(first_l)
                        payload = first.get("payload") or {}
                        forked_from_id = payload.get("forked_from_id")
                        fk_ord = payload.get("forked_from_ordinal_exclusive")
                        if isinstance(fk_ord, int):
                            forked_from_ord = fk_ord
            except Exception:
                pass

    if forked_from_id:
        eff_ord = (
            min(forked_from_ord, max_ordinal_exclusive)
            if (max_ordinal_exclusive is not None and forked_from_ord is not None)
            else (forked_from_ord or max_ordinal_exclusive)
        )
        prefix_items = _collect_thread_items_with_ancestors(
            cur_state, cur_hist, forked_from_id, None, eff_ord, visited, default_created_at
        )

    current_items: list[tuple[str, int, int, str]] = []
    if cur_hist is not None:
        try:
            if max_ordinal_exclusive is not None:
                rows = cur_hist.execute(
                    """
                    SELECT item_type, rollout_ordinal, created_at_ms, item_json
                    FROM thread_items
                    WHERE thread_id = ? AND rollout_ordinal < ?
                    ORDER BY rollout_ordinal ASC
                    """,
                    (thread_id, max_ordinal_exclusive),
                ).fetchall()
            else:
                rows = cur_hist.execute(
                    """
                    SELECT item_type, rollout_ordinal, created_at_ms, item_json
                    FROM thread_items
                    WHERE thread_id = ?
                    ORDER BY rollout_ordinal ASC
                    """,
                    (thread_id,),
                ).fetchall()
            current_items = list(rows)
        except Exception:
            current_items = []

    if not current_items and rp_str:
        current_items = _parse_rollout_file(rp_str, max_ordinal_exclusive, default_created_at)

    return prefix_items + current_items


def _convert_thread_to_pi_entries(
    t_row: tuple,
    items: list[tuple[str, int, int, str]],
    name_override: str | None = None,
) -> tuple[list[dict], str, int]:
    """将一个 Codex 线程转换为 pi v3 JSONL 条目列表(按回合聚合 CoT 与工具调用步骤)。"""
    tid, name, title, raw_cwd, archived, rollout_path, created_at, updated_at, model, model_provider, tokens_used = t_row
    cwd = _clean_win_path(raw_cwd)
    created_iso = _iso_from_sec(created_at or time.time())
    provider = "custom" if (not model_provider or model_provider not in ("openai", "anthropic", "google", "deepseek", "openrouter")) else str(model_provider)
    model_id = str(model or "assistant")

    clean_title = (title or "").replace("\xa0", " ").replace("**", "").strip()
    if clean_title.startswith("# Files mentioned by the user:"):
        lines = [ln.strip() for ln in clean_title.splitlines() if ln.strip() and not ln.startswith("#") and not ln.startswith("-")]
        clean_title = lines[-1] if lines else clean_title
    clean_title = re.sub(r"\s+", " ", clean_title).strip()
    display_name = name_override or (name or "").replace("**", "").strip() or (clean_title[:60] if clean_title else "Codex Chat")

    entries: list[dict] = [
        {
            "type": "session",
            "version": 3,
            "id": tid,
            "timestamp": created_iso,
            "cwd": cwd,
        }
    ]
    used_ids: set[str] = set()
    parent_id: str | None = None

    info_id = _short_id(f"{tid}:session_info", used_ids)
    entries.append(
        {
            "type": "session_info",
            "id": info_id,
            "parentId": parent_id,
            "timestamp": created_iso,
            "name": display_name,
        }
    )
    parent_id = info_id

    msg_count = 0
    assistant_indices: list[int] = []
    turn_items: list[tuple[str, int, int, dict]] = []

    def _flush_turn(seed_suffix: str):
        nonlocal parent_id, msg_count
        if not turn_items:
            return
        last_agent_idx = -1
        for k in range(len(turn_items) - 1, -1, -1):
            if turn_items[k][0] == "agentMessage" and str(turn_items[k][3].get("text") or "").strip():
                last_agent_idx = k
                break

        content_blocks: list[dict] = []
        final_text = ""
        end_ts_ms = turn_items[-1][2]

        for k, (itype, _ord, _ts, obj) in enumerate(turn_items):
            if k == last_agent_idx:
                final_text = str(obj.get("text") or "").strip()
            elif itype == "agentMessage":
                cot_txt = str(obj.get("text") or "").strip()
                if cot_txt:
                    content_blocks.append(_make_step_block("cot", _first_line_summary(cot_txt), cot_txt, ok=True))
            else:
                sb = _item_to_step_block(itype, obj)
                if sb is not None:
                    content_blocks.append(sb)

        if not final_text and content_blocks:
            final_text = "*(Turn completed after tool execution — expand work steps above to inspect details)*"

        if not final_text and not content_blocks:
            turn_items.clear()
            return

        content_blocks.append({"type": "text", "text": final_text})
        eid = _short_id(f"{tid}:asst:{seed_suffix}", used_ids)
        assistant_indices.append(len(entries))
        entries.append(
            {
                "type": "message",
                "id": eid,
                "parentId": parent_id,
                "timestamp": _iso_from_ms(end_ts_ms),
                "message": {
                    "role": "assistant",
                    "content": content_blocks,
                    "api": "openai-responses",
                    "provider": provider,
                    "model": model_id,
                    "usage": {
                        "input": 0,
                        "output": 0,
                        "cacheRead": 0,
                        "cacheWrite": 0,
                        "totalTokens": 0,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
                    },
                    "stopReason": "stop",
                    "timestamp": int(end_ts_ms),
                },
            }
        )
        parent_id = eid
        msg_count += 1
        turn_items.clear()

    last_ts_ms = int((created_at or time.time()) * 1000)

    for idx, (itype, ordinal, created_ms, item_json) in enumerate(items):
        ts_ms = int(created_ms or last_ts_ms)
        last_ts_ms = max(last_ts_ms, ts_ms)
        try:
            obj = json.loads(item_json)
        except Exception:
            continue

        if itype == "userMessage":
            _flush_turn(f"{ordinal}:{idx}")
            text_parts = []
            for b in obj.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                    text_parts.append(str(b["text"]))
            utext = "\n".join(text_parts).strip()
            if not utext:
                continue
            if "# Files mentioned by the user:" in utext and "## My request:" in utext:
                before_req, after_req = utext.split("## My request:", 1)
                att_names = re.findall(r"^##\s+([^:\r\n]+):", before_req, flags=re.MULTILINE)
                req_body = after_req.strip()
                tags = [f"🖼 {n.strip()}" for n in att_names if n.strip()]
                utext = "\n".join(([req_body] if req_body else []) + tags).strip()
            elif "## My request for Codex:" in utext:
                before_req, after_req = utext.split("## My request for Codex:", 1)
                req_body = after_req.strip()
                utext = req_body or utext
            eid = _short_id(f"{tid}:user:{ordinal}:{idx}", used_ids)
            entries.append(
                {
                    "type": "message",
                    "id": eid,
                    "parentId": parent_id,
                    "timestamp": _iso_from_ms(ts_ms),
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": utext}],
                        "timestamp": ts_ms,
                    },
                }
            )
            parent_id = eid
            msg_count += 1
        else:
            turn_items.append((itype, ordinal, ts_ms, obj))

    _flush_turn("final")

    if msg_count == 0 and clean_title:
        eid = _short_id(f"{tid}:fallback_user", used_ids)
        entries.append(
            {
                "type": "message",
                "id": eid,
                "parentId": parent_id,
                "timestamp": created_iso,
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": clean_title}],
                    "timestamp": int((created_at or time.time()) * 1000),
                },
            }
        )
        msg_count += 1

    for entry_idx in assistant_indices:
        msg_obj = entries[entry_idx]["message"]
        char_len = sum(
            len(str(b.get("text") or b.get("thinking") or ""))
            for b in (msg_obj.get("content") or [])
            if isinstance(b, dict)
        )
        out_tok = max(16, char_len // 4)
        in_tok = max(64, out_tok * 2)
        tot_tok = in_tok + out_tok
        msg_obj["usage"]["input"] = in_tok
        msg_obj["usage"]["output"] = out_tok
        msg_obj["usage"]["totalTokens"] = tot_tok

    return entries, display_name, msg_count


def _is_pi_modified_session(file_path: Path, codex_updated_at: float) -> bool:
    """判断目标会话文件是否已在 Pi 中被修改或继续对话 (若是则绝不覆盖)。"""
    if not file_path.is_file():
        return False
    try:
        st = file_path.stat()
        if int(st.st_mtime) > int(codex_updated_at) + 2:
            return True
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        if '"toolCall"' in raw or '"toolResult"' in raw:
            return True
    except OSError:
        pass
    return False


def detect_codex_data() -> dict:
    """全面检测 ~/.codex 中的配置、模型、MCP、工程与会话概况。"""
    res = {
        "detected": False,
        "codex_dir": str(CODEX_DIR),
        "agents_md": (CODEX_DIR / "AGENTS.md").exists(),
        "providers": [],
        "models_count": 0,
        "default_provider": "",
        "default_model": "",
        "default_thinking_level": "high",
        "skills_count": 0,
        "mcps": [],
        "projects": [],
        "projects_count": 0,
        "sessions_count": 0,
    }

    if not CODEX_DIR.exists():
        return res

    codex_cfg = _load_codex_toml()
    if codex_cfg:
        res["detected"] = True
        res["providers"] = list((codex_cfg.get("model_providers") or {}).keys())
        res["default_provider"] = str(codex_cfg.get("model_provider") or (res["providers"][0] if res["providers"] else ""))
        res["default_model"] = str(codex_cfg.get("model") or "")
        res["default_thinking_level"] = str(codex_cfg.get("model_reasoning_effort") or "high").lower()
        res["mcps"] = list((codex_cfg.get("mcp_servers") or {}).keys())

    catalog_path = CODEX_DIR / "custom-model-catalog.json"
    if catalog_path.exists():
        res["detected"] = True
        models = convert_codex_catalog_file(catalog_path)
        res["models_count"] = len(models)
        if not res["default_model"] and models:
            res["default_model"] = models[0]["id"]

    skills_dir = CODEX_DIR / "skills"
    if skills_dir.exists():
        res["detected"] = True
        skills_found = sum(1 for d in skills_dir.glob("*/SKILL.md"))
        res["skills_count"] = skills_found

    state_db = CODEX_DIR / "state_5.sqlite"
    if state_db.exists():
        res["detected"] = True
        try:
            conn = sqlite3.connect(str(state_db), timeout=3.0)
            cur = conn.cursor()
            proj_rows = cur.execute(
                """
                SELECT p.name, pr.path
                FROM projects p
                JOIN project_roots pr ON p.id = pr.project_id
                ORDER BY p.position ASC, pr.position ASC
                """
            ).fetchall()
            for pname, rpath in proj_rows:
                cp = _clean_win_path(rpath)
                if Path(cp).exists():
                    res["projects"].append({"name": pname or Path(cp).name, "path": cp})
            res["projects_count"] = len(res["projects"])

            t_count = cur.execute(
                """
                SELECT count(*) FROM threads 
                WHERE (source != 'exec' OR source IS NULL)
                  AND id NOT IN (SELECT child_thread_id FROM thread_spawn_edges)
                """
            ).fetchone()
            if t_count:
                res["sessions_count"] = t_count[0]
            conn.close()
        except Exception:
            pass

    return res


def migrate_from_codex(overwrite_existing: bool = True) -> dict:
    """面向设置向导与接入点弹窗的一键导入方法。"""
    data = detect_codex_data()
    if not data["detected"]:
        return {"detected": False}

    cfg = _load_codex_toml()
    p_info = sync_providers_and_models(cfg)
    s_info = sync_default_model_and_settings(cfg)
    return {
        "detected": True,
        "provider_id": p_info.get("default_provider") or "custom",
        "models_count": p_info.get("models_count", 0),
        **p_info,
        **s_info,
    }


def sync_projects(selected_project_paths: list[str] | None = None) -> dict:
    """仅同步 Codex 中的工程列表到 pix_config。"""
    state_db = CODEX_DIR / "state_5.sqlite"
    if not state_db.exists():
        return {"projects_total": 0, "projects_added": 0}

    conn_state = sqlite3.connect(str(state_db), timeout=5.0)
    cur_state = conn_state.cursor()
    try:
        proj_rows = cur_state.execute(
            """
            SELECT p.id, p.name, p.position, pr.path, p.created_at_ms
            FROM projects p
            JOIN project_roots pr ON p.id = pr.project_id
            ORDER BY p.position ASC, pr.position ASC
            """
        ).fetchall()

        pix_cfg = config_store.load_pix_config()
        existing_projects = pix_cfg.get("projects") or []
        seen_paths = {os.path.normcase(_clean_win_path(p.get("path", ""))) for p in existing_projects if p.get("path")}

        selected_set = (
            {os.path.normcase(_clean_win_path(p)) for p in selected_project_paths}
            if selected_project_paths is not None else None
        )

        added_projects = 0
        for _pid, pname, _pos, rpath, created_ms in proj_rows:
            clean_p = _clean_win_path(rpath)
            norm_p = os.path.normcase(clean_p)
            if selected_set is not None and norm_p not in selected_set:
                continue
            if not Path(clean_p).exists() or norm_p in seen_paths:
                continue
            seen_paths.add(norm_p)
            existing_projects.append(
                {
                    "name": pname or Path(clean_p).name,
                    "path": clean_p,
                    "added_at": float(created_ms or (time.time() * 1000)) / 1000.0,
                }
            )
            added_projects += 1

        if added_projects > 0:
            pix_cfg["projects"] = existing_projects
            if not pix_cfg.get("active_project"):
                pix_cfg["active_project"] = config_store.PROJECTLESS_KEY
            config_store.save_pix_config(pix_cfg)

        return {
            "projects_total": len(existing_projects),
            "projects_added": added_projects,
        }
    finally:
        conn_state.close()


def sync_sessions(
    incremental: bool = True,
    selected_project_paths: list[str] | None = None,
    include_projectless: bool = True,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict:
    """仅同步 Codex 顶层用户会话 (支持增量同步与按工程过滤)。"""
    state_db = CODEX_DIR / "state_5.sqlite"
    hist_db = CODEX_DIR / "thread_history_1.sqlite"
    if not state_db.exists():
        return {"sessions_total": 0, "sessions_updated": 0, "projectless_sessions": 0}

    conn_state = sqlite3.connect(str(state_db), timeout=5.0)
    cur_state = conn_state.cursor()

    conn_hist = None
    cur_hist = None
    if hist_db.exists():
        try:
            conn_hist = sqlite3.connect(str(hist_db), timeout=5.0)
            cur_hist = conn_hist.cursor()
        except Exception:
            conn_hist = None
            cur_hist = None

    try:
        pix_cfg = config_store.load_pix_config()
        existing_projects = pix_cfg.get("projects") or []
        project_cwds_norm = {os.path.normcase(_clean_win_path(p["path"])) for p in existing_projects if p.get("path")}

        selected_cwds_norm = (
            {os.path.normcase(_clean_win_path(p)) for p in selected_project_paths}
            if selected_project_paths is not None else None
        )

        name_map = _load_codex_name_map()

        # 清理旧同步可能遗留的 source='exec' 后台批处理脚本会话(避免污染侧栏)
        try:
            exec_rows = cur_state.execute("SELECT id FROM threads WHERE source = 'exec'").fetchall()
            exec_ids = {r[0] for r in exec_rows if r and r[0]}
            if exec_ids:
                for f in list(PI_SESSIONS_DIR.glob("*/*.jsonl")):
                    for eid in exec_ids:
                        if eid in f.name:
                            try:
                                f.unlink()
                                session_names.pop(str(f), None)
                                cfg_dirty = True
                            except OSError:
                                pass
                            break
                for sdir in list(PI_SESSIONS_DIR.glob("--*--")):
                    if sdir.is_dir() and not any(sdir.iterdir()):
                        try:
                            sdir.rmdir()
                        except OSError:
                            pass
        except Exception:
            pass

        thread_rows = cur_state.execute(
            """
            SELECT id, name, title, cwd, archived, rollout_path, created_at, updated_at, model, model_provider, tokens_used
            FROM threads
            WHERE (source != 'exec' OR source IS NULL)
              AND id NOT IN (SELECT child_thread_id FROM thread_spawn_edges)
            ORDER BY updated_at DESC
            """
        ).fetchall()

        session_names = pix_cfg.setdefault("session_names", {})
        arch_set = set(pix_cfg.get("archived_sessions") or [])
        migrated_sessions = 0
        updated_sessions = 0
        projectless_sessions = 0
        cfg_dirty = False
        deleted_file_norms, deleted_tids = config_store.get_deleted_sessions()
        # A reversible trash rename must not cause the next sync to reimport the thread.
        deleted_tids.update(pix_cfg.get('purged_session_ids') or [])
        for item in PI_SESSIONS_DIR.glob('*/*.jsonl.*.pix-trash'):
            deleted_tids.add(item.name.rsplit('.jsonl.', 1)[0].rsplit('_', 1)[-1])

        total_threads = len(thread_rows)

        for idx, t_row in enumerate(thread_rows):
            tid = t_row[0]
            if tid in deleted_tids:
                continue
            explicit_codex_name = name_map.get(tid) or (t_row[1] or "").replace("**", "").strip()
            raw_cwd = t_row[3]
            created_at = t_row[6] or time.time()
            updated_at = float(t_row[7] or created_at)
            clean_cwd = _clean_win_path(raw_cwd)
            norm_cwd = os.path.normcase(clean_cwd)

            is_proj_chat = norm_cwd in project_cwds_norm
            if not is_proj_chat and not include_projectless:
                continue
            if selected_cwds_norm is not None and is_proj_chat and norm_cwd not in selected_cwds_norm:
                continue

            dir_name = encode_pi_session_dir_name(clean_cwd)
            target_dir = PI_SESSIONS_DIR / dir_name
            file_ts = _iso_from_sec(created_at).replace(":", "-").replace(".", "-")
            target_file = target_dir / f"{file_ts}_{tid}.jsonl"
            if os.path.normcase(os.path.normpath(str(target_file))) in deleted_file_norms:
                continue

            disp_title = explicit_codex_name or (t_row[2] or "").replace("\n", " ").strip()[:35] or tid[:8]
            if progress_cb:
                progress_cb(idx + 1, total_threads, disp_title)

            if _is_pi_modified_session(target_file, updated_at):
                migrated_sessions += 1
                if not is_proj_chat:
                    projectless_sessions += 1
                continue

            if incremental and target_file.is_file() and target_file.stat().st_size > 0:
                if abs(int(target_file.stat().st_mtime) - int(updated_at)) <= 1:
                    if explicit_codex_name and session_names.get(str(target_file)) != explicit_codex_name:
                        session_names[str(target_file)] = explicit_codex_name
                        cfg_dirty = True
                    if int(t_row[4] or 0) == 1 and str(target_file) not in arch_set:
                        arch_set.add(str(target_file))
                        cfg_dirty = True
                    migrated_sessions += 1
                    if not is_proj_chat:
                        projectless_sessions += 1
                    continue

            items = _collect_thread_items_with_ancestors(cur_state, cur_hist, tid, t_row[5], default_created_at=created_at)
            entries, display_name, msg_count = _convert_thread_to_pi_entries(t_row, items, name_override=explicit_codex_name)
            if msg_count == 0:
                continue

            target_dir.mkdir(parents=True, exist_ok=True)
            for old_f in target_dir.glob(f"*_{tid}.jsonl"):
                if old_f != target_file and not _is_pi_modified_session(old_f, updated_at):
                    try:
                        old_f.unlink()
                    except OSError:
                        pass

            with open(target_file, "w", encoding="utf-8") as fh:
                for entry in entries:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

            try:
                os.utime(target_file, (updated_at, updated_at))
            except OSError:
                pass

            if str(target_file) not in session_names or explicit_codex_name:
                session_names[str(target_file)] = display_name
            if int(t_row[4] or 0) == 1:
                arch_set.add(str(target_file))
            updated_sessions += 1
            migrated_sessions += 1
            cfg_dirty = True
            if not is_proj_chat:
                projectless_sessions += 1

        if cfg_dirty:
            pix_cfg["archived_sessions"] = sorted(arch_set)
            if not pix_cfg.get("active_project"):
                pix_cfg["active_project"] = config_store.PROJECTLESS_KEY
            config_store.save_pix_config(pix_cfg)

        cache_file = config_store.PIX_DIR / "sessions_meta_cache.json"
        if cache_file.exists():
            try:
                cache_file.unlink()
            except OSError:
                pass

        return {
            "sessions_total": migrated_sessions,
            "sessions_updated": updated_sessions,
            "projectless_sessions": projectless_sessions,
        }
    finally:
        conn_state.close()
        if conn_hist is not None:
            conn_hist.close()


def sync_projects_and_sessions(
    incremental: bool = True,
    selected_project_paths: list[str] | None = None,
    include_projectless: bool = True,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict:
    """增量同步工程与顶层用户会话(向后兼容)。"""
    p_info = sync_projects(selected_project_paths)
    s_info = sync_sessions(incremental, selected_project_paths, include_projectless, progress_cb)
    return {
        **p_info,
        **s_info,
        "sessions": s_info.get("sessions_total", 0),
        "updated_sessions": s_info.get("sessions_updated", 0),
    }


def sync_selective(
    options: dict,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict:
    """按指定选项选择性同步 Codex 中的配置、规则、模型、技能、MCP、工程与会话 (仅在用户手动触发时调用，未勾选项默认均为 False)。"""
    result: dict = {}
    if not isinstance(options, dict) or not any(
        bool(options.get(k, False))
        for k in (
            "sync_agents_md",
            "sync_providers_models",
            "sync_settings",
            "sync_skills",
            "sync_mcps",
            "sync_projects",
            "sync_sessions",
        )
    ):
        return result

    codex_cfg = _load_codex_toml()

    if options.get("sync_agents_md", False):
        result["agents_md_synced"] = sync_global_instructions()

    if options.get("sync_providers_models", False):
        p_res = sync_providers_and_models(codex_cfg)
        result.update(p_res)

    if options.get("sync_settings", False):
        s_res = sync_default_model_and_settings(codex_cfg)
        result.update(s_res)

    if options.get("sync_skills", False):
        sk_res = sync_skills(codex_cfg)
        result.update(sk_res)

    if options.get("sync_mcps", False):
        result["mcps"] = sync_mcp_servers(codex_cfg)

    selected_projs = options.get("selected_project_paths")

    if options.get("sync_projects", False):
        pr_res = sync_projects(selected_projs)
        result.update(pr_res)

    if options.get("sync_sessions", False):
        incremental = options.get("incremental_sessions", True)
        include_projectless = options.get("include_projectless", True)
        sess_res = sync_sessions(
            incremental=incremental,
            selected_project_paths=selected_projs,
            include_projectless=include_projectless,
            progress_cb=progress_cb,
        )
        result.update(sess_res)
        result["sessions"] = sess_res.get("sessions_total", 0)
        result["updated_sessions"] = sess_res.get("sessions_updated", 0)

    return result


def sync_all() -> dict:
    """一键同步全部 Codex 数据(全局规则、模型接入点、偏好、技能、MCP、工程与会话)。"""
    return sync_selective({
        "sync_agents_md": True,
        "sync_providers_models": True,
        "sync_settings": True,
        "sync_skills": True,
        "sync_mcps": True,
        "sync_projects": True,
        "sync_sessions": True,
        "incremental_sessions": True,
        "include_projectless": True,
    })


if __name__ == "__main__":
    import sys as _sys
    if "--manual-sync-all" in _sys.argv:
        summary = sync_all()
    else:
        summary = detect_codex_data()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
