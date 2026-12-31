"""Distinguish unavailable source entries from incomplete or failed ZIP writes."""
import errno
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/core'))
import workstation as ws


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.tmp / 'project'
        self.src.mkdir()
        (self.src / 'normal').write_bytes(b'content')
        self.enterContext(patch.object(ws, 'inventory', side_effect=lambda: {'environments': []}))

    def pack(self):
        return ws.pack([self.src], self.tmp, False, False, lambda *_: None)

    def test_unreadable_subtree_and_racing_file(self):
        denied = self.src / 'denied'
        denied.mkdir()
        gone = self.src / 'removed'
        gone.touch()
        original = os.listdir

        def listing(folder):
            if folder == denied:
                raise PermissionError(errno.EACCES, 'denied')
            names = original(folder)
            if folder == self.src:
                gone.unlink()
            return names

        with patch.object(os, 'listdir', listing):
            kit = self.pack()
        self.assertEqual(kit['unavailable'], 2)
        self.assertEqual(kit['skipped'], 2)
        with zipfile.ZipFile(Path(kit['path']) / ws.ARCHIVE) as z:
            self.assertEqual(z.read('data/01-project/normal'), b'content')
            self.assertNotIn('data/01-project/denied/', z.namelist())
            log = z.read('excluded.jsonl')
            self.assertIn(b'PermissionError', log)
            self.assertIn(b'FileNotFoundError', log)

    def test_first_read_denied_does_not_create_zip_entry(self):
        class Locked(io.BytesIO):
            def read(self, n):
                raise PermissionError(errno.EACCES, 'locked')

        original = Path.open
        locked = self.src / 'busy.db'
        locked.touch()
        with patch.object(Path, 'open', lambda p, *a, **kw: Locked() if p == locked else original(p, *a, **kw)):
            kit = self.pack()
        self.assertEqual(kit['unavailable'], 1)
        with zipfile.ZipFile(Path(kit['path']) / ws.ARCHIVE) as z:
            self.assertNotIn('data/01-project/busy.db', z.namelist())
            self.assertIsNone(z.testzip())

    def test_target_error_not_suppressed(self):
        with patch.object(ws.DigestStream, 'write', side_effect=PermissionError('output denied')):
            with self.assertRaisesRegex(PermissionError, 'output denied'):
                self.pack()
        self.assertEqual(list(self.tmp.iterdir()), [self.src])

    def test_mid_stream_error_not_suppressed(self):
        (self.src / 'large').write_bytes(b'X' * (ws.CHUNK + 1))
        with patch.object(ws, 'copy_stream', side_effect=PermissionError('interrupted')):
            with self.assertRaisesRegex(PermissionError, 'interrupted'):
                self.pack()
        self.assertEqual(list(self.tmp.iterdir()), [self.src])
