"""Run the shipped extension in Pi against a deterministic, loopback-only SSE fixture."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import pi_backend


class FakeProvider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append(request)
        model = request['model']
        n = sum(call['model'] == model for call in self.server.calls)
        if model == 'lead':
            verdict = ['execute', 'correct', 'approve'][min(n, 3) - 1]
            plan = [{'title': 'Answer', 'accept': 'Correct number'}]
            if self.server.multi:
                plan.insert(0, {'title': 'Investigate', 'accept': 'Report the result'})
                verdict = 'execute' if n < 3 else 'approve'
            text = json.dumps({'decision': verdict, 'instruction': f'review-{n}', 'plan': plan})
        else:
            text = 'wrong draft' if n == 1 else 'approved answer'
        if self.server.write_decision and model == 'lead' and n == 2:
            text = json.dumps({'decision': self.server.write_decision, 'instruction': 'Check the scope first.'})
        if self.server.handoff:
            if model == 'lead':
                verdict = {1: 'execute', 2: 'correct', 3: 'correct', 4: 'execute'}.get(n, 'pause')
                text = json.dumps({'decision': verdict, 'instruction': 'check output', 'plan': plan})
            else:
                text = 'same rejected answer' if n <= 2 else 'done'
        if model == 'executor' and ((self.server.write_decision and n == 1) or (self.server.handoff and n in (3, 5))):
            target = 'next.txt' if n == 5 else 'fixture.txt'
            tool = {'index': 0, 'id': f'call_{n}', 'type': 'function', 'function': {
                'name': 'write', 'arguments': json.dumps({'path': target, 'content': 'example'})}}
            chunks = [({'role': 'assistant', 'tool_calls': [tool]}, None), ({}, 'tool_calls')]
        else:
            chunks = [({'role': 'assistant', 'content': text}, None), ({}, 'stop')]
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for delta, reason in chunks:
            chunk = {'id': 'test', 'object': 'chat.completion.chunk', 'model': model, 'created': 1,
                     'choices': [{'index': 0, 'delta': delta, 'finish_reason': reason}]}
            if reason:
                chunk['usage'] = {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14}
            self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode())
        self.wfile.write(b'data: [DONE]\n\n')


@unittest.skipUnless(pi_backend.resolve_pi_argv(), 'Pi CLI required for transport test')
class GuidedTransport(unittest.TestCase):
    def run_fixture(self, *, write_decision=None, multi=False, style='autonomous', handoff=False):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        agent = base / 'agent'
        agent.mkdir()
        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), FakeProvider))
        server.calls = []
        server.multi = multi
        server.handoff = handoff
        server.write_decision = write_decision
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        provider = {'api': 'openai-completions', 'apiKey': 'fixture',
                    'baseUrl': f'http://127.0.0.1:{server.server_port}/v1',
                    'models': [{'id': name, 'name': name} for name in ['lead', 'executor']]}
        (agent / 'models.json').write_text(json.dumps({'providers': {'fixture': provider}}))
        config = base / 'config.json'
        # Both thresholds are exhausted during kickoff. The real Pi tool must
        # still require a positive preflight, then send its result to the lead.
        config.write_text(json.dumps({'advisor': {'mode': 'guided', 'provider': 'fixture', 'model': 'lead',
                                                  'style': style, 'maxCalls': 1, 'maxTokens': 1}}))
        env = {**os.environ, 'HOME': str(base), 'USERPROFILE': str(base), 'NO_PROXY': '127.0.0.1',
               'PI_CODING_AGENT_DIR': str(agent), 'PIX_CONFIG_FILE': str(config), 'PI_OFFLINE': '1',
               'PI_AUTH_FILE': str(agent / 'auth.json'), 'PI_MODELS_FILE': str(agent / 'models.json'),
               'CODEX_AUTH_FILE': str(base / 'codex.json')}
        cli = [*pi_backend.resolve_pi_argv(), '--offline', '--no-extensions', '--no-skills', '--no-mcp',
               '--no-context-files', '--agent-dir', str(agent), '--extension', str(ROOT / 'assets/extensions/advisor.mjs'),
               '--provider', 'fixture', '--model', 'executor']
        if handoff:
            self.exercise_rpc_handoff(cli, base, env)
        else:
            cli += ['--print', '--mode', 'json',
                    'Write fixture.txt in this temporary project' if write_decision else 'What is 2 + 2?']
            result = subprocess.run(cli, cwd=base, env=env, capture_output=True, encoding='utf8', errors='replace', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
        journal = next((agent / 'sessions').rglob('*.jsonl')).read_text(encoding='utf8')
        return base, server.calls, journal

    def exercise_rpc_handoff(self, cli, base, env):
        with subprocess.Popen([*cli, '--mode', 'rpc'], cwd=base, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding='utf8') as proc:
            def send(**cmd):
                proc.stdin.write(json.dumps(cmd) + '\n')
                proc.stdin.flush()

            timer = threading.Timer(30, proc.kill)
            timer.start()
            dialogs = 0
            settled = 0
            try:
                send(type='prompt', message='Write fixture.txt')
                for line in proc.stdout:
                    event = json.loads(line)
                    if event.get('type') == 'extension_ui_request' and event.get('method') == 'select':
                        dialogs += 1
                        self.assertEqual(dialogs, 1)
                        self.assertFalse((base / 'fixture.txt').exists())
                        choice = next(s for s in event['options'] if '独立接管' in s)
                        send(type='extension_ui_response', id=event['id'], value=choice)
                    if event.get('type') == 'agent_settled':
                        settled += 1
                        if settled == 2:
                            break
                        self.assertEqual(dialogs, 1)
                        self.assertEqual((base / 'fixture.txt').read_text(), 'example')
                        send(type='prompt', message='Write next.txt')
                self.assertEqual(settled, 2)
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()

    def test_handoff_runs_real_write_but_does_not_extend_to_next_rpc_prompt(self):
        base, calls, journal = self.run_fixture(handoff=True)
        self.assertIn('guided_handoff', journal)
        self.assertIn('guided_independent', journal)
        self.assertIn('guided_pause', journal)
        self.assertEqual(sum(c['model'] == 'lead' for c in calls), 5)
        self.assertFalse((base / 'next.txt').exists())

    def test_real_tool_call_is_blocked_before_write(self):
        base, calls, journal = self.run_fixture(write_decision='pause')
        self.assertEqual([c['model'] for c in calls[:3]], ['lead', 'executor', 'lead'])
        self.assertIn('fixture.txt', str(calls[2]['messages']))
        self.assertIn('guided_pause', journal)
        self.assertFalse((base / 'fixture.txt').exists())

    def test_approved_tool_runs_only_on_executor_and_advisor_receives_result(self):
        base, calls, journal = self.run_fixture(write_decision='execute')
        self.assertEqual([c['model'] for c in calls], ['lead', 'executor', 'lead', 'executor', 'lead'])
        self.assertTrue(all(not c.get('tools') for c in calls if c['model'] == 'lead'))
        self.assertEqual((base / 'fixture.txt').read_text(), 'example')
        self.assertIn('guided_preflight', journal)
        events = [json.loads(line) for line in journal.splitlines()]
        snapshots = [e['data']['guided'] for e in events if e.get('customType') == 'pix-advisor']
        self.assertEqual(snapshots[-1]['status'], 'approved')
        self.assertGreater(snapshots[-1]['calls'], snapshots[-1]['maxCalls'])
        self.assertGreater(snapshots[-1]['tokens'], snapshots[-1]['maxTokens'])
        content = calls[-1]['messages'][-1]['content']
        final = json.loads(content if isinstance(content, str) else content[0]['text'])
        self.assertTrue(any(row['tool'] == 'write' and not row['failed'] for row in final['observedTools']))

    def test_real_pi_automatically_submits_report_without_checkpoint_tool(self):
        _, calls, journal = self.run_fixture(multi=True)
        self.assertEqual([c['model'] for c in calls], ['lead', 'executor', 'lead', 'executor', 'lead'])
        self.assertIn('wrong draft', str(calls[2]['messages']))
        self.assertNotIn('wrong draft', journal)
        self.assertIn('guided_checkpoint', journal)
        self.assertIn('guided_final', journal)
        self.assertIn('approved answer', journal)
        self.assertIn('autonomous', journal)

    def test_supervised_mode_still_blocks_real_write_on_pause(self):
        base, _, journal = self.run_fixture(write_decision='pause', style='supervised')
        self.assertFalse((base / 'fixture.txt').exists())
        self.assertIn('guided_pause', journal)

    def test_rejected_draft_replaced_before_pi_persists_message(self):
        _, calls, journal = self.run_fixture()
        self.assertEqual([c['model'] for c in calls], ['lead', 'executor', 'lead', 'executor', 'lead'])
        self.assertFalse(any(c.get('tools') for c in calls if c['model'] == 'lead'))
        self.assertIn('wrong draft', str(calls[2]['messages']))
        self.assertIn('review-2', str(calls[3]['messages']))
        self.assertNotIn('wrong draft', journal)
        self.assertIn('pixGuidedInterim', journal)
        self.assertIn('approved answer', journal)
        self.assertIn('guided_final', journal)
        self.assertLess(journal.index('What is 2 + 2?'), journal.index('guided_kickoff'))
