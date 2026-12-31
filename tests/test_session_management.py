"""Exercise the management endpoints against real, disposable session journals."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store as config
from conversation_hub import ConversationHub
from pix_web_server import _build_projects_payload
import scheduled_tasks_store
from session_management import register_session_management
import sessions_store

URL = '/api/sessions/manage'


class ChatLibraryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.store = base / 'agent' / 'sessions'
        self.home = base / 'pix'
        self.project = base / 'work'
        self.other = base / 'other'
        for p in [self.store / 'demo', self.home, self.project, self.other]:
            p.mkdir(parents=True)
        for obj, attrs in [
            (config, dict(PIX_DIR=self.home, PIX_CONFIG_FILE=self.home / 'config.json',
                          SESSIONS_DIR=self.store, DRAFTS_FILE=self.home / 'drafts.json', _PIX_CFG_CACHE=None)),
            (sessions_store, dict(_META_CACHE_FILE=self.home / 'meta.json', _MEM_CACHE=None)),
            (scheduled_tasks_store, dict(SCHEDULED_TASKS_FILE=self.home / 'tasks.json')),
            (ConversationHub, dict(_adoptable={})),
        ]:
            scope = patch.multiple(obj, **attrs)
            scope.start()
            self.addCleanup(scope.stop)
        config.add_project(str(self.project))
        config.add_project(str(self.other))
        self.hubs = []
        self.scheduler = SimpleNamespace(active={})
        app = web.Application()
        register_session_management(app, self.hubs, self.scheduler)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def journal(self, name, turns=1, project=None, sid=None):
        path = self.store / 'demo' / (name + '.jsonl')
        entries = [dict(type='session', cwd=str(project or self.project), id=sid or name)]
        for _ in range(turns):
            for role in ('user', 'assistant', 'assistant'):
                entries.append(dict(type='message', message=dict(role=role, content=name)))
        path.write_text(''.join(json.dumps(row) + '\n' for row in entries), encoding='utf-8')
        return path

    async def rows(self):
        res = await self.client.get(URL)
        data = await res.json()
        self.assertEqual(res.status, 200, data)
        return {Path(r['file']): r for r in data['sessions']}

    async def change(self, action, *rows, status=200, **extra):
        items = [dict(file=r['file'], revision=r['revision']) for r in rows]
        res = await self.client.post(URL, json=dict(action=action, items=items, **extra))
        data = await res.json()
        self.assertEqual(res.status, status, data)
        return data

    async def test_counts_sizes_pin_beyond_sidebar_limit_and_protect_favorites(self):
        files = [self.journal(str(i), i % 3) for i in range(33)]
        damaged = self.journal('broken', 0)
        with damaged.open('ab') as stream:
            stream.write(b'{bad')
        rows = await self.rows()
        self.assertEqual(len(rows), 34)
        self.assertEqual(rows[damaged]['turns'], -1)
        self.assertEqual([rows[f]['turns'] for f in files], [i % 3 for i in range(33)])
        self.assertEqual(sum(r['size'] for r in rows.values()), sum(f.stat().st_size for f in rows))
        visible = {s['file'] for s in _build_projects_payload()[1]['sessions']}
        old = next(f for f in files if str(f) not in visible)
        for action in ('pin', 'favorite'):
            res = await self.client.post(URL, json=dict(action=action, items=[dict(file=str(old))]))
            self.assertEqual(res.status, 200)
        first = _build_projects_payload()[1]['sessions'][0]
        self.assertEqual(first['file'], str(old))
        self.assertTrue(first['pinned'] and first['favorite'])
        await self.change('trash', (await self.rows())[old], status=409)
        self.assertTrue(old.is_file())

    async def test_archive_trash_restore_and_purge_keep_sources_and_other_journals(self):
        a, b = self.journal('a'), self.journal('b')
        another = self.journal('other', project=self.other, sid='a')
        note = self.project / 'keep.txt'
        note.write_text('source', encoding='utf-8')
        original = a.read_bytes()
        config.set_session_name(str(a), 'Important')
        config.save_session_drafts({str(a): {'text': 'one'}, str(b): {'text': 'two'}})
        rows = await self.rows()
        await self.change('purge', rows[a], status=409)
        await self.change('archive', rows[a], rows[b])
        rows = await self.rows()
        self.assertTrue(rows[a]['archived'] and rows[b]['archived'])
        await self.change('trash', rows[a], rows[b])
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(sessions_store.list_sessions(str(self.project), include_archived=True), [])
        sessions_store._MEM_CACHE = None  # restart
        trash = [r for r in (await self.rows()).values() if r['trashed_at']]
        self.assertEqual(len(trash), 2)
        self.assertEqual({r['title'] for r in trash}, {'Important', 'b'})
        await self.change('restore', *trash)
        self.assertEqual(a.read_bytes(), original)
        self.assertTrue(config.is_session_archived(str(a)))
        self.assertEqual(config.get_session_name(str(a)), 'Important')
        await self.change('unarchive', (await self.rows())[b])
        self.assertFalse(config.is_session_archived(str(b)))
        res = await self.client.delete('/api/session', json={'file': str(a)})
        self.assertEqual(res.status, 200)
        entry = next(r for r in (await self.rows()).values() if r['trashed_at'])
        await self.change('purge', entry)
        self.assertFalse(Path(entry['file']).exists())
        self.assertFalse(config.is_session_archived(str(a)))
        self.assertFalse(config.get_session_name(str(a)))
        self.assertEqual([d['text'] for d in config.load_session_drafts().values()], ['two'])
        self.assertIn('a', config.load_pix_config()['purged_session_ids'])
        self.assertEqual(sessions_store.list_sessions(str(self.other))[0]['file'], str(another))
        self.assertEqual(note.read_text(encoding='utf-8'), 'source')

    async def test_no_overwrite_on_restore_and_refuse_outside_paths(self):
        a = self.journal('a')
        foreign = self.project / 'source.jsonl'
        foreign.write_bytes(a.read_bytes())
        for target in (foreign, a.parent, self.project):
            res = await self.client.delete('/api/session', params={'file': str(target)})
            self.assertEqual(res.status, 404)
        link = a.parent / 'link.jsonl'
        os.link(foreign, link)
        self.assertNotIn(link, await self.rows())
        await self.change('trash', (await self.rows())[a])
        trash = next(iter((await self.rows()).values()))
        a.write_text('new content', encoding='utf-8')
        await self.change('restore', trash, status=409)
        self.assertEqual(a.read_text(encoding='utf-8'), 'new content')
        self.assertEqual(Path(trash['file']).read_bytes(), foreign.read_bytes())

    async def test_recheck_protection_on_submit_including_detached_and_queued(self):
        files = [self.journal(str(i)) for i in range(7)]
        before = await self.rows()
        class Session:
            def __init__(self, file, running):
                self.session_file = str(file)
                self.project = str(file.parent)
                self.running = running
        detached, queued = Session(files[0], True), Session(files[1], False)
        ConversationHub._adoptable['key'] = detached
        self.hubs.append(SimpleNamespace(sessions=[queued], pending=set(), preparing={}, _queue_jobs={},
                                         queues={queued: ['queued']}, selecting=False))
        self.scheduler.active['run'] = {'session_file': str(files[2])}
        config.save_json(self.home / 'tasks.json', {'tasks': [{'target_session_file': str(files[3])}]})
        db = sqlite3.connect(self.home / 'blueprint_drafts.sqlite3')
        try:
            for table, path in zip(('links', 'drafts'), files[4:6]):
                db.execute(f'CREATE TABLE {table}(sessionFile TEXT)')
                db.execute(f'INSERT INTO {table} VALUES (?)', (str(path),))
            db.commit()
        finally:
            db.close()
        rows = await self.rows()
        self.assertEqual([rows[p]['protected'] for p in files], ['running'] * 3 + ['linked'] * 3 + [''])
        await self.change('purgeProject', *before.values(), project=str(self.project), status=409)
        result = await self.change('trash', *before.values())
        self.assertEqual(result['skipped'], 6)
        self.assertEqual(result['files'], [str(files[-1])])
        self.assertTrue(all(p.exists() for p in files[:-1]))

    async def test_purge_project_requires_exact_current_membership_and_archive_consent(self):
        root = str(self.project)
        former = self.project.parent / 'former'
        config.update_pix_config(lambda cfg: cfg['projects'][0].update(session_folders=[str(former)]))
        a = self.journal('a')
        b = self.journal('b', project=former)
        archived = self.journal('archived')
        config.set_session_archived(str(archived), True)
        foreign = self.journal('unrelated', project=self.other)
        source = self.project / 'keep.py'
        source.write_text('original', encoding='utf-8')
        rows = await self.rows()
        self.assertTrue(rows[b]['missing'])
        self.assertEqual(rows[b]['project'], root)
        await self.change('purgeProject', project=config.PROJECTLESS_KEY, status=400)
        for bad in ([a], [a, b, foreign], [a, b, archived]):
            await self.change('purgeProject', *(rows[p] for p in bad), project=root, status=409)
        with b.open('ab') as stream:
            stream.write(b'\n')
        await self.change('purgeProject', rows[a], rows[b], project=root, status=409)
        rows = await self.rows()
        new = self.journal('new')
        await self.change('purgeProject', rows[a], rows[b], project=root, status=409)
        self.assertTrue(all(f.exists() for f in rows))
        rows = await self.rows()
        result = await self.change('purgeProject', rows[a], rows[b], rows[new], project=root)
        self.assertEqual(result['removedProject'], root)
        self.assertIsNone(config.get_project(root))
        self.assertFalse(any(f.exists() for f in (a, b, new)))
        self.assertTrue(archived.exists() and foreign.exists())
        config.add_project(root)
        await self.change('purgeProject', (await self.rows())[archived], project=root, includeArchived=True)
        self.assertFalse(archived.exists())
        self.assertEqual(source.read_text(encoding='utf-8'), 'original')

    async def test_locked_chat_does_not_remove_project_or_get_deferred_deletion(self):
        file = self.journal('busy')
        root = str(self.project)
        row = (await self.rows())[file]
        with patch.object(Path, 'unlink', side_effect=PermissionError):
            result = await self.change('purgeProject', row, project=root)
        self.assertNotIn('removedProject', result)
        self.assertEqual(result['skipped'], 1)
        self.assertTrue(config.get_project(root))
        self.assertEqual(sessions_store.list_sessions(root)[0]['file'], str(file))
