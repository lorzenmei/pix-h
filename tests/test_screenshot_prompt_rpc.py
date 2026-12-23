"""Exercise the real Pix WebSocket -> Pi JSONL path with a local synthetic PNG."""
import asyncio
import base64
from contextlib import ExitStack
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = '''import json, sys
for line in sys.stdin:
    cmd = json.loads(line)
    data = cmd if cmd['type'] == 'prompt' else {}
    print(json.dumps({'type': 'response', 'success': True, 'command': cmd['type'],
                      'id': cmd['id'], 'data': data}), flush=True)
    if cmd['type'] == 'prompt' and 'streamingBehavior' not in cmd:
        print(json.dumps({'type': 'agent_start'}), flush=True)
    if cmd.get('message') == 'text only':
        break
'''


def fixture_image():
    def chunk(kind, value):
        return struct.pack('!I', len(value)) + kind + value + struct.pack('!I', zlib.crc32(kind + value))
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', 1, 1, 8, 6, 0, 0, 0)) +
           chunk(b'IDAT', zlib.compress(b'\x00\x10\x20\x30\xff')) + chunk(b'IEND', b''))
    return {'type': 'image', 'data': base64.b64encode(png).decode('ascii'), 'mimeType': 'image/png'}


class ScreenshotPromptRpcTest(unittest.IsolatedAsyncioTestCase):
    async def test_images_forward_as_pi_blocks_but_invalid_prompt_never_reaches_pi(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            fixture = root / 'fake_pi.py'
            fixture.write_text(FIXTURE, encoding='utf-8')
            stack.enter_context(patch.dict(os.environ, PIX_TEST_MODE='1', PIX_ALLOW_REAL_ENV='0',
                                           PI_CODING_AGENT_DIR=str(root / 'agent'), PIX_SUPERAGENT_DIR=str(root / 'sa')))
            sys.path.insert(0, str(ROOT / 'src'))
            from bootstrap_paths import setup_paths
            setup_paths(ROOT)
            import pix_web_server as server
            for key, value in {'PIX_DIR': root, 'PIX_CONFIG_FILE': root / 'config.json',
                               'PI_AGENT_DIR': root / 'agent', 'SESSIONS_DIR': root / 'sessions',
                               'AUTH_FILE': root / 'auth.json', 'MODELS_FILE': root / 'models.json',
                               'SETTINGS_FILE': root / 'settings.json'}.items():
                stack.enter_context(patch.object(server.config_store, key, value))
            stack.enter_context(patch.object(server.pi_backend, 'resolve_pi_argv', return_value=[sys.executable, '-u', str(fixture)]))
            stack.enter_context(patch.object(server.memory_store, 'memory_context_block', return_value=''))
            app = server.create_web_app(plugins_root=root / 'plugins')
            async with TestClient(TestServer(app)) as client, client.ws_connect('/ws') as ws, asyncio.timeout(6):
                async def until(predicate):
                    while True:
                        packet = await ws.receive_json()
                        if predicate(packet):
                            return packet

                def prompt_response(packet):
                    return packet.get('event', {}).get('command') == 'prompt'

                async def prompt(text, images=None):
                    packet = {'type': 'prompt', 'text': text}
                    if images is not None:
                        packet['images'] = images
                    await ws.send_json(packet)
                    result = (await until(prompt_response))['event']['data']
                    result.pop('id')
                    return result

                await ws.send_json({'type': 'connect', 'project': str(root), 'startEmpty': True})
                self.assertTrue((await until(lambda pkt: pkt['type'] == 'connected'))['ok'])
                image = fixture_image()
                await ws.send_json({'type': 'prompt', 'text': 'must not forward', 'images': [{**image, 'data': 'invalid'}]})
                status = await until(lambda pkt: pkt['type'] == 'prompt_error' or prompt_response(pkt))
                self.assertEqual(status['type'], 'prompt_error', 'Invalid PNG reached Pi')
                self.assertEqual(status.get('code'), 'invalid_screenshot')
                self.assertEqual(await prompt('  OCR fixture  ', [image]), {'type': 'prompt', 'message': 'OCR fixture', 'images': [image]})
                await until(lambda pkt: pkt.get('event', {}).get('type') == 'agent_start')
                self.assertEqual(await prompt('', [image]), {'type': 'prompt', 'message': '', 'images': [image], 'streamingBehavior': 'steer'})
                self.assertEqual(await prompt('text only'), {'type': 'prompt', 'message': 'text only', 'streamingBehavior': 'steer'})
                await until(lambda pkt: pkt['type'] == 'rpc_offline')


if __name__ == '__main__':
    unittest.main()
