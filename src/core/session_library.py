"""Local chat catalog. A trash entry is the original journal with a non-JSONL suffix.

Renaming on the same volume avoids a second copy or a separate trash index that
could go out of sync. The original path remains the key for names and marks.
"""
from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

import config_store as config
import sessions_store as store

norm = store.norm_path
_TRASH_NAME = re.compile(r'(.+\.jsonl)\.(\d{16,20})\.pix-trash')
_MARKS = {'pin': 'pinned_sessions', 'unpin': 'pinned_sessions',
          'favorite': 'favorite_sessions', 'unfavorite': 'favorite_sessions',
          'archive': 'archived_sessions', 'unarchive': 'archived_sessions'}
ACTIONS = {*_MARKS, 'trash', 'restore', 'purge', 'purgeProject'}


class Conflict(ValueError):
    """The catalog changed since the user reviewed it."""


def _plain(path: Path, directory=False):
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if (not check(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.st_nlink > 1)):
        raise OSError('Not a regular session path')
    return info


def _entries(root):
    if not root.is_dir():
        return
    _plain(root, True)
    for folder in root.iterdir():
        try:
            _plain(folder, True)
        except OSError:
            continue
        for path in folder.iterdir():
            trash = _TRASH_NAME.fullmatch(path.name)
            if trash or path.suffix == '.jsonl':
                yield path, trash


@dataclass
class Chat:
    path: Path
    original: Path
    sid: str
    stamp: str
    row: dict

    def verify(self):
        # Never trust a filename supplied by the browser or follow a redirected folder.
        _plain(self.path.parent.parent, True)
        _plain(self.path.parent, True)
        if store._journal_revision(_plain(self.path)) != self.stamp:
            raise Conflict('对话已变化，请刷新后重试')
        if self.original != self.path and os.path.lexists(self.original):
            raise Conflict('原位置已有同名对话，不会覆盖，请检查后重试')


def scan(only_files: set[str] | None = None) -> dict[str, Chat]:
    cfg = config.load_pix_config()
    projects = config.project_session_folder_map(cfg)
    names = {norm(k): v for k, v in (cfg.get('session_names') or {}).items()}
    flags = {key: {norm(p) for p in cfg.get(key, [])} for key in set(_MARKS.values())}
    deleted, ids = config.get_deleted_sessions()
    result = {}
    missing = {}
    dirty = False
    for path, trash in _entries(store._sessions_root()):
        if only_files is not None and str(path) not in only_files:
            continue
        original = path.with_name(trash[1]) if trash else path
        key = norm(str(original))
        try:
            info = _plain(path)
        except OSError:
            continue
        meta, changed = store._get_cached_meta(path)
        dirty |= changed
        if not meta or key in deleted or meta['id'] in ids:
            continue
        project = projects.get(meta['cwd_norm'], config.PROJECTLESS_KEY)
        cwd = meta['cwd']
        if cwd not in missing:
            try:
                missing[cwd] = not Path(cwd).is_dir()
            except (OSError, ValueError):
                missing[cwd] = True
        stamp = store._journal_revision(info)
        archived, pinned, favorite = (key in flags[k] for k in ('archived_sessions', 'pinned_sessions', 'favorite_sessions'))
        row = dict(file=str(path), title=str(names.get(key) or meta.get('file_name') or meta['preview'] or '未命名对话'),
                   project=project, updated_at=meta['mtime'], turns=meta['turns'], size=info.st_size,
                   revision=f'{stamp}:{int(archived)}{int(pinned)}{int(favorite)}:{project}',
                   archived=archived, pinned=pinned, favorite=favorite, missing=missing[cwd],
                   trashed_at=int(trash[2]) / 1e9 if trash else 0, protected='')
        result[str(path)] = Chat(path, original, meta['id'], stamp, row)
    if dirty:
        store._save_cache()
    return result


def select(catalog: dict[str, Chat], body: dict, *, single=False) -> list[Chat]:
    action = body.get('action')
    items = body.get('items')
    if not isinstance(action, str) or action not in ACTIONS or not isinstance(items, list):
        raise ValueError('无效的对话操作')
    if not items and action != 'purgeProject':
        raise ValueError('请选择对话')
    selected = {}
    for item in items:
        file = item.get('file') if isinstance(item, dict) else None
        if not isinstance(file, str) or file in selected:
            raise ValueError('无效或重复的对话')
        chat = catalog.get(file)
        if not chat or bool(chat.row['trashed_at']) != (action in ('restore', 'purge')):
            raise Conflict('对话不存在或状态已变化，请刷新')
        row = chat.row
        if not single and action not in ('pin', 'unpin', 'favorite', 'unfavorite'):
            if row['revision'] != item.get('revision'):
                raise Conflict('对话已变化，请刷新后重新选择')
            if (action != 'restore' and body.get('protectMarked') is not False
                    and (row['pinned'] or row['favorite'])):
                raise Conflict('所选对话包含受保护的置顶或收藏对话')
        if action == 'pin' and row['archived']:
            raise Conflict('请先恢复已归档对话')
        selected[file] = chat
    if action == 'purgeProject':
        project = body.get('project')
        if (not isinstance(project, str) or config.is_projectless(project) or config.is_virtual_project(project)
                or not any(p['path'] == project for p in config.list_projects())):
            raise ValueError('请选择已登记的工程')
        # The browser must have reviewed exactly this set, including all older pages.
        expected = {f for f, c in catalog.items() if c.row['project'] == project and not c.row['trashed_at']
                    and (not c.row['archived'] or body.get('includeArchived') is True)}
        if selected.keys() != expected:
            raise Conflict('工程对话已变化，请重新确认范围')
    return list(selected.values())


