"""Working-tree copies for SuperAgent workers, not process sandboxes.

The manifest is private to the caller; it reflects exactly the bytes copied, not
Git's index. Merges serialize with turn-change toggles, and recheck live paths
immediately before writing. A worker should be stopped before its copy is merged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from threading import Event
from types import MappingProxyType
from typing import Container, Iterator, Mapping
from uuid import uuid4

import config_store
from superagent_plan import _write_path
import turn_changes

MAX_FILES = 10_000
MAX_ENTRIES = 40_000
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024

_OMIT_DIRS = frozenset({
    ".git", ".hg", ".svn", ".codex-work", ".notes", ".worker-notes", ".idea", ".vs",
    "node_modules", "vendor", "third_party", ".venv", "venv", "__pycache__", ".cache",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".gradle", ".next",
    ".turbo", ".parcel-cache", "build", "dist", "build_new", "dist_new", "target", "out",
    "obj", "debug", "release", "coverage", "htmlcov", "twister-out", "tmp", ".tmp", "temp",
    "test-results", "playwright-report", "pixexe", "_merge_backup_icons",
})
_VCS = frozenset({".git", ".hg", ".svn"})
_OMIT_NAMES = _VCS | {".codex-work", ".ds_store", "thumbs.db", ".coverage", "task_log.md"}
_PIX_BUILD = re.compile(r"pix_v[0-9][a-z0-9.\-]*\Z")
_OMIT_PATHS = frozenset({"pixapp/cpolar", "scripts/bench_results"})


class WorkspaceError(turn_changes.ChangeError):
    """The workspace could not be safely prepared or integrated."""


class WorkspaceCancelled(WorkspaceError):
    """Integration was cancelled; the copy is still available."""


@dataclass(frozen=True)
class _File:
    data: bytes = field(repr=False)
    mode: int

    def state(self) -> dict:
        return {"blob": turn_changes._put_blob(self.data), "kind": "file", "mode": self.mode}


@dataclass(frozen=True)
class Workspace:
    root: Path
    source: Path
    manifest: Mapping[str, _File] = field(repr=False)
    _dirs: frozenset[str] = field(repr=False)
    _protected: frozenset[str] = field(repr=False)
    _root_id: tuple[int, int] = field(repr=False)
    _source_id: tuple[int, int] = field(repr=False)


@dataclass
class MergeResult:
    change_id: str  # Empty if no source files were written.
    conflicts: list[str]  # Workspace-relative path and human-readable reason.
    files: list[str]  # Absolute source paths actually written and snapshotted.


@dataclass
class _Budget:
    entries: int = 0
    files: int = 0
    total: int = 0

    def entry(self, path: Path) -> None:
        self.entries += 1
        if self.entries > MAX_ENTRIES:
            raise WorkspaceError(f"Workspace entry limit ({MAX_ENTRIES}) exceeded at {path}")

    def capacity(self, path: Path, size: int) -> int:
        self.files += 1
        if self.files > MAX_FILES:
            raise WorkspaceError(f"Workspace file count limit ({MAX_FILES}) exceeded at {path}")
        return self.room(path, size)

    def room(self, path: Path, size: int) -> int:
        if size > MAX_FILE_BYTES:
            raise WorkspaceError(f"Workspace per-file byte limit ({MAX_FILE_BYTES}) exceeded at {path}")
        if size > MAX_TOTAL_BYTES - self.total:
            raise WorkspaceError(f"Workspace total byte limit ({MAX_TOTAL_BYTES}) exceeded at {path}")
        return min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - self.total)


def _cancelled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise WorkspaceCancelled("Workspace merge cancelled")


def _key(rel: str) -> str:
    return os.path.normcase(rel).replace(os.sep, "/")


def _id(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _stamp(info: os.stat_result, *, file_type_only: bool = False) -> tuple:
    mode = stat.S_IFMT(info.st_mode) if file_type_only else info.st_mode
    return _id(info), mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _directory(path: Path, info: os.stat_result) -> None:
    if _linked(info) or not stat.S_ISDIR(info.st_mode):
        raise turn_changes.ChangeConflict(f"Not a regular directory (link, reparse point or non-directory): {path}")


def _check_dirs(path: Path, *, root: Path | None = None,
                root_id: tuple[int, int] | None = None) -> list[Path]:
    """lstat top-down, never deliberately following a path through a link."""
    missing = []
    for parent in (*reversed(path.parents), path):
        info = _lstat(parent)
        if parent == root and (info is None or _linked(info) or _id(info) != root_id):
            raise WorkspaceError(f"Workspace directory was replaced: {parent}")
        if info is None:
            missing.append(parent)
        else:
            _directory(parent, info)
    return missing


def _omitted(rel: str, info: os.stat_result, protected: frozenset[str]) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    return (
        _key(rel) in protected or rel.lower() in _OMIT_PATHS or name in _OMIT_NAMES
        or name.endswith((".pyc", ".pyo", ".pyd", ".tmp", ".temp", ".tsbuildinfo", ".log", ".swp", "~"))
        or name.startswith((".pix-change-", ".coverage."))
        or (name in _OMIT_DIRS and (stat.S_ISDIR(info.st_mode) or _linked(info)))
        or (_PIX_BUILD.fullmatch(name) is not None and (stat.S_ISDIR(info.st_mode) or name.endswith(".exe")))
    )


def _walk(root: Path, root_id: tuple[int, int], protected: frozenset[str], budget: _Budget,
          cancel: Event | None = None, *, tracked: Container[str] = ()) -> Iterator[tuple[str, Path, os.stat_result]]:
    pending = [(root, root_id)]
    while pending:
        _cancelled(cancel)
        path, expected = pending.pop()
        _check_dirs(path, root=root, root_id=root_id)
        info = path.lstat()
        _directory(path, info)
        if _id(info) != expected:
            raise WorkspaceError(f"Directory changed during workspace scan: {path}")
        with os.scandir(path) as entries:
            for entry in entries:
                _cancelled(cancel)
                child = path / entry.name
                budget.entry(child)
                info = entry.stat(follow_symlinks=False)
                rel = child.relative_to(root).as_posix()
                if _omitted(rel, info, protected):
                    if _key(rel) in tracked:
                        # An excluded directory can have replaced a tracked regular file.
                        yield rel, child, info
                    continue
                yield rel, child, info
                if not _linked(info) and stat.S_ISDIR(info.st_mode):
                    # On Windows scandir may return a cached stat with zero inode/device.
                    child_info = child.lstat()
                    _directory(child, child_info)
                    pending.append((child, _id(child_info)))


def _read(path: Path, root: Path, root_id: tuple[int, int], budget: _Budget) -> _File | None:
    if _check_dirs(path.parent, root=root, root_id=root_id):
        return None
    info = _lstat(path)
    if info is None:
        return None
    if _linked(info) or not stat.S_ISREG(info.st_mode):
        raise turn_changes.ChangeConflict(f"Not a regular file (link, reparse point or other type): {path}")
    limit = budget.capacity(path, info.st_size)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        _check_dirs(path.parent, root=root, root_id=root_id)
        checked = _lstat(path)
        # Windows lstat synthesizes executable bits from the filename; fstat
        # does not. Compare full modes within each API, not across them there.
        type_only = os.name == "nt"
        if (checked is None or _linked(checked) or _stamp(info) != _stamp(checked)
                or _stamp(info, file_type_only=type_only) != _stamp(opened, file_type_only=type_only)):
            raise turn_changes.ChangeConflict(f"File changed while opening it: {path}")
        data = stream.read(min(info.st_size, limit) + 1)
        final = os.fstat(stream.fileno())
    _check_dirs(path.parent, root=root, root_id=root_id)
    checked = _lstat(path)
    if (len(data) != info.st_size or _stamp(final) != _stamp(opened)
            or checked is None or _linked(checked) or _stamp(info) != _stamp(checked)):
        budget.room(path, len(data))
        raise turn_changes.ChangeConflict(f"File changed while reading it: {path}")
    budget.total += len(data)
    return _File(data, stat.S_IMODE(info.st_mode))


def _remove_tree(root: Path) -> None:
    def onerror(func, name, error):
        path = Path(name)
        info = _lstat(path)
        if (os.name != "nt" or not isinstance(error[1], PermissionError) or info is None
                or _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1):
            raise error[1]
        path.chmod(stat.S_IWRITE)
        func(name)

    shutil.rmtree(root, onerror=onerror)


def prepare_workspace(source: str, store: Path, *, cancel: Event | None = None) -> Workspace:
    """Copy filtered current files, including dirty and untracked files, without Git."""
    if not source or not source.strip():
        raise WorkspaceError("Workspace source directory is required")
    src = Path(os.path.abspath(source))
    home = Path(os.path.abspath(store))
    root = None
    if any(part.lower() in _VCS for path in (src, home) for part in path.parts):
        raise WorkspaceError("Workspace source and store must be outside version-control metadata")
    try:
        _cancelled(cancel)
        if _check_dirs(src):
            raise WorkspaceError(f"Workspace source directory does not exist: {src}")
        if src == home:
            raise WorkspaceError("Workspace store must not be the source directory itself")
        _check_dirs(home)
        home.mkdir(parents=True, exist_ok=True)
        _check_dirs(home)
        source_id = _id(src.lstat())
        # If a caller puts app state or the store in the source tree, never copy
        # it or allow the worker to write back into its mirror path.
        excluded = (home, config_store.PIX_DIR, config_store.SESSIONS_DIR, turn_changes.store_dir())
        protected = frozenset(_key(p.relative_to(src).as_posix()) for raw in excluded
                              if (p := Path(os.path.abspath(raw))) != src and p.is_relative_to(src))
        root = Path(tempfile.mkdtemp(prefix="pix-worker-", dir=home))
        root_id = _id(root.lstat())
        # Handles a store above source (normal) as well as a store below it.
        budget = _Budget()
        manifest = {}
        directories = set()
        for rel, path, info in _walk(src, source_id, protected, budget, cancel):
            dest = root / rel
            if _linked(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                dest.mkdir()
                directories.add(_key(rel))
            elif stat.S_ISREG(info.st_mode):
                item = _read(path, src, source_id, budget)
                if item is None:
                    raise WorkspaceError(f"File disappeared during workspace copy: {path}")
                # Do not overwrite a different source name that aliases this
                # one on a case-insensitive workspace filesystem.
                with dest.open("xb") as stream:
                    stream.write(item.data)
                dest.chmod(item.mode)
                manifest[rel] = item
        _cancelled(cancel)
        return Workspace(root, src, MappingProxyType(manifest), frozenset(directories), protected, root_id, source_id)
    except (OSError, turn_changes.ChangeError) as exc:
        if root is not None:
            try:
                _remove_tree(root)
            except OSError as cleanup:
                raise WorkspaceError(f"Could not prepare workspace: {exc}; cleanup failed at {root}: {cleanup}") from exc
        if isinstance(exc, WorkspaceError):
            raise
        raise WorkspaceError(f"Could not prepare workspace for {src}: {exc}") from exc


@dataclass(frozen=True)
class _Edit:
    rel: str
    path: Path
    before: dict | None
    after: dict | None

    def record(self) -> dict:
        return {"path": str(self.path), "before": self.before, "after": self.after}


def _matches(item: _File | None, state: dict | None) -> bool:
    if item is None or state is None:
        return item is None and state is None
    return item.mode == state["mode"] and hashlib.sha256(item.data).hexdigest() == state["blob"]


def _plan(workspace: Workspace, allowed: set[str] | None, cancel: Event | None,
          conflicts: list[str]) -> list[_Edit]:
    baseline = {_key(rel): (rel, item) for rel, item in workspace.manifest.items()}
    changes: dict[str, tuple[str, _File | None]] = {}
    seen, blocked = set(), set()
    budget = _Budget()
    for rel, path, info in _walk(workspace.root, workspace._root_id, workspace._protected,
                                 budget, cancel, tracked=baseline):
        key = _key(rel)
        if _linked(info):
            reason = "links and reparse points are not merged"
        elif stat.S_ISDIR(info.st_mode):
            if key not in baseline:
                continue
            reason = "replacing a file with a directory is not supported"
        elif not stat.S_ISREG(info.st_mode):
            reason = "not a regular file"
        elif key in workspace._dirs:
            reason = "replacing a directory with a file is not supported"
        else:
            seen.add(key)
            old_rel, old = baseline.get(key, (rel, None))
            if old_rel == rel:
                item = _read(path, workspace.root, workspace._root_id, budget)
                if item is None:
                    raise WorkspaceError(f"File disappeared during workspace merge: {path}")
                if item != old:
                    changes[key] = (rel, item)
                continue
            reason = "case-only renames are not supported"
        blocked.add(key)
        conflicts.append(f"{rel}: {reason}")

    for key in baseline.keys() - seen:
        changes[key] = (baseline[key][0], None)
    edits = []
    live_budget = _Budget()
    for key, (rel, item) in sorted(changes.items()):
        _cancelled(cancel)
        if key in blocked or any(_key(parent.as_posix()) in blocked for parent in Path(rel).parents):
            continue  # A replaced subtree is not a deletion of its baseline files.
        if allowed is not None and key not in allowed:
            conflicts.append(f"{rel}: edited outside allowed_paths; not merged")
            continue
        path = workspace.source / rel
        old = baseline.get(key, (rel, None))[1]
        try:
            current = _read(path, workspace.source, workspace._source_id, live_budget)
            before = current.state() if current is not None else None
            desired = turn_changes._merge(rel, before, old.state() if old is not None else None,
                                          item.state() if item is not None else None)
            if turn_changes._identity(before) != turn_changes._identity(desired):
                if desired is not None and len(turn_changes._blob(desired)) > MAX_FILE_BYTES:
                    raise WorkspaceError(f"Workspace per-file byte limit ({MAX_FILE_BYTES}) exceeded merging {path}")
                edits.append(_Edit(rel, path, before, desired))
        except turn_changes.ChangeConflict as exc:
            conflicts.append(f"{rel}: {exc}")
    return edits


def _publish(folder: Path, edits: list[_Edit], cancel: Event | None) -> str:
    change_id = str(uuid4())
    fd, name = tempfile.mkstemp(prefix=".workspace-", dir=folder)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "id": change_id, "files": [edit.record() for edit in edits],
                       "errors": [], "coverage": {"complete": True, "scope": "applied-workspace-files"}}, stream)
        _cancelled(cancel)
        os.replace(temp, folder / f"{change_id}.json")
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return change_id


def _rollback(workspace: Workspace, attempted: list[_Edit], created: dict[Path, tuple[int, int]]) -> list[str]:
    errors = []
    for edit in reversed(attempted):
        try:
            current = _read(edit.path, workspace.source, workspace._source_id, _Budget())
            if _matches(current, edit.before):
                continue  # The failed write might not have reached the source.
            if not _matches(current, edit.after):
                raise WorkspaceError("file changed again during rollback")
            turn_changes._write_file(edit.path, edit.before)
        except Exception as exc:
            errors.append(f"{edit.rel}: {exc}")
    return errors + _prune_dirs(workspace, created)


def _prune_dirs(workspace: Workspace, created: dict[Path, tuple[int, int]]) -> list[str]:
    errors = []
    for path, identity in reversed(created.items()):
        try:
            if not _check_dirs(path, root=workspace.source, root_id=workspace._source_id) and _id(path.lstat()) == identity:
                path.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY, errno.ENOENT):
                errors.append(f"{path}: {exc}")
        except turn_changes.ChangeError as exc:
            errors.append(str(exc))
    return errors


def _apply(workspace: Workspace, edits: list[_Edit], conflicts: list[str], cancel: Event | None) -> MergeResult:
    _cancelled(cancel)
    if not edits:
        return MergeResult("", conflicts, [])
    folder = turn_changes.store_dir() / "rounds"
    folder.mkdir(parents=True, exist_ok=True)
    attempted: list[_Edit] = []
    written: list[_Edit] = []
    created: dict[Path, tuple[int, int]] = {}
    budget = _Budget()
    try:
        _check_dirs(workspace.source, root=workspace.source, root_id=workspace._source_id)
        for edit in edits:
            _cancelled(cancel)
            try:
                current = _read(edit.path, workspace.source, workspace._source_id, budget)
                if not _matches(current, edit.before):
                    raise turn_changes.ChangeConflict("source changed while preparing the merge")
                if edit.after is not None and current is None:
                    missing = _check_dirs(edit.path.parent, root=workspace.source, root_id=workspace._source_id)
                    for path in missing:
                        _cancelled(cancel)
                        _check_dirs(path.parent, root=workspace.source, root_id=workspace._source_id)
                        try:
                            path.mkdir()
                        except FileExistsError as exc:
                            raise turn_changes.ChangeConflict(f"parent appeared during the merge: {path}") from exc
                        created[path] = _id(path.lstat())
                    if missing and _read(edit.path, workspace.source, workspace._source_id, budget) is not None:
                        raise turn_changes.ChangeConflict("source appeared while preparing the merge")
            except turn_changes.ChangeConflict as exc:
                conflicts.append(f"{edit.rel}: {exc}")
                continue
            _cancelled(cancel)
            attempted.append(edit)
            turn_changes._write_file(edit.path, edit.after)
            written.append(edit)
        _cancelled(cancel)
        _check_dirs(workspace.source, root=workspace.source, root_id=workspace._source_id)
        if len(edits) != len(written):
            prune_errors = _prune_dirs(workspace, created)
            if prune_errors:
                raise WorkspaceError(f"Could not clean up unneeded directories: {'; '.join(prune_errors)}")
        change_id = _publish(folder, written, cancel) if written else ""
    except BaseException as exc:
        errors = _rollback(workspace, attempted, created)
        if errors:
            raise WorkspaceError(f"Workspace merge failed: {exc}; rollback incomplete: {'; '.join(errors)}") from exc
        raise
    return MergeResult(change_id, conflicts, [str(edit.path) for edit in written])


def merge_workspace(workspace: Workspace, *, allowed_paths: list[str] | None = None,
                    cancel: Event | None = None) -> MergeResult:
    """Merge eligible changes; retain the copy for caller cleanup or conflict recovery.

    An allowlist is a list of literal source-relative files (empty means read-only).
    Eligible edits outside it are reported, while generated files are ignored.
    Cancellation raises WorkspaceCancelled and rolls back any applied files.
    """
    _cancelled(cancel)
    try:
        allowed = None if allowed_paths is None else {_key(_write_path(path)) for path in allowed_paths}
    except ValueError as exc:
        raise WorkspaceError(f"Invalid allowed_paths: {exc}") from exc
    conflicts: list[str] = []
    try:
        with turn_changes._LOCK:
            _cancelled(cancel)
            edits = _plan(workspace, allowed, cancel, conflicts)
            return _apply(workspace, edits, conflicts, cancel)
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"Could not merge workspace at {workspace.root}: {exc}") from exc


def discard_workspace(workspace: Workspace) -> None:
    """Remove a successfully integrated copy; callers must retain conflicted copies."""
    try:
        if _check_dirs(workspace.root.parent) or _lstat(workspace.root) is None:
            return
        _check_dirs(workspace.root, root=workspace.root, root_id=workspace._root_id)
        _remove_tree(workspace.root)
    except (OSError, turn_changes.ChangeError) as exc:
        raise WorkspaceError(f"Could not remove workspace at {workspace.root}: {exc}") from exc
