"""Extended Pix Web Host API routes (ported from legacy PySide6 dialogs/views).

Covers:
- Provider API Keys & Default Model (/api/auth, /api/auth/key, /api/settings/default-model)
- Long-Term Memory & /remember rules (/api/memory)
- Subagent Experts (/api/experts)
- Skills Workshop (/api/skills)
- Session Rename / Delete (/api/session/rename, /api/session)
- Git Branch Status (/api/project/git)
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from aiohttp import web

import config_store
import ext_store
import git_repository
import memory_store
import sessions_store
import subagent_manager

_NO_STORE = {"Cache-Control": "no-store"}


def _mask_secret(raw: str) -> str:
    s = (raw or "").strip()
    if len(s) <= 8:
        return "****" if s else ""
    return f"{s[:4]}...{s[-4:]}"


def register_extra_routes(app: web.Application, *, pi_install_lock=None, pi_busy=None, on_pi_changed=None) -> None:
    # ---- Auth & Default Model
    def _defaults(pid: str) -> tuple[str, str]:
        tpl = config_store.PROVIDER_SETUP.get(pid, {})
        url, api = config_store.DEFAULT_PROVIDER_BASE_URLS.get(pid, ("", ""))
        if pid == "openai":
            url, api = "https://api.openai.com/v1", "openai-responses"
        elif pid == "anthropic":
            url, api = "https://api.anthropic.com/v1", "anthropic-messages"
        return tpl.get("baseUrl", url), tpl.get("api", api)

    async def api_auth_list(_req: web.Request) -> web.Response:
        auth = config_store.read_auth()
        custom = config_store.load_custom_providers()
        providers = []
        for pid in dict.fromkeys([*config_store.KNOWN_PROVIDERS, *auth, *custom]):
            cred = auth.get(pid) if isinstance(auth.get(pid), dict) else {}
            entry = custom.get(pid) if isinstance(custom.get(pid), dict) else {}
            key = str(cred.get("key") or entry.get("apiKey") or "")
            oauth = cred.get("type") == "oauth" or bool(cred.get("access"))
            url, api = _defaults(pid)
            # Only expose display metadata, never headers, tokens or the full model record.
            models = [m for m in entry.get("models") or [] if isinstance(m, dict) and m.get("id")]
            providers.append({
                "id": pid, "label": config_store.KNOWN_PROVIDERS.get(pid, pid), "env_var": "",
                "configured": bool(key or cred.get("access")), "oauth": oauth,
                "saved": pid in auth or pid in custom,
                "masked_key": "" if oauth else _mask_secret(key),
                "base_url": entry.get("baseUrl") or "", "api": entry.get("api") or "",
                "preset_url": url, "preset_api": api,
                "models": [m["id"] for m in models],
                "details": [{"id": m["id"], "contextWindow": m.get("contextWindow"),
                             "reasoning": bool(m.get("reasoning")), "vision": "image" in (m.get("input") or [])}
                            for m in models],
            })
        dm = config_store.get_default_model()
        return web.json_response({
            "providers": providers,
            "default_model": {"provider": dm[0], "id": dm[1]} if dm else None,
        }, headers=_NO_STORE)

    def _saved_provider_auth(provider: str, base_url: str = "") -> tuple[str, str]:
        """Resolve stored (base_url, api_key) for a provider (mirrors Pix LoginDialog._sync_models)."""
        auth = config_store.read_auth()
        custom = config_store.load_custom_providers()
        pid = provider.strip()
        pcfg = custom.get(pid) if (pid and isinstance(custom.get(pid), dict)) else None
        if not pid and base_url.strip():
            norm_target = config_store.normalize_base_url(base_url)
            for k, v in custom.items():
                if isinstance(v, dict) and v.get("baseUrl") and config_store.normalize_base_url(str(v["baseUrl"])) == norm_target:
                    pid, pcfg = k, v
                    break
        eff_url = str((pcfg or {}).get("baseUrl") or _defaults(pid)[0]).strip()
        auth_entry = auth.get(pid) if (pid and isinstance(auth.get(pid), dict)) else {}
        if auth_entry.get("type") == "oauth" or auth_entry.get("access"):
            return eff_url, ""
        if base_url and config_store.normalize_base_url(base_url) != config_store.normalize_base_url(eff_url):
            return eff_url, ""
        return eff_url, str(auth_entry.get("key") or (pcfg or {}).get("apiKey") or "").strip()

    def _valid_url(value: str) -> bool:
        from urllib.parse import urlsplit
        try:
            url = urlsplit(config_store.normalize_base_url(value))
            return bool(url.scheme in ('http', 'https') and url.hostname and url.username is None
                        and not url.query and not url.fragment and not any(c.isspace() for c in value))
        except ValueError:
            return False

    async def api_auth_save(req: web.Request) -> web.Response:
        body = await req.json()
        provider = str(body.get("provider") or "").strip()
        api_key = str(body.get("api_key") or "").strip()
        base_url = str(body.get("base_url") or "").strip()
        if not provider:
            return web.json_response({"ok": False, "error": "provider 必填"}, status=400)
        if provider == '__custom__' or '/' in provider or len(provider) > 128:
            return web.json_response({'error': 'Provider ID 无效'}, status=400)
        cred = config_store.read_auth().get(provider) or {}
        if cred.get('type') == 'oauth' or cred.get('access'):
            return web.json_response({'error': '不能用 API Key 覆盖 OAuth 登录，请新建接入点'}, status=409)
        if body.get('create') and (cred or provider in config_store.load_custom_providers()):
            return web.json_response({'error': 'Provider ID 已存在'}, status=409)
        if base_url and not _valid_url(base_url):
            return web.json_response({'error': '请检查 Base URL（仅支持 HTTP/HTTPS 地址）'}, status=400)
        _, saved_key = await asyncio.to_thread(_saved_provider_auth, provider, base_url)
        if not api_key and not saved_key:
            return web.json_response({'error': '请填写 API Key，更改地址后需重新输入'}, status=400)
        models=str(body.get('models') or '')
        if any(x.strip().lower().endswith('.json') for x in models.replace('\n',',').split(',')):
            raise web.HTTPBadRequest(text='请输入模型 ID，而非本地文件')
        # Leave saved credentials (including environment variable references) in place.
        provider, changed, count = await asyncio.to_thread(
            config_store.upsert_provider_and_key, provider, api_key, base_url, str(body.get('api') or ''), models)
        return web.json_response({'ok': True, 'provider': provider, 'models_changed': changed,
                                  'count': count, 'masked_key': _mask_secret(api_key or saved_key)})

    async def fetch_models(req: web.Request) -> web.Response:
        body = await req.json()
        provider = str(body.get("provider") or "").strip()
        raw_url = str(body.get("base_url") or "").strip()
        raw_key = str(body.get("api_key") or "").strip()
        saved_url, saved_key = await asyncio.to_thread(_saved_provider_auth, provider, raw_url)
        eff_url = raw_url or saved_url
        eff_key = raw_key or saved_key
        if not raw_key and saved_key.isupper() and '_' in saved_key:
            eff_key = os.environ.get(saved_key, saved_key).strip()
        if eff_url and not _valid_url(eff_url):
            return web.json_response({'error': '请检查 Base URL（仅支持 HTTP/HTTPS 地址）'}, status=400)
        if not eff_url:
            return web.json_response({"ok": False, "models": [], "error": "请先填写 Base URL 后再拉取模型列表"}, status=400)
        if not eff_key:
            return web.json_response({"ok": False, "models": [], "error": "请先填写 API Key（或先保存凭据）后再拉取模型"}, status=400)
        ok, ids, error = await asyncio.to_thread(config_store.fetch_openai_models, eff_url, eff_key)
        # Upstream errors can echo authorization headers.
        return web.json_response({"ok": ok, "models": ids, "error": error.replace(eff_key, '****')},
                                 status=200 if ok else 400)

    async def api_auth_delete(req: web.Request) -> web.Response:
        body = await req.json()
        provider = str(body.get("provider") or "").strip()
        if not provider:
            return web.json_response({"ok": False, "error": "provider 必填"}, status=400)
        config_store.remove_provider(provider, remove_models_entry=True)
        default = config_store.get_default_model()
        if default and default[0] == provider:
            config_store.clear_default_model()
        return web.json_response({"ok": True, "provider": provider})

    async def api_default_model(req: web.Request) -> web.Response:
        body = await req.json()
        provider = str(body.get("provider") or "").strip()
        model_id = str(body.get("model") or "").strip()
        if not provider or not model_id:
            return web.json_response({"ok": False, "error": "provider 与 model 必填"}, status=400)
        config_store.set_default_model(provider, model_id)
        return web.json_response({"ok": True, "default_model": {"provider": provider, "id": model_id}})

    # ---- Long-Term Memory & /remember
    async def api_memory_list(req: web.Request) -> web.Response:
        q = req.query.get("q", "").strip()
        proj = req.query.get("project", "").strip()
        proj_key = config_store._path_key(proj) if proj and not config_store.is_projectless(proj) else ""
        rows = await asyncio.to_thread(memory_store.search_observations, q, proj_key, 80)
        stats = await asyncio.to_thread(memory_store.stats)
        return web.json_response({"items": rows, "stats": stats})

    async def api_memory_add(req: web.Request) -> web.Response:
        body = await req.json()
        content = str(body.get("content") or "").strip()
        if not content:
            return web.json_response({"ok": False, "error": "记忆内容为空"}, status=400)
        category = str(body.get("category") or "rule").strip()
        scope_global = bool(body.get("global", False))
        proj = str(body.get("project") or "").strip()
        proj_key = "" if scope_global else (config_store._path_key(proj) if proj else "")
        res = await asyncio.to_thread(
            memory_store.add_observation,
            content,
            project=proj_key,
            category=category,
            tags=str(body.get("tags") or "web-ui"),
            confidence="high" if category in ("rule", "correction") else "normal",
        )
        return web.json_response({"ok": bool(res.get("id")), **res})

    async def api_memory_delete(req: web.Request) -> web.Response:
        try:
            obs_id = int(req.match_info["id"])
        except ValueError:
            return web.json_response({"ok": False, "error": "无效 ID"}, status=400)
        ok = await asyncio.to_thread(memory_store.delete_observation, obs_id)
        return web.json_response({"ok": ok})

    # ---- Subagent Experts
    async def api_experts_list(_req: web.Request) -> web.Response:
        all_exp = subagent_manager.load_experts()
        builtin_ids = set(subagent_manager.BUILTIN_EXPERTS)
        items = [
            {
                "name": name,
                "builtin": name in builtin_ids,
                "description": spec.get("description", ""),
                "model": spec.get("model", "auto"),
                "tools": spec.get("tools", []),
                "appendSystemPrompt": spec.get("appendSystemPrompt", ""),
                "maxTurns": spec.get("maxTurns", 20),
            }
            for name, spec in all_exp.items()
        ]
        return web.json_response({"experts": items})

    async def api_experts_save(req: web.Request) -> web.Response:
        body = await req.json()
        name = str(body.get("name") or "").strip().lower().replace(" ", "-")
        name = "".join(c for c in name if c.isalnum() or c in "-_.")[:48]
        desc = str(body.get("description") or "").strip()
        tools = [str(t).strip() for t in (body.get("tools") or []) if str(t).strip()]
        if not name or not desc or not tools:
            return web.json_response({"ok": False, "error": "专家名、描述和工具列表必填"}, status=400)
        p = subagent_manager.experts_file()
        cur: dict[str, Any] = {}
        if p.is_file():
            try:
                cur = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur = {}
        cur[name] = {
            "description": desc,
            "model": str(body.get("model") or "auto").strip() or "auto",
            "tools": [t for t in tools if t not in ("dispatch_subagent", "task")],
            "appendSystemPrompt": str(body.get("appendSystemPrompt") or "").strip(),
            "maxTurns": max(5, min(60, int(body.get("maxTurns") or 20))),
        }
        subagent_manager.save_experts(cur)
        return web.json_response({"ok": True, "name": name})

    async def api_experts_delete(req: web.Request) -> web.Response:
        name = req.match_info["name"]
        if name in subagent_manager.BUILTIN_EXPERTS:
            return web.json_response({"ok": False, "error": "内置专家不可删除"}, status=400)
        p = subagent_manager.experts_file()
        if not p.is_file():
            return web.json_response({"ok": False, "error": "未找到自定义专家"}, status=404)
        cur = json.loads(p.read_text(encoding="utf-8"))
        if name not in cur:
            return web.json_response({"ok": False, "error": "未找到自定义专家"}, status=404)
        cur.pop(name, None)
        subagent_manager.save_experts(cur)
        return web.json_response({"ok": True})

    # ---- Skills Workshop
    async def api_skills_list(_req: web.Request) -> web.Response:
        return web.json_response({"skills": await asyncio.to_thread(ext_store.installed_skills)})

    async def api_skills_save(req: web.Request) -> web.Response:
        body = await req.json()
        name = str(body.get("name") or "").strip()
        desc = str(body.get("description") or "").strip()
        content = str(body.get("content") or "").strip()
        if not name or not content:
            return web.json_response({"ok": False, "error": "技能名与内容必填"}, status=400)
        ok, msg = await asyncio.to_thread(ext_store.save_workshop_skill, name, desc, content)
        return web.json_response({"ok": ok, "message": msg}, status=200 if ok else 400)

    async def api_skills_delete(req: web.Request) -> web.Response:
        name = req.match_info["name"]
        ok, msg = await asyncio.to_thread(ext_store.remove_skill, name)
        return web.json_response({"ok": ok, "message": msg}, status=200 if ok else 400)

    # ---- Session Rename & Delete
    async def api_session_rename(req: web.Request) -> web.Response:
        body = await req.json()
        sf = str(body.get("file") or "").strip()
        title = str(body.get("title") or "").strip()
        if not sf or not title:
            return web.json_response({"ok": False, "error": "file 与 title 必填"}, status=400)
        config_store.set_session_name(sf, title, automatic=False)
        return web.json_response({"ok": True, "file": sf, "title": title})

    async def api_session_delete(req: web.Request) -> web.Response:
        # The sidebar sends DELETE /api/session?file=..., older callers may send a JSON body.
        sf = req.query.get("file", "").strip()
        if not sf:
            try:
                body = await req.json()
            except ValueError:
                body = {}
            sf = str((body or {}).get("file") or "").strip()
        if not sf:
            return web.json_response({"ok": False, "error": "file 必填"}, status=400)
        if not Path(sf).is_file():
            return web.json_response({"ok": False, "error": "对话文件不存在或已被删除"}, status=404)
        ok = await asyncio.to_thread(sessions_store.delete_session, sf)
        if ok:
            try:
                config_store.set_session_archived(sf, False)
                config_store.set_session_unread(sf, False)
            except Exception:  # noqa: BLE001 - metadata cleanup must not fail the delete
                pass
        return web.json_response({"ok": bool(ok)})

    # ---- Git Status for Active Project
    async def api_project_git(req: web.Request) -> web.Response:
        path = req.query.get("path", "").strip()
        if not path or config_store.is_projectless(path) or not Path(path).is_dir():
            return web.json_response({"is_git": False, "branch": ""})
        try:
            repo = await asyncio.to_thread(git_repository.inspect_repository, path)
            return web.json_response({
                "is_git": repo is not None,
                "branch": getattr(repo, "branch", "") or "",
                "root": getattr(repo, "root", "") or "",
            })
        except Exception:  # noqa: BLE001
            return web.json_response({"is_git": False, "branch": ""})

    async def pi_versions(_req: web.Request) -> web.Response:
        import pi_backend
        local, latest = await asyncio.to_thread(pi_backend.check_pi_update)
        return web.json_response({"local": local, "latest": latest})

    # ---- Skill 导入 (本地目录 / github:owner/repo / GitHub 链接)
    async def api_skills_import(req: web.Request) -> web.Response:
        import skill_import
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        ref = str((body or {}).get("ref") or "").strip()
        if not ref or len(ref) > 1024:
            return web.json_response({"ok": False, "error": "导入来源必填（本地目录 / github:owner/repo）"}, status=400)
        try:
            res = await asyncio.to_thread(
                skill_import.import_skill,
                ref,
                name=str((body or {}).get("name") or "").strip(),
                overwrite=bool((body or {}).get("overwrite")),
                with_deps=bool((body or {}).get("with_deps")),
            )
            return web.json_response(res, headers=_NO_STORE)
        except (ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_skills_toggle(req: web.Request) -> web.Response:
        """启用/停用已安装技能：写入 settings.json 的 `-<path>` 条目（Pi 与 Pix 都遵守）。"""
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        name = str((body or {}).get("name") or "").strip()
        enabled = bool((body or {}).get("enabled"))
        try:
            await asyncio.to_thread(ext_store.set_skill_enabled, name, enabled)
        except (ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "name": name, "enabled": enabled,
                                  "restart_hint": "新会话生效"}, headers=_NO_STORE)

    async def api_skills_imported(_req: web.Request) -> web.Response:
        import skill_import
        return web.json_response({"items": await asyncio.to_thread(skill_import.list_imported)},
                                 headers=_NO_STORE)

    async def api_skills_imported_delete(req: web.Request) -> web.Response:
        import skill_import
        name = req.match_info["name"]
        ok = await asyncio.to_thread(skill_import.remove_imported_skill, name)
        if not ok:
            return web.json_response({"ok": False, "error": "未找到由 Pix 导入的该技能"}, status=404,
                                     headers=_NO_STORE)
        return web.json_response({"ok": True}, headers=_NO_STORE)

    # ---- pi CLI 更新 (移植自 Pix main_window._auto_check_pi_update / ui.pi_update) ----
    def _pi_custom_path() -> bool:
        return bool(config_store.load_pix_config().get("pi_command") or os.environ.get("PIX_PI_COMMAND"))

    async def pi_update_check(req: web.Request) -> web.Response:
        """自动(静默)检查: GET /api/pi/update/check?manual=1&registry=...

        返回 current/latest/needs_update/dismissed/custom_path; 自动模式尊重 pi_update_check 开关。
        """
        import pi_backend
        manual = req.query.get("manual") == "1"
        registry = (req.query.get("registry") or "").strip() or None
        cfg = config_store.load_pix_config()
        if not manual and cfg.get("pi_update_check") is False:
            return web.json_response({"skipped": True, "reason": "disabled", "local": None, "latest": None})
        if _pi_custom_path():
            return web.json_response({"skipped": True, "reason": "custom_path",
                                      "local": await asyncio.to_thread(pi_backend.pi_cli_version), "latest": None})
        if not registry and manual:
            registry = str(cfg.get('npm_registry') or '').strip() or None
        local, latest = await asyncio.to_thread(pi_backend.check_pi_update, 8.0, registry)
        missing = await asyncio.to_thread(pi_backend.missing_pi_chunks) if manual and local else []
        needs = pi_backend.needs_update(local, latest)
        previous = cfg.get("pi_cli_previous_version")
        if not pi_backend.valid_pi_version(previous) or not pi_backend.needs_update(previous, local):
            previous = None
        dismissed = (not manual) and bool(latest) and cfg.get("pi_cli_dismissed_version") == latest
        return web.json_response({"local": local, "latest": latest, "needs_update": needs,
                                  "dismissed": dismissed, "custom_path": False, "registry": registry or "",
                                  "previous": previous, "missing_chunks": missing[:3]},
                                 headers={"Cache-Control": "no-store"})

    async def pi_update_dismiss(req: web.Request) -> web.Response:
        body = await req.json()
        ver = str((body or {}).get("version") or "").strip()[:32]
        if not re.fullmatch(r"\d+(?:\.\d+){0,3}", ver):
            return web.json_response({"ok": False, "error": "invalid version"}, status=400)
        def _save() -> None:
            cfg = config_store.load_pix_config()
            cfg["pi_cli_dismissed_version"] = ver
            config_store.save_pix_config(cfg)
        await asyncio.to_thread(_save)
        return web.json_response({"ok": True, "dismissed": ver})

    async def pi_update_set_registry(req: web.Request) -> web.Response:
        body = await req.json()
        reg = str((body or {}).get("registry") or "").strip()
        import pi_backend
        if not pi_backend.valid_pi_registry(reg):
            return web.json_response({"ok": False, "error": "invalid registry"}, status=400)
        def _save() -> None:
            cfg = config_store.load_pix_config()
            cfg["npm_registry"] = reg
            config_store.save_pix_config(cfg)
        await asyncio.to_thread(_save)
        return web.json_response({"ok": True, "registry": reg})

    async def pi_update_versions(req: web.Request) -> web.Response:
        import pi_backend
        registry = req.query.get("registry", "").strip()
        if _pi_custom_path() or not pi_backend.valid_pi_registry(registry):
            return web.json_response({"error": "无法查询该安装源"}, status=400)
        versions = await asyncio.to_thread(pi_backend.npm_pi_versions, registry)
        return web.json_response({"versions": versions}, headers=_NO_STORE)

    if pi_install_lock is None:
        pi_install_lock = asyncio.Lock()

    async def pi_update_run(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "请求格式错误"}, status=400)
        if pi_install_lock.locked():
            return web.json_response({"ok": False, "error": "Pi 版本切换正在进行中"}, status=409)
        if pi_busy and pi_busy():
            return web.json_response({"ok": False, "error": "有对话正在运行、排队或压缩，请等任务结束后再切换 Pi 版本。"}, status=409)
        async with pi_install_lock:
            return await _install_pi(body)

    async def _install_pi(body: dict) -> web.Response:
        import pi_backend
        registry = str(body.get("registry") or "").strip()
        if _pi_custom_path():
            return web.json_response({"ok": False, "error": "pi 使用自定义路径，请自行管理更新"}, status=400)
        if not pi_backend.valid_pi_registry(registry):
            return web.json_response({"ok": False, "error": "invalid registry"}, status=400)
        rollback = "rollback_to" in body
        target = body.get("rollback_to")
        if rollback and (not pi_backend.valid_pi_version(target) or body.get("confirm") is not True):
            return web.json_response({"ok": False, "error": "请确认要回退的完整版本号"}, status=400)
        current = await asyncio.to_thread(pi_backend.pi_cli_version)
        if rollback:
            if not current or current != body.get("from_version"):
                return web.json_response({"ok": False, "error": "当前版本未知或已变化，请重新检查"}, status=409)
            if not pi_backend.needs_update(target, current):
                return web.json_response({"ok": False, "error": "回退版本必须低于当前版本"}, status=400)
            argv = pi_backend.npm_install_pi_version(target, registry or None)
        else:
            # Pin the release displayed in the UI: a registry tag can change
            # between checking and installing. Never downgrade via this path.
            if 'update_to' in body:
                target = body['update_to']
                if (not pi_backend.valid_pi_version(target) or not pi_backend.needs_update(current, target)
                        or current != body.get('from_version')):
                    return web.json_response({'ok': False, 'error': '版本信息已变化，请重新检查。'}, status=409)
                argv = pi_backend.npm_install_pi_version(target, registry or None)
            else:
                argv = pi_backend.npm_install_pi_latest(registry or None)
        if not argv:
            return web.json_response({"ok": False, "error": "未找到 npm — 请先安装 Node.js LTS", "log": ""}, status=400)
        if registry:
            await asyncio.to_thread(config_store.update_pix_config, lambda cfg: cfg.update(npm_registry=registry))
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except OSError as exc:
            return web.json_response({"ok": False, "error": str(exc), "log": ""}, status=500)
        chunks: list[bytes] = []
        try:
            async def _drain() -> None:
                assert proc.stdout is not None
                while True:
                    chunk = await proc.stdout.read(4096)
                    if not chunk:
                        break
                    if sum(map(len, chunks)) < 256 * 1024:
                        chunks.append(chunk)
            await asyncio.wait_for(_drain(), timeout=600)
            code = await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.TimeoutError:
            proc.kill()
            code = -1
            chunks.append(b"\n[timeout] npm install exceeded 10 minutes")
        log = b"".join(chunks).decode("utf-8", "replace").strip()
        new_ver = await asyncio.to_thread(pi_backend.pi_cli_version) if code == 0 else None
        if code == 0 and (not new_ver or (target and new_ver != target)):
            expected = target or "latest"
            return web.json_response({"ok": False, "code": code, "log": log, "version": new_ver,
                                      "error": f"安装后版本校验失败：目标 {expected}，实际 {new_ver or '未知'}。请检查 npm 全局路径。"})
        if new_ver:
            missing = await asyncio.to_thread(pi_backend.missing_pi_chunks)

            def remember(cfg: dict) -> None:
                if rollback and not missing:
                    # Keep the problematic version out of automatic reminders only.
                    cfg["pi_cli_dismissed_version"] = current
                elif pi_backend.needs_update(current, new_ver):
                    cfg["pi_cli_previous_version"] = current
            try:
                await asyncio.to_thread(config_store.update_pix_config, remember)
            except OSError:
                log += "\n[warn] 未能保存版本记录"
            if missing:
                # Keep the previous known installation selectable even after a partial npm install.
                return web.json_response({"ok": False, "code": code, "log": log, "version": new_ver,
                                          "error": f"Pi CLI {new_ver} 缺少模块 {missing[0]}。请重新检查并回退到可用版本。"})
            # 刷新便携插件部署缓存并重写 mcp.json 指向新 pi (与 Pix _on_pi_cli_updated 一致)
            try:
                import plugin_runtime
                plugin_runtime._INSTALLED_RESULT_CACHE = None
                await asyncio.to_thread(plugin_runtime.ensure_portable_plugins_installed, force=True)
            except Exception:  # noqa: BLE001
                log += "\n[warn] 便携插件重载失败"
            if on_pi_changed:
                on_pi_changed()
        return web.json_response({"ok": code == 0, "code": code, "log": log, "version": new_ver,
                                  "needs_restart": bool(new_ver)})

    app.router.add_post("/api/pi/update/check", pi_update_check)
    app.router.add_get("/api/pi/update/check", pi_update_check)
    app.router.add_post("/api/pi/update/dismiss", pi_update_dismiss)
    app.router.add_post("/api/pi/update/registry", pi_update_set_registry)
    app.router.add_get("/api/pi/update/versions", pi_update_versions)
    app.router.add_post("/api/pi/update/run", pi_update_run)

    async def scheduled(_req: web.Request) -> web.Response:
        import scheduled_tasks_store
        tasks = await asyncio.to_thread(scheduled_tasks_store.list_tasks)
        return web.json_response({"tasks": [{"name": t.get("name"), "status": t.get("status")} for t in tasks]})

    async def worker_history(_req: web.Request) -> web.Response:
        import superagent_mcp_server
        snapshot = json.loads(await asyncio.to_thread(superagent_mcp_server.tool_list_workers, {}))
        return web.json_response({"tasks": [{"name": w.get("name") or w.get("workerId"), "status": w.get("status")} for w in snapshot["workers"] if isinstance(w, dict)]})

    app.router.add_get("/api/workers/history", worker_history)
    async def pi_local(req):
        import pi_backend
        return web.json_response({'version':await asyncio.to_thread(pi_backend.pi_cli_version)})
    app.router.add_get('/api/pi/local',pi_local)
    app.router.add_get("/api/pi/versions", pi_versions)
    app.router.add_get("/api/scheduled", scheduled)
    app.router.add_get("/api/auth", api_auth_list)
    app.router.add_post('/api/auth/models',fetch_models)
    app.router.add_post("/api/auth/key", api_auth_save)
    app.router.add_delete("/api/auth/key", api_auth_delete)
    app.router.add_post("/api/settings/default-model", api_default_model)
    app.router.add_get("/api/memory", api_memory_list)
    app.router.add_post("/api/memory", api_memory_add)
    app.router.add_delete("/api/memory/{id}", api_memory_delete)
    app.router.add_get("/api/experts", api_experts_list)
    app.router.add_post("/api/experts", api_experts_save)
    app.router.add_delete("/api/experts/{name}", api_experts_delete)
    app.router.add_get("/api/skills", api_skills_list)
    app.router.add_post("/api/skills", api_skills_save)
    app.router.add_post("/api/skills/toggle", api_skills_toggle)
    app.router.add_get("/api/skills/imported", api_skills_imported)
    app.router.add_post("/api/skills/import", api_skills_import)
    app.router.add_delete("/api/skills/imported/{name}", api_skills_imported_delete)
    app.router.add_delete("/api/skills/{name}", api_skills_delete)
    app.router.add_post("/api/session/rename", api_session_rename)
    app.router.add_delete("/api/session", api_session_delete)
    app.router.add_get("/api/project/git", api_project_git)
