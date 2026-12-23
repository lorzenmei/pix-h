"""Installed plugin index and source-scoped dispatch to the owning runtime."""
from __future__ import annotations

import asyncio
import logging

from aiohttp import web

import dsh_market_discovery as discovery
import dsh_sidecar
from native_routes import uninstall_native


def _base(row: dict, runtime: str, source: str, package: str = '') -> dict:
    pid = row['id']
    enabled = bool(row.get('enabled'))
    return {
        'key': f'{runtime}:{pid}', 'runtime': runtime, 'source': source, 'id': pid,
        'name': row.get('title') or row.get('name') or pid,
        'version': row.get('version') or '', 'description': row.get('description') or '',
        'npm_name': package, 'installed': True, 'enabled': enabled,
        'state': 'enabled' if enabled else 'disabled', 'compatibility': 'unverified',
        'runtime_status': 'n/a', 'client_state': 'n/a', 'missing_capabilities': [],
    }


def market_item(row: dict) -> dict:
    source = row['source_type']
    if source == 'dsh-market':
        source = 'pix-replacement' if row['id'] in ('dsh-market', 'dsh-context') else 'pix-adapted'
    # Ignore stale upstream metadata in historical Pix adapter records.
    item = _base(row, 'market', source, '' if source == 'pix-replacement' else row.get('npm_name', ''))
    if source in ('pix-native', 'pix-replacement', 'pix-adapted'):
        item['compatibility'] = source
    return item


def web_item(row: dict) -> dict:
    ref = row.get('adapted_from')
    package = ref.get('npm', '') if isinstance(ref, dict) else ''
    source = 'pix-replacement' if row.get('builtin') and package else (
        'pix-adapted' if ref else 'pix-web')
    item = _base(row, 'web', source, package)
    if source != 'pix-web':
        item['compatibility'] = source
    item.update(builtin=bool(row.get('builtin')), slots=row.get('slots') or [], rev=row.get('rev') or '')
    if package:
        item['adapted_from'] = {'npm': package, 'version': ref.get('version', '')}
    # The browser knows whether this particular revision mounted in its window.
    if row.get('bundle_url'):
        item['client_state'] = 'unknown'
    return item


def sidecar_item(row: dict) -> dict:
    package = row.get('npm_name') or row['id']
    item = _base(row, 'dsh-sidecar', 'npm', package)
    if row.get('adapter') == discovery.MARKET_ADAPTER and package == discovery.COMMUNITY_MARKET:
        item['source'] = 'dsh-adapter'
    host = row.get('runtime_status') or 'unknown'
    client = row.get('client_state') or 'unknown'
    missing = list(discovery.market_requirements(package))
    missing.extend(row.get('missing_capabilities') or [])
    no_entry = not row.get('has_host') and not row.get('has_client')
    if host == 'blocked':
        state = 'blocked'
    elif host == 'error' or client == 'failed':
        state = 'failed'
    elif host == 'unsupported' or (no_entry and not (row.get('dsh') or {}).get('bundle')):
        state = 'unsupported'
    elif missing or host == 'partial' or client == 'partial' or row.get('failures'):
        state = 'partial'
    elif host == 'stopped':
        state = 'stopped'
    elif no_entry or (row.get('has_host') and host != 'running'):
        state = 'unknown'
    elif row.get('has_client'):
        state = 'mounted' if client == 'mounted' else 'unknown'
    else:
        state = 'running'
    # A successful import/mount is not evidence of functional compatibility.
    if state in ('unsupported', 'partial', 'blocked'):
        item['compatibility'] = state
    item.update(state=state if item['enabled'] else 'disabled',
                runtime_status=host, client_state=client,
                missing_capabilities=list(dict.fromkeys(missing)))
    for key in ('has_host', 'has_client', 'routes', 'failures', 'client_error', 'requires', 'provides', 'bundle_entries', 'gateway'):
        if key in row:
            item[key] = row[key]
    return item


