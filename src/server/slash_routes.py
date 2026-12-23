"""Slash command & skill catalog routes plus session lifecycle actions (archive, fork, export)."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
from typing import Any

from aiohttp import web

import config_store
import i18n
import sessions_store

_NO_STORE = {"Cache-Control": "no-store"}

BUILTIN_SLASH_SPECS: tuple[tuple[str, str, str, str, bool, list[str]], ...] = (
    ("new", "", "开启全新对话", "Start a new chat session", True, ["clear"]),
    ("schedule", "", "打开定时任务 (Scheduled tasks) 管理页", "Open Scheduled tasks manager page", True, ["scheduled", "automations"]),
    ("ssh", "[user@host]", "打开 SSH 远程开发工作站或快速连接远程主机 (如 /ssh root@192.168.0.101)", "Open Remote SSH workstation or quick-connect (e.g. /ssh root@192.168.0.101)", False, ["remote", "remote-ssh"]),
    ("market", "", "打开 Pix 插件市场", "Open the Pix plugin market", True, ["plugin-market", "plugins"]),
    ("dsh-context", "", "查看 DSH 上下文投影", "Inspect the DSH context projection", True, []),
    ("compact", "[instructions]", "压缩当前对话上下文以节省 token", "Compact conversation context to reduce token usage", False, []),
    ("model", "[provider/model]", "打开模型选择器或按名字切换模型", "Open model picker or switch to a model by name", False, ["cycle-model"]),
    ("thinking", "[level]", "设置或循环切换思考级别 (off/minimal/low/medium/high/xhigh/max)", "Set or cycle reasoning effort level", False, ["effort"]),
    ("transport", "[auto|ws|sse]", "切换流式传输协议: 默认 (auto) / 强制 WebSocket (ws) / 强制 SSE (sse)", "Switch streaming transport: Default (auto) / Force WebSocket (ws) / Force SSE (sse)", False, []),
    ("name", "<title>", "重命名当前对话标题", "Set the display name of the current chat", False, []),
    ("resume", "[query]", "在侧栏搜索并切换历史对话", "Search and switch to another saved session", False, []),
    ("fork", "", "从一条消息分叉到新对话", "Fork a new chat from a message", True, []),
    ("clone", "", "复制当前整个对话", "Clone the entire current chat", True, []),
    ("archive", "", "归档当前对话 (从活跃列表移入归档区)", "Archive the current chat session", True, []),
    ("unarchive", "", "取消归档当前对话", "Unarchive / restore the current chat session", True, []),
    ("archived", "", "打开已归档对话管理窗口", "Open Archived Chats manager dialog", True, []),
    ("copy", "", "复制最后一条助手回答到剪贴板", "Copy the last assistant response to clipboard", True, []),
    ("export", "", "导出当前会话为 Markdown 文档", "Export the current session as Markdown", True, []),
    ("mcp", "", "查看已配置的 MCP 服务器与工具状态", "Inspect configured MCP servers and tool exposure", True, []),
    ("skills", "[filter]", "查看本地与内置技能 (Skills) 开关", "Open Skills & extensions configuration", True, []),
    ("remember", "<rule>", "记住一条行为规则 (--global 全局生效), 跨会话纠正行为", "Remember a behavior rule (--global for all projects)", False, ["memorize"]),
    ("sync-codex", "", "从 Codex 同步配置、模型、技能、MCP 与历史对话", "Sync configs, models, skills, MCPs, and chats from Codex", True, ["codex-sync"]),
    ("login", "", "打开 API Key 与凭据管理对话框", "Open API key and provider credentials manager", True, []),
    ("models", "", "勾选启用 / 禁用模型列表", "Enable or disable models in the picker", True, []),
    ("pricing", "", "打开本地模型单价估算设置", "Open Local Pricing estimator settings", True, []),
    ("side-chat", "", "打开或关闭侧边临时对话", "Toggle ephemeral side chat drawer", True, ["sidechat"]),
    ("changelog", "", "查看 Pix 最近更新日志与用法说明", "View recent Pix changelog & usage hints", True, []),
    ("wizard", "", "打开安装 / 配置向导", "Open Setup Wizard", True, ["setup"]),
    ("theme", "[dark|light]", "切换深色 / 浅色界面主题", "Switch or toggle dark / light UI theme", False, []),
    ("lang", "[zh|en]", "切换中 / 英文界面语言", "Switch or toggle Chinese / English UI language", False, []),
    ("hotkeys", "", "显示全部快捷键列表", "Show active keyboard shortcuts", True, ["shortcuts"]),
    ("help", "", "显示全部 / 斜杠命令与技能使用帮助", "Show all / slash commands and skill shortcuts", True, ["commands", "?"]),
    ("quit", "", "退出 Pix 应用", "Exit Pix application", True, ["exit"]),
)


def build_slash_catalog() -> list[dict[str, Any]]:
    from composer_add_routes import discover_local_skills

    is_en = i18n.current() == "en"
    catalog: list[dict[str, Any]] = []
    for sk in discover_local_skills():
        sname = sk["name"]
        scmd = sk["cmd"]
        aliases = [sname.lower(), sname.lower().replace("-", ""), sname.lower().replace("_", "")]
        if sname.lower() == "computer-use":
            aliases.extend(["cua", "sky", "computer"])
        catalog.append({
            "name": sname,
            "skill_cmd": scmd,
            "display": f"/{sname}",
            "sub_display": f"/{scmd}",
            "insert": f"/{sname} ",
            "description": sk.get("description") or "",
            "kind": "skill",
            "immediate": False,
            "aliases": list(dict.fromkeys(aliases)),
        })
    for name, arg_hint, zh_desc, en_desc, immediate, extra_aliases in BUILTIN_SLASH_SPECS:
        catalog.append({
            "name": name,
            "display": f"/{name}" + (f" {arg_hint}" if arg_hint else ""),
            "insert": f"/{name}" + (" " if arg_hint else ""),
            "description": en_desc if is_en else zh_desc,
            "kind": "command",
            "immediate": bool(immediate and not arg_hint),
            "aliases": [name.lower(), *[a.lower() for a in extra_aliases]],
        })
    return catalog


def expand_skill_shorthands(text: str) -> str:
    """Rewrite `/<skill-name>` (including aliases like `/cua`) into `/skill:<skill-name>`."""
    from composer_add_routes import discover_local_skills

    skill_map: dict[str, str] = {}
    for sk in discover_local_skills():
        sname = sk["name"]
        skill_map[sname.lower()] = sname
        skill_map[sname.lower().replace("-", "")] = sname
        skill_map[sname.lower().replace("_", "")] = sname
    if "computer-use" in skill_map:
        for al in ("cua", "sky", "computer"):
            skill_map[al] = skill_map["computer-use"]
    if not skill_map:
        return text

    def _repl(m: re.Match[str]) -> str:
        tok = m.group(1)
        if tok.lower().startswith("skill:"):
            hit = skill_map.get(tok[6:].lower())
            return f"/skill:{hit}" if hit else m.group(0)
        hit = skill_map.get(tok.lower())
        return f"/skill:{hit}" if hit else m.group(0)

    return re.sub(r"(?:^|(?<=\s))/([A-Za-z0-9_.:-]+)(?=\s|$)", _repl, text)


def _valid_session_path(raw: object) -> Path | None:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
        return None
    p = Path(raw.strip())
    if p.suffix.lower() != ".jsonl":
        return None
    try:
        resolved = p.resolve()
        root = sessions_store._sessions_root().resolve()
        if resolved != root and root not in resolved.parents:
            return None
    except OSError:
        return None
    return resolved


def _fork_message_with_attachments(file: str, entry_id: str) -> dict[str, Any]:
    from attachment_routes import _decode_upload_base64, _save_upload_sync

    res = sessions_store.fork_session_file_at(file, entry_id)
    paths = list(res.get("attachments") or [])
    formats = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
    lost = 0
    budget = 24 * 1024 * 1024
    for i, image in enumerate(res.pop("images", [])):
        mime = str(image.get("mimeType") or "").lower()
        data = image.get("data")
        if i >= 6 or len(paths) >= 8 or mime not in formats or not isinstance(data, str) or len(data) > (budget * 4 // 3 + 4):
            lost += 1
            continue
        try:
            raw, _ = _decode_upload_base64(data)
            if len(raw) > budget or not raw:
                raise ValueError("invalid history image size")
            saved = _save_upload_sync(f"fork-image-{i + 1}.{formats[mime]}", mime, raw, provider="", model="")
            paths.append(saved["path"])
            budget -= len(raw)
        except (OSError, OverflowError, ValueError):
            lost += 1
    return {**res, "attachments": paths, "omitted_images": lost}


def register_slash_routes(app: web.Application) -> None:
    async def api_slash_catalog(_req: web.Request) -> web.Response:
        items = await asyncio.to_thread(build_slash_catalog)
        return web.json_response({"items": items}, headers=_NO_STORE)

    async def api_archived_list(_req: web.Request) -> web.Response:
        def _load():
            _bp, _pl, archived = sessions_store.list_all_grouped(limit_per_group=500, include_archived=False)
            folder_map = config_store.project_session_folder_map()
            out = []
            for s in archived:
                cwd = str(s.get("cwd") or "")
                project = folder_map.get(
                    config_store._path_key(cwd), config_store.PROJECTLESS_KEY
                ) if cwd else config_store.PROJECTLESS_KEY
                out.append({
                    "file": s.get("file", ""),
                    "title": (s.get("name") or s.get("preview") or "未命名对话").replace("**", "").strip(),
                    "cwd": cwd,
                    "project": project,
                    "messages": int(s.get("messages") or 0),
                    "mtime": float(s.get("mtime") or 0.0),
                })
            return out

        items = await asyncio.to_thread(_load)
        return web.json_response({"sessions": items}, headers=_NO_STORE)

    async def api_session_archive(req: web.Request) -> web.Response:
        body = await req.json()
        p = _valid_session_path(body.get("file"))
        if p is None or not p.is_file():
            return web.json_response({"ok": False, "error": "会话文件不存在"}, status=400)
        archived = body.get("archived", True) is not False
        await asyncio.to_thread(config_store.set_session_archived, str(p), archived)
        return web.json_response({"ok": True, "file": str(p), "archived": archived}, headers=_NO_STORE)

    async def api_session_fork(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "invalid request"}, status=400)
        p = _valid_session_path(body.get("file"))
        if p is None or not p.is_file():
            return web.json_response({"ok": False, "error": "会话文件不存在"}, status=400)
        if "entry_id" in body:
            entry_id = body["entry_id"]
            if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 512:
                return web.json_response({"ok": False, "error": "无效的分叉位置"}, status=400)
            try:
                res = await asyncio.to_thread(_fork_message_with_attachments, str(p), entry_id)
            except ValueError:
                return web.json_response({"ok": False, "error": "该消息不在当前会话分支中，或不能安全分叉"}, status=409)
            except OSError:
                return web.json_response({"ok": False, "error": "无法写入新会话"}, status=500)
            return web.json_response({"ok": True, **res}, headers=_NO_STORE)
        res = await asyncio.to_thread(sessions_store.fork_session_file, str(p))
        if res is None:
            return web.json_response({"ok": False, "error": "分叉会话失败"}, status=500)
        new_file, new_title = res
        return web.json_response({"ok": True, "file": new_file, "title": new_title}, headers=_NO_STORE)

    async def api_session_export(req: web.Request) -> web.Response:
        body = await req.json()
        p = _valid_session_path(body.get("file"))
        if p is None or not p.is_file():
            return web.json_response({"ok": False, "error": "会话文件不存在"}, status=400)
        md = await asyncio.to_thread(sessions_store.export_session_markdown, str(p))
        title = config_store.get_session_name(str(p)) or p.stem
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip() or "chat"
        return web.json_response({"ok": True, "filename": f"{safe_name}.md", "markdown": md}, headers=_NO_STORE)

    app.router.add_get("/api/slash/catalog", api_slash_catalog)
    app.router.add_get("/api/sessions/archived", api_archived_list)
    app.router.add_post("/api/session/archive", api_session_archive)
    app.router.add_post("/api/session/fork", api_session_fork)
    app.router.add_post("/api/session/export", api_session_export)
