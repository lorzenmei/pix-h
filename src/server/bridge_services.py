"""Explicit remote access to the conversation selected in the local desktop UI."""
from __future__ import annotations

import asyncio
import hashlib
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import time
import unicodedata
from uuid import uuid4

import config_store
import tunnel_providers
import tunnel_routing
from i18n import L
from bridge_tunnel import BridgeTunnel, valid_phone_token
from feishu_bridge import FeishuBridge
from phone_bridge import PhoneBridge, _MAX_UPLOADS, bind_cpolar, cpolar_bound, find_cpolar, lan_ips, load_token
from thinking_catalog import THINKING_LEVEL_ORDER

PHONE, FEISHU = 'pix-phone-monitor', 'pix-feishu-bridge'
_LAN = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16')))


def _peer_scope(address: str) -> str | None:
    try:
        peer = IPv4Address(address)
    except ValueError:
        return None
    if peer.is_loopback:
        return 'local'
    if any(peer in subnet for subnet in _LAN):
        return 'lan'
    return None


def _phone_port(value) -> int:
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,5}', value):
        value = int(value)
    if type(value) is not int or not 1024 <= value <= 65535:
        raise ValueError('手机端端口须为 1024–65535 之间的整数')
    return value


def _saved_phone_port(cfg: dict) -> int:
    try:
        return _phone_port(cfg.get('phone_bridge_port'))
    except ValueError:
        return 8517


def _feishu_config(cfg):
    value = cfg.get('feishu')
    return dict(value) if isinstance(value, dict) else {}


_FEISHU_IDENTITY = ('app_id', 'app_secret', 'chat_id')
_FEISHU_PAIRING_RETRY_DELAYS = (0, 5, 30)


def _feishu_pairing_key(cfg: dict) -> str:
    # Bind persisted p2p proof to exactly the credentials and chat verified by Feishu.
    identity = json.dumps([cfg.get(key) for key in _FEISHU_IDENTITY])
    return hashlib.sha256(identity.encode('ascii')).hexdigest()


def _validate_feishu_config(cfg: dict) -> None:
    if any(not isinstance(cfg.get(key), str) or not cfg[key].strip() or len(cfg[key]) > 256
           for key in _FEISHU_IDENTITY):
        raise ValueError('请输入飞书应用 ID、Secret 和授权单聊 chat_id')
    if not re.fullmatch(r'oc_[A-Za-z0-9_-]+', cfg['chat_id']):
        raise ValueError('授权单聊 chat_id 应以 oc_ 开头')
    if not re.fullmatch(r'cli_[A-Za-z0-9_-]+', cfg['app_id']):
        raise ValueError('飞书应用 ID 应以 cli_ 开头')


_COMPLETION_CARD = {
    'success': ('✓ 任务完成', 'ok'),
    'error': ('✗ 任务出错', 'error'),
    'aborted': ('⏹ 任务已停止', 'stop'),
    'unknown': ('任务已结束（结果未知）', 'info'),
}


def _completion_reply(reply: str) -> str:
    # Remote delivery always requires redaction, even if it is disabled locally.
    if not reply or not config_store.get_sensitive_filter_enabled():
        return ''
    text = reply[:3000].replace('\r\n', '\n').replace('\r', '\n')
    text = ''.join(ch for ch in text if ch in '\n\t' or unicodedata.category(ch) not in ('Cc', 'Cf', 'Cs'))
    return config_store.redact_sensitive_text(text).strip()[:3000]


class _AuthorizedFeishu(FeishuBridge):
    """Disable the native bridge's first-sender auto pairing in the Web host."""

    _verified_chat_id = ''

    def configure(self, cfg):
        self._verified_chat_id = ''
        self.verification_error = ''
        super().configure(cfg)
        self.pairing_key = _feishu_pairing_key(cfg)

    @property
    def authorized(self):
        # oc_ IDs can also identify group chats. Only a matching p2p message can verify the ID.
        return bool(not self._stopped and self.chat_id and self._verified_chat_id == self.chat_id)

    @property
    def notify_pairing(self):
        # Only the pairing notice can reuse persisted proof; commands/cards still
        # require a matching p2p event on this bridge instance.
        return not self._stopped and (self.authorized or self._cfg.get('verified_p2p') == self.pairing_key)

    @property
    def notify_task(self):
        return self._cfg.get('notify_task') is True

    def _on_message_event(self, ev):
        message = ev.get('message') or {}
        if (not self._stopped and self.chat_id and message.get('chat_id') == self.chat_id
                and message.get('chat_type') == 'p2p'):
            if not self.authorized:
                self._verified_chat_id = self.chat_id
                self.chatBound.emit(self.chat_id)
            super()._on_message_event(ev)

    def _on_p2p_entered_event(self, ev):
        # Feishu sends this specific WS event only for a user entering a bot DM.
        # Never auto-bind a destination or authorize commands on entry alone.
        operator = ev.get('operator_id')
        if (not self._stopped and self.chat_id and ev.get('chat_id') == self.chat_id
                and isinstance(operator, dict) and isinstance(operator.get('open_id'), str)
                and re.fullmatch(r'ou_[A-Za-z0-9_-]+', operator['open_id'])
                and ev.get('chat_type', 'p2p') == 'p2p' and not self.notify_pairing):
            self._cfg['verified_p2p'] = self.pairing_key
            self.chatBound.emit(self.chat_id)

    def _run_status_card_action(self, ev):
        if not self.authorized or not isinstance(ev, dict):
            return False
        action, ctx = ev.get('action'), ev.get('context')
        if not isinstance(action, dict) or not isinstance(ctx, dict):
            return False
        value = action.get('value')
        if (ctx.get('open_chat_id') != self.chat_id or ctx.get('chat_type', 'p2p') != 'p2p'
                or not isinstance(value, dict) or value.get('cmd') != '/status'):
            return False
        self.phoneMessage.emit('/status')
        return True

    def _on_card_action(self, ev):
        self._run_status_card_action(ev)

    def _on_card_frame(self, pl):
        self._last_ws_activity = time.monotonic()
        try:
            data = json.loads(pl)
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict) and self._run_status_card_action(data.get('event')):
            return {'toast': {'type': 'success', 'content': L('已请求状态')}}
        return {'toast': {'type': 'error', 'content': L('不允许此卡片操作')}}

    def reply(self, text):
        if self.authorized:
            super().reply(text)

    def reply_card(self, title, body, color='info', buttons=None):
        if self.authorized:
            super().reply_card(title, body, color=color, buttons=buttons)

    def _post_message(self, msg_type, content, *, send_if=None, request_id=None):
        permitted = self.authorized if send_if is None else self.notify_pairing
        if permitted:
            return super()._post_message(msg_type, content, send_if=send_if, request_id=request_id)
        return False

    def _patch_card_dispatch(self, client):
        super()._patch_card_dispatch(client)
        if self._stopped or self._client is not client:
            # Inherited stop() can finish before the SDK creates its client.
            raise RuntimeError('飞书启动已取消')

    def connection_state(self):
        thread = self._ws_thread
        if thread is None or self._stopped:
            return 'stopped'
        if not thread.is_alive():
            return 'disconnected'
        if self._ws_connected:
            return 'connected' if self.authorized else 'awaiting-chat'
        return 'connecting' if time.monotonic() - self._last_ws_activity < 60 else 'disconnected'


