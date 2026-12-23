"""DSH discovery and explicit verification for the Pix Web/Electron market.

Discovery only reads declarations. Verification reads bounded archive evidence in
memory using the original Pix modules; it does not install an upstream package.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from http.client import HTTPException
from threading import BoundedSemaphore, Lock

from aiohttp import web

import dsh_auto_adapt
import dsh_compat
import dsh_market_discovery as discovery
import dsh_package_source
import dsh_web_plugins
from plugin_market import PluginMarketManager


@dataclass(frozen=True)
class Recommendation:
    id: str
    package: str
    title: str
    mapping: str
    version: str = ""
    description: str = ""
    description_zh: str = ""


# Names/versions from the original Pix curated catalog and reviewed fixtures;
# an npm reference here is a discovery hint, not permission to run or install it.
_RECOMMENDED = (
    Recommendation("dsh-token-meter", "@deepseek-ai/dsh-token-meter", "Token Meter", "token",
                   description="Replay-aware context token measurement.",
                   description_zh="回放感知的上下文 Token 计量与占用统计。"),
    Recommendation("dsh-action-cards", "@deepseek-ai/dsh-experimental-action-cards", "Action Cards", "cards",
                   description="Reusable prompt action cards for one-click composer insertion and execution.",
                   description_zh="可复用的快捷指令提示词卡片，支持一键填入输入框或直接执行。"),
    Recommendation("dsh-tool-subagent", "@deepseek-ai/dsh-tool-subagent", "Tool Subagent", "workers",
                   description="DeepSeek Harness managed delegation; Pix has a partial native equivalent.",
                   description_zh="DeepSeek Harness 受管子代理派工；Pix 提供部分原生替代能力。"),
    Recommendation("dsh-tool-schedule", "@deepseek-ai/dsh-tool-schedule", "Tool Schedule", "schedule",
                   description="DeepSeek Harness scheduling tools.",
                   description_zh="DeepSeek Harness 定时与排期调度工具。"),
    Recommendation("dsh-memory-vault", "", "Memory Vault", "memory",
                   description="Memory management ecosystem entry; inspect before use.",
                   description_zh="记忆库管理生态条目；使用前请先审阅。"),
    Recommendation("dsh-todo", "", "Todo", "todo",
                   description="Todo and task state integration.",
                   description_zh="待办清单与任务状态集成。"),
    Recommendation("dsh-market", "", "Pix · DSH Market", "market",
                   description=dsh_compat._MARKET_METADATA["description"],
                   description_zh=dsh_compat._MARKET_METADATA["description_i18n"]["zh"]),
    Recommendation("dsh-market-community", discovery.COMMUNITY_MARKET, "DSH Market · Community", "", discovery.MARKET_VERSION,
                   description="Pinned community UI with Pix catalog and management. No DSH scripts or AI installs.",
                   description_zh="受限适配版：社区界面、Pix 目录和统一管理。支持侧栏、搜索、收藏和已装，不执行上游安装脚本。"),
    Recommendation("dsh-market-official", discovery.OFFICIAL_MARKET, "DSH Market · DeepSeek", "",
                   description="Official experimental bundle. Requires dynamic configuration and DSH management services.",
                   description_zh="DeepSeek 官方实验性市场组合包。需要动态配置和 DSH 插件管理服务。"),
    Recommendation("dsh-context", "", "DSH Context", "context",
                   description="Native Pix snapshot of recent agent lifecycle events.",
                   description_zh="Pix 原生捕获的近期代理生命周期事件快照。"),
    Recommendation("dsh-better-sidebar", "dsh-better-sidebar", "Better Sidebar", "sidebar", "0.32.1",
                   description="Enhanced sidebar workbench with file viewer and extensible panel tabs.",
                   description_zh="增强型侧边栏工作台，提供文件查看器与可扩展面板标签。"),
    Recommendation(dsh_auto_adapt._ARCHIFY_MARKET_ID, dsh_auto_adapt._ARCHIFY_PACKAGE, "Archify", "archify",
                   dsh_auto_adapt._ARCHIFY_VERSION,
                   description="Codebase architecture diagram, sequence, and dataflow visualization plugin.",
                   description_zh="代码库架构图、时序图与数据流可视化插件。"),
)
_BY_PACKAGE = {r.package: r for r in _RECOMMENDED if r.package}
_BY_ID = {r.id: r for r in _RECOMMENDED}
_ZH_BY_PACKAGE: dict[str, str] = {
    **{item["npm_name"]: item["description_i18n"]["zh"]
       for item in dsh_compat._CURATED
       if isinstance(item.get("npm_name"), str) and item.get("npm_name")
       and isinstance(item.get("description_i18n"), dict) and item["description_i18n"].get("zh")},
    **{r.package: r.description_zh for r in _RECOMMENDED if r.package and r.description_zh},
}
_WEB_ADAPTERS = {row["adapted_from"]["npm"]: row["id"] for row in dsh_web_plugins.BUILTIN_WEB_PLUGINS}
_LIMIT = 48


def enrich_bilingual_description(record: dict, rec: Recommendation | None = None) -> tuple[str, dict[str, str]]:
    """Return (description, description_i18n) with curated Chinese fallback when missing."""
    raw_desc = str(record.get("description") or "").strip()
    labels = record.get("description_i18n")
    i18n = ({lang: labels[lang] for lang in ("zh", "zh-CN", "en", "en-US") if labels.get(lang)}
            if isinstance(labels, dict) else {})
    if not raw_desc and rec and rec.description:
        raw_desc = rec.description
    if "en" not in i18n and "en-US" not in i18n:
        if raw_desc and not any("\u3400" <= ch <= "\u9fff" for ch in raw_desc):
            i18n["en"] = raw_desc
        elif rec and rec.description:
            i18n["en"] = rec.description
    if "zh" not in i18n and "zh-CN" not in i18n:
        pkg = record.get("npm_name") or (rec.package if rec else "")
        zh = (rec.description_zh if rec and rec.description_zh else "") or _ZH_BY_PACKAGE.get(pkg, "")
        if zh:
            i18n["zh"] = zh
    return raw_desc, i18n


def _ref(text: str) -> discovery.DshPluginRef:
    if not re.fullmatch(r"[\x20-\x7e\t]+", text):
        raise ValueError("Expected a single DSH npm reference")
    parts = text.split()
    # DSH's short form is also accepted here. The original Pix CLI parser
    # still requires --profile for command form.
    if len(parts) == 4 and parts[:3] == ["dsh", "plugin", "add"]:
        text = parts[-1]
    return discovery.parse_dsh_plugin_ref(text)


def _spec(ref: discovery.DshPluginRef) -> str:
    return f"{ref.package_name}@{ref.version}" if ref.version else ref.package_name


def _row(record: dict, rec: Recommendation | None = None) -> dict:
    origin = record.get("dsh_origin", "curated")
    package = record.get("npm_name") or (rec.package if rec else "")
    # A compatibility adapter's version is not an upstream version.
    version = (record.get("version") if origin in {"npm-exact", "community-index"}
               else rec.version if rec else "") or ""
    versions = list(dict.fromkeys([v for v in [version, *(
        entry.get("version") for entry in record.get("versions", [])[:32]
    ), rec.version if rec else ""] if discovery._valid_version(v)]))
    report = (record.get("adaptation_report") or {}) if origin == "curated" else {}
    adapter = _WEB_ADAPTERS.get(package)

    def localized(key: str) -> dict:
        labels = record.get(key, {})
        return {lang: labels[lang] for lang in ("zh", "zh-CN", "en", "en-US") if lang in labels}
    description, description_i18n = enrich_bilingual_description(record, rec)
    return {
        "id": rec.id if rec else record["id"], "npm_name": package,
        "title": record.get("title") if origin in {"npm-exact", "community-index"} else (
            rec.title if rec else record.get("title")),
        "title_i18n": localized("title_i18n"), "description": description,
        "description_i18n": description_i18n,
        "origin": origin, "version": version, "versions": versions,
        "recommended": rec is not None, "adapter": adapter, "mapping": rec.mapping if rec else "",
        "compatibility": "limited_adapter" if package == discovery.COMMUNITY_MARKET and version == discovery.MARKET_VERSION else (
            "pix_adapter" if adapter else "pix_feature" if rec and rec.mapping == "market" else (
            "partial" if rec and rec.mapping in {"workers", "schedule", "memory", "context"} else "needs_adaptation")),
        "mapped": [{"capability": item["capability"], "pix": item["pix"]}
                   for item in report.get("mapped", []) if isinstance(item.get("pix"), str)] if not rec else [],
        "unsupported": report.get("unsupported", []) if not rec else [],
        "missing_capabilities": discovery.market_requirements(package),
    }


async def search_online(query: str) -> dict:
    """Keep successful sources and explain failed ones; never redirect an install."""
    items: list[dict] = []
    warnings: list[str] = []
    lowered = query.casefold()
    if lowered in ('dsh-market', discovery.LEGACY_MARKET, 'dsh market'):
        # These are discovery suggestions, not proof of existence or compatibility.
        if lowered == discovery.LEGACY_MARKET:
            warnings.append('legacy_market')
        items.extend(_row({}, _BY_PACKAGE[pkg]) for pkg in (
            discovery.COMMUNITY_MARKET, discovery.OFFICIAL_MARKET))
    elif query:
        try:
            ref = _ref(query)
        except ValueError:
            if query.startswith(('@', 'dsh plugin ', 'pix plugin ')):
                warnings.append('invalid_reference')
        else:
            try:
                manifest = await asyncio.to_thread(discovery.fetch_npm_manifest, ref)
                items.append(discovery.community_market_record(manifest))
            except (OSError, ValueError, HTTPException, RuntimeError) as exc:
                # A plain keyword also parses as a package name. Avoid a 404 for each keyword.
                explicit = query.startswith(('@', 'dsh plugin ', 'pix plugin ')) or ref.version
                if getattr(exc, 'code', None) == 404:
                    if explicit:
                        warnings.append('npm_not_found')
                elif isinstance(exc, ValueError):
                    if explicit:
                        warnings.append('invalid_manifest')
                else:
                    warnings.append('npm_failed')
    try:
        catalog = await asyncio.to_thread(discovery.fetch_dsh_community_index)
    except (OSError, ValueError, HTTPException, RuntimeError):
        warnings.append('catalog_failed')
    else:
        seen = {it.get('npm_name') for it in items}
        for row in catalog:
            if row.get('npm_name') in seen:
                continue
            if lowered in ' '.join(str(row.get(k) or '') for k in (
                    'npm_name', 'title', 'title_i18n', 'description', 'description_i18n')).casefold():
                items.append(row)
                if len(items) >= 25:
                    break
    for row in items:
        package = str(row.get('npm_name') or '')
        desc, labels = enrich_bilingual_description(row, _BY_PACKAGE.get(package))
        row.update(description=desc, description_i18n=labels,
                   missing_capabilities=discovery.market_requirements(package))
    return {'ok': bool(items) or 'catalog_failed' not in warnings, 'items': items, 'warnings': warnings}


class DshWebMarket:
    def __init__(self, manager: PluginMarketManager) -> None:
        self.manager = manager
        self.slots = BoundedSemaphore(4)
        self.refresh_lock = Lock()

    def catalog(self, query: str) -> dict:
        original = dsh_compat.list_dsh_plugins()
        curated = {r["id"]: r for r in original if r.get("dsh_origin") == "curated"}
        rows: dict[str, dict] = {}
        # A recommendation may also be found by its recorded upstream version.
        for rec in _RECOMMENDED:
            rows[rec.id] = _row(curated.get(rec.id, {}), rec)
        for record in original:
            if record["id"] in _BY_ID or record.get("npm_name") in _BY_PACKAGE:
                continue
            rows[record["id"]] = _row(record)

        def matches(row: dict) -> bool:
            return query.casefold() in " ".join(str(row.get(key, "")) for key in (
                "id", "npm_name", "title", "title_i18n", "description", "description_i18n", "version",
            )).casefold()

        # Use the original manager's indexed search, including localized labels/keywords.
        hits = set()
        for record in self.manager.search_dsh_market(query, limit=_LIMIT):
            rec = _BY_PACKAGE.get(record["npm_name"])
            row = _row(record, rec)
            rows[row["id"]] = row
            hits.add(row["id"])
        return {"items": [r for r in rows.values() if matches(r) or r["id"] in hits][:_LIMIT], "limit": _LIMIT}

    def action(self, op: str, body: dict) -> dict:
        if not self.slots.acquire(blocking=False):
            raise RuntimeError("DSH market is busy; try again shortly")
        try:
            return self._action(op, body)
        finally:
            self.slots.release()

    def _action(self, op: str, body: dict) -> dict:
        if op == "search":
            query = _input(body, "query", 160).strip()
            if not self.refresh_lock.acquire(blocking=False):
                raise RuntimeError("A public DSH catalog refresh is already running")
            try:
                count = self.manager.refresh_dsh_market(notify=False)
            finally:
                self.refresh_lock.release()
            return {**self.catalog(query), "index_count": count}
        if op == "draft":
            reference = _input(body, "reference", 1024)
            integrity = _input(body, "integrity", 96)
            note = _input(body, "extra_instructions", 4000)
            provider = _input(body, "provider", 160)
            model = _input(body, "model", 160)
            source = _input(body, "source", 18000)
            if reference:
                ref = _ref(reference)
                if not ref.version or not integrity:
                    raise ValueError("Verify an exact upstream archive before drafting a Pix adaptation")
                source = _spec(ref)
            return dsh_web_plugins.adapt_dsh_to_tsx_plugin(
                source, preferred_model=(provider, model) if provider and model else None,
                allow_online=bool(reference), extra_instructions=note,
                expected_integrity=integrity or None, user_spec=not reference,
            )
        if op not in {"resolve", "verify"}:
            raise ValueError("Unknown DSH market operation")
        ref = _ref(_input(body, "reference", 1024))
        if op == "verify" and not ref.version:
            raise ValueError("Select an exact npm version before verifying its archive")
        record = self.manager.resolve_dsh_plugin(_spec(ref), allow_online=True)
        row = _row(record, _BY_PACKAGE.get(record["npm_name"]))
        reference = f"{record['npm_name']}@{record['version']}"
        if op == "resolve":
            return {"item": row, "reference": reference}
        evidence = dsh_package_source.read_package_evidence(record)
        try:
            dsh_auto_adapt._policy_for(record)
        except ValueError:
            reviewed = False
        else:
            reviewed = True
        return {"item": row, "reference": reference, "integrity": evidence["integrity"],
                "file_count": len(evidence["files"]), "reviewed": reviewed}


def _input(body: dict, key: str, limit: int) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError(f"Invalid or oversized {key}")
    return value


def register_dsh_market(app: web.Application, manager: PluginMarketManager) -> None:
    market = DshWebMarket(manager)
    headers = {"Cache-Control": "no-store"}

    async def catalog(req: web.Request) -> web.Response:
        try:
            query = _input(dict(req.query), "q", 160).strip()
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=headers)
        return web.json_response(await asyncio.to_thread(market.catalog, query), headers=headers)

    async def action(req: web.Request) -> web.Response:
        try:
            body = await req.json()
            if type(body) is not dict:
                raise ValueError("Expected a DSH market request object")
            op = _input(body, "op", 16)
            result = await asyncio.to_thread(market.action, op, body)
        except (ValueError, OSError, RuntimeError, HTTPException) as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=headers)
        return web.json_response(result, headers=headers)

    app.router.add_get("/api/dsh-market", catalog)
    app.router.add_post("/api/dsh-market/action", action)
