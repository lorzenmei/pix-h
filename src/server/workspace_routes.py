"""Workspace repo-shelf HTTP routes (project folders, local explorer open, Git branches & worktrees)."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import subprocess
import sys

from aiohttp import web

import config_store
import git_operations
import git_repository

_NO_STORE = {"Cache-Control": "no-store"}
_BUSY_CHECK_KEY = web.AppKey("workspace_busy_check", list)
_VALID_FOLDER_ACTIONS = {"add", "remove", "set_main"}
_VALID_GIT_ACTIONS = {"switch", "create_branch", "create_worktree", "select_worktree"}
_VALID_DIRTY_ACTIONS = {"cancel", "stash", "keep"}


def bind_workspace_busy_check(app: web.Application, check: Callable[[str], str]) -> None:
    """Store host callback returning localized blocking reason if an active task streams in a repo root."""
    holder = app.get(_BUSY_CHECK_KEY)
    if holder is not None:
        holder[0] = check
    else:
        app[_BUSY_CHECK_KEY] = [check]


def _check_busy(app: web.Application, root: str) -> str:
    holder = app.get(_BUSY_CHECK_KEY)
    busy_check = holder[0] if holder else None
    if callable(busy_check) and root:
        reason = busy_check(root)
        if reason:
            return str(reason)
    return ""


def _norm_path(path: str) -> str:
    try:
        resolved = str(Path(path).expanduser().resolve())
    except OSError:
        resolved = path
    return os.path.normcase(os.path.normpath(resolved))


def _same_path(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return _norm_path(a) == _norm_path(b)


def _find_registered_project(raw_project: str) -> dict | None:
    raw = (raw_project or "").strip()
    if not raw or config_store.is_projectless(raw) or config_store.is_virtual_project(raw):
        return None
    cfg = config_store.load_pix_config()
    proj = config_store.get_project(raw, cfg)
    if proj is not None:
        return proj
    owners = config_store.project_folder_map(cfg)
    owner_key = owners.get(config_store._path_key(raw))
    if owner_key:
        return config_store.get_project(owner_key, cfg)
    return None


def _serialize_repo(repo: git_repository.Repository | None) -> dict | None:
    if repo is None:
        return None
    return {
        "root": repo.root,
        "branch": repo.branch,
        "head": repo.head,
        "github": repo.github,
        "github_url": repo.github_url,
        "branches": list(repo.branches),
        "worktrees": [
            {
                "path": wt.path,
                "branch": wt.branch,
                "head": wt.head,
                "bare": wt.bare,
                "prunable": wt.prunable,
            }
            for wt in repo.worktrees
        ],
    }


def _resolve_project_context(raw_project: str) -> tuple[str, str, bool, str, list[str], bool]:
    """Return (project_key, name, is_projectless, main_folder, folders, is_registered)."""
    raw = (raw_project or "").strip()
    if not raw or config_store.is_projectless(raw):
        main_folder = str(config_store.get_projectless_dir())
        return config_store.PROJECTLESS_KEY, "通用对话", True, main_folder, [main_folder], False
    if config_store.is_virtual_project(raw):
        main_folder = str(config_store.get_projectless_dir())
        return raw, "SuperAgent", True, main_folder, [main_folder], False

    proj = _find_registered_project(raw)
    if proj is not None:
        key = str(proj.get("path") or raw)
        name = str(proj.get("name") or Path(key).name or key)
        main_folder = str(config_store.get_project_main_folder(key))
        folders = [str(f) for f in config_store.get_project_folders(key) if f]
        if not folders and main_folder:
            folders = [main_folder]
        return key, name, False, main_folder, folders, True

    main_folder = str(config_store.get_project_main_folder(raw))
    name = Path(main_folder).name or raw
    return raw, name, False, main_folder, [main_folder] if main_folder else [], False


def _inspect_shelf_sync(raw_project: str) -> dict:
    project_key, name, is_projectless, main_folder, folders, _ = _resolve_project_context(raw_project)
    repo: git_repository.Repository | None = None
    if main_folder and Path(main_folder).is_dir():
        try:
            repo = git_repository.inspect_repository(main_folder)
        except git_repository.GitError:
            repo = None
    return {
        "project": project_key,
        "name": name,
        "is_projectless": is_projectless,
        "main_folder": main_folder,
        "folders": folders,
        "is_git": repo is not None,
        "repo": _serialize_repo(repo),
    }


def _open_in_file_explorer(directory: str) -> None:
    if sys.platform == "win32" or os.name == "nt":
        os.startfile(directory)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", directory])
    else:
        subprocess.Popen(["xdg-open", directory])


def _allowed_open_dirs(raw_project: str) -> tuple[bool, list[str]]:
    """Return (project_recognized, allowed_directories) for safe OS folder opening."""
    raw = (raw_project or "").strip()
    if not raw or config_store.is_projectless(raw) or config_store.is_virtual_project(raw):
        main_dir = str(config_store.get_projectless_dir())
        allowed = [main_dir]
    else:
        proj = _find_registered_project(raw)
        if proj is None:
            return False, []
        key = str(proj["path"])
        main_dir = str(config_store.get_project_main_folder(key))
        allowed = [str(f) for f in config_store.get_project_folders(key) if f]
        if main_dir:
            allowed.append(main_dir)

    if main_dir and Path(main_dir).is_dir():
        try:
            repo = git_repository.inspect_repository(main_dir)
        except git_repository.GitError:
            repo = None
        if repo is not None:
            allowed.append(repo.root)
            for wt in repo.worktrees:
                if wt.path and not wt.bare and not wt.prunable:
                    allowed.append(wt.path)
    return True, allowed


def _mutate_folders_sync(project_key: str, action: str, raw_folder: str) -> dict:
    current_folders = list(config_store.get_project_folders(project_key))
    current_main = str(config_store.get_project_main_folder(project_key))

    if action in {"add", "set_main"}:
        cand = Path(raw_folder).expanduser()
        if not cand.is_dir():
            raise ValueError(f"文件夹不存在: {raw_folder}")
        resolved = str(cand.resolve())
        updated = list(current_folders)
        existing = next((f for f in updated if _same_path(f, resolved)), None)
        if existing is None:
            updated.append(resolved)
            target = resolved
        else:
            target = existing
        new_main = target if action == "set_main" else current_main
        config_store.set_project_folders(project_key, updated, new_main)
        return _inspect_shelf_sync(project_key)

    # action == "remove"
    matched = next(
        (f for f in current_folders if _same_path(f, raw_folder) or f == raw_folder),
        None,
    )
    if matched is None:
        raise ValueError("文件夹不在当前工程中")
    if len(current_folders) <= 1:
        raise ValueError("至少需要保留一个工程文件夹")
    updated = [f for f in current_folders if not (_same_path(f, matched) or f == matched)]
    if not updated:
        raise ValueError("至少需要保留一个工程文件夹")
    new_main = current_main if any(_same_path(f, current_main) for f in updated) else updated[0]
    config_store.set_project_folders(project_key, updated, new_main)
    return _inspect_shelf_sync(project_key)


def _add_and_select_project_folder_sync(project_key: str, target_folder: str) -> None:
    resolved = str(Path(target_folder).expanduser().resolve())
    folders = list(config_store.get_project_folders(project_key))
    if not any(_same_path(f, resolved) for f in folders):
        folders.append(resolved)
    config_store.set_project_folders(project_key, folders, resolved)


async def _read_json_object(req: web.Request) -> dict | None:
    try:
        body = await req.json()
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _clean_text(value: object, *, max_len: int = 4096) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > max_len or "\x00" in text:
        return ""
    return text


def register_workspace_routes(app: web.Application) -> None:
    app.setdefault(_BUSY_CHECK_KEY, [None])

    async def get_shelf(req: web.Request) -> web.Response:
        project = req.query.get("project", "")
        payload = await asyncio.to_thread(_inspect_shelf_sync, project)
        return web.json_response(payload, headers=_NO_STORE)

    async def post_folders(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)

        raw_project = _clean_text(body.get("project"))
        action = _clean_text(body.get("action"), max_len=32)
        folder = _clean_text(body.get("folder"))

        if action not in _VALID_FOLDER_ACTIONS:
            return web.json_response({"error": "无效的文件夹操作"}, status=400, headers=_NO_STORE)
        if not raw_project or config_store.is_projectless(raw_project) or config_store.is_virtual_project(raw_project):
            return web.json_response({"error": "通用对话不支持管理工程文件夹"}, status=400, headers=_NO_STORE)
        if not folder:
            return web.json_response({"error": "文件夹路径不能为空"}, status=400, headers=_NO_STORE)

        proj = await asyncio.to_thread(_find_registered_project, raw_project)
        if proj is None:
            return web.json_response({"error": "工程未注册"}, status=400, headers=_NO_STORE)
        project_key = str(proj["path"])
        main_folder = await asyncio.to_thread(config_store.get_project_main_folder, project_key)
        blocked = _check_busy(app, main_folder)
        if blocked:
            return web.json_response({"error": blocked}, status=409, headers=_NO_STORE)

        try:
            shelf = await asyncio.to_thread(_mutate_folders_sync, project_key, action, folder)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response(shelf, headers=_NO_STORE)

    async def post_open(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)

        raw_project = body.get("project", "")
        if not isinstance(raw_project, str) or "\x00" in raw_project:
            return web.json_response({"error": "无效的工程标识"}, status=400, headers=_NO_STORE)
        raw_path = _clean_text(body.get("path"))
        if not raw_path:
            return web.json_response({"error": "目录路径不能为空"}, status=400, headers=_NO_STORE)

        target_path = Path(raw_path).expanduser()
        if not target_path.is_dir():
            return web.json_response({"error": "目录不存在"}, status=400, headers=_NO_STORE)
        resolved_target = str(target_path.resolve())

        recognized, allowed_dirs = await asyncio.to_thread(_allowed_open_dirs, raw_project)
        if not recognized or not any(_same_path(resolved_target, d) for d in allowed_dirs):
            return web.json_response({"error": "不允许打开工程范围之外的目录"}, status=403, headers=_NO_STORE)

        try:
            await asyncio.to_thread(_open_in_file_explorer, resolved_target)
        except OSError as exc:
            return web.json_response({"error": f"打开目录失败: {exc}"}, status=500, headers=_NO_STORE)
        return web.json_response({"ok": True}, headers=_NO_STORE)

    async def post_git(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)

        raw_project = body.get("project", "")
        if not isinstance(raw_project, str) or "\x00" in raw_project:
            return web.json_response({"error": "无效的工程标识"}, status=400, headers=_NO_STORE)
        action = _clean_text(body.get("action"), max_len=32)
        if action not in _VALID_GIT_ACTIONS:
            return web.json_response({"error": "无效的 Git 操作"}, status=400, headers=_NO_STORE)

        project_key, _name, is_projectless, main_folder, _folders, is_registered = await asyncio.to_thread(
            _resolve_project_context, raw_project
        )
        if not is_projectless and not is_registered:
            return web.json_response({"error": "工程未注册"}, status=400, headers=_NO_STORE)
        if not main_folder or not Path(main_folder).is_dir():
            return web.json_response({"error": "工程目录不存在"}, status=400, headers=_NO_STORE)

        try:
            repo = await asyncio.to_thread(git_repository.inspect_repository, main_folder)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        if repo is None:
            return web.json_response({"error": "当前目录不是 Git 仓库"}, status=400, headers=_NO_STORE)

        blocked = _check_busy(app, repo.root)
        if not blocked and not _same_path(main_folder, repo.root):
            blocked = _check_busy(app, main_folder)
        if blocked:
            return web.json_response({"error": blocked}, status=409, headers=_NO_STORE)

        if action == "switch":
            branch = _clean_text(body.get("branch"), max_len=256)
            if not branch:
                return web.json_response({"error": "分支名不能为空"}, status=400, headers=_NO_STORE)
            dirty_action = _clean_text(body.get("dirty_action") or "cancel", max_len=16)
            if dirty_action not in _VALID_DIRTY_ACTIONS:
                return web.json_response({"error": "无效的未提交改动处理方式"}, status=400, headers=_NO_STORE)
            try:
                stash_id = await asyncio.to_thread(
                    git_repository.switch_branch, repo.root, branch, dirty_action=dirty_action
                )
            except git_repository.DirtyWorktreeError as exc:
                return web.json_response(
                    {"code": "dirty_worktree", "error": str(exc)}, status=409, headers=_NO_STORE
                )
            except (git_repository.GitError, ValueError) as exc:
                return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
            shelf = await asyncio.to_thread(_inspect_shelf_sync, project_key)
            return web.json_response({"ok": True, "stash_id": stash_id or "", "shelf": shelf}, headers=_NO_STORE)

        if action == "create_branch":
            branch = _clean_text(body.get("branch"), max_len=256)
            if not branch:
                return web.json_response({"error": "分支名不能为空"}, status=400, headers=_NO_STORE)
            try:
                await asyncio.to_thread(git_repository.create_branch, repo.root, branch)
            except (git_repository.GitError, ValueError) as exc:
                return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
            shelf = await asyncio.to_thread(_inspect_shelf_sync, project_key)
            return web.json_response({"ok": True, "branch": branch, "shelf": shelf}, headers=_NO_STORE)

        if action == "create_worktree":
            branch = _clean_text(body.get("branch"), max_len=256)
            raw_dest = _clean_text(body.get("destination"))
            if not branch:
                return web.json_response({"error": "分支名不能为空"}, status=400, headers=_NO_STORE)
            if not raw_dest:
                return web.json_response({"error": "工作树路径不能为空"}, status=400, headers=_NO_STORE)
            destination = str(Path(raw_dest).expanduser().resolve())
            try:
                await asyncio.to_thread(git_repository.create_worktree, repo.root, branch, destination)
            except (git_repository.GitError, ValueError) as exc:
                return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
            if is_registered and not is_projectless:
                try:
                    await asyncio.to_thread(_add_and_select_project_folder_sync, project_key, destination)
                except ValueError as exc:
                    return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
            shelf = await asyncio.to_thread(_inspect_shelf_sync, project_key)
            return web.json_response({"ok": True, "path": destination, "shelf": shelf}, headers=_NO_STORE)

        # action == "select_worktree"
        raw_target = _clean_text(body.get("destination") or body.get("path"))
        if not raw_target:
            return web.json_response({"error": "工作树路径不能为空"}, status=400, headers=_NO_STORE)
        matched_wt = next(
            (wt for wt in repo.worktrees if not wt.bare and not wt.prunable and _same_path(wt.path, raw_target)),
            None,
        )
        if matched_wt is None or not Path(matched_wt.path).is_dir():
            return web.json_response({"error": "工作树不存在或已不可用，请刷新后重试"}, status=400, headers=_NO_STORE)
        try:
            target_repo = await asyncio.to_thread(git_repository.inspect_repository, matched_wt.path)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        if target_repo is None or not _same_path(target_repo.root, matched_wt.path):
            return web.json_response({"error": "工作树已不可用，请刷新后重试"}, status=400, headers=_NO_STORE)
        target_path = str(Path(matched_wt.path).resolve())
        if not _same_path(target_path, repo.root):
            blocked_target = _check_busy(app, target_path)
            if blocked_target:
                return web.json_response({"error": blocked_target}, status=409, headers=_NO_STORE)
        if is_registered and not is_projectless:
            try:
                await asyncio.to_thread(_add_and_select_project_folder_sync, project_key, target_path)
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        shelf = await asyncio.to_thread(_inspect_shelf_sync, project_key)
        return web.json_response({"ok": True, "shelf": shelf}, headers=_NO_STORE)

    # ---- Git window: status / log / diff / stage / commit / push / undo / revert ----
    async def _resolve_git_repo(raw_project: str):
        project_key, _name, is_projectless, main_folder, _folders, is_registered = await asyncio.to_thread(
            _resolve_project_context, raw_project
        )
        if not is_projectless and not is_registered:
            return None, web.json_response({"error": "工程未注册"}, status=400, headers=_NO_STORE)
        if not main_folder or not Path(main_folder).is_dir():
            return None, web.json_response({"error": "工程目录不存在"}, status=400, headers=_NO_STORE)
        try:
            repo = await asyncio.to_thread(git_operations.require_repo, main_folder)
        except git_repository.GitError as exc:
            return None, web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return (project_key, repo), None

    async def get_git_status(req: web.Request) -> web.Response:
        ctx, error = await _resolve_git_repo(req.query.get("project", ""))
        if error is not None:
            return error
        _key, repo = ctx
        try:
            status = await asyncio.to_thread(git_operations.repository_status, repo.root)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, **status}, headers=_NO_STORE)

    async def get_git_log(req: web.Request) -> web.Response:
        ctx, error = await _resolve_git_repo(req.query.get("project", ""))
        if error is not None:
            return error
        _key, repo = ctx
        try:
            commits = await asyncio.to_thread(git_operations.commit_log, repo.root, req.query.get("limit", "30"))
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "commits": commits}, headers=_NO_STORE)

    async def get_git_diff(req: web.Request) -> web.Response:
        ctx, error = await _resolve_git_repo(req.query.get("project", ""))
        if error is not None:
            return error
        _key, repo = ctx
        rel = req.query.get('path', '')
        if not rel or len(rel) > 2048:
            return web.json_response({"error": "文件路径不能为空"}, status=400, headers=_NO_STORE)
        try:
            diff = await asyncio.to_thread(
                git_operations.read_diff, repo.root, rel, staged=req.query.get("staged") == "1"
            )
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "diff": diff}, headers=_NO_STORE)

    def _git_paths(body: dict, key: str = 'paths') -> list[str] | None:
        if key not in body:
            return None
        raw = body[key]
        if not isinstance(raw, list) or any(not isinstance(p, str) or not p for p in raw):
            raise git_repository.GitError('无效的文件选择')
        return raw

    async def post_git_stage(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        ctx, error = await _resolve_git_repo(str(body.get("project") or ""))
        if error is not None:
            return error
        _key, repo = ctx
        try:
            await asyncio.to_thread(git_operations.stage_paths, repo.root, _git_paths(body) or [],
                                    stage=body.get('stage') is not False, untracked=_git_paths(body, 'untracked'))
            status = await asyncio.to_thread(git_operations.repository_status, repo.root)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "status": status}, headers=_NO_STORE)

    async def post_git_commit(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        ctx, error = await _resolve_git_repo(str(body.get("project") or ""))
        if error is not None:
            return error
        _key, repo = ctx
        blocked = _check_busy(app, repo.root)
        if blocked:
            return web.json_response({"error": blocked}, status=409, headers=_NO_STORE)
        try:
            commit = await asyncio.to_thread(
                git_operations.commit_changes, repo.root, str(body.get("message") or ""),
                files=_git_paths(body), stage_all=body.get("stageAll") is True, untracked=_git_paths(body, 'untracked'),
            )
            status = await asyncio.to_thread(git_operations.repository_status, repo.root)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "commit": commit, "status": status}, headers=_NO_STORE)

    async def post_git_push(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        ctx, error = await _resolve_git_repo(str(body.get("project") or ""))
        if error is not None:
            return error
        _key, repo = ctx
        blocked = _check_busy(app, repo.root)
        if blocked:
            return web.json_response({"error": blocked}, status=409, headers=_NO_STORE)
        try:
            push = await asyncio.to_thread(
                git_operations.push_branch, repo.root,
                remote=_clean_text(body.get("remote"), max_len=120),
                branch=_clean_text(body.get("branch"), max_len=256),
                set_upstream=body.get("setUpstream") is True,
            )
            status = await asyncio.to_thread(git_operations.repository_status, repo.root)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": bool(push.get("ok")), "push": push, "status": status}, headers=_NO_STORE)

    async def post_git_undo(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        ctx, error = await _resolve_git_repo(str(body.get("project") or ""))
        if error is not None:
            return error
        _key, repo = ctx
        blocked = _check_busy(app, repo.root)
        if blocked:
            return web.json_response({"error": blocked}, status=409, headers=_NO_STORE)
        try:
            result = await asyncio.to_thread(git_operations.undo_last_commit, repo.root)
            status = await asyncio.to_thread(git_operations.repository_status, repo.root)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "undo": result, "status": status}, headers=_NO_STORE)

    async def post_git_revert(req: web.Request) -> web.Response:
        body = await _read_json_object(req)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400, headers=_NO_STORE)
        ctx, error = await _resolve_git_repo(str(body.get("project") or ""))
        if error is not None:
            return error
        _key, repo = ctx
        blocked = _check_busy(app, repo.root)
        if blocked:
            return web.json_response({"error": blocked}, status=409, headers=_NO_STORE)
        try:
            result = await asyncio.to_thread(git_operations.revert_commit, repo.root, str(body.get("rev") or ""))
            status = await asyncio.to_thread(git_operations.repository_status, repo.root)
        except git_repository.GitError as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response({"ok": True, "revert": result, "status": status}, headers=_NO_STORE)


    app.router.add_get("/api/workspace/shelf", get_shelf)
    app.router.add_post("/api/workspace/folders", post_folders)
    app.router.add_post("/api/workspace/open", post_open)
    app.router.add_post("/api/workspace/git", post_git)
    app.router.add_get("/api/git/status", get_git_status)
    app.router.add_get("/api/git/log", get_git_log)
    app.router.add_get("/api/git/diff", get_git_diff)
    app.router.add_post("/api/git/stage", post_git_stage)
    app.router.add_post("/api/git/commit", post_git_commit)
    app.router.add_post("/api/git/push", post_git_push)
    app.router.add_post("/api/git/undo-commit", post_git_undo)
    app.router.add_post("/api/git/revert", post_git_revert)
