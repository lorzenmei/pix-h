"""Smart routing owns at most one serving tunnel and one recovery candidate."""
from __future__ import annotations

import asyncio
import time

import config_store
import tunnel_providers as providers

TICK = 0.5
PROBE_TIMEOUT = 9
RECHECK = 5
STABLE = 30
COOLDOWN = 180
MAX_MISSES = 3
INTERVAL = {'ngrok': 300, 'cpolar': 60, 'natapp': 60}


class _Route:
    def __init__(self, name, child, port, token):
        self.name = name
        self.child = child
        self.port = port
        self.stop = asyncio.Event()
        self.process = asyncio.create_task(child.run_provider(name, port, token, self.stop))
        self.probe = None
        self.observed = self.verified = ''
        self.next_check = 0
        self.first_ok = 0
        self.passes = self.misses = 0

    @property
    def url(self):
        if self.process.done() or self.child.url != self.verified:
            return ''
        return self.verified

    async def close(self):
        self.stop.set()
        if self.probe:
            self.probe.cancel()
            await asyncio.gather(self.probe, return_exceptions=True)
        await asyncio.gather(self.process, return_exceptions=True)
        if not await self.child._reap():
            raise RuntimeError('未能停止隧道进程')

    async def _test(self, url):
        try:
            return await asyncio.wait_for(asyncio.to_thread(providers.check_origin, url, self.port), PROBE_TIMEOUT)
        except (OSError, ValueError, TimeoutError):
            return False

    def tick(self, now, serving):
        if self.process.done():
            if self.process.exception():
                return '客户端异常退出'
            return self.process.result() or '客户端已退出'
        if self.child.url != self.observed:
            if self.probe:
                self.probe.cancel()
                self.probe = None
            self.observed = self.child.url
            self.verified = ''
            self.next_check = self.passes = self.misses = 0
        if not self.observed:
            return ''
        if self.probe and self.probe.done():
            good = self.probe.result()
            self.probe = None
            if not good:
                self.misses += 1
                self.passes = 0
                self.next_check = now + RECHECK
                if self.misses >= MAX_MISSES:
                    self.verified = ''
                    return '连续三次 HTTPS 验证未通过，请检查线路、域名和端口'
            else:
                if not self.passes:
                    self.first_ok = now
                self.passes += 1
                self.misses = 0
                self.verified = self.observed
                self.next_check = now + (INTERVAL[self.name] if serving else STABLE / 2)
        if self.probe is None and now >= self.next_check:
            self.probe = asyncio.create_task(self._test(self.observed))
        return ''


