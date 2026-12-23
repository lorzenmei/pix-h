"""Opt-in @dsh-market/plugin client. Pix owns catalog, inventory and all mutations.

The pinned npm client (2BingLing/dsh-market, MIT) is fetched on explicit install,
not shipped in Pix. No upstream Node entry, package scripts or DSH profiles.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import tempfile
import time

from aiohttp import web

import dsh_market_discovery as discovery
import dsh_package_source as source
import dsh_sidecar

PACKAGE = discovery.COMMUNITY_MARKET
VERSION = discovery.MARKET_VERSION
ADAPTER = discovery.MARKET_ADAPTER
_URL = f'https://registry.npmjs.org/{PACKAGE}/-/plugin-{VERSION}.tgz'
_SRI = 'AbvRwDu5jfj5zZ+BU3WdKPDtv/xhKe1gHPppNmZX5Vbw8s3TgPR5ZjWVc3xC/xUq5NvnW3NRha+fsjn/OWOaJw=='
_CLIENT_SHA256 = 'b6326886ceb020b7954b9a050b92373b756427d6ab4bc7951bbbd84603b6bcba'


def client_path() -> Path:
    return dsh_sidecar.runtime_dir() / f'{ADAPTER}-{VERSION}.js'


def _download_client() -> bytes:
    deadline = time.monotonic() + 40
    archive = source._download_with_deadline(_URL, deadline)
    if hashlib.sha512(archive).digest() != base64.b64decode(_SRI):
        raise ValueError('DSH Market npm 归档摘要不匹配，已拒绝安装')
    raw = source._inflate(archive, deadline)
    offset, size = source._tar_entries(raw, deadline)['lib/client.js']
    return bytes(raw[offset:offset + size])


def install_client(version: str) -> dict:
    discovery.market_client_plan(version)
    if any(p['id'] == PACKAGE and p.get('adapter') != ADAPTER for p in dsh_sidecar.list_installed_packages()):
        raise ValueError('已存在原版 DSH Market，请先确认并卸载旧包，再安装受限适配版')
    client = _download_client()
    adapt_client(client)  # check identity and all patch anchors before writing anything
    target = client_path()
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    try:
        with tmp:
            tmp.write(client)
        os.replace(tmp.name, target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    record = {
        'id': PACKAGE, 'npm_name': PACKAGE, 'name': 'DSH Market · Pix', 'version': VERSION,
        'description': '社区版界面 · Pix 目录与统一管理。支持搜索、收藏、已装；不执行 DSH 安装脚本或 AI 代装。',
        'author': '2BingLing / Pix', 'adapter': ADAPTER, 'profile': 'web', 'enabled': True,
        'has_host': False, 'host_entry': '', 'has_client': True, 'client_entry': target.name,
        'installed_at': time.time(),
    }
    previous = [p for p in dsh_sidecar.list_installed_packages() if p['id'] != PACKAGE]
    dsh_sidecar._save_installed_packages([*previous, record])
    return {'ok': True, 'installed': True, 'plugin': record, 'version': VERSION,
            'message': '已安装 DSH Market 受限适配版，请从左侧栏打开。'}


def adapt_client(client: bytes) -> str:
    """Constrain the pinned UI to read-only calls. All action buttons navigate only."""
    if hashlib.sha256(client).hexdigest() != _CLIENT_SHA256:
        raise ValueError('DSH Market 客户端摘要不匹配，请重新安装')
    js = client.decode('utf-8')

    def replace(old: str, new: str, count: int = 1) -> None:
        nonlocal js
        if js.count(old) != count:
            raise ValueError(f'DSH Market 接口不匹配: {old[:40]}')
        js = js.replace(old, new)

    def cut(start: str, end: str, replacement: str = '') -> None:
        begin = js.index(start)
        replace(js[begin:js.index(end, begin + len(start))], replacement)

    replace('fetch("/market/api",', 'fetch("/api/plugins/market-data",')
    replace('function MarketPanel(props) {', '''function pixManage(detail) {
        window.dispatchEvent(new CustomEvent("pix:dsh-manage", { detail }));
    }
    function MarketPanel(props) {''')
    replace('onInstall: setInstallTarget,', 'onInstall: p => pixManage({package:p.id, version:p.version}),', 3)
    replace('}, "安装")), starErr', '}, "在 Pix 中预检")), starErr')
    replace('const inMain = mode === "main";', '''const inMain = mode === "main";
        tabs.splice(0, tabs.length, ...tabs.filter(t => !["settings", "packs"].includes(t.id)));''')
    # No GitHub identity, semantic search, personalization, or DSH write controls.
    cut('El("button", {\n\t\t\t\tclassName: styles_module_css_default.repoBtn,',
        'El("span", { className: styles_module_css_default.spacer })')
    cut('El("button", {\n\t\t\t\tclassName: `${styles_module_css_default.iconBtn} ${starring',
        'El("button", {\n\t\t\t\tclassName: `${styles_module_css_default.btn} ${styles_module_css_default.btnPrimary}')
    cut('showQuiz ? El("div",', '...groups.map((g) =>')
    cut('El("div", { className: styles_module_css_default.semanticToggle }',
        'El("div", { className: styles_module_css_default.hotTagsTitle }')
    replace('["skill", "skill"]', '')
    cut('El("span", { className: styles_module_css_default.cardStars }', 'plugin.descriptionZh ? El(',
        '''El("span", {className:styles_module_css_default.cardStars}, plugin.version || "npm")), ''')
    replace('"插件市场"), El("span", { className: styles_module_css_default.subtitle }',
            '"DSH Market · Pix"), El("span", { className: styles_module_css_default.subtitle }')
    replace('`${plugins.length} 个插件`',
            '`${plugins.length} 个插件 · ${plugins[0]?.catalogLabel || "Pix 目录"} · 管理操作需确认`')
    cut('installed.length > 0 ? El("button",', 'matched.length === 0 ?',
        '''El("button", { className: styles_module_css_default.btn, onClick: () => pixManage({}) }, "统一管理")), ''')
    cut('`${i.version ?? "未知版本"}', 'unmatched.length > 0 ?',
        '''`${i.version || "—"} · ${i.source} · ${i.status}`)),
        El("button", {className: styles_module_css_default.btn, onClick: () => pixManage({key:i.key})}, "管理")))), ''')
    return js


def serve_client() -> web.Response:
    try:
        script = adapt_client(client_path().read_bytes())
    except (ValueError, OSError) as exc:
        raise web.HTTPConflict(reason='DSH Market client integrity check failed') from exc
    return web.Response(text=script, content_type='application/javascript', headers={'Cache-Control': 'no-store'})


def _card(package: str, title: str, desc: str, version: str, tags: list[str]) -> dict:
    return {'id': package, 'type': 'cordis-plugin', 'name': title or package, 'fullName': package,
            'descriptionZh': desc, 'tags': tags, 'stars': 0, 'version': version, 'scoreTotal': 0}


def _catalog(rows: list[dict]) -> list[dict]:
    from dsh_web_market import _RECOMMENDED
    by_name = {}
    for rec in _RECOMMENDED:
        if rec.package and rec.package != discovery.OFFICIAL_MARKET:
            by_name[rec.package] = _card(rec.package, rec.title, rec.description_zh, rec.version, ['Pix 精选'])
            by_name[rec.package]['curated'] = True
    for row in rows:
        name = row['npm_name']
        labels = row.get('description_i18n') or {}
        desc = labels.get('zh') or labels.get('zh-CN') or row.get('description', '')
        tags = [row.get('catalog_category', ''), *row.get('catalog_labels', []), *row.get('catalog_keywords', [])]
        if name in by_name:
            by_name[name]['version'] = by_name[name]['version'] or row['version']
        else:
            by_name[name] = _card(name, row.get('title') or name, desc, row['version'], list(filter(bool, tags))[:10])
    cards = list(by_name.values())
    cards[0]['catalogLabel'] = 'Pix + DSH 社区目录' if rows else '社区目录暂不可用，仅显示 Pix 精选'
    return cards


class MarketBridge:
    """Serve discovery metadata only. Runtime actions require Pix's own UI."""
    def __init__(self, inventory):
        self.inventory = inventory
        self._lock = asyncio.Lock()
        self._expires = 0.0
        self._cards = []


    async def catalog(self) -> list[dict]:
        async with self._lock:
            if self._expires > time.monotonic():
                return self._cards
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(discovery.fetch_dsh_community_index), 8)
            except (OSError, ValueError, RuntimeError, HTTPException):
                rows = []
            self._cards = _catalog(rows)
            self._expires = time.monotonic() + (600 if rows else 60)
            return self._cards

    async def dispatch(self, method: str, args: dict):
        if method == 'installed':
            items = (await self.inventory.snapshot())['items']
            return [{'pluginId': p['npm_name'] if p['runtime'] == 'dsh-sidecar' else p['key'],
                     'key': p['key'], 'localName': p['key'], 'version': p['version'],
                     'source': p['source'], 'status': p['state'],
                     'plugin': {'name': p['name'], 'tags': []}} for p in items]
        if method == 'settings':
            return {'profile': 'pix-local'}
        if method in ('profile:read', 'update:self'):
            return None
        if method == 'packs':
            return []
        if method not in ('plugins', 'recommend', 'search'):
            raise ValueError('该功能未接入。请在 Pix 统一插件管理器操作。')
        cards = await self.catalog()
        if method == 'plugins':
            return cards
        options = args.get('options', {})
        if not isinstance(options, dict):
            raise ValueError('无效的目录请求')
        if method == 'recommend':
            excluded = {s for s in options.get('excludeIds', []) if isinstance(s, str)}
            return [{'plugin': p, 'origin': 'curated', 'reasons': ['Pix 精选 · 非兼容保证']}
                    for p in cards if p.get('curated') and p['id'] not in excluded][:24]
        query = str(args.get('query', ''))[:160].strip().casefold()
        tags = options.get('tags', [])
        if not isinstance(tags, list) or len(tags) > 40:
            raise ValueError('无效的筛选条件')
        results = []
        for card in cards:
            if not all(t in card['tags'] for t in tags):
                continue
            keywords = ' '.join([card['id'], card['name'], card['descriptionZh'], *card['tags']])
            if query and query not in keywords.casefold():
                continue
            rank = 100 if query == card['id'] else 90 if card['id'].startswith(query) else 50
            results.append({'plugin': card, 'relevance': rank, 'tagHits': len(tags)})
        return sorted(results, key=lambda r: -r['relevance'])

    async def handle(self, req: web.Request) -> web.Response:
        try:
            if not any(p['id'] == PACKAGE and p.get('adapter') == ADAPTER and p.get('enabled')
                       for p in dsh_sidecar.list_installed_packages()):
                raise ValueError('DSH Market 适配器未启用')
            body = await req.json()
            if not isinstance(body, dict) or not isinstance(body.get('args', {}), dict):
                raise ValueError('无效的市场请求')
            result = await self.dispatch(body.get('method'), body.get('args', {}))
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            return web.json_response({'ok': False, 'error': str(exc)}, status=400)
        return web.json_response({'ok': True, 'result': result}, headers={'Cache-Control': 'no-store'})
