"""Compile installed, declarative Cordis inserts to a bounded local activation plan.

Never used for registry search or --plan. No JS tags, interpolation, dependency
installation, or lookup outside the bundle's installed dependency tree.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

import yaml
from semantic_version import NpmSpec, Version

from dsh_market_discovery import _safe_package_path, _valid_package

_MAX_ENTRIES = 64
_MAX_DEPTH = 6
_IDENTIFIER = re.compile(r'[a-zA-Z0-9@][a-zA-Z0-9@._/-]{0,126}')


class _DeclarationLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        names = set()
        for key, _ in node.value:
            if (key.tag != 'tag:yaml.org,2002:str' or key.value in names
                    or key.value in ('__proto__', 'constructor', 'prototype', '<<')):
                raise ValueError('Bundle 含重复或不支持的键')
            names.add(key.value)
        return super().construct_mapping(node, deep)


def parse_patch(text: str) -> list[dict]:
    depth = 0
    try:
        for count, event in enumerate(yaml.parse(text, Loader=yaml.SafeLoader)):
            if count >= 4096 or getattr(event, 'anchor', None) or getattr(event, 'tag', None):
                raise ValueError('Bundle 超限或包含动态标签、锚点；仅支持静态声明')
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
                if depth > 16:
                    raise ValueError('Bundle 配置嵌套过深')
            elif isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1
        doc = yaml.load(text, Loader=_DeclarationLoader)
    except (yaml.YAMLError, OverflowError, RecursionError) as exc:
        raise ValueError('无效的 Cordis YAML 声明') from exc
    if not isinstance(doc, list) or not doc:
        raise ValueError('Bundle 缺少 insert 列表')
    result, seen = [], set()
    for patch in doc:
        if not isinstance(patch, dict) or set(patch) != {'insert'} or not isinstance(patch['insert'], list):
            raise ValueError('仅支持静态 insert，不修改已有宿主配置')
        for row in patch['insert']:
            if not isinstance(row, dict) or row.keys() - {'id', 'name', 'config', 'disabled'}:
                raise ValueError('不支持的 Cordis 插件声明')
            key = row.get('id')
            if not isinstance(key, str) or not _IDENTIFIER.fullmatch(key) or key in seen:
                raise ValueError('Bundle 插件 ID 缺失、重复或格式无效')
            seen.add(key)
            if not _valid_package(row.get('name')) or type(row.get('disabled', False)) is not bool:
                raise ValueError(f'{key}: 包名或 disabled 无效')
            config = row.get('config', {})
            if not isinstance(config, dict):
                raise ValueError(f'{key}: config 必须是静态对象')
            try:
                json.dumps(config, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError(f'{key}: config 只能包含 JSON 值') from exc
            result.append(row)
    if not result or len(result) > _MAX_ENTRIES:
        raise ValueError('Bundle 插件数应为 1–64')
    return result


def local_path(base: Path, rel: str) -> Path:
    rel = rel.removeprefix('./') if isinstance(rel, str) else ''
    if not _safe_package_path(rel) or any(part in ('.', '..') for part in rel.split('/')):
        raise ValueError('不安全的包内相对路径')
    target = (base / rel).resolve()
    if not target.is_relative_to(base.resolve()):
        raise ValueError('包内路径超出安装范围')
    return target


def _read(base: Path, rel: str, limit: int) -> str:
    with local_path(base, rel).open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Bundle 声明文件过大')
    return data.decode('utf-8-sig')


def _manifest(base: Path, name: str) -> dict:
    data = json.loads(_read(base, 'package.json', 1024 * 1024))
    if not isinstance(data, dict) or data.get('name') != name or not isinstance(data.get('version'), str):
        raise ValueError(f'{name}: 安装包身份不符')
    return data


def _dependency(modules: Path, parents: list[Path], manifest: dict, name: str) -> tuple[Path, dict]:
    spec = None
    for group in ('dependencies', 'optionalDependencies', 'peerDependencies'):
        if isinstance(manifest.get(group), dict) and name in manifest[group]:
            spec = manifest[group][name]
            break
    if not isinstance(spec, str) or not 0 < len(spec) <= 128:
        raise ValueError(f'{name}: 未声明的依赖')
    # Follow physical node_modules ancestors, not logical parents: a hoisted
    # child cannot borrow dependencies private to its original parent.
    base = parents[-1]
    folders = [base / 'node_modules']
    for ancestor in base.parents:
        if ancestor.name == 'node_modules':
            folders.append(ancestor)
        if ancestor == modules:
            break
    for folder in folders:
        candidate = local_path(folder, name)
        if not candidate.is_relative_to(modules):
            raise ValueError(f'{name}: 依赖路径超出运行目录')
        if not candidate.exists():
            continue
        pkg = _manifest(candidate, name)
        try:
            matches = NpmSpec(spec).match(Version(pkg['version']))
        except ValueError as exc:
            raise ValueError(f'{name}: 无法验证 npm 版本约束') from exc
        if not matches:
            raise ValueError(f"{name}: 需要 {spec}，实际 {pkg['version']}")
        return candidate, pkg
    raise ValueError(f'{name}: 缺少本地依赖 ({spec})')


def resolve_export(pkg: dict, key: str) -> str:
    exports = pkg.get('exports')
    target = exports.get(key) if isinstance(exports, dict) else None
    if isinstance(target, dict):
        target = next((target[k] for k in ('default', 'import', 'browser', 'node')
                       if isinstance(target.get(k), str)), '')
    return target.removeprefix('./') if isinstance(target, str) else ''


def entrypoints(base: Path, pkg: dict) -> tuple[str, str]:
    main = resolve_export(pkg, '.') or str(pkg.get('main') or '').removeprefix('./')
    client = resolve_export(pkg, './client') or 'lib/client.js'
    if main and not local_path(base, main).is_file():
        main = ''
    if not local_path(base, client).is_file():
        client = ''
    return main, client


def _entry_id(root: str, key: str) -> str:
    return 'bundle-' + hashlib.sha256(f'{root}:{key}'.encode()).hexdigest()[:32]


def _expand(row: dict, modules: Path) -> list[dict]:
    root = row['npm_name']
    if not _valid_package(root) or root != row['id']:
        raise ValueError('Bundle 安装记录身份不一致')
    base = local_path(modules, root)
    package = _manifest(base, root)
    if package['version'] != row.get('version'):
        raise ValueError('Bundle 版本已变更，请重新安装')
    result = []
    budget = _MAX_ENTRIES

    def walk(pkg: dict, parents: list[Path], prefix: str) -> None:
        nonlocal budget
        if len(parents) > _MAX_DEPTH:
            raise ValueError('组合包嵌套超过限制')
        patch = pkg['dsh']['bundle']['patch']
        entries = parse_patch(_read(parents[-1], patch, 64 * 1024))
        budget -= len(entries)
        if budget < 0:
            raise ValueError('组合包子项超过限制')
        for entry in entries:
            name = entry['name']
            key = prefix + entry['id']
            meta = {'id': _entry_id(root, key), 'entry_id': key, 'npm_name': name,
                    'enabled': not entry.get('disabled'), 'config': entry.get('config', {})}
            if not meta['enabled']:
                result.append(meta)
                continue
            try:
                if name == pkg['name']:
                    folder, child = parents[-1], pkg
                else:
                    folder, child = _dependency(modules, parents, pkg, name)
                    if folder in parents:
                        raise ValueError('组合包循环引用')
                dsh = child.get('dsh') or {}
                if not isinstance(dsh, dict):
                    raise ValueError('无效的 DSH 配置')
                if name != pkg['name'] and 'bundle' in dsh:
                    if meta['config']:
                        raise ValueError('嵌套组合包不能覆盖子项配置')
                    walk(child, [*parents, folder], key + ':')
                    continue
                host, client = entrypoints(folder, child)
                client_meta = dsh.get('client') or {}
                if not isinstance(client_meta, dict):
                    raise ValueError('无效的 DSH client 配置')
                hints = client_meta.get('inject', [])
                if not isinstance(hints, list) or not all(isinstance(s, str) for s in hints):
                    raise ValueError('无效的 client.inject 声明')
                meta.update(version=child['version'], package_path=folder.relative_to(modules).as_posix(),
                            host_entry=host, client_entry=client, has_host=bool(host), has_client=bool(client),
                            client_inject=hints)
                if not host and not client:
                    raise ValueError('找不到声明的服务端或客户端入口')
            except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
                meta['error'] = f'{key}: {exc}'
            result.append(meta)

    walk(package, [base], '')
    return result


def normalize_disabled_entries(value: object) -> list[str]:
    """User-level component exclusions on an install record: a list of bundle entry ids."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and _valid_key(v) for v in value):
        raise ValueError('disabled_entries 必须是组件 id 列表')
    return list(dict.fromkeys(value))