class BridgeServices:
    def __init__(self):
        self.phone = self.feishu = None
        self.tunnel = BridgeTunnel(on_url=self._on_tunnel_url)
        self.hub = None
        self._superagent: dict | None = None
        self._remote_batches: set[str] = set()
        self._lock = asyncio.Lock()
        self._phone_command_lock = asyncio.Lock()
        self._phone_binding = None
        self._phone_target = ''
        self._phone_state_seq = 0
        self._closed = False
        self._lan_ips = []
        self._last_feishu_tunnel_notice: tuple[str, str, str] | None = None
        self._pending_feishu_tunnel_key: tuple[str, str, str] | None = None
        self._tunnel_day_task: asyncio.Task | None = None
        self._notice_retry_at = 0.0
        self._feishu_tunnel_notice: asyncio.Task | None = None
        self._feishu_verify_task: asyncio.Task | None = None
        self._feishu_verify_failed_key = ''
        self._verify_retry_at = 0.0
        self._autostart_task: asyncio.Task | None = None

    @staticmethod
    def _cpolar_pkg_dir() -> Path:
        return Path(__file__).resolve().parents[2] / 'pixapp' / 'cpolar'

    @staticmethod
    def _feishu_pairing_verification(enabled: bool, cfg: dict) -> str:
        if not enabled or cfg.get('enabled') is not True:
            return 'disabled'
        try:
            _validate_feishu_config(cfg)
        except ValueError:
            return 'not-configured'
        return 'verified' if cfg.get('verified_p2p') == _feishu_pairing_key(cfg) else 'awaiting-chat'

    async def startup(self) -> None:
        """Restore the enabled remote bridges without changing tunnel preferences."""
        if getattr(config_store, 'IS_TEST_MODE', False) or self._closed:
            return
        async with self._lock:
            if self._closed:
                return
            cfg = config_store.load_pix_config()
            if (cfg.get('phone_bridge_enabled', True) and config_store.get_market_native_enabled(PHONE)
                    and not self._active(self.phone)):
                try:
                    await self._start_phone_with_fallback(_saved_phone_port(cfg), save_port=False)
                except Exception:  # noqa: BLE001
                    pass
                else:
                    self._schedule_tunnel_autostart()
            feishu = _feishu_config(config_store.load_pix_config())
            if (feishu.get('enabled') is True and config_store.get_market_native_enabled(FEISHU)
                    and not self._active(self.feishu)):
                try:
                    _validate_feishu_config(feishu)
                except ValueError:
                    return
                await self._start_feishu(feishu)

    def _schedule_tunnel_autostart(self, delay: float = 2.0) -> None:
        self._cancel_tunnel_autostart()
        cfg = config_store.load_pix_config()
        if (not self.phone or not self.phone.running or self._closed
                or not cfg.get('phone_bridge_enabled', True)
                or not cfg.get('phone_tunnel_autostart', True)
                or not config_store.get_market_native_enabled(PHONE)
                or self.tunnel.state in ('starting', 'running')):
            return

        async def _auto():
            try:
                await asyncio.sleep(delay)
                async with self._lock:
                    if (self._closed or not self.phone or not self.phone.running
                            or self.tunnel.state in ('starting', 'running')):
                        return
                    cur_cfg = config_store.load_pix_config()
                    if (not cur_cfg.get('phone_bridge_enabled', True)
                            or not cur_cfg.get('phone_tunnel_autostart', True)
                            or not config_store.get_market_native_enabled(PHONE)):
                        return
                    self.tunnel.start(self.phone.port, self.phone.token)
            except asyncio.CancelledError:
                return

        self._autostart_task = asyncio.create_task(_auto())

    def _cancel_tunnel_autostart(self) -> None:
        task, self._autostart_task = self._autostart_task, None
        if task is not None and not task.done():
            task.cancel()

    def _on_tunnel_url(self, _origin: str) -> None:
        if self._closed:
            return
        self._maybe_notify_feishu_tunnel()
        if not self._tunnel_day_task or self._tunnel_day_task.done():
            self._tunnel_day_task = asyncio.create_task(self._watch_notice_day())

    async def _watch_notice_day(self):
        # Re-read the local calendar after sleep/resume; no dependence on a
        # particular vendor's refresh cycle, or on the length of a process run.
        while not self._closed and self.tunnel.state in ('running', 'starting'):
            await asyncio.sleep(60)
            if not self._closed and self._public_pairing_url():
                self._maybe_notify_feishu_tunnel()

    async def _stop_tunnel(self):
        self._cancel_feishu_tunnel_notice()
        self._cancel_feishu_verify()
        if self._tunnel_day_task:
            self._tunnel_day_task.cancel()
            await asyncio.gather(self._tunnel_day_task, return_exceptions=True)
            self._tunnel_day_task = None
        await self.tunnel.stop()

    def _public_pairing_url(self) -> str:
        phone = self.phone
        if (self._active(phone) and self.tunnel.state == 'running' and self.tunnel.url
                and (not self.tunnel.router or self.tunnel.router.url == self.tunnel.url)
                and valid_phone_token(phone.token)):
            return f'{self.tunnel.url}/?token={phone.token}'
        return ''

    def _maybe_notify_feishu_tunnel(self, *, force=False) -> None:
        bridge = self.feishu
        full = self._public_pairing_url()
        if not full or not self._active(bridge):
            return
        if force and not bridge.authorized:
            return
        key = (bridge.pairing_key, full, time.strftime('%Y-%m-%d'))
        if key != self._pending_feishu_tunnel_key:
            self._cancel_feishu_tunnel_notice()
            self._notice_retry_at = 0.0
        if not force and (key == self._last_feishu_tunnel_notice or time.time() < self._notice_retry_at):
            return
        if (key == self._pending_feishu_tunnel_key and self._feishu_tunnel_notice
                and not self._feishu_tunnel_notice.done()):
            return
        # Only the latest delivered link is recorded: A → B → A must notify on return.
        if not force and self._tunnel_notice_sent_today(full, bridge.pairing_key):
            return
        if not bridge.notify_pairing:
            # Plan A: try to rebuild the pairing proof via an outbound p2p check
            # instead of silently dropping the notice. Commands stay gated on live p2p.
            self._schedule_feishu_outbound_verify(bridge)
            return

        def still_current():
            # Recheck just before posting as well: the outbox may have waited
            # behind other messages while the tunnel or recipient changed.
            if (bridge is not self.feishu or not self._active(bridge) or not bridge.notify_pairing
                    or self._public_pairing_url() != full):
                return False
            cfg = config_store.load_pix_config()
            feishu = _feishu_config(cfg)
            return (cfg.get('phone_bridge_enabled', True) and feishu.get('enabled') is True
                    and config_store._market_native_enabled(cfg, PHONE)
                    and config_store._market_native_enabled(cfg, FEISHU)
                    and _feishu_pairing_key(feishu) == bridge.pairing_key
                    and (bridge.authorized or feishu.get('verified_p2p') == bridge.pairing_key))

        if not still_current():
            return

        async def deliver_once(request_id):
            loop = asyncio.get_running_loop()
            result = loop.create_future()

            def on_result(accepted):
                def complete():
                    if not result.done():
                        result.set_result(accepted)
                try:
                    loop.call_soon_threadsafe(complete)
                except RuntimeError:
                    pass  # The host loop was already shut down.

            bridge._queue_tunnel_card(
                full, lambda: not result.cancelled() and still_current(), on_result, request_id)
            return await result

        async def deliver():
            request_id = uuid4().hex
            for delay in _FEISHU_PAIRING_RETRY_DELAYS:
                if delay:
                    await asyncio.sleep(delay)
                if not still_current():
                    return
                if await deliver_once(request_id):
                    if still_current():
                        self._last_feishu_tunnel_notice = (*key[:2], time.strftime('%Y-%m-%d'))
                        self._notice_retry_at = 0.0
                        self._record_tunnel_notice(full, bridge.pairing_key)
                    return
            self._notice_retry_at = time.time() + 900
            bridge.bridgeNotice.emit('手机端链接发送失败，15 分钟后重试。')

        self._cancel_feishu_tunnel_notice()
        self._pending_feishu_tunnel_key = key
        self._feishu_tunnel_notice = asyncio.create_task(deliver())

    def _cancel_feishu_tunnel_notice(self):
        task, self._feishu_tunnel_notice = self._feishu_tunnel_notice, None
        self._pending_feishu_tunnel_key = None
        if task is not None and not task.done():
            task.cancel()

    def _tunnel_notice_sent_today(self, full: str, pairing_key: str) -> bool:
        rec = config_store.load_pix_config().get('feishu_tunnel_notice')
        if not isinstance(rec, dict):
            return False
        return (rec.get('day') == time.strftime('%Y-%m-%d')
                and rec.get('pairing_key') == pairing_key
                and rec.get('url_sha') == hashlib.sha256(full.encode('utf-8')).hexdigest())

    def _record_tunnel_notice(self, full: str, pairing_key: str) -> None:
        record = {'day': time.strftime('%Y-%m-%d'), 'pairing_key': pairing_key,
                  'url_sha': hashlib.sha256(full.encode('utf-8')).hexdigest(), 'at': time.time()}

        def remember(cfg):
            cfg['feishu_tunnel_notice'] = record
        try:
            config_store.update_pix_config(remember)
        except OSError:
            pass  # Delivery already succeeded; a missing record only risks one repeat.

    def _feishu_tunnel_notice_state(self) -> str:
        full = self._public_pairing_url()
        if not full:
            return 'idle'
        bridge = self.feishu
        if not self._active(bridge):
            return 'idle'
        if self._tunnel_notice_sent_today(full, bridge.pairing_key):
            return 'sent'
        if self._feishu_verify_task is not None and not self._feishu_verify_task.done():
            return 'verifying'
        if bridge is not None and bridge.notify_pairing:
            return 'failed' if self._notice_retry_at > time.time() else 'pending'
        return 'awaiting-chat'

    def _cancel_feishu_verify(self):
        task, self._feishu_verify_task = self._feishu_verify_task, None
        if task is not None and not task.done():
            task.cancel()

    def _schedule_feishu_outbound_verify(self, bridge) -> None:
        if self._closed or bridge is not self.feishu:
            return
        if self._feishu_verify_task is not None and not self._feishu_verify_task.done():
            return
        if self._feishu_verify_failed_key == bridge.pairing_key and time.time() < self._verify_retry_at:
            return  # A verified WS event bypasses this cooldown immediately.

        async def run():
            try:
                ok = await asyncio.to_thread(bridge.verify_p2p_outbound)
            except Exception:  # noqa: BLE001
                ok = False
            if not self._active(bridge) or bridge.notify_pairing:
                return
            if ok:
                bridge._cfg['verified_p2p'] = bridge.pairing_key
                self._on_feishu_verified(bridge)
            else:
                self._feishu_verify_failed_key = bridge.pairing_key
                self._verify_retry_at = time.time() + 900
                bridge.bridgeNotice.emit(
                    '📱 公网隧道已就绪，但飞书私聊尚未验证。请在机器人私聊发送一条消息（如 /status）以接收手机端链接。')
        self._feishu_verify_task = asyncio.create_task(run())

    def snapshot(self):
        cfg = config_store.load_pix_config()
        feishu = _feishu_config(cfg)
        phone = self.phone
        phone_running = bool(phone and phone.running)
        addresses = []
        if phone_running:
            lan_list = [ip for ip in self._lan_ips if _peer_scope(ip) == 'lan']
            all_ips = list(dict.fromkeys(lan_list or ['127.0.0.1']))
            for address in all_ips:
                if scope := _peer_scope(address):
                    addresses.append({'scope': scope, 'url': f'http://{address}:{phone.port}/?token={phone.token}'})
        feishu_state = self.feishu.connection_state() if self.feishu else 'stopped'
        feishu_enabled = config_store._market_native_enabled(cfg, FEISHU)
        tunnel_url = self._public_pairing_url()
        cpolar_exe = find_cpolar()
        bound = cpolar_bound()
        saved_tok = str(cfg.get('cpolar_authtoken') or '').strip()
        routing = tunnel_routing.snapshot(self.tunnel, cfg, bool(cpolar_exe), bool(bound or saved_tok))
        return {
            # Retain legacy keys for old renditions of the market UI.
            'phone': phone_running, 'url': addresses[0]['url'] if addresses else '',
            'feishu': {'stopped': '未启动', 'connecting': '正在连接飞书服务器…',
                       'awaiting-chat': '已连接 · 等待授权单聊消息',
                       'connected': '已连接 · 仅授权单聊', 'disconnected': '未连接'}[feishu_state],
            'phoneDetails': {
                'enabled': config_store.get_market_native_enabled(PHONE),
                'bridgeEnabled': bool(cfg.get('phone_bridge_enabled', True)),
                'configPort': _saved_phone_port(cfg),
                'port': phone.port if phone_running else _saved_phone_port(cfg),
                'addresses': addresses,
                'urls': [a['url'] for a in addresses],
            },
            'tunnel': {
                'tool': routing['active'] or routing['order'][0],
                'routing': routing,
                'available': cpolar_exe is not None,
                'exePath': cpolar_exe or '',
                'bound': bound,
                'authtoken': '' if routing['smart'] else saved_tok,
                'tokenSaved': bool(saved_tok),
                'autostart': bool(cfg.get('phone_tunnel_autostart', True)),
                'hasLocalPkg': self._cpolar_pkg_dir().is_dir(),
                'state': self.tunnel.state,
                'error': self.tunnel.error,
                'detail': self.tunnel.detail,
                'url': tunnel_url,
            },
            'feishuDetails': {'enabled': feishu_enabled, 'state': feishu_state,
                              'pairingVerification': self._feishu_pairing_verification(feishu_enabled, feishu),
                              'appId': str(feishu.get('app_id') or ''),
                              'chatId': str(feishu.get('chat_id') or ''),
                              'secretSaved': bool(feishu.get('app_secret')),
                              'notifyTask': feishu.get('notify_task') is True,
                              'verificationError': self.feishu.verification_error if self._active(self.feishu)
                              and not self.feishu.notify_pairing else '',
                              'tunnelNotice': self._feishu_tunnel_notice_state()},
        }

    async def control(self, data):
        if not isinstance(data, dict):
            raise ValueError('无效的远程桥请求')
        kind = data.get('plugin')
        scope = data.get('scope')
        if kind not in (PHONE, FEISHU) or scope not in (None, 'tunnel', 'tunnel-routing', 'cpolar-bind', 'apply', 'cpolar-pkg'):
            raise ValueError('未知远程桥')
        if scope and kind != PHONE:
            raise ValueError('仅手机监控端支持公网隧道')
        if scope == 'tunnel-routing':
            async with self._lock:
                if self._closed or not config_store.get_market_native_enabled(PHONE):
                    raise ValueError('请先启用手机监控插件')
                # Reject invalid input before interrupting a working route. Stop
                # the old clients before persisting removal of consent.
                tunnel_providers.save_settings(dict(config_store.load_pix_config()), data)
                running = self.tunnel.state in ('starting', 'running')
                if running or self.tunnel.state == 'error':
                    await self._stop_tunnel()
                config_store.update_pix_config(lambda cfg: tunnel_providers.save_settings(cfg, data))
                if running and self.phone and self.phone.running:
                    self.tunnel.start(self.phone.port, self.phone.token)
                return self.snapshot()
        if scope == 'cpolar-pkg':
            pkg_dir = self._cpolar_pkg_dir()
            if pkg_dir.is_dir() and hasattr(os, 'startfile'):
                os.startfile(str(pkg_dir))
                return {**self.snapshot(), 'opened': 'local'}
            return {**self.snapshot(), 'downloadUrl': 'https://www.cpolar.com/download'}
        if scope == 'cpolar-bind':
            async with self._lock:
                if self._closed:
                    raise RuntimeError('远程桥正在关闭')
                await self._bind_cpolar_token(data)
                return self.snapshot()
        if scope == 'apply':
            async with self._lock:
                if self._closed:
                    raise RuntimeError('远程桥正在关闭')
                await self._apply_phone_settings(data)
                return self.snapshot()
        if type(data.get('start')) is not bool:
            raise ValueError('无效的远程桥请求')
        on = data['start']
        async with self._lock:
            if self._closed:
                raise RuntimeError('远程桥正在关闭')
            if on and not config_store.get_market_native_enabled(kind):
                raise ValueError('请先在市场启用插件')
            if scope == 'tunnel':
                if on:
                    self._cancel_tunnel_autostart()
                    if not self.phone or not self.phone.running:
                        raise ValueError('请先启用手机监控端并点击「应用」。')
                    if data.get('restart') is True:
                        await self._stop_tunnel()
                    self.tunnel.start(self.phone.port, self.phone.token)
                else:
                    self._cancel_tunnel_autostart()
                    await self._stop_tunnel()
            elif kind == PHONE:
                await self._control_phone(data, on)
            else:
                await self._control_feishu(data, on)
            return self.snapshot()

    async def _apply_phone_settings(self, data):
        """Match original Pix PhoneBridgeDialog._apply: save port/enabled/autostart and reconcile runtime."""
        cfg = config_store.load_pix_config()
        old_port = _saved_phone_port(cfg)
        new_port = _phone_port(data['port']) if 'port' in data else old_port
        enabled = bool(data.get('enabled', cfg.get('phone_bridge_enabled', True)))
        autostart = bool(data.get('autostart', cfg.get('phone_tunnel_autostart', True)))
        config_store.update_pix_config(lambda c: c.update(
            phone_bridge_port=new_port,
            phone_bridge_enabled=enabled,
            phone_tunnel_autostart=autostart,
        ))
        market_on = config_store.get_market_native_enabled(PHONE)
        if not enabled or not market_on:
            await self._control_phone({}, False)
            return
        running = bool(self.phone and self.phone.running)
        if not running or old_port != new_port:
            was_tunnel = self.tunnel.state in ('starting', 'running')
            await self._control_phone({}, False)
            await self._start_phone_with_fallback(new_port, save_port=False)
            if was_tunnel and not autostart and self.phone and self.phone.running:
                self.tunnel.start(self.phone.port, self.phone.token)
            else:
                self._schedule_tunnel_autostart(delay=0.5)
        else:
            if autostart:
                self._schedule_tunnel_autostart(delay=0.5)
            else:
                self._cancel_tunnel_autostart()

    async def _bind_cpolar_token(self, data):
        raw = data.get('authtoken', '')
        if not isinstance(raw, str) or len(raw) > 256:
            raise ValueError('无效的 cpolar authtoken')
        token = raw.strip()
        if not token:
            token = str(config_store.load_pix_config().get('cpolar_authtoken') or '').strip()
        if not token or any(ch.isspace() or ord(ch) < 32 for ch in token):
            raise ValueError('请先粘贴 authtoken')
        exe = find_cpolar()
        if not exe:
            raise ValueError('未检测到 cpolar，请先完成第 2 步安装')
        ok, msg = await asyncio.to_thread(bind_cpolar, exe, token)
        config_store.update_pix_config(lambda cfg: cfg.update(cpolar_authtoken=token))
        if not ok:
            safe = config_store.redact_sensitive_text(msg, [token])
            raise ValueError(f'绑定失败: {safe}')
        if self.tunnel.state == 'error' and self.tunnel.error == 'cpolar-notbound':
            self.tunnel.state, self.tunnel.error, self.tunnel.detail = 'stopped', '', ''

    async def _start_phone_with_fallback(self, port: int, *, save_port: bool = True) -> None:
        if self.tunnel.error == 'cleanup-failed':
            await self._stop_tunnel()
        token = await asyncio.to_thread(load_token)
        if not valid_phone_token(token):
            raise ValueError('手机配对码无效：请在 Pix 配置中清除旧配对码后重试')
        if not self.phone:
            self.phone = phone = PhoneBridge()
            phone.accept_peer = lambda address: _peer_scope(address) is not None
            phone.commandReceived.connect(lambda text: self.command(phone, text))
            phone.remote_command = lambda data: self._phone_request(phone, data)
        self._lan_ips = await asyncio.to_thread(lan_ips)
        if isinstance(self.phone, PhoneBridge):
            self.phone._start_retries = 1
        try:
            ok, message = await asyncio.to_thread(self.phone.start, port, token)
            if not ok and '占用' in str(message):
                for fallback in range(port + 1, min(65536, port + 9)):
                    ok, message = await asyncio.to_thread(self.phone.start, fallback, token)
                    if ok:
                        break
        finally:
            if isinstance(self.phone, PhoneBridge):
                self.phone._start_retries = 3
        if not ok:
            raise ValueError(message)
        if save_port:
            config_store.update_pix_config(lambda cfg: cfg.update(phone_bridge_port=port, phone_bridge_enabled=True))
        self.publish()

    async def _control_phone(self, data, on):
        if not on:
            self._cancel_tunnel_autostart()
            try:
                await self._stop_tunnel()
            finally:
                if self.phone:
                    self._phone_binding = None
                    self._phone_target = ''
                    await asyncio.to_thread(self.phone.stop)
            return
        port = (_phone_port(data['port']) if 'port' in data
                else _saved_phone_port(config_store.load_pix_config()))
        if self.phone and self.phone.running:
            if port != self.phone.port:
                await self._control_phone({}, False)
            else:
                return
        await self._start_phone_with_fallback(port, save_port=True)

    async def _control_feishu(self, data, on):
        cfg = _feishu_config(config_store.load_pix_config())
        if not on:
            config_store.update_pix_config(lambda config: config.update(feishu={**cfg, 'enabled': False}))
            self._cancel_feishu_tunnel_notice()
            self._cancel_feishu_verify()
            if self.feishu:
                await asyncio.to_thread(self.feishu.stop)
            return
        notify_task = data.get('notify_task', cfg.get('notify_task') is True)
        if type(notify_task) is not bool:
            raise ValueError(L('飞书任务通知设置无效'))
        for key in _FEISHU_IDENTITY:
            value = data.get(key, '')
            if not isinstance(value, str) or len(value) > 256:
                raise ValueError('无效的飞书配置')
            if value.strip():
                cfg[key] = value.strip()
        _validate_feishu_config(cfg)
        if cfg.get('verified_p2p') != _feishu_pairing_key(cfg):
            cfg.pop('verified_p2p', None)
        cfg.update(enabled=True, notify_task=notify_task)
        config_store.update_pix_config(lambda config: config.update(feishu=cfg))
        await self._start_feishu(cfg)

    async def _start_feishu(self, cfg):
        self._cancel_feishu_tunnel_notice()
        self._cancel_feishu_verify()
        self._feishu_verify_failed_key = ''
        if self.feishu and self.feishu.is_running():
            await asyncio.to_thread(self.feishu.stop)
        # New outbox prevents any old queued replies from crossing accounts.
        self.feishu = bridge = _AuthorizedFeishu()
        bridge.phoneMessage.connect(lambda text: self.command(bridge, text))
        bridge.chatBound.connect(lambda _chat_id: self._on_feishu_verified(bridge))
        bridge.configure(cfg)
        await asyncio.to_thread(bridge.start)
        self._maybe_notify_feishu_tunnel()

    def _on_feishu_verified(self, bridge):
        if bridge is not self.feishu or not self._active(bridge) or not bridge.notify_pairing:
            return
        self._feishu_verify_failed_key = ''
        self._verify_retry_at = 0.0
        bridge.verification_error = ''

        def matches(config):
            cfg = _feishu_config(config)
            return (cfg.get('enabled') is True and cfg.get('verified_p2p') != bridge.pairing_key
                    and config_store._market_native_enabled(config, FEISHU)
                    and _feishu_pairing_key(cfg) == bridge.pairing_key)

        def remember(config):
            if matches(config):
                config['feishu']['verified_p2p'] = bridge.pairing_key

        if matches(config_store.load_pix_config()):
            try:
                config_store.update_pix_config(remember)
            except OSError:
                pass  # Runtime p2p proof still permits this run's notice.
        self._maybe_notify_feishu_tunnel()

    def _phone_selection(self):
        hub = self.hub
        s = hub.current if hub else None
        matches = getattr(hub, 'matches_current', None)
        if s is None or (callable(matches) and not matches(s)):
            return None
        return hub, s, getattr(hub, 'view', None), s.project, s.session_file

    @staticmethod
    def _online(s):
        return getattr(s, 'online', False)

    @staticmethod
    def _idle(hub, s):
        return (BridgeServices._online(s) and not s.running and not getattr(s, 'finishing', False)
                and not getattr(s, 'manual_compacting', False) and s not in hub.pending
                and s not in getattr(hub, 'preparing', ()) and not hub.queues.get(s) and s not in hub._queue_jobs)

    def publish(self):
        phone = self.phone
        if not phone or not phone.running:
            return
        binding = self._phone_selection()
        if binding != self._phone_binding:
            self._phone_binding = binding
            self._phone_target = uuid4().hex if binding else ''
        hub, s = binding[:2] if binding else (None, None)
        phone.sessions = {s.session_file} if s and s.session_file else set()
        phone.media_roots = (Path(s.cwd).resolve(),) if s and s.cwd else ()
        queues = getattr(hub, 'queues', None)
        queue = queues.get(s, []) if s and queues else []
        # Do not publish attachment paths, screenshots, Pi state or model records wholesale.
        queue_items = []
        for item in queue:
            if isinstance(item, dict):
                count = len(item.get('attachments') or []) + len(item.get('images') or [])
                queue_items.append({'text': str(item.get('text') or ''), 'attachment_count': count})
            else:
                queue_items.append({'text': str(item), 'attachment_count': 0})
        self._phone_state_seq += 1
        phone.publish_state({
            'ok': True, 'state_seq': self._phone_state_seq, 'state_epoch': phone.thread_key(''),
            'target': self._phone_target, 'online': bool(s and self._online(s)),
            'active_project': s.project if s else '', 'active_session': s.session_file if s else '',
            'active_project_key': phone.thread_key(s.project or config_store.PROJECTLESS_KEY) if s else '',
            'active_thread_key': phone.thread_key(s.session_file) if s and s.session_file else '',
            'model': self._phone_model(getattr(s, '_model', None)),
            'thinking': level if (level := getattr(s, '_thinking_level', None)) in THINKING_LEVEL_ORDER else None,
            'projects': ([{'path': s.project, 'name': Path(s.cwd).name, 'target': True, 'running': s.running,
                           'queued_items': queue_items,
                           'threads': [{'file': s.session_file, 'title': Path(s.cwd).name, 'running': s.running}]}]
                         if s else []),
        })

    @staticmethod
    def _phone_error(status: int, message: str):
        return status, {'ok': False, 'error': message}

    async def _phone_request(self, phone, req):
        error = self._phone_error
        if not self._active(phone):
            return error(503, 'Phone Monitor is not running.')
        action, text = req.get('action', 'send'), req.get('text', '')
        if not isinstance(action, str) or not isinstance(text, str) or len(text) > 16000:
            return error(400, 'Invalid or oversized command.')
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
            return error(400, 'Invalid text encoding.')
        text = text.strip()
        if req.get('new_thread'):
            return error(400, 'Open a new thread on the desktop first.')
        binding = self._phone_selection()
        target = req.get('target')
        legacy = 'action' not in req and not target
        stale = 'The desktop session changed. Re-select the current session and retry.'

        def current():
            return (self._active(phone) and binding == self._phone_selection()
                    and (binding is not None or not getattr(self.hub, 'current', None))
                    and (legacy or (target and target == self._phone_target and binding == self._phone_binding)))

        if not current():
            return error(409, stale)
        if binding and (req.get('project') not in (None, binding[3]) or req.get('session_file') not in (None, binding[4])):
            return error(409, stale)
        ids = req.get('attachments', [])
        if (not isinstance(ids, list) or len(ids) > _MAX_UPLOADS
                or any(not isinstance(key, str) or not re.fullmatch(r'[a-f0-9]{32}', key) for key in ids)
                or len(set(ids)) != len(ids)):
            return error(400, 'Invalid attachment references. Reattach the files on your phone.')
        raw_images = req.get('images')
        if text.startswith('/') and (ids or raw_images):
            return error(400, 'Commands cannot include attachments.')
        if action == 'send' and (text.lower() in ('/sa', '/superagent')
                or text.lower().startswith(('/sa ', '/superagent '))):
            # SuperAgent already reports its own async progress/results via SSE.
            # Capture this selection instead of retargeting an accepted request.
            async def dispatch_superagent():
                if current():
                    try:
                        await self._handle_superagent_command(phone, text, binding[1] if binding else None)
                    except Exception:
                        phone.reply('SuperAgent could not complete the request.')
                elif self._active(phone):
                    phone.reply(stale)
            asyncio.create_task(dispatch_superagent())
            return 202, {'ok': True, 'disposition': 'superagent_requested'}
        if not binding or not self._online(binding[1]):
            return error(409, 'Open an active Pi session on the desktop first.')
        hub, s = binding[:2]
        if text == '/status' and action == 'send':
            return 200, {'ok': True, 'disposition': 'status', 'running': s.running}
        if action == 'stop' or (action == 'send' and text == '/stop'):
            if not s.running:
                return error(409, 'There is no run to stop.')
            s._user_abort_sent = True
            phone._last_stop_cmd_ts = time.time()
            reply = await self._phone_rpc(s, {'type': 'abort'})
            if reply:
                return 200, {'ok': True, 'disposition': 'stop_requested'}
            return error(503, 'Pi did not confirm the stop request.')
        if action in ('send', 'steer', 'queue') and 'sjhp-peace' in text:
            await hub.halt()
            self.publish()
            return 200, {'ok': True, 'disposition': 'halted'}
        if self._phone_command_lock.locked():
            return error(409, 'Another phone command is in progress. Try again shortly.')
        async with self._phone_command_lock:
            if action in ('controls', 'set_model', 'set_thinking'):
                return await self._phone_controls(hub, s, req, current)
            if action not in ('send', 'steer', 'queue') or text.startswith('/'):
                return error(400, 'Supported commands: /status, /stop and /sa. Use the desktop to switch threads.')
            return await self._phone_prompt(phone, hub, s, action, text, ids, raw_images, target, current)

    @staticmethod
    async def _phone_rpc(s, command: dict):
        """Wait for the correlated Pi response, including successes without a data body."""
        future = asyncio.get_running_loop().create_future()
        rid = None
        try:
            rid = await s.send_cmd(command, reply=future)
            if not rid:
                return False
            reply = await asyncio.wait_for(future, 4)
            return reply if reply.get('success') is True and reply.get('command') == command['type'] else False
        except TimeoutError:
            return None
        finally:
            if rid:
                s._replies.pop(rid, None)
            if not future.done():
                future.cancel()

    async def _phone_prompt(self, phone, hub, s, action, text, upload_ids, raw_images, target, current):
        from prompt_attachments import PromptAttachmentError, validate_prompt_images
        from attachment_routes import prepare_prompt_file_attachments
        from composer_add_routes import prepare_prompt_directives, prepare_prompt_screenshots, split_mode_prefix

        error = self._phone_error
        if len(upload_ids) + (len(raw_images) if isinstance(raw_images, list) else 0) > _MAX_UPLOADS:
            return error(400, 'A prompt can contain up to six attachments.')
        try:
            images = await asyncio.to_thread(validate_prompt_images, raw_images) if raw_images is not None else []
            attachments = await asyncio.to_thread(phone.resolve_uploads, upload_ids, target) if upload_ids else []
        except PromptAttachmentError:
            return error(400, 'Unsupported or invalid PNG screenshot.')
        except (ValueError, OSError):
            return error(400, 'An attachment is missing or expired. Remove and reattach it before retrying.')
        if not text and not images and not attachments:
            return error(400, 'Enter a prompt or attach a file.')

        def allowed():
            if not current() or not self._online(s):
                return False
            if action in ('steer', 'queue'):
                return s.running and (action == 'queue' or not s.finishing)
            return self._idle(hub, s)

        if not allowed():
            return error(409, 'The session or run state changed. The prompt was not sent.')
        if action == 'queue':
            q = hub.queues.get(s)
            if q is None or len(q) >= 6:
                return error(409, 'The desktop queue is unavailable or full (6 items maximum).')
            # queue() appends synchronously before its first await if these
            # checks pass; the socket notification is not the acknowledgement.
            await hub.queue(text, attachments=attachments, images=images)
            phone.finish_uploads(upload_ids)
            self.publish()
            return 200, {'ok': True, 'disposition': 'queued'}

        model = s._model
        try:
            _, query = split_mode_prefix(text)
            sections = []
            if images:
                images, shot_sections, warnings = await asyncio.to_thread(
                    prepare_prompt_screenshots, images, model=model, user_query=query)
                if warnings or not (images or shot_sections):
                    return error(422, 'Could not prepare the screenshots for this model. Nothing was sent.')
                sections.extend(shot_sections)
            if attachments:
                media, file_sections, warnings = await asyncio.to_thread(
                    prepare_prompt_file_attachments, [item['path'] for item in attachments], model=model, user_query=query)
                if warnings or not (media or file_sections):
                    return error(422, 'Could not prepare the media for this model. Nothing was sent.')
                images.extend(media)
                sections.extend(file_sections)
            prepared = prepare_prompt_directives(text, has_attachments=bool(images or sections))
            if sections:
                prepared = (prepared or '（见附件）') + '\n\n附件文件:\n' + '\n\n'.join(sections)
        except Exception:
            return error(422, 'Could not prepare the attachments. Nothing was sent.')
        if not allowed() or ((raw_images or attachments) and model != s._model):
            return error(409, 'The session, run state or model changed during preparation. Nothing was sent.')
        cmd = {'type': 'prompt', 'message': prepared}
        if images:
            cmd['images'] = images
        if action == 'steer':
            cmd['streamingBehavior'] = 'steer'
        else:
            hub.pending.add(s)
        reply = False
        try:
            reply = await self._phone_rpc(s, cmd)
        finally:
            if not reply and action == 'send':
                hub.pending.discard(s)
        if reply is None:
            return error(504, 'Pi did not confirm delivery. Check the chat before retrying to avoid a duplicate.')
        if not reply:
            return error(503, 'Pi did not accept the prompt. Check the desktop before retrying.')
        phone.finish_uploads(upload_ids)
        data = reply.get('data')
        disposition = data.get('disposition') if isinstance(data, dict) else None
        if disposition == 'handled':
            return 200, {'ok': True, 'disposition': 'handled'}
        steered = action == 'steer' and disposition != 'started'
        if current():
            await hub.send_current(s, {'type': 'remote_prompt', 'started': text,
                                       **({'steering': True} if steered else {})})
        return 200, {'ok': True, 'disposition': 'steered' if steered else 'sent'}

    @staticmethod
    def _phone_model(value):
        if not isinstance(value, dict):
            return None
        provider, model_id = value.get('provider'), value.get('id')
        # Model identifiers only, never any URL, arbitrary display label, auth
        # data or nested provider metadata from Pi's records.
        if (isinstance(provider, str) and re.fullmatch(r'[A-Za-z0-9._-]{1,128}', provider)
                and isinstance(model_id, str) and re.fullmatch(r'[A-Za-z0-9._@:+/-]{1,384}', model_id)
                and '://' not in model_id):
            return {'provider': provider, 'id': model_id}
        return None

    async def _phone_controls(self, hub, s, req, current):
        error = self._phone_error
        action = req['action']
        stale = 'The session or model changed. Refresh Model & Thinking and try again.'
        busy = 'Model & Thinking can only be changed in the current idle desktop session with an empty queue.'

        def can_change():
            return current() and self._idle(hub, s)

        async def read_state(*, exclusive=False):
            seq = getattr(s, '_seq', None)
            state = await s._rpc_reply({'type': 'get_state'})
            if (not can_change() or state.get('isStreaming') is not False
                    or state.get('isCompacting') is not False or state.get('pendingMessageCount', 0) != 0
                    or (state.get('sessionFile') or '') != s.session_file
                    or (exclusive and (type(seq) is not int or s._seq != seq + 1))):
                return None
            model = self._phone_model(state.get('model'))
            thinking = state.get('thinkingLevel')
            return (model, thinking, state.get('sessionId')) if model and thinking in THINKING_LEVEL_ORDER else None

        if not can_change():
            return error(409, busy)
        baseline = await read_state()
        if baseline is None:
            return error(409, busy)
        model, thinking, _ = baseline
        catalog, reasoning = await asyncio.gather(
            s._rpc_reply({'type': 'get_available_models'}),
            s._rpc_reply({'type': 'get_available_thinking_levels'}),
        )
        if baseline != await read_state(exclusive=True):
            return error(409, stale)
        disabled = config_store.get_disabled_models()
        rows = catalog.get('models')
        models = {}
        if isinstance(rows, list):
            for row in rows:
                if (ref := self._phone_model(row)) and (key := (ref['provider'], ref['id'])) not in disabled:
                    models[key] = ref
        options = [models[k] for k in sorted(models)[:2000]]
        raw_levels = reasoning.get('levels')
        levels = [level for level in THINKING_LEVEL_ORDER if isinstance(raw_levels, list) and level in raw_levels]
        if action == 'controls':
            return 200, {'ok': True, 'model': model, 'thinking': thinking, 'models': options, 'levels': levels}
        if req.get('expected_model') != model or req.get('expected_thinking') != thinking:
            return error(409, stale)
        new_model, new_thinking = model, thinking
        if action == 'set_model':
            chosen = self._phone_model(req.get('model'))
            if not chosen or chosen not in options:
                return error(400, 'That model is not available from Pi in this session.')
            command = {'type': 'set_model', 'provider': chosen['provider'], 'modelId': chosen['id']}
            new_model = chosen
        else:
            level = req.get('level')
            if level not in levels:
                return error(400, 'That thinking level is not available for the current model.')
            command = {'type': 'set_thinking_level', 'level': level}
            new_thinking = level
        if not can_change():
            return error(409, stale)
        if not await self._phone_rpc(s, command):
            return error(503, 'Pi did not confirm the change. Refresh controls before retrying.')
        verified = await read_state(exclusive=True)
        if (not verified or verified[2] != baseline[2] or verified[0] != new_model
                or (action == 'set_thinking' and verified[1] != new_thinking)):
            return error(409, 'Could not verify the change. Refresh controls to read the current values.')
        return 200, {'ok': True, 'disposition': 'controls_changed', 'model': verified[0], 'thinking': verified[1]}

    def _active(self, bridge):
        return bool(bridge and not self._closed and (
            (bridge is self.phone and bridge.running) or (bridge is self.feishu and bridge.is_running())))

    def command(self, bridge, text):
        if self._active(bridge):
            asyncio.create_task(self._command(bridge, text))

    def bind_superagent(self, handle: dict | None) -> None:
        """Connect phone/Feishu bridges to the SuperAgent dispatcher for async task dispatch & callbacks."""
        self._superagent = handle
        if isinstance(handle, dict) and callable(handle.get('add_listener')):
            handle['add_listener'](self._on_superagent_event)

    def _broadcast_remote(self, text: str, *, card_title: str = '', card_color: str = 'green') -> None:
        feishu = self.feishu if (self._active(self.feishu) and self.feishu.authorized) else None
        phone = self.phone if self._active(self.phone) else None
        if feishu:
            if card_title:
                feishu.reply_card(card_title, text, color=card_color)
            else:
                feishu.reply(text)
        if phone:
            phone.reply(text.replace('](', ']（'))

    def _on_superagent_event(self, event: str, payload: dict) -> None:
        if self._closed:
            return
        bid = str(payload.get('batchId') or '')
        if event == 'superagent_worker_attention':
            name = str(payload.get('name') or 'worker')
            question = str(payload.get('question') or '').strip()
            msg = f'❓ Worker [{name}] 等待确认：\n{question}\n回复 `/sa reply {name} <答案>` 继续执行'
            self._broadcast_remote(msg, card_title=f'SuperAgent · 待确认 ({name})', card_color='yellow')
            return
        if event == 'superagent_batch_summarized' and bid in self._remote_batches:
            self._remote_batches.discard(bid)
            outcome = str(payload.get('outcome') or 'completed')
            done = int(payload.get('doneCount') or 0)
            failed = int(payload.get('failedCount') or 0)
            total = int(payload.get('workerCount') or (done + failed))
            goal = str(payload.get('userGoal') or '').splitlines()[0][:80]
            color = 'green' if outcome == 'completed' else ('red' if outcome == 'blocked' else 'yellow')
            msg = f'目标：{goal}\n结果：{outcome}（完成 {done}/{total}' + (f'，受阻 {failed}' if failed else '') + '）'
            self._broadcast_remote(msg, card_title='👑 SuperAgent 批次已完成', card_color=color)

    async def _handle_superagent_command(self, bridge, raw_text: str, session) -> None:
        sa = self._superagent
        if not isinstance(sa, dict):
            bridge.reply('SuperAgent 服务尚未就绪')
            return
        rest = raw_text.split(None, 1)[1].strip() if ' ' in raw_text.strip() else ''
        if not rest or rest.lower() == 'status':
            bridge.reply(sa['status']())
            return
        if rest.lower().startswith('reply ') or rest.lower() == 'reply':
            tail = rest[5:].strip()
            if not tail:
                bridge.reply('用法：/sa reply <答案> 或 /sa reply <Worker名> <答案>')
                return
            parts = tail.split(None, 1)
            if len(parts) == 2:
                res = sa['reply'](parts[0], parts[1])
                if not res.get('ok') and '未找到' in str(res.get('error') or ''):
                    res = sa['reply']('', tail)
            else:
                res = sa['reply']('', tail)
            if res.get('ok'):
                wname = (res.get('worker') or {}).get('name') or ''
                bridge.reply(f'✅ 已回复 Worker [{wname}]，继续执行中')
            else:
                bridge.reply(f'⚠ {res.get("error") or "回复失败"}')
            return
        if len(rest) > 10000:
            bridge.reply('目标过长（上限 10000 字符）')
            return
        cwd = ''
        if session and getattr(session, 'cwd', ''):
            cwd = str(session.cwd)
        if not cwd or not Path(cwd).is_dir():
            projects = config_store.list_projects()
            if projects:
                cwd = str(config_store.get_project_main_folder(projects[0]['path']) or '')
        if not cwd or not Path(cwd).is_dir():
            bridge.reply('请先在桌面登记并打开一个本地工程目录')
            return
        bridge.reply(f'👑 SuperAgent 正在制定计划（{Path(cwd).name}）…')
        result = await sa['dispatch'](rest, cwd)
        if not self._active(bridge):
            return
        if result.get('ok'):
            bid = str(result.get('batchId') or '')
            if bid:
                self._remote_batches.add(bid)
            workers = result.get('workers') or []
            names = ', '.join(str(w.get('name') or '') for w in workers[:6])
            bridge.reply(f'✅ 已派发 {len(workers)} 个 Worker（{names}），完成后会自动汇总回报')
        else:
            bridge.reply(f'⚠ 派工失败：{result.get("error") or "未知错误"}')

    async def _command(self, bridge, text):
        if not self._active(bridge):
            return
        if bridge is self.feishu and text.strip().lower() in ('/url', '/tunnel'):
            if bridge.authorized:
                if self._public_pairing_url():
                    self._maybe_notify_feishu_tunnel(force=True)
                else:
                    bridge.reply('公网隧道尚未就绪，连接成功后会自动推送。')
            return
        hub = self.hub
        s = hub.current if hub else None
        matches = getattr(hub, 'matches_current', None)
        if s is not None and callable(matches) and not matches(s):
            bridge.reply('桌面会话已变化，操作未执行。请重新选择对话。')
            return
        action = 'send'
        if bridge is self.phone and text.startswith('__JSON__:'):
            try:
                req = json.loads(text[9:])
            except ValueError:
                req = None
            if not isinstance(req, dict):
                bridge.reply('无效的手机端指令')
                return
            action, text = req.get('action'), str(req.get('text') or '')
            if s and (req.get('project') not in (None, '', s.project)
                      or req.get('session_file') not in (None, '', s.session_file)):
                bridge.reply('仅支持控制桌面当前会话')
                return
        stripped = text.strip()
        if stripped.lower() in ('/sa', '/superagent') or stripped.lower().startswith(('/sa ', '/superagent ')):
            await self._handle_superagent_command(bridge, stripped, s)
            return
        if not s:
            bridge.reply('请先在桌面打开会话')
            return
        if text == '/status':
            bridge.reply('执行中' if s.running else '空闲')
            return
        if action == 'stop' or text == '/stop':
            await s.send_cmd({'type': 'abort'})
            return
        if action not in ('send', 'steer') or not text.strip() or text.startswith('/'):
            bridge.reply('支持文本任务、/sa <目标>、/status、/url 和 /stop')
            return
        if len(text) > 16000:
            bridge.reply('任务过长')
            return
        if 'sjhp-peace' in text:
            await hub.halt()
            bridge.reply('[pix] 终止密钥已确认, 一切行为已停止。')
            return
        if getattr(s, 'manual_compacting', False):
            bridge.reply(L('上下文压缩中，请稍后发送。'))
            return
        if await s.send_cmd({'type': 'prompt', 'message': text,
                             **({'streamingBehavior': 'steer'} if s.running else {})}):
            if self.hub is hub and hub.current is s:
                await hub.send_current(s, {'type': 'remote_prompt', 'started': text})
            if self._active(bridge):
                bridge.reply('任务已发送')

    def observe(self, s, packet):
        hub = self.hub
        if self._closed or hub is None:
            return
        if packet.get('type') == 'rpc_offline' and s is hub.current:
            self.publish()
            return
        if packet.get('type') != 'pi_event':
            return
        current = s is hub.current
        if not current and not any(owned is s for owned in hub.sessions):
            return  # A different desktop hub (or a released session) is not monitored.
        r = packet.get('event', {})
        et = r.get('type')
        if current and (et in ('agent_start', 'agent_settled') or r.get('command') in ('get_state', 'prompt')):
            self.publish()
        if et != 'agent_settled' or (outcome := getattr(s, 'last_completion', None)) is None:
            return

        feishu = self.feishu
        if not self._active(feishu) or not feishu.authorized:
            feishu = None
        phone = self.phone if current and self._active(self.phone) else None
        if feishu and feishu.notify_task:
            title, color = _COMPLETION_CARD.get(outcome.status, _COMPLETION_CARD['unknown'])
            body = L('当前会话') if current else L('后台会话')
            buttons = None
            if current:
                if type(outcome.elapsed_ms) is int and outcome.elapsed_ms > 0:
                    body += '\n' + L('耗时 {seconds} 秒', seconds=f'{outcome.elapsed_ms / 1000:.1f}')
                buttons = [(L('查看状态'), '/status')]
            feishu.reply_card(L(title), body, color=color, buttons=buttons)
        if phone and outcome.status == 'success':
            phone.notify_task_done(Path(s.cwd).name or L('当前会话'))
        if current and (phone or feishu) and (text := _completion_reply(outcome.reply)):
            # Keep authorized legacy replies separate from the Feishu card's Markdown.
            if feishu:
                feishu.reply(text)
            if phone:
                # The phone renders replies as Markdown; do not create active media/links here.
                phone.reply(text.replace('](', ']（'))

    async def close(self):
        async with self._lock:
            self._closed = True
            self._cancel_tunnel_autostart()
            try:
                await self._stop_tunnel()
            finally:
                await asyncio.gather(*(asyncio.to_thread(b.stop) for b in (self.phone, self.feishu) if b))
