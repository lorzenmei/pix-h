"""Web adapter for the original local registry and LAN catalog. Never trust LAN code implicitly."""
import asyncio
from aiohttp import web
import config_store
import plugin_market
import plugin_bus
from bridge_services import BridgeServices, PHONE, FEISHU


MARKET_MANAGER = web.AppKey('market_manager', plugin_market.PluginMarketManager)


async def uninstall_native(manager, bridges, pid):
    if pid in (PHONE, FEISHU) and bridges is None:
        raise RuntimeError('远程桥服务不可用')
    ok, msg = await asyncio.to_thread(manager.uninstall_plugin, pid)
    if ok and pid in (PHONE, FEISHU):
        await bridges.control({'plugin': pid, 'start': False})
    return ok, msg


def register_native(app, *, bus=None, ctx=None):
    from dsh_web_market import register_dsh_market
    manager = plugin_market.PluginMarketManager()
    app[MARKET_MANAGER] = manager
    register_dsh_market(app, manager)
    bridges = BridgeServices()
    startup_task = {'task': None}
    async def startup(app):
        share = config_store.load_pix_config().get('web_market_lan') is True
        # Share the host plugin bus so native-plugin state changes reach the built-in plugins.
        manager.bind_bus(bus or plugin_bus.PluginBus(), ctx or plugin_bus.PluginContext(None), start_lan=share)
        startup_task['task'] = asyncio.create_task(bridges.startup())
    async def shutdown(app):
        task = startup_task.get('task')
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        try:
            manager.server.stop()
        finally:
            await bridges.close()
    app.on_startup.append(startup); app.on_cleanup.append(shutdown)

    async def catalog(req):
        rows = await asyncio.to_thread(manager.list_market_plugins)
        return web.json_response({'items':[{k:r.get(k) for k in ('id','title','description','source_type','installed','author_tag','package_digest')} for r in rows if r['source_type'] in ('pix-native','pix-lan')],
                                  'lanPort':manager.server.port,'sharing':manager.server._thread.is_alive()})

    async def action(req):
        b=await req.json(); op=b.get('op'); pid=str(b.get('id',''))
        try:
            if op=='lan':
                enable=b.get('enabled') is True
                config_store.update_pix_config(lambda cfg: cfg.update(web_market_lan=enable,plugin_market_lan_disabled=not enable))
                if enable and not manager.server._thread.is_alive():
                    manager.server=plugin_market.LanPluginMarketServer(manager); manager.server.start()
                elif not enable:
                    manager.server.stop()
                    if manager.server._thread.ident: await asyncio.to_thread(manager.server._thread.join, 3)
                return web.json_response({'ok':True})
            if op=='sync':
                count,msg=await asyncio.to_thread(manager.sync_lan_market, b.get('peers') or [],4)
                return web.json_response({'ok':True,'message':msg,'count':count})
            if op=='publish':
                ok,msg,_=await asyncio.to_thread(manager.publish_plugin_to_market,{'id':pid,'title':b.get('title') or pid,'payload':{'skill_md':str(b.get('skill') or '')}}, True)
            elif op=='install':
                ok,msg,_=await asyncio.to_thread(manager.subscribe_or_install_plugin,pid,expected_digest=b.get('digest'),trusted=False)
            elif op=='uninstall':
                ok,msg=await uninstall_native(manager, bridges, pid)
            else: raise ValueError('未知市场操作')
            return web.json_response({'ok':ok,'message':msg,'error':None if ok else msg},status=200 if ok else 400)
        except (ValueError,OSError,RuntimeError) as e: return web.json_response({'error':str(e)},status=400)

    async def bridge(req):
        headers = {'Cache-Control': 'no-store'}
        try:
            data = await req.json()
        except ValueError:
            return web.json_response({'error': '无效的远程桥请求'}, status=400, headers=headers)
        try:
            return web.json_response(await bridges.control(data), headers=headers)
        except (ValueError, RuntimeError, OSError) as e:
            return web.json_response({'error': str(e)}, status=400, headers=headers)

    async def status(req):
        return web.json_response(bridges.snapshot(), headers={'Cache-Control': 'no-store'})
    app.router.add_get('/api/native-market',catalog)
    app.router.add_post('/api/native-market/action',action)
    app.router.add_get('/api/native-market/bridges',status)
    app.router.add_post('/api/native-market/bridges',bridge)
    return bridges
