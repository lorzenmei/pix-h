"""Git window operations: status, staging, commit, push, undo/revert, log.

Uses the same non-interactive environment as `git_repository` so credentials cannot
prompt in a hidden process. Network pushes have a bounded timeout and never force.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from git_repository import GitError, Repository, _git, inspect_repository

_MAX_DIFF_CHARS = 240_000
_NET_TIMEOUT_S = 180.0


def _run_git(path: str, args: tuple[str, ...], *, timeout: float = 30.0,
             stdin: str | None = None) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            ["git", "-C", path, *args], input=stdin, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode, result.stdout, result.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(str(exc)) from exc


def require_repo(path: str) -> Repository:
    repo = inspect_repository(path)
    if repo is None:
        raise GitError("当前目录不是 Git 仓库")
    return repo


def _safe_remote(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        if parts.scheme and parts.hostname:
            host = parts.hostname
            if parts.port:
                host += f":{parts.port}"
            return f"{parts.scheme}://{host}{parts.path}"
    except ValueError:
        pass
    return re.sub(r"(?<=://)[^/@\s]+@", "", text)


def repo_relative(root: str, rel: str) -> str:
    raw = str(rel or "").replace("\\", "/")
    if not raw or "\0" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise GitError(f"无效的文件路径: {rel}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise GitError(f"无效的文件路径: {rel}")
    candidate = (Path(root) / Path(*parts)).resolve()
    root_path = Path(root).resolve()
    if candidate != root_path and root_path not in candidate.parents:
        raise GitError(f"文件不在仓库内: {rel}")
    return "/".join(parts)


def working_tree_changes(root: str) -> list[dict[str, str]]:
    raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
               "--ignore-submodules=none", check=False)
    items = [chunk for chunk in raw.split("\0") if chunk]
    changes: list[dict[str, str]] = []
    index = 0
    while index < len(items):
        entry = items[index]
        index += 1
        if len(entry) < 4:
            continue
        code, rel = entry[:2], entry[3:]
        orig = ""
        if code[0] in "RC" and index < len(items):
            orig = items[index]
            index += 1
        changes.append({
            "path": rel,
            "orig": orig,
            "index": code[0],
            "worktree": code[1],
            "untracked": code == "??",
            "staged": code[0] not in (" ", "?"),
        })
    return changes


def _ahead_behind(root: str, upstream: str) -> tuple[int, int]:
    if not upstream:
        return 0, 0
    code, out, _ = _run_git(root, ("rev-list", "--left-right", "--count", f"HEAD...{upstream}"))
    if code != 0:
        return 0, 0
    values = out.split()
    try:
        return int(values[0]), int(values[1])
    except (IndexError, ValueError):
        return 0, 0


def _parse_commits(raw: str) -> list[dict[str, str]]:
    commits: list[dict[str, str]] = []
    for line in raw.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 6:
            continue
        commits.append({
            "hash": parts[0], "short": parts[1], "author": parts[2],
            "date": parts[3], "subject": parts[4], "refs": parts[5],
        })
    return commits


def _range_commits(root: str, spec: str, limit: int = 50) -> list[dict[str, str]]:
    limit = max(1, min(int(limit or 50), 200))
    fmt = "%H%x1f%h%x1f%an%x1f%ad%x1f%s%x1f%D"
    raw = _git(root, "log", f"-n{limit}", "--date=iso-strict", f"--pretty=format:{fmt}", spec, check=False)
    return _parse_commits(raw)


def repository_status(path: str) -> dict:
    repo = require_repo(path)
    root = repo.root
    upstream = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    ahead, behind = _ahead_behind(root, upstream)
    if upstream:
        pending = _range_commits(root, f"{upstream}..HEAD", min(ahead, 50)) if ahead else []
    else:
        # First push: show the branch history that will be published (no upstream yet).
        pending = _range_commits(root, "HEAD", 10) if repo.branch else []
    remotes = [r for r in _git(root, "remote").splitlines() if r]
    remote_urls = {name: _safe_remote(_git(root, "remote", "get-url", name, check=False)) for name in remotes}
    branches = _git(root, "for-each-ref", "--format=%(refname:lstrip=2)",
                    "refs/heads/", "refs/remotes/").splitlines()
    changes = working_tree_changes(root)
    return {
        "root": root,
        "branch": repo.branch,
        "head": repo.head,
        "branches": sorted({b for b in branches if b and not b.endswith("/HEAD")}),
        "local_branches": list(repo.branches),
        "remotes": remotes,
        "remote_urls": remote_urls,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "diverged": ahead > 0 and behind > 0,
        "pending_commits": pending,
        "changes": changes,
        "clean": not changes,
    }


def selected_changes(root: str, files: list[str], untracked: list[str] | None = None) -> list[dict]:
    """Resolve exact leaves, never directory prefixes or Git pathspec patterns."""
    if not files:
        raise GitError('未选择文件')
    changes = working_tree_changes(root)
    by_path = {c['path']: c for c in changes}
    allowed = set(untracked) if untracked is not None else None
    result = []
    for raw in dict.fromkeys(files):
        path = repo_relative(root, raw)
        change = by_path.get(path)
        if (not change or path != raw or (allowed is not None and change['untracked'] and path not in allowed)
                or (change['index'] == 'R' and change['orig'] in by_path)):
            raise GitError(f'文件状态已变化，请刷新并重新选择：{raw}')
        result.append(change)
    return result


def _selected_git(root: str, *args: str, paths: list[str]) -> None:
    if not paths:
        raise GitError('未选择文件')
    # NUL-delimited literal paths bypass shell/Windows command length and wildcard matching.
    code, out, err = _run_git(root, ('--literal-pathspecs', *args, '--pathspec-from-file=-', '--pathspec-file-nul'),
                              stdin='\0'.join(paths) + '\0', timeout=90)
    if code:
        raise GitError((err or out).strip() or 'Git 操作失败')


def _change_paths(changes: list[dict]) -> list[str]:
    return [p for c in changes for p in (c['path'], c['orig'] if c['index'] == 'R' else '') if p]


def stage_paths(path: str, files: list[str], *, stage: bool = True, untracked: list[str] | None = None) -> None:
    repo = require_repo(path)
    changes = selected_changes(repo.root, files, untracked)
    if stage:
        paths = [c['path'] for c in changes if c['untracked'] or c['worktree'] != ' ']
        if paths:
            _selected_git(repo.root, 'add', paths=paths)
    else:
        paths = _change_paths([c for c in changes if c['staged']])
        if paths:
            _selected_git(repo.root, 'restore', '--staged', paths=paths)


def read_diff(path: str, rel: str, *, staged: bool = False) -> str:
    repo = require_repo(path)
    target = repo_relative(repo.root, rel)
    args = ['--literal-pathspecs', 'diff', '--no-color', '--no-ext-diff', '--no-textconv', '--unified=3']
    if staged:
        args.append('--cached')
    elif repo.head:
        # The window commits the checked working-tree files, not just their unstaged portion.
        args.append('HEAD')
    else:
        _, empty_tree, _ = _run_git(repo.root, ('hash-object', '-t', 'tree', '--stdin'), stdin='')
        args.append(empty_tree.strip() or '--cached')
    args += ["--", target]
    code, out, err = _run_git(repo.root, tuple(args))
    if code != 0:
        raise GitError(err.strip() or "读取差异失败")
    if not out.strip() and not staged:
        # Only synthesize an addition for a genuine untracked file, never a tracked file
        # with no net change or a binary archive. Let Git supply hunk headers and markers.
        if not _git(repo.root, '--literal-pathspecs', 'ls-files', '--others', '--exclude-standard', '-z', '--', target):
            return ''
        file_path = Path(repo.root) / target
        if file_path.is_file() and file_path.stat().st_size <= 512 * 1024:
            code, out, err = _run_git(repo.root, ('diff', '--no-index', '--no-color', '--no-ext-diff',
                                                   '--no-textconv', '--', '/dev/null', target))
            if code not in (0, 1):
                raise GitError(err.strip() or '读取差异失败')
    if len(out) > _MAX_DIFF_CHARS:
        return out[:_MAX_DIFF_CHARS] + '\n… [diff truncated]'
    return out


def commit_log(path: str, limit: int = 30) -> list[dict[str, str]]:
    repo = require_repo(path)
    return _range_commits(repo.root, "HEAD", limit)


def commit_changes(path: str, message: str, *, files: list[str] | None = None,
                   stage_all: bool = False, untracked: list[str] | None = None) -> dict:
    repo = require_repo(path)
    text = str(message or "").strip()
    if not text:
        raise GitError("提交说明不能为空")
    if len(text) > 8000:
        raise GitError("提交说明过长")
    if files is not None:
        changes = selected_changes(repo.root, files, untracked)
        new = [c['path'] for c in changes if c['untracked']]
        if new:
            _selected_git(repo.root, 'add', paths=new)
        _selected_git(repo.root, 'commit', '--only', '-m', text, paths=_change_paths(changes))
    else:
        if stage_all:
            _git(repo.root, 'add', '-A')
        _git(repo.root, 'commit', '-m', text, timeout=90)
    staged = _git(repo.root, 'diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '-z', 'HEAD')
    return {
        "hash": _git(repo.root, "rev-parse", "HEAD"),
        "short": _git(repo.root, "rev-parse", "--short", "HEAD"),
        "subject": _git(repo.root, "log", "-1", "--pretty=%s"),
        "files": [name for name in staged.split('\0') if name],
    }


def push_branch(path: str, *, remote: str = "", branch: str = "", set_upstream: bool = False) -> dict:
    """Push without force. Rejections are returned verbatim; history is never rewritten."""
    repo = require_repo(path)
    root = repo.root
    remotes = [r for r in _git(root, "remote").splitlines() if r]
    target_remote = remote or ("origin" if "origin" in remotes else (remotes[0] if remotes else ""))
    if not target_remote or target_remote not in remotes:
        raise GitError("未配置可用的远程仓库")
    target_branch = branch or repo.branch
    if not target_branch:
        raise GitError("当前处于游离 HEAD，请先切换到分支")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", target_branch):
        raise GitError("无效的分支名")
    tracks = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    args = ["push", "--porcelain"]
    if set_upstream or not tracks:
        args.append("--set-upstream")
    args += [target_remote, f"{target_branch}:{target_branch}"]
    code, out, err = _run_git(root, tuple(args), timeout=_NET_TIMEOUT_S)
    return {
        "ok": code == 0,
        "remote": target_remote,
        "branch": target_branch,
        "set_upstream": bool(set_upstream or not tracks),
        "output": ((out or "") + (err or "")).strip()[-8000:],
    }


def undo_last_commit(path: str) -> dict:
    """Soft-reset the unpublished last commit, keeping every change staged."""
    repo = require_repo(path)
    root = repo.root
    head = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    if not head:
        raise GitError("仓库还没有任何提交")
    if not _git(root, "rev-parse", "--verify", "HEAD~1", check=False):
        raise GitError("这是仓库的第一个提交，无法撤销")
    upstream = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    if upstream:
        code, _, _ = _run_git(root, ("merge-base", "--is-ancestor", head, upstream))
        if code == 0:
            raise GitError("该提交已经推送到远程，不能用撤销改写历史；请使用「回滚」生成反向提交")
    _git(root, "reset", "--soft", "HEAD~1", timeout=60)
    return {
        "undone": head,
        "head": _git(root, "rev-parse", "HEAD"),
        "short": _git(root, "rev-parse", "--short", "HEAD"),
        "subject": _git(root, "log", "-1", "--pretty=%s", check=False),
    }


def revert_commit(path: str, rev: str) -> dict:
    """Create a reverse commit for a published change (never rewrite shared history)."""
    repo = require_repo(path)
    sha = str(rev or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        raise GitError("无效的提交哈希")
    _git(repo.root, "revert", "--no-edit", sha, timeout=120)
    return {
        "reverted": sha,
        "hash": _git(repo.root, "rev-parse", "HEAD"),
        "short": _git(repo.root, "rev-parse", "--short", "HEAD"),
        "subject": _git(repo.root, "log", "-1", "--pretty=%s"),
    }