class SmartRouter:
    def __init__(self, owner, opts, factory):
        self.owner = owner
        self.opts = opts
        self.factory = factory
        self.order = opts['order']
        self.active = self.candidate = None
        self.status = {}
        self.failures = {}
        self.due = {}
        self.cooldown = 0
        self.last_switch = self.retry_at = 0
        self.last_name = self.reason = ''

    @property
    def url(self):
        return self.active.url if self.active else ''

    def _failed(self, name, why, now):
        count = self.failures[name] = min(6, self.failures.get(name, 0) + 1)
        delay = min(600, 20 * 2 ** (count - 1))
        self.due[name] = now + delay
        self.status[name] = why
        if not self.active or name == self.active.name:
            self.reason = f'{name}：{why}'

    async def _promote(self, now):
        new, old = self.candidate, self.active
        if old:
            # A recovering preferred provider must stay healthy while the current
            # route continues serving. A dead current route needs no probation.
            if (new.misses or new.passes < 3 or now - new.first_ok < STABLE
                    or now < self.cooldown):
                return
            self.owner.url = ''
            await old.close()
            self.status[old.name] = '备用'
            self.reason = f'{new.name} 已稳定恢复'
        self.active, self.candidate = new, None
        self.due.pop(new.name, None)
        self.cooldown = now + COOLDOWN
        if self.last_name != new.name:
            self.last_switch = int(time.time())
            self.last_name = new.name
        new.next_check = now + INTERVAL[new.name]
        self.status[new.name] = '运行中'

    async def _step(self, now, port, token, stop):
        for key in ('active', 'candidate'):
            route = getattr(self, key)
            if not route:
                continue
            why = route.tick(now, key == 'active')
            if why:
                self._failed(route.name, why, now)
                if key == 'active':
                    self.owner.url = ''
                await route.close()
                setattr(self, key, None)
            elif route.misses:
                self.status[route.name] = f'正在复检 {route.misses}/{MAX_MISSES}'
            elif route.url:
                if key == 'candidate':
                    self.status[route.name] = '恢复观察中'
                    await self._promote(now)
                else:
                    self.status[route.name] = '运行中'
                    if now - route.first_ok >= STABLE:
                        self.failures.pop(route.name, None)
            elif route.observed:
                self.status[route.name] = '验证公网连通性'

        if stop.is_set():
            return
        if self.url:
            self.owner._publish_url(self.url)
        else:
            self.owner.url = ''
            self.owner.state = 'starting'

        self.retry_at = 0
        if self.candidate:
            return
        eligible = self.order
        earliest = now
        if self.active:
            if not self.opts['failback'] or not self.active.url:
                return
            eligible = self.order[:self.order.index(self.active.name)]
            earliest = max(now, self.cooldown)
        if not eligible:
            return
        # Try every untried backup before retrying a slow failed primary.
        # Recoveries prefer the highest configured rank once its cooldown expires.
        if not self.active:
            eligible = sorted(eligible, key=lambda k: self.due.get(k, 0))
        for name in eligible:
            if max(earliest, self.due.get(name, 0)) > now:
                continue
            self.candidate = _Route(name, self.factory(), port, token)
            self.status[name] = '正在启动'
            if not self.active:
                self.owner.detail = f'正在连接 {name}'
            return
        wait = max(earliest, min(self.due.get(k, 0) for k in eligible)) - now
        self.retry_at = int(time.time() + wait + 1)
        if not self.active:
            self.owner.detail = f'暂无可用线路，{max(1, int(wait))} 秒后重试'

    async def run(self, port, token, stop):
        try:
            while not stop.is_set():
                cfg = config_store.load_pix_config()
                if (not cfg.get('phone_bridge_enabled', True)
                        or not config_store._market_native_enabled(cfg, 'pix-phone-monitor')
                        or providers.settings(cfg) != self.opts):
                    self.owner.state = 'stopped'
                    break
                await self._step(time.monotonic(), port, token, stop)
                try:
                    await asyncio.wait_for(stop.wait(), TICK)
                except TimeoutError:
                    pass
        except Exception as exc:  # Do not surface arbitrary client messages or credentials.
            self.owner.state, self.owner.error = 'error', 'routing-failed'
            self.owner.detail = f'线路调度异常：{type(exc).__name__}'
        finally:
            self.owner.url = ''
            await self.close()

    async def close(self):
        for key in ('active', 'candidate'):
            route = getattr(self, key)
            if route:
                try:
                    await route.close()
                except (RuntimeError, OSError):
                    self.owner.state, self.owner.error = 'error', 'cleanup-failed'
                else:
                    setattr(self, key, None)
                    self.status[route.name] = '已停止'


def snapshot(tunnel, cfg, cpolar_installed, cpolar_configured):
    try:
        opts = providers.settings(cfg)
    except ValueError:
        opts = dict(providers.DEFAULT)
    router = tunnel.router
    active = router.active.name if router and router.url else ''
    if not router and tunnel.state == 'running':
        active = 'cpolar'
    rows = {}
    for name in providers.NAMES:
        status = router.status.get(name) if router else None
        rows[name] = dict(installed=cpolar_installed if name == 'cpolar' else bool(providers.executable(name)),
                          configured=cpolar_configured if name == 'cpolar' else providers.configured(name, cfg, opts),
                          status=status or ('运行中' if name == active else '待命' if name in opts['order'] else '未启用'))
    return dict(**opts, active=active, providers=rows,
                reason=router.reason if router else '', lastSwitch=router.last_switch if router else 0,
                retryAt=router.retry_at if router else 0)