class PluginInventory:
    def __init__(self, market, registry, sidecar, bridges=None):
        self.market = market
        self.registry = registry
        self.sidecar = sidecar
        self.bridges = bridges
        self._manage_lock = asyncio.Lock()

    async def snapshot(self) -> dict:
        # Do not refresh catalogs, install assets, or start the Node host on reads.
        market, plugins, runtime = await asyncio.gather(
            asyncio.to_thread(self.market.list_market_plugins, source_filter='installed'),
            asyncio.to_thread(self.registry.list_plugins),
            self.sidecar.inspect_runtime(),
        )
        items = [market_item(row) for row in market if row.get('installed')]
        items.extend(web_item(row) for row in plugins if row.get('id'))
        items.extend(sidecar_item(row) for row in runtime['plugins'])
        return {'items': items, 'total': len(items), 'sidecar': {
            'running': runtime['running'], 'port': runtime['port'],
        }}

    async def handle(self, _req: web.Request) -> web.Response:
        return web.json_response(await self.snapshot(), headers={'Cache-Control': 'no-store'})

    async def preflight(self, req: web.Request) -> web.Response:
        from dsh_web_market import _ref
        from http.client import HTTPException
        try:
            body = await req.json()
            reference = body.get('reference') if isinstance(body, dict) else None
            if not isinstance(reference, str) or len(reference) > 1024:
                raise ValueError('无效的 DSH 安装请求')
            ref = _ref(reference.strip())
            if ref.profile not in (None, 'web'):
                raise ValueError('Pix 直装只支持 web profile')
            if ref.package_name == discovery.COMMUNITY_MARKET:
                plan = discovery.market_client_plan(ref.version)
            else:
                manifest = await asyncio.to_thread(discovery.fetch_npm_manifest, ref)
                plan = discovery.npm_preflight(ref, manifest)
                plan['package'] = ref.package_name
                if ref.package_name == discovery.OFFICIAL_MARKET:
                    raise ValueError('官方市场需要动态配置和未适配的管理服务，请改选社区版 @dsh-market/plugin')
            return web.json_response(plan, headers={'Cache-Control': 'no-store'})
        except (ValueError, RuntimeError, OSError, HTTPException) as exc:
            return web.json_response({'error': str(exc) or '无法预检安装包'}, status=400)

    async def manage(self, req: web.Request) -> web.Response:
        try:
            body = await req.json()
            if not isinstance(body, dict):
                raise ValueError('无效的插件管理请求')
            if body.get('op') == 'capabilities':
                # A browser grant must be explicit and from this origin, not a form post.
                origin = req.headers.get('Origin')
                if (req.content_type != 'application/json' or (origin and origin != f'{req.scheme}://{req.host}')
                        or req.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'):
                    raise web.HTTPForbidden(reason='请在本地插件管理器中授权')
            # Include lookup and reload in the critical section: queued requests must
            # recheck the installation left by the preceding mutation.
            async with self._manage_lock:
                await self._dispatch(body)
            return web.json_response({'ok': True})
        except web.HTTPException as exc:
            return web.json_response({'error': exc.reason}, status=exc.status)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({'error': str(exc) or '插件操作失败'}, status=400)
        except Exception:
            logging.getLogger(__name__).exception('Plugin management failed')
            return web.json_response({'error': '插件操作失败'}, status=500)

    async def _installed(self, runtime: str, pid: str) -> dict:
        if runtime == 'market':
            rows = await asyncio.to_thread(self.market.list_market_plugins, source_filter='installed')
            rows = [row for row in rows if row.get('installed')]
        elif runtime == 'web':
            rows = await asyncio.to_thread(self.registry.list_plugins)
        elif runtime == 'dsh-sidecar':
            rows = await asyncio.to_thread(dsh_sidecar.list_installed_packages)
        else:
            raise ValueError('未知插件来源')
        matches = [row for row in rows if row.get('id') == pid]
        if not matches:
            raise web.HTTPNotFound(reason='插件未安装')
        if len(matches) != 1:
            raise web.HTTPConflict(reason='插件安装记录重复')
        return matches[0]

    async def _dispatch(self, body: dict) -> None:
        op = body.get('op')
        version = body.get('version', '')
        if not isinstance(version, str):
            raise ValueError('无效的版本号')
        if op == 'install':
            package = body.get('package')
            if (body.keys() - {'op', 'package', 'version', 'profile'} or body.get('profile') != 'web'
                    or not isinstance(package, str) or not package.strip()):
                raise ValueError('仅支持 DSH 原包直装，其他来源请使用对应安装接口')
            result = await dsh_sidecar.install_and_reload(self.sidecar, package.strip(), version.strip(), 'web')
            if result.get('ok') is False:
                raise ValueError(result.get('error') or '安装失败')
            return

        key = body.get('key')
        if op == 'capabilities':
            if (set(body) != {'op', 'key', 'version', 'revision', 'grants', 'confirm'} or body['confirm'] is not True
                    or not isinstance(key, str) or not key.startswith('dsh-sidecar:') or key.count(':') != 1):
                raise ValueError('请显式确认 DSH 能力授权')
            pid = key.split(':', 1)[1]
            row = await self._installed('dsh-sidecar', pid)
            if not version or version != row.get('version'):
                raise web.HTTPConflict(reason='已安装版本已变化，请刷新后重试')
            await self.sidecar.authorize(pid, body['revision'], body['grants'])
            return
        # toggle-entry switches one component of a bundle on its install record (reversible, files untouched).
        enabled = body.get('enabled')
        if op == 'toggle-entry':
            if (not isinstance(key, str) or not key.startswith('dsh-sidecar:') or key.count(':') != 1
                    or body.keys() - {'op', 'key', 'enabled', 'version', 'entry'} or not isinstance(enabled, bool)
                    or not isinstance(body.get('entry'), str) or not body['entry'].strip()):
                raise ValueError('无效的组件管理请求')
            pid = key.split(':', 1)[1]
            row = await self._installed('dsh-sidecar', pid)
            if version and version != row.get('version'):
                raise web.HTTPConflict(reason='已安装版本已变化，请刷新后重试')
            return await dsh_sidecar.set_entry_enabled_and_reload(self.sidecar, pid, body['entry'].strip(), enabled)
        if (op not in ('toggle', 'uninstall') or not isinstance(key, str)
                or body.keys() - {'op', 'key', 'enabled', 'version'}):
            raise ValueError('无效的插件管理请求')
        runtime, _, pid = key.partition(':')
        if not pid.strip() or ':' in pid:
            raise ValueError('无效的插件标识')
        enabled = body.get('enabled')
        if (op == 'toggle' or 'enabled' in body) and not isinstance(enabled, bool):
            raise ValueError('enabled 必须为布尔值')
        row = await self._installed(runtime, pid)
        if version and version != row.get('version'):
            raise web.HTTPConflict(reason='已安装版本已变化，请刷新后重试')

        if runtime == 'market':
            if op != 'uninstall' or row.get('source_type') not in ('pix-native', 'pix-lan'):
                raise web.HTTPForbidden(reason='此市场插件不支持该操作')
            ok, message = await uninstall_native(self.market, self.bridges, pid)
            if not ok:
                raise ValueError(message)
        elif runtime == 'web':
            if op == 'toggle':
                if await asyncio.to_thread(self.registry.set_enabled, pid, enabled) is None:
                    raise web.HTTPNotFound(reason='插件未安装')
            else:
                if row.get('builtin'):
                    raise web.HTTPForbidden(reason='不能卸载内置插件')
                ok, message = await asyncio.to_thread(self.registry.uninstall, pid)
                if not ok:
                    raise ValueError(message)
        elif runtime == 'dsh-sidecar':
            if op == 'toggle':
                await dsh_sidecar.toggle_and_reload(self.sidecar, pid, enabled)
            else:
                result = await dsh_sidecar.uninstall_and_reload(self.sidecar, pid)
                if not result['ok']:
                    raise web.HTTPNotFound(reason=result['error'])
