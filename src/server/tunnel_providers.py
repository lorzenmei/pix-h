"""Explicitly consented HTTP tunnel providers. No arbitrary command/config input."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import tempfile

import config_store
import phone_bridge

NAMES = ('cpolar', 'ngrok', 'natapp')
DEFAULT = dict(smart=False, order=['cpolar'], failback=True, natappUrl='')
_SECRET = re.compile(r'[A-Za-z0-9_.~+/=-]{8,256}')
_HOST = re.compile(r'https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')


def origin(value):
    if not isinstance(value, str):
        return ''
    url = value.strip().lower().removesuffix('/')
    return url if len(url) <= 261 and _HOST.fullmatch(url) else ''


def _valid_order(order):
    return (isinstance(order, list) and 1 <= len(order) <= len(NAMES)
            and all(k in NAMES for k in order) and len(set(order)) == len(order))


def settings(cfg):
    raw = cfg.get('phone_tunnel_routing')
    if raw is None:
        return dict(DEFAULT)
    if not isinstance(raw, dict) or not _valid_order(raw.get('order')):
        raise ValueError('隧道配置损坏，请重新保存线路设置')
    smart = raw.get('smart')
    if (type(smart) is not bool or type(raw.get('failback')) is not bool
            or (smart and raw.get('consent') is not True)
            or (not smart and raw['order'] != ['cpolar'])):
        raise ValueError('请重新确认隧道授权')
    return dict(smart=smart, order=raw['order'], failback=raw['failback'],
                natappUrl=origin(raw.get('natappUrl')))


def save_settings(cfg, data):
    # Mutate only the deep copy held by update_pix_config, after all checks.
    if data.get('consent') is not True:
        raise ValueError('请先确认允许所选服务商转发手机端流量')
    opts = settings({'phone_tunnel_routing': data})
    updates = {}
    for name in ('ngrok', 'natapp'):
        supplied = data.get(name + 'Token', '')
        if not isinstance(supplied, str) or (supplied and not _SECRET.fullmatch(supplied)):
            raise ValueError(f'{name} 凭据格式无效')
        if name not in opts['order']:
            continue
        key = name + '_authtoken'
        if supplied:
            updates[key] = supplied
        elif not _SECRET.fullmatch(str(cfg.get(key, ''))):
            raise ValueError(f'请填写 {name} 隧道凭据')
    if 'natapp' in opts['order'] and not opts['natappUrl']:
        raise ValueError('请填写 NATAPP 固定 HTTPS 地址，不含端口、路径或参数')
    if 'natapp' not in opts['order']:
        previous = cfg.get('phone_tunnel_routing')
        opts['natappUrl'] = origin(previous.get('natappUrl')) if isinstance(previous, dict) else ''
    # NATAPP maps a port in its dashboard, not via the launch command. Never
    # reuse that mapping silently after the user changes the local port.
    if 'natapp' in opts['order']:
        updates['phone_natapp_port'] = cfg.get('phone_bridge_port', 8517)
    cfg.update(updates, phone_tunnel_routing={**opts, 'consent': True})


def executable(name):
    if name == 'cpolar':
        return phone_bridge.find_cpolar()
    # Use installed executables only, not a script in the current project.
    binary = name + ('.exe' if os.name == 'nt' else '')
    for directory in [config_store.PIX_DIR, *os.get_exec_path()]:
        root = Path(directory)
        if not root.is_absolute():
            continue
        path = root / binary
        if path.is_file() and os.access(path, os.X_OK) and root.resolve() != Path.cwd().resolve():
            return str(path)
    return None


def configured(name, cfg, opts):
    if name == 'cpolar':
        return bool(cfg.get('cpolar_authtoken') or phone_bridge.cpolar_bound())
    token = cfg.get(name + '_authtoken')
    return bool(isinstance(token, str) and _SECRET.fullmatch(token)
                and (name != 'natapp' or opts['natappUrl']))


@contextmanager
def launch_args(name, exe, port, inspect_port):
    if name == 'cpolar':
        yield [exe, '-log=stdout', f'-inspect-addr=127.0.0.1:{inspect_port}', str(port)], None
        return
    cfg = config_store.load_pix_config()
    opts = settings(cfg)
    if name not in opts['order'] or not configured(name, cfg, opts):
        raise ValueError('隧道凭据或授权缺失')
    token = cfg[name + '_authtoken']
    # Do not expose credentials via argv, shell history, or a shared vendor config.
    # A private directory also isolates existing ngrok endpoints and NATAPP ini files.
    with tempfile.TemporaryDirectory(prefix='pix-route-', dir=config_store.PIX_DIR) as directory:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('NGROK_', 'NATAPP_'))}
        if name == 'ngrok':
            path = Path(directory) / 'ngrok.yml'
            path.write_text('version: "3"\nagent:\n  web_addr: false\n  update_check: false\n', encoding='ascii')
            env['NGROK_AUTHTOKEN'] = token
            yield [exe, 'http', f'http://127.0.0.1:{port}', f'--config={path}', '--inspect=false',
                   '--log=stdout', '--log-format=json'], env
        elif name == 'natapp':
            path = Path(directory) / 'config.ini'
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
                handle.write(f'[default]\nauthtoken={token}\nlog=none\nloglevel=ERROR\n')
            yield [exe, f'-config={path}'], env
        else:
            raise ValueError('未知的隧道服务')


def published_origin(name, line):
    if name == 'cpolar':
        return phone_bridge.parse_cpolar_public_url(line)
    if name == 'ngrok':
        try:
            message = json.loads(line)
        except ValueError:
            return ''
        if isinstance(message, dict) and message.get('msg') == 'started tunnel':
            return origin(message.get('url'))
    return ''


class _PublicConnection(http.client.HTTPSConnection):
    """Check DNS results before connecting, keep original TLS SNI and hostname checks."""
    def connect(self):
        for family, _, _, _, address in socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM):
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast:
                continue
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(self.timeout)
                try:
                    sock.connect(address)
                except OSError:
                    continue  # e.g. IPv6 DNS result on an IPv4-only connection
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
        raise OSError('No public address')


def check_origin(url, port):
    """No redirects, proxy, cookies, credentials, pairing link, or conversation data."""
    site = origin(url)
    if not site:
        return False
    nonce = secrets.token_hex(16)
    try:
        with closing(_PublicConnection(site[8:], timeout=5, context=ssl.create_default_context())) as conn:
            conn.request('GET', '/api/tunnel-check/' + nonce, headers={'Cache-Control': 'no-store'})
            with conn.getresponse() as response:
                return (response.status == 200 and hmac.compare_digest(
                    response.read(65), phone_bridge.tunnel_probe_response(port, nonce)))
    except (OSError, ValueError, http.client.HTTPException):
        return False