def _mark(chats, action):
    files = [str(c.original) for c in chats]
    keys = {norm(f) for f in files}

    def update(cfg):
        def without(field):
            return [p for p in cfg.get(field, []) if norm(p) not in keys]
        field = _MARKS[action]
        cfg[field] = ([] if action.startswith('un') else files) + without(field)
        if action == 'archive':
            cfg['pinned_sessions'] = without('pinned_sessions')
    config.update_pix_config(update)


def _forget(chats, project):
    keys = {norm(str(c.original)) for c in chats}

    def update(cfg):
        # Sync suppression is NOT a deferred unlink instruction. Another journal
        # (e.g. a copy in a different project) may share a session ID.
        ids = set(cfg.get('purged_session_ids') or [])
        ids.update(c.sid for c in chats if c.sid)
        cfg['purged_session_ids'] = sorted(ids)
        for field in {*_MARKS.values(), 'unread_sessions', 'superagent_sessions'}:
            if field in cfg:
                cfg[field] = [p for p in cfg[field] if norm(p) not in keys]
        for field in ('session_names', 'session_auto_titles', 'superagent_session_owners', 'advisorSessions'):
            if isinstance(cfg.get(field), dict):
                cfg[field] = {p: v for p, v in cfg[field].items() if norm(p) not in keys}
        if project:
            cfg['projects'] = [p for p in cfg['projects'] if p['path'] != project]
            if cfg.get('active_project') == project:
                cfg['active_project'] = None
    config.update_pix_config(update)


def _move(source: Path, dest: Path):
    if os.name == 'nt':
        source.rename(dest)  # On Windows, rename already refuses to overwrite.
    else:
        # POSIX rename would overwrite a new live session that appeared during restore.
        os.link(source, dest, follow_symlinks=False)
        try:
            source.unlink()
        except OSError:
            dest.unlink()
            raise


def _trash_path(chat):
    return chat.original.with_name(f'{chat.original.name}.{time.time_ns()}.pix-trash')


def apply(chats: list[Chat], body: dict) -> dict:
    action = body['action']
    project = body['project'] if action == 'purgeProject' else None
    accepted = [c for c in chats if not c.row['protected'] or action in ('pin', 'unpin', 'favorite', 'unfavorite', 'restore')]
    if project and len(accepted) != len(chats):
        raise Conflict('工程仍有关联任务或运行中的对话，未删除工程')
    changed = []
    if accepted and action in _MARKS:
        _mark(accepted, action)
        changed = accepted
    elif action not in _MARKS:
        folders = config.project_session_folder_map()
        # Preflight the entire reviewed set before the first destructive change.
        for chat in accepted:
            chat.verify()
            header = store._read_header(chat.path)
            owner = folders.get(norm((header or {}).get('cwd')), config.PROJECTLESS_KEY)
            if not header or owner != chat.row['project'] or (header.get('id') or '') != chat.sid:
                raise Conflict('对话归属已变更，请重新确认')
        for chat in accepted:
            try:
                chat.verify()
                dest = None
                if action in ('trash', 'restore'):
                    dest = _trash_path(chat) if action == 'trash' else chat.original
                    _move(chat.path, dest)
                else:
                    chat.path.unlink()
            except (OSError, Conflict):
                continue  # e.g. a sharing violation; never forget or tombstone failed rows.
            changed.append(chat)
            # A rename does not change message content. Keep the cached counts and
            # preview so opening the bin need not reparse gigabytes of journals.
            cache = store._load_cache()
            meta = cache.pop(str(chat.path), None)
            if dest and meta:
                cache[str(dest)] = {**meta, 'file': str(dest)}
        if project and len(changed) != len(chats):
            project = None
        if action in ('purge', 'purgeProject') and (changed or project):
            _forget(changed, project)
        if changed:
            store._save_cache()
    return {'ok': True, 'files': [str(c.original) for c in changed], 'skipped': len(chats) - len(changed),
            **({'removedProject': project} if project else {})}
