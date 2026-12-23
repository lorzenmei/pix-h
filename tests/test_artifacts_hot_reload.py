"""The native MCP launcher executes the script as __main__ over one stdin loop."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SERVER = Path(__file__).resolve().parents[1] / 'assets' / 'mcp' / 'artifacts_mcp_server.py'
FOOTER = 'if __name__ == "__main__":\n    main()'


class ArtifactsHotReloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_successive_edits_and_broken_write_keep_the_original_stdio_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / SERVER.name
            stock = SERVER.read_text(encoding='utf8')
            self.assertEqual(stock.count(FOOTER), 1)

            def fixture(value):
                # Use the existing worker-thread route without invoking an actual A2A/tool call.
                return stock.replace(FOOTER, f'_DISPATCH["pix_send_to_thread"] = lambda _: {value!r}\n' + FOOTER)

            def deploy(text):
                stage = target.with_suffix('.next')
                stage.write_text(text, encoding='utf8')
                os.replace(stage, target)

            deploy(fixture('initial'))
            proc = await asyncio.create_subprocess_exec(
                sys.executable, '-X', 'utf8', str(target), cwd=tmp,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )

            async def exchange(*calls):
                for rid, method, params in calls:
                    msg = {'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params}
                    proc.stdin.write((json.dumps(msg) + '\n').encode())
                await proc.stdin.drain()
                replies = {}
                for _ in calls:
                    line = await asyncio.wait_for(proc.stdout.readline(), 5)
                    self.assertTrue(line, 'MCP stdout closed')
                    packet = json.loads(line)
                    replies[packet['id']] = packet['result']
                self.assertEqual(set(replies), {call[0] for call in calls})
                return replies

            call = {'name': 'pix_send_to_thread', 'arguments': {}}
            try:
                init = await exchange((1, 'initialize', {}), (2, 'tools/call', call))
                self.assertEqual(init[1]['serverInfo']['name'], 'pix-artifacts')
                self.assertEqual(init[2]['content'][0]['text'], 'initial')
                for i, (code, expected) in enumerate([
                    (fixture('first live edit'), 'first live edit'),
                    (fixture('second edit'), 'second edit'),
                    ('def broken(:\n', 'second edit'),
                    (fixture('must not leak') + '\nraise RuntimeError("failed reload")\n', 'second edit'),
                    (fixture('recovered'), 'recovered'),
                ], start=2):
                    deploy(code)
                    replies = await exchange((i * 3, 'tools/call', call), (i * 3 + 1, 'ping', {}),
                                             (i * 3 + 2, 'tools/call', call))
                    self.assertEqual(replies[i * 3 + 1], {})
                    for rid in (i * 3, i * 3 + 2):
                        self.assertEqual(replies[rid]['content'][0]['text'], expected)
            finally:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
