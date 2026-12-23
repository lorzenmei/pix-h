"""Persistent, round-scoped file diffs and reversible working-tree changes.

Snapshots are produced by the bundled Pi extension before tools execute. Git's
index, commits and refs are never changed by a toggle. Text merges preserve
non-overlapping edits made after the round; conflicting edits are left alone.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
from uuid import UUID

import config_store


class ChangeError(RuntimeError):
    pass


class ChangeConflict(ChangeError):
    pass


@dataclass
class FileChange:
    path: str
    before: dict | None
    after: dict | None
    additions: int = 0
    deletions: int = 0
    binary: bool = False

    @property
    def status(self) -> str:
        return "added" if self.before is None else "deleted" if self.after is None else "modified"


@dataclass
class ChangeSet:
    ids: tuple[str, ...]
    files: list[FileChange] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    reverted: bool = False

    @property
    def additions(self) -> int:
        return sum(item.additions for item in self.files)

    @property
    def deletions(self) -> int:
        return sum(item.deletions for item in self.files)


_LOCK = threading.Lock()


def store_dir() -> Path:
    return config_store.PIX_DIR / "turn_changes"


def _identity(state: dict | None):
    return (state["blob"], state["kind"], state["mode"]) if state is not None else None


def _ids(ids) -> tuple[str, ...]:
    if isinstance(ids, str):
        ids = (ids,)
    return tuple(dict.fromkeys(str(UUID(str(value))) for value in ids if value))


def _state_path(ids: tuple[str, ...]) -> Path:
    key = hashlib.sha256("\n".join(ids).encode()).hexdigest()
    return store_dir() / "states" / f"{key}.json"


def _blob_path(state: dict) -> Path:
    digest = state.get("blob", "")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ChangeError("Invalid change snapshot")
    return store_dir() / "blobs" / digest


def _blob(state: dict | None) -> bytes:
    if state is None:
        return b""
    return _read_blob(_blob_path(state))


def _read_blob(path: Path) -> bytes:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != path.name:
        raise ChangeError("The saved file snapshot is damaged")
    return data


def _text(data: bytes) -> str | None:
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _snapshot_key(state: dict | None) -> tuple | None:
    if state is None:
        return None
    path = _blob_path(state)
    info = path.stat()
    return (path, state["kind"], info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=4096)
def _diff_stats(before: tuple | None, after: tuple | None) -> tuple[int, int, bool]:
    # Only retain counts, never file contents, mutable records or toggle state.
    def read(key):
        return _text(_read_blob(key[0])) if key else ""

    old, new = read(before), read(after)
    if old is None or new is None or any(key and key[1] != "file" for key in (before, after)):
        return 0, 0, True
    additions = deletions = 0
    matcher = difflib.SequenceMatcher(None, old.splitlines(keepends=True), new.splitlines(keepends=True))
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            deletions += b - a
        if tag in ("replace", "insert"):
            additions += d - c
    return additions, deletions, False


def _counts(item: FileChange) -> None:
    item.additions, item.deletions, item.binary = _diff_stats(
        _snapshot_key(item.before), _snapshot_key(item.after)
    )


def load_changes(ids) -> ChangeSet:
    try:
        ids = _ids(ids)
        result = ChangeSet(ids=ids)
        by_path: dict[str, FileChange] = {}
        for change_id in ids:
            record = json.loads((store_dir() / "rounds" / f"{change_id}.json").read_text(encoding="utf-8"))
            if record.get("version") != 1 or record.get("id") != change_id:
                raise ChangeError("Invalid round snapshot")
            result.errors.extend(record.get("errors") or [])
            # Version-1 records predate coverage metadata and remain restorable.
            # New producers must never advertise a partial baseline as undo-all,
            # even if an interrupted producer omitted its human-readable errors.
            if record.get("coverage", {}).get("complete") is False:
                result.errors.append("This round has partial checkpoint coverage")
            for entry in record["files"]:
                path = entry["path"]
                if not Path(path).is_absolute() or any(part.lower() in {".git", ".hg", ".svn"} for part in Path(path).parts):
                    raise ChangeError("Invalid snapshot file path")
                key = os.path.normcase(os.path.normpath(path))
                if key in by_path:
                    by_path[key].after = entry["after"]
                else:
                    by_path[key] = FileChange(path, entry["before"], entry["after"])
        result.files = sorted((item for item in by_path.values() if _identity(item.before) != _identity(item.after)),
                              key=lambda item: os.path.normcase(item.path))
        for item in result.files:
            _counts(item)
        state_path = _state_path(ids)
        if state_path.exists():
            result.reverted = bool(json.loads(state_path.read_text(encoding="utf-8"))["reverted"])
        return result
    except ChangeError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ChangeError(f"Could not load this round's changes: {exc}") from exc


def file_diff(item: FileChange) -> str:
    if item.binary:
        return f"{item.path}\n\nBinary file or symbolic link changed.\n"
    old, new = _text(_blob(item.before)), _text(_blob(item.after))
    lines = list(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile="/dev/null" if item.before is None else f"a/{item.path}",
        tofile="/dev/null" if item.after is None else f"b/{item.path}", lineterm="\n",
    ))
    if not lines:
        return f"{item.path}\n\nFile metadata or encoding changed.\n"
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def _put_blob(data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    folder = store_dir() / "blobs"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / digest
    if not target.exists():
        fd, name = tempfile.mkstemp(prefix=".tmp-", dir=folder)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)
    return digest


def _check_parents(path: Path) -> None:
    for parent in path.parents:
        is_junction = getattr(parent, "is_junction", None)
        if parent.is_symlink() or (is_junction is not None and is_junction()):
            raise ChangeConflict(f"A parent folder is now a symbolic link or junction: {parent}")
        if parent.exists() and not parent.is_dir():
            raise ChangeConflict(f"A parent path is no longer a folder: {parent}")


def _current(path: Path) -> dict | None:
    _check_parents(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        data, kind = os.readlink(path).encode("utf-8"), "symlink"
    elif stat.S_ISREG(info.st_mode):
        data, kind = path.read_bytes(), "file"
    else:
        raise ChangeConflict(f"The file is no longer a regular file: {path}")
    return {"blob": _put_blob(data), "kind": kind, "mode": stat.S_IMODE(info.st_mode)}


def _merge(path: str, current: dict | None, expected: dict | None, target: dict | None) -> dict | None:
    if _identity(current) == _identity(expected):
        return target
    if _identity(current) == _identity(target):
        return current
    if any(state is None or state["kind"] != "file" for state in (current, expected, target)):
        raise ChangeConflict(f"This file was changed after the round: {path}")
    contents = [_blob(state) for state in (current, expected, target)]
    if any(_text(data) is None for data in contents):
        raise ChangeConflict(f"This binary file was changed after the round: {path}")
    if expected["mode"] == target["mode"]:
        mode = current["mode"]
    elif current["mode"] in (expected["mode"], target["mode"]):
        mode = target["mode"]
    else:
        raise ChangeConflict(f"File permissions have changed: {path}")
    with tempfile.TemporaryDirectory(prefix="pix-change-merge-") as tmp:
        names = []
        for index, data in enumerate(contents):
            file = Path(tmp) / str(index)
            file.write_bytes(data)
            names.append(str(file))
        try:
            result = subprocess.run(["git", "merge-file", "--stdout", "--quiet", *names],
                                    capture_output=True, timeout=15,
                                    env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ChangeConflict(f"Could not merge later edits in {path}: {exc}") from exc
    if result.returncode:
        raise ChangeConflict(f"Later edits overlap this round's changes: {path}")
    return {"blob": _put_blob(result.stdout), "kind": "file", "mode": mode}


def _write_file(path: Path, state: dict | None) -> None:
    _check_parents(path)
    if state is None:
        path.unlink(missing_ok=True)
        return
    data = _blob(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".pix-change-", dir=path.parent)
    temp = Path(name)
    try:
        if state["kind"] == "symlink":
            os.close(fd)
            temp.unlink()
            os.symlink(data.decode("utf-8"), temp)
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            temp.chmod(state["mode"])
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def toggle_changes(ids, expected_reverted: bool | None = None) -> ChangeSet:
    """Plan the entire toggle before writing; roll back a failed batch."""
    with _LOCK:
        changes = load_changes(ids)
        if expected_reverted is not None and changes.reverted != expected_reverted:
            return changes  # Another view already performed the requested action.
        if changes.errors:
            raise ChangeError("This round was only partially captured; automatic revert is unavailable")
        if not changes.files:
            return changes
        state_path = _state_path(changes.ids)
        previous = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        receipts = previous.get("files", {})
        plan = []
        new_receipts = {}
        for item in changes.files:
            # A summary cache hit must never replace full integrity checks on mutation.
            _blob(item.before)
            _blob(item.after)
            path = Path(item.path)
            current = _current(path)
            receipt = receipts.get(item.path)
            if receipt:
                expected = receipt["reverted" if changes.reverted else "applied"]
                target = receipt["applied" if changes.reverted else "reverted"]
            else:
                expected, target = item.after, item.before
            desired = _merge(item.path, current, expected, target)
            # Verify backups before any file is modified.
            _blob(desired)
            plan.append((path, current, desired))
            new_receipts[item.path] = {
                "applied": desired if changes.reverted else current,
                "reverted": current if changes.reverted else desired,
            }
        payload = {"reverted": not changes.reverted, "files": new_receipts}
        state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".toggle-", dir=state_path.parent)
        staged = Path(name)
        written = []
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False)
            for path, current, desired in plan:
                if _identity(_current(path)) != _identity(current):
                    raise ChangeConflict(f"The file changed while preparing the toggle: {path}")
                if _identity(current) != _identity(desired):
                    _write_file(path, desired)
                    written.append((path, current, desired))
            os.replace(staged, state_path)
        except Exception as exc:
            rollback_errors = []
            for path, current, desired in reversed(written):
                try:
                    if _identity(_current(path)) != _identity(desired):
                        raise ChangeConflict(f"The file changed during rollback: {path}")
                    _write_file(path, current)
                except Exception as rollback_error:
                    rollback_errors.append(str(rollback_error))
            suffix = "\nCould not restore: " + "; ".join(rollback_errors) if rollback_errors else ""
            raise ChangeError(f"Changes were not toggled: {exc}{suffix}") from exc
        finally:
            staged.unlink(missing_ok=True)
        changes.reverted = not changes.reverted
        return changes
