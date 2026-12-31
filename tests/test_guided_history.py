"""Offline guided advisor journal projection, including the Web UI's synthetic IDs."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)
import sessions_store  # noqa: E402


class GuidedHistoryTests(unittest.TestCase):
    def test_guided_journal_snapshots_and_usage(self):
        guided = dict(taskId='t', executorId='primary', status='execute', calls=1, maxCalls=5,
                      tokens=30, maxTokens=1000, corrections=0,
                      steps=[dict(id='M1', title='Review', status='in_progress')])
        usage = dict(model='p/review', tokens=30, input=12, output=6, cacheRead=10, cacheWrite=2, cost=0.001)
        entries = [dict(type='message', id='u', parentId=None, timestamp=1, message=dict(role='user', content='test'))]
        for eid, name, data in [
            ('g', 'pix-advisor', dict(kind='guided_execute', guided=guided, text='开始执行')),
            ('c', 'pix-advisor-usage', usage),
            ('q', 'pix-advisor', dict(quiet=True, text='hidden', guided=dict(guided, status='paused'))),
            ('n', 'pix-advisor-usage', dict(tokens=3, cost=None, input=-5)),
            ('l', 'pix-advisor', dict(quiet=True, text='legacy')),
        ]:
            entries.append(dict(type='custom', id=eid, parentId=entries[-1]['id'], timestamp=len(entries)+1,
                                customType=name, data=data))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'session.jsonl'
            path.write_text(''.join(json.dumps(row) + '\n' for row in entries), encoding='utf8')
            rows = sessions_store.load_session_messages_page(str(path))['messages']
            full = sessions_store.load_full_session_messages(str(path))
        self.assertEqual([row['entry_id'] for row in rows], ['u', 'synthetic:g#0', 'synthetic:c#0',
                                                             'synthetic:q#0', 'synthetic:n#0'])
        for messages in (rows, full):
            self.assertEqual(messages[1]['guided'], guided)
            self.assertEqual(messages[1]['text'], '开始执行')
            self.assertEqual({k: messages[2][k] for k in usage}, usage)
            self.assertEqual(messages[3]['guided']['status'], 'paused')
            self.assertEqual(messages[3]['text'], '')
            self.assertNotIn('cost', messages[4])
            self.assertNotIn('input', messages[4])
