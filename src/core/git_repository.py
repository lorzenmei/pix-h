"""Local, non-network Git inspection and safe branch selection."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit


class GitError(RuntimeError):
    pass


class DirtyWorktreeError(GitError):
    """The UI must obtain the user's decision before handling local changes."""


@dataclass(frozen=True)
class Worktree:
    path: str
    branch: str = ""
    head: str = ""
    bare: bool = False
    prunable: bool = False


@dataclass(frozen=True)
class Repository:
    root: str
    branch: str
    head: str
    github: str
    branches: tuple[str, ...]
    worktrees: tuple[Worktree, ...]

    @property
    def github_url(self) -> str:
        return f"https://github.com/{self.github}" if self.github else ""


def _git(path: str, *args: str, check: bool = True, timeout: float = 10.0) -> str:
    # A shell's Git overrides must not redirect commands away from the chosen folder.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            ["git", "-C", path, *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(str(exc)) from exc
    if result.returncode and check:
        raise GitError(result.stderr.strip() or "Git command failed")
    return result.stdout.rstrip("\r\n") if not result.returncode else ""


def github_repo(remote: str) -> str:
    """Canonical public GitHub owner/repo; never expose credentials in the UI."""
    remote = remote.strip()
    if "://" not in remote:
        match = re.fullmatch(r"(?:[^@/\s]+@)?github\.com:([^\s]+)", remote, re.I)
        path = match.group(1) if match else ""
    else:
        try:
            url = urlsplit(remote)
            path = (url.path.lstrip("/") if url.scheme.lower() in {"https", "http", "ssh", "git", "git+ssh", "ssh+git"}
                    and url.hostname and url.hostname.lower() == "github.com" else "")
        except ValueError:
            return ""
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return path if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", path) else ""


def _parse_worktrees(raw: str) -> tuple[Worktree, ...]:
    records, fields = [], {}
    for token in raw.split("\0"):
        if not token:
            if fields:
                records.append(Worktree(
                    path=fields["worktree"], branch=fields.get("branch", "").removeprefix("refs/heads/"),
                    head=fields.get("HEAD", ""), bare="bare" in fields, prunable="prunable" in fields,
                ))
                fields = {}
        else:
            key, _, value = token.partition(" ")
            fields[key] = value
    return tuple(records)


def inspect_repository(path: str) -> Repository | None:
    if not path or not Path(path).is_dir():
        return None
    # Probes already run in a bounded background job. Read Git afresh: HEAD and
    # refs-directory mtimes miss linked-worktree metadata and packed/nested refs.
    if _git(path, "rev-parse", "--is-inside-work-tree", check=False) != "true":
        return None
    root = _git(path, "rev-parse", "--show-toplevel")
    branch = _git(root, "symbolic-ref", "--quiet", "HEAD", check=False).removeprefix("refs/heads/")
    head = _git(root, "rev-parse", "--verify", "HEAD", check=False)
    remotes = _git(root, "remote").splitlines()
    remotes.sort(key=lambda name: name != "origin")
    github = next((repo for name in remotes
                   if (repo := github_repo(_git(root, "remote", "get-url", name, check=False)))), "")
    branches = _git(root, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads/").splitlines()
    return Repository(root, branch, head, github, tuple(branches),
                      _parse_worktrees(_git(root, "worktree", "list", "--porcelain", "-z")))


def create_branch(path: str, branch: str) -> None:
    """Create a local branch at HEAD without changing the checkout or edits."""
    _git(path, "check-ref-format", "--branch", branch)
    _git(path, "branch", "--", branch, "HEAD")


def create_worktree(path: str, branch: str, destination: str) -> None:
    """Create a checkout on a new branch; never force or reuse an existing branch."""
    _git(path, "check-ref-format", "--branch", branch)
    _git(path, "worktree", "add", "-b", branch, "--", destination, "HEAD")


def _has_stashable_changes(root: str) -> bool:
    """Parent edits only: Git stash does not clean submodule/nested repositories."""
    # Staged gitlink changes belong to the parent: never silently carry them
    # when Git refuses to stash a gitlink-only index.
    if _git(root, "diff", "--cached", "--name-only", "-z", "--ignore-submodules=none"):
        return True
    status = _git(root, "status", "--porcelain", "-z", "--ignore-submodules=all", "--untracked-files=all")
    for entry in status.split("\0"):
        if not entry:
            continue
        if not entry.startswith("?? "):
            return True
        candidate = Path(root) / entry[3:].rstrip("/")
        if (candidate / ".git").exists():
            nested_root = _git(str(candidate), "rev-parse", "--show-toplevel", check=False)
            if nested_root and os.path.normcase(str(Path(nested_root).resolve())) == os.path.normcase(str(candidate.resolve())):
                # E.g. switching from a branch without a submodule to one with it.
                # Do not move/delete/stash that independently managed worktree.
                continue
        return True
    return False


def switch_branch(path: str, branch: str, *, dirty_action: str = "cancel") -> str | None:
    """Switch safely; only stash/carry local changes after explicit user consent.

    Return the created stash's object ID, if any. Never pop/drop a stash, including
    when switching fails. The default is still to refuse a dirty working tree.
    """
    if dirty_action not in {"cancel", "stash", "keep"}:
        raise ValueError("Invalid uncommitted-changes action")
    repo = inspect_repository(path)
    if repo is None or branch not in repo.branches:
        raise GitError("The selected local branch no longer exists.")
    if branch == repo.branch:
        return
    if any(w.branch == branch for w in repo.worktrees):
        raise GitError("This branch is already checked out in another worktree. Select that worktree instead.")
    dirty = _git(repo.root, "status", "--porcelain", "--untracked-files=normal")
    if dirty and dirty_action == "cancel":
        raise DirtyWorktreeError("The working tree has uncommitted changes (including untracked files).")
    stash_id = ""
    try:
        if dirty and dirty_action == "stash" and _has_stashable_changes(repo.root):
            previous = _git(repo.root, "rev-parse", "--verify", "refs/stash", check=False)
            try:
                _git(repo.root, "-c", "submodule.recurse=false", "stash", "push", "--include-untracked", "--message",
                     f"pix: {repo.branch or repo.head[:8]} -> {branch}")
            finally:
                # A stash may have been saved even if cleaning the worktree failed.
                current = _git(repo.root, "rev-parse", "--verify", "refs/stash", check=False)
                stash_id = current if current != previous else ""
            if _has_stashable_changes(repo.root):
                raise GitError("The parent worktree still has unstashed changes; the branch was not switched. "
                               "Git cannot stash some submodule-pointer-only changes. "
                               "Commit or unstage any remaining submodule pointers before retrying; "
                               "submodule files have not been changed.")
        # No force, reset, clean, network, or automatic stash restoration.
        # Git refuses overwrites; leftover submodule/nested-repo dirt is not a
        # reason to refuse a parent-branch switch. Override submodule.recurse so
        # existing nested files and checkouts are never changed by this operation.
        _git(repo.root, "switch", "--no-recurse-submodules", "--no-guess", branch)
    except GitError as exc:
        if stash_id:
            raise GitError(f"{exc}\nYour changes are saved in stash {stash_id}. "
                           "The stash has not been applied or dropped.") from exc
        raise
    return stash_id or None
