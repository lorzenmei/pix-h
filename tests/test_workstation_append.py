"""Append-only ZIP and final selection boundary, with synthetic source data only."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/core'))
import workstation as ws


class AppendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.tmp / 'original'
        self.src.mkdir()
        (self.src / 'test.bin').write_bytes(b'A' * (ws.CHUNK + 13))
        self.enterContext(patch.object(ws, 'inventory', return_value={'environments': []}))

    def test_append_after_readback_never_reopens_sources(self):
        new = self.tmp / 'another'
        new.mkdir()
        (new / 'test.bin').write_bytes(b'B')
        calls = []

        def pull(final):
            calls.append(final)
            if final and calls.count(True) == 1:
                (self.src / 'test.bin').unlink()
                return [new]
            return []

        progress = []
        kit = ws.pack([self.src], self.tmp, False, False, lambda *args: progress.append(args), pull)
        self.assertEqual(calls, [False, True, False, True])
        archive = Path(kit['path']) / ws.ARCHIVE
        self.assertEqual(kit['sha256'], hashlib.sha256(archive.read_bytes()).hexdigest())
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(z.read('data/01-original/test.bin'), b'A' * (ws.CHUNK + 13))
            self.assertEqual(z.read('data/02-another/test.bin'), b'B')
            self.assertEqual(z.namelist().count('recipe.json'), 1)
        offsets = [p[1] for p in progress if p[0] == 'verify']
        self.assertEqual(offsets, sorted(set(offsets)))

    def test_bad_late_selections_reported_not_silently_accepted(self):
        secret = self.tmp / '.ssh'
        secret.mkdir()
        batches = iter([[self.src, self.tmp, secret, self.tmp / 'missing'], [], []])
        result = ws.pack([self.src], self.tmp, True, False, lambda *_: None, lambda _: next(batches))
        self.assertEqual(len(result['rejected']), 4)
        with zipfile.ZipFile(Path(result['path']) / ws.ARCHIVE) as z:
            recipe = json.loads(z.read('recipe.json'))
            self.assertEqual(recipe['rejected'], result['rejected'])
            self.assertEqual(len(recipe['roots']), 1)

    def test_cancel_at_final_handshake(self):
        def pull(final):
            if final:
                raise InterruptedError()
            return []

        with self.assertRaises(InterruptedError):
            ws.pack([self.src], self.tmp, False, False, lambda *_: None, pull)
        self.assertEqual(list(self.tmp.iterdir()), [self.src])