def _valid_key(key: str) -> bool:
    return bool(key) and len(key) <= 128 and all(c.isalnum() or c in '-_.:@/' for c in key)


def expand_record(row: dict, runtime: Path) -> dict:
    """Build a fresh plan, never persisting child records as installed packages."""
    dsh = row.get('dsh')
    if not (row.get('enabled') and isinstance(dsh, dict) and 'bundle' in dsh):
        return row
    try:
        entries = _expand(row, (runtime / 'node_modules').resolve())
        # Components the user switched off on this install record stay off across reloads and
        # upgrades; the package's own file is never edited.
        disabled = set(normalize_disabled_entries(row.get('disabled_entries')))
        for entry in entries:
            if entry.get('entry_id') in disabled:
                entry['enabled'] = False
                entry.setdefault('user_disabled', True)
        if not any(entry['enabled'] for entry in entries):
            raise ValueError('组合包内所有子项均已停用')
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError, RuntimeError) as exc:
        entries = [{'id': _entry_id(row['id'], 'invalid'), 'entry_id': 'bundle',
                    'npm_name': row.get('npm_name', row['id']), 'enabled': True, 'error': f'Bundle: {exc}'}]
    if len(entries) == 1 and not entries[0].get('error') and entries[0]['npm_name'] == row.get('npm_name'):
        # A self insert (e.g. dsh-pet) is a single plugin, not a second client.
        direct = entries[0]
        return {**row, **{k: direct[k] for k in ('client_entry', 'host_entry', 'has_host', 'has_client')},
                'config': {**direct['config'], **(row.get('config') or {})}}
    active = [e for e in entries if e['enabled'] and not e.get('error')]
    return {**row, 'bundle_entries': entries, 'host_entry': '', 'client_entry': '',
            'has_host': any(e.get('has_host') for e in active),
            'has_client': any(e.get('has_client') for e in active)}
