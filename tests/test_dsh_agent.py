"""DSH agent integration tests: only run a local Python stand-in for Pi."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import dsh_agent  # noqa: E402


_DUMMY = r'''
import json, os, sys, time
from pathlib import Path

prompt = sys.stdin.buffer.read().decode('utf-8')
work = Path.cwd()
Path(__file__).with_suffix('.cwd').write_text(str(work), encoding='utf-8')
print('secret-stderr', file=sys.stderr)
if prompt == 'fail':
    print('secret-partial-output')
    sys.exit(2)
if prompt == 'hang':
    time.sleep(30)
if prompt == 'flood':
    while True:
        sys.stdout.buffer.write(b'x' * 65536)
if prompt == 'empty':
    sys.exit(0)
if prompt == 'limit':
    sys.stdout.buffer.write(b'x' * 1024)
    sys.exit(0)
print(json.dumps(dict(prompt=prompt, args=sys.argv[1:], cwd=str(work),
                      empty=not any(work.iterdir()),
                      leaks=[k for k in os.environ if k.upper().startswith(('PIX_', 'DSH_'))
                             or k.upper() in ('NODE_OPTIONS', 'NODE_PATH', 'PI_CODING_AGENT_SESSION_DIR')])) )
'''


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cli = Path(tmp.name) / 'dummy pi.py'
        cli.write_text(_DUMMY, encoding='utf-8')
        self.marker = cli.with_suffix('.cwd')
        self.resolve = self.enterContext(patch.object(
            dsh_agent.pi_backend, 'resolve_pi_argv', return_value=[sys.executable, str(cli)]))
        self.enterContext(patch.dict(os.environ, {
            'PIX_REQUEST_COORDINATOR_TOKEN': 'secret', 'PIX_CONFIG_FILE': 'secret',
            'PIX_PI_COMMAND': 'secret', 'DSH_BRIDGE_URL': 'secret',
            'NODE_OPTIONS': 'secret', 'PI_CODING_AGENT_SESSION_DIR': 'secret',
            'PI_CODING_AGENT_DIR': tmp.name,
        }))

    def assert_cleaned(self):
        work = Path(self.marker.read_text(encoding='utf-8'))
        self.assertFalse(work.exists())

    async def test_stdin_flags_environment_and_cwd(self):
        prompt = '--extension bad\n@private.txt\n$(echo test)\n' + '中文' * 20000
        result = json.loads(await dsh_agent.run_agent(prompt))
        self.resolve.assert_called_once_with()
        self.assertEqual(result['prompt'], prompt)
        self.assertTrue(result['empty'])
        self.assertEqual(result['leaks'], [])
        self.assertNotEqual(Path(result['cwd']), Path.cwd())
        self.assert_cleaned()
        args = result['args']
        for option in ('--system-prompt', '--append-system-prompt'):
            pos = args.index(option)
            self.assertNotIn('private.txt', args[pos + 1])
            del args[pos:pos + 2]
        self.assertCountEqual(args, [
            '--print', '--mode', 'text', '--offline', '--no-approve', '--no-session',
            '--no-tools', '--no-mcp', '--no-extensions', '--no-skills',
            '--no-prompt-templates', '--no-themes', '--no-context-files',
        ])

    async def test_errors_hide_process_output(self):
        for prompt in ('fail', 'empty'):
            with self.assertRaises(RuntimeError) as cm:
                await dsh_agent.run_agent(prompt)
            self.assertNotIn('secret', str(cm.exception))
            self.assert_cleaned()

    async def test_output_limit(self):
        with patch.object(dsh_agent, '_MAX_OUTPUT_BYTES', 1024):
            self.assertEqual(await dsh_agent.run_agent('limit'), 'x' * 1024)
            with self.assertRaisesRegex(RuntimeError, 'too large'):
                await asyncio.wait_for(dsh_agent.run_agent('flood'), 5)
            self.assert_cleaned()

    async def test_timeout(self):
        with patch.object(dsh_agent, '_TIMEOUT_SECONDS', 1):
            with self.assertRaisesRegex(RuntimeError, 'timed out'):
                await dsh_agent.run_agent('hang')
        self.assert_cleaned()

    async def test_cancel_reaps_before_return(self):
        launch = asyncio.create_subprocess_exec
        children = []

        async def capture(*args, **kwargs):
            child = await launch(*args, **kwargs)
            children.append(child)
            return child

        with patch.object(asyncio, 'create_subprocess_exec', capture):
            task = asyncio.create_task(dsh_agent.run_agent('hang'))
            for _ in range(250):
                if self.marker.exists():
                    break
                await asyncio.sleep(.02)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNotNone(children[0].returncode)
        self.assert_cleaned()

    async def test_reject_invalid_before_launch(self):
        with self.assertRaises(ValueError):
            await dsh_agent.run_agent(' ')
        self.resolve.assert_not_called()
        with patch.object(asyncio, 'create_subprocess_exec') as launch:
            for command in (None, ['cmd.exe', '/c', 'pi.cmd'], ['pi.bat'], ['pi', '-e', 'bad']):
                self.resolve.return_value = command
                with self.assertRaises(RuntimeError):
                    await dsh_agent.run_agent('test')
            launch.assert_not_called()

    async def test_launch_error_redacted(self):
        self.resolve.side_effect = OSError('secret')
        with self.assertRaisesRegex(RuntimeError, '^Pi request failed$'):
            await dsh_agent.run_agent('test')
