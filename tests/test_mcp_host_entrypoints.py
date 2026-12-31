"""Verify source and optionally packaged MCP hosts without invoking any tools."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class McpHostTests(unittest.TestCase):
    def test_builtin_servers(self):
        commands = [[sys.executable, str(ROOT / 'pix_web_main.py')]]
        if os.environ.get('PIX_TEST_MCP_HOST'):
            commands.append([os.environ['PIX_TEST_MCP_HOST']])
        requests = [
            {'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-03-26', 'capabilities': {},
                'clientInfo': {'name': 'probe', 'version': '1'}}},
            {'method': 'notifications/initialized'},
            {'id': 2, 'method': 'tools/list', 'params': {}},
        ]
        data = ''.join(json.dumps(dict(r, jsonrpc='2.0')) + '\n' for r in requests)
        for cmd in commands:
            for name in ('scheduler', 'computer-use', 'artifacts', 'ssh'):
                with self.subTest(host=cmd, service=name):
                    result = subprocess.run([*cmd, '--mcp-' + name], input=data,
                                            capture_output=True, encoding='utf-8', timeout=30,
                                            env=dict(os.environ, PYTHONUTF8='1'))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    replies = {msg['id']: msg for msg in map(json.loads, result.stdout.splitlines())
                               if 'id' in msg}
                    self.assertIn('protocolVersion', replies[1]['result'])
                    self.assertTrue(replies[2]['result']['tools'])


if __name__ == '__main__':
    unittest.main()
