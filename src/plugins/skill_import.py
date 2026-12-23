"""Import an Agent Skill (SKILL.md + references/scripts/demos) into Pix.

Handles the two shapes users actually have:
  * a local folder already on disk (e.g. `C:/.../CodeUnit/huashu/huashu-design`)
  * a GitHub repository ref (`github:owner/repo`, `gh:owner/repo#sub/dir`, or a github.com URL)

Installs into `<home>/.agents/skills/<name>/`, which `composer_add_routes.discover_local_skills()`
already scans, so the skill shows up in the `/` popup, the Extension Center and the model context
without any Pix rebuild. This is the right adapter for DSH *skill* bundles such as
`huashu-design` (their `cordis.patch.yml` only re-points DSH's own skill-filesystem provider).

No third-party dependencies; GitHub archives are fetched from codeload and extracted with
explicit path/size/symlink checks (zip-slip safe).
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import config_store

_MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
_MAX_MEMBER_BYTES = 32 * 1024 * 1024
_MAX_ENTRIES = 4000
_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_SKIP_DIRS = {".git", ".github", ".gitlab", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode"}
_SKIP_SUFFIXES = {".pyc", ".pyo", ".pdb"}
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_GH_REF = re.compile(r"^(?:github:|gh:)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:@([A-Za-z0-9._/-]+))?(?:#(.+))?$")


class SkillImportError(ValueError):
    """Invalid or unsupported skill source."""


@dataclass(frozen=True)
class SkillRef:
    kind: str            # 'local' | 'github'
    raw: str
    path: Path | None = None
    owner: str = ""
    repo: str = ""
    revision: str = "HEAD"
    subdir: str = ""


def skills_root() -> Path:
    """Pi's own skills directory.

    `pi` loads skills from `<agentDir>/skills` (= `~/.pi/agent/skills`) only, and Pix's
    `discover_local_skills()` / `ext_store.installed_skills()` also scan it, so this single
    location is visible to both the model and the UI (the `/` popup, Extension Center).
    """
    return Path(config_store.PI_AGENT_DIR) / "skills"


def registry_path() -> Path:
    return config_store.PIX_DIR / "skills_imported.json"


def _read_registry() -> dict[str, dict[str, Any]]:
    data = config_store.load_json(registry_path(), {})
    items = data.get("skills") if isinstance(data, dict) else None
    return {k: v for k, v in (items or {}).items() if isinstance(v, dict)} if isinstance(items, dict) else {}


def _write_registry(items: dict[str, dict[str, Any]]) -> None:
    p = registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    config_store.save_json(p, {"version": 1, "skills": items})


def list_imported() -> list[dict[str, Any]]:
    out = []
    for name, rec in sorted(_read_registry().items()):
        out.append({"name": name, **rec, "exists": (skills_root() / name / "SKILL.md").is_file()})
    return out


def parse_skill_ref(ref: str) -> SkillRef:
    """Parse a local path, `github:owner/repo`, `gh:owner/repo#sub`, or a github.com URL."""
    raw = str(ref or "").strip().strip('"').strip("'")
    if not raw:
        raise SkillImportError("导入来源不能为空")
    low = raw.lower()
    if low.startswith("file://"):
        return parse_skill_ref(raw[7:])
    if low.startswith(("github:", "gh:")):
        return _parse_github(raw.split(":", 1)[1], raw)
    if low.startswith(("https://github.com/", "http://github.com/", "https://www.github.com/")):
        return _parse_github_url(raw)
    # Anything that already exists on disk (or looks like a path) is treated as local.
    candidate = Path(raw).expanduser()
    if candidate.exists() or raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", raw):
        return SkillRef(kind="local", raw=raw, path=candidate)
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:#.+)?", raw):
        # Shorthand `owner/repo` is unambiguous enough to mean GitHub.
        return _parse_github(raw, raw)
    raise SkillImportError(f"无法识别的导入来源: {raw}（支持本地目录、github:owner/repo 或 GitHub 链接）")


def _parse_github(spec: str, raw: str) -> SkillRef:
    m = _GH_REF.match(spec)
    if not m:
        raise SkillImportError(f"GitHub 引用格式应为 owner/repo[#子目录]: {spec}")
    owner, repo, revision, subdir = m.group(1), m.group(2), m.group(3) or "HEAD", (m.group(4) or "").strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        raise SkillImportError(f"非法的 GitHub 仓库名: {spec}")
    if revision != "HEAD" and not re.fullmatch(r"[A-Za-z0-9._/-]{1,128}", revision):
        raise SkillImportError(f"非法的 git 引用: {revision}")
    if subdir and (subdir.startswith("/") or ".." in subdir.split("/")):
        raise SkillImportError(f"非法的子目录: {subdir}")
    return SkillRef(kind="github", raw=raw, owner=owner, repo=repo, revision=revision, subdir=subdir)


def _parse_github_url(url: str) -> SkillRef:
    parts = urlsplit(url)
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        raise SkillImportError(f"不是有效的 GitHub 仓库链接: {url}")
    owner, repo = segs[0], segs[1].removesuffix(".git")
    revision, subdir = "HEAD", ""
    if len(segs) >= 4 and segs[2] in ("tree", "blob"):
        revision = segs[3]
        subdir = "/".join(segs[4:])
    return _parse_github(f"{owner}/{repo}@{revision}#{subdir}" if subdir else f"{owner}/{repo}@{revision}", url)


def _deadline(fn, seconds: float, label: str):
    """Run `fn` in a daemon thread with a hard wall-clock limit.

    urllib's `timeout` does not cover DNS or a silently blackholed TCP connection, and codeload
    can hang indefinitely behind a filtered network; a deadline keeps the CLI responsive.
    """
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=run, name="pix-skill-fetch", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise SkillImportError(f"{label} 超时（{int(seconds)}s），网络可能被拦截，可改用本地下好的文件夹导入")
    exc = box.get("error")
    if exc is not None:
        raise exc if isinstance(exc, SkillImportError) else SkillImportError(f"{label} 失败: {exc}")
    return box.get("value")


def _fetch_bytes(url: str, timeout: float = 30.0) -> bytes:
    opener = build_opener(ProxyHandler({}))
    req = Request(url, headers={"User-Agent": "pix-skill-import", "Accept": "*/*"})
    buf = bytearray()
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise SkillImportError(f"HTTP {resp.status}")
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > _MAX_ARCHIVE_BYTES:
                    raise SkillImportError(f"超过 {_MAX_ARCHIVE_BYTES // (1024 * 1024)} MB 上限")
    except HTTPError as exc:
        exc.close()
        hint = "（私有仓库或引用不存在）" if exc.code in (403, 404) else ""
        raise SkillImportError(f"HTTP {exc.code}{hint}") from None
    except OSError as exc:
        raise SkillImportError(f"网络错误: {exc}") from None
    return bytes(buf)


def _download_archive(ref: SkillRef) -> bytes:
    """codeload tarball, with the classic archive URL as a second attempt."""
    urls = (
        f"https://codeload.github.com/{ref.owner}/{ref.repo}/tar.gz/{ref.revision}",
        f"https://github.com/{ref.owner}/{ref.repo}/archive/{ref.revision}.tar.gz",
    )
    errors = []
    for url in urls:
        try:
            return _deadline(lambda u=url: _fetch_bytes(u, timeout=20.0), 25.0, "GitHub 归档下载")
        except SkillImportError as exc:
            errors.append(str(exc))
    raise SkillImportError("GitHub 归档下载失败：" + " / ".join(errors))


_JSDELIVR_HOSTS = ("cdn.jsdelivr.net", "gcore.jsdelivr.net", "testingcf.jsdelivr.net")


def _jsdelivr_file(owner: str, repo: str, revision: str, name: str) -> bytes:
    """Fetch one repo file from whichever jsDelivr edge answers first (retries across hosts)."""
    last: Exception | None = None
    for host in _JSDELIVR_HOSTS:
        try:
            return _fetch_bytes(f"https://{host}/gh/{owner}/{repo}@{revision}/{name.lstrip('/')}", timeout=15.0)
        except SkillImportError as exc:
            last = exc
    raise SkillImportError(str(last or "jsDelivr 文件不可用"))


def _jsdelivr_fetch(ref: SkillRef, dest: Path) -> Path:
    """Fallback mirror: jsDelivr's git CDN (works where codeload/git are filtered)."""
    revisions = [ref.revision] if ref.revision != "HEAD" else ["main", "master"]
    last: Exception | None = None
    listing: list[dict[str, Any]] | None = None
    revision = ""
    for rev in revisions:
        try:
            raw = _fetch_bytes(
                f"https://data.jsdelivr.com/v1/packages/gh/{ref.owner}/{ref.repo}@{rev}?structure=flat",
                timeout=20,
            )
            files = json.loads(raw.decode("utf-8")).get("files") or []
            if files:
                listing, revision = files, rev
                break
        except (SkillImportError, ValueError) as exc:
            last = exc
    if not listing:
        raise SkillImportError(f"jsDelivr 未找到仓库文件: {last or '空仓库'}")
    entries: list[tuple[list[str], str]] = []
    total = 0
    for entry in listing[:_MAX_ENTRIES]:
        name = str(entry.get("name") or "")
        size = int(entry.get("size") or 0)
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or name.startswith("/../") or ".." in parts:
            continue
        if any(p in _SKIP_DIRS for p in parts[:-1]) or parts[-1].endswith(tuple(_SKIP_SUFFIXES)):
            continue
        if size > _MAX_MEMBER_BYTES:
            continue
        total += size
        if total > _MAX_TOTAL_BYTES:
            raise SkillImportError("镜像文件总量超过上限")
        entries.append((parts, name))

    # 154-file skills need concurrency: a sequential CDN walk takes minutes and looks like a hang.
    failures = 0
    lock = threading.Lock()

    def fetch_one(item: tuple[list[str], str]) -> None:
        nonlocal failures
        parts, name = item
        try:
            data = _jsdelivr_file(ref.owner, ref.repo, revision, name)
        except SkillImportError:
            with lock:
                failures += 1
            return
        target = dest.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="pix-skill-cdn") as pool:
        list(pool.map(fetch_one, entries))
    if failures >= max(6, len(entries) // 3):
        raise SkillImportError(f"镜像下载失败 {failures}/{len(entries)} 个文件，已中止")
    return dest


def _git_clone(ref: SkillRef, dest: Path) -> Path:
    """Last resort: a shallow clone (respects the user's git/proxy configuration)."""
    git = shutil.which("git")
    if not git:
        raise SkillImportError("未安装 git")
    args = [git, "clone", "--depth", "1", "--no-tags"]
    if ref.revision != "HEAD":
        args += ["--branch", ref.revision]
    args += [f"https://github.com/{ref.owner}/{ref.repo}.git", str(dest / "repo")]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=150, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SkillImportError(f"git clone 失败: {exc}") from None
    if proc.returncode != 0 or not (dest / "repo").is_dir():
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise SkillImportError("git clone 失败: " + (detail[-1] if detail else f"exit {proc.returncode}"))
    return dest / "repo"


def _materialize_github(ref: SkillRef, dest: Path) -> Path:
    """Download a GitHub repo into `dest`.

    Order matters on filtered networks: the jsDelivr git CDN answers quickly, while
    codeload/git can hang for minutes before failing. Each attempt has a hard deadline.
    """
    errors: list[str] = []
    try:
        return _deadline(lambda: _jsdelivr_fetch(ref, dest / "jsdelivr"), 300.0, "jsDelivr 镜像")
    except SkillImportError as exc:
        errors.append(f"jsDelivr 镜像: {exc}")
    try:
        archive = _download_archive(ref)
        unpacked = dest / "unpacked"
        unpacked.mkdir(parents=True, exist_ok=True)
        _safe_extract(archive, unpacked)
        return unpacked
    except SkillImportError as exc:
        errors.append(f"归档: {exc}")
    try:
        return _deadline(lambda: _git_clone(ref, dest / "git"), 150.0, "git clone")
    except SkillImportError as exc:
        errors.append(f"git clone: {exc}")
    raise SkillImportError("GitHub 获取失败（已尝试镜像/归档/git）：" + " | ".join(errors))


def _safe_extract(data: bytes, dest: Path) -> None:
    """Extract a .tar.gz with explicit traversal/symlink/size guards."""
    total = 0
    count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            for member in tf:
                count += 1
                if count > _MAX_ENTRIES:
                    raise SkillImportError(f"归档条目超过 {_MAX_ENTRIES} 上限")
                name = member.name.replace("\\", "/")
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if not parts or name.startswith("/") or ".." in parts:
                    continue
                if member.issym() or member.islnk() or member.ischr() or member.isblk() or member.isfifo():
                    continue  # never materialise links / specials
                target = dest.joinpath(*parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile() or member.size > _MAX_MEMBER_BYTES:
                    continue
                total += member.size
                if total > _MAX_TOTAL_BYTES:
                    raise SkillImportError("归档解压后超过体积上限")
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, 65536)
    except tarfile.TarError as exc:
        raise SkillImportError(f"归档格式损坏: {exc}") from None


def _frontmatter(skill_md: Path) -> dict[str, str]:
    meta: dict[str, str] = {}
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return meta
    if not text.startswith("---"):
        return meta
    block = text.split("\n---", 1)[0]
    for line in block.splitlines()[1:]:
        if ":" in line and not line.startswith((" ", "\t")):
            k, _, v = line.partition(":")
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta


def _normalize_name(raw: str, fallback: str) -> str:
    name = re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-_")
    if not _NAME_RE.fullmatch(name):
        name = re.sub(r"[^a-z0-9_-]+", "-", fallback.strip().lower()).strip("-_") or "skill"
    if not _NAME_RE.fullmatch(name):
        raise SkillImportError(f"无法推导合法的技能名: {raw or fallback}")
    return name


def _find_skill_root(base: Path, subdir: str) -> Path:
    if subdir:
        cand = base / subdir
        if not (cand / "SKILL.md").is_file():
            raise SkillImportError(f"子目录 {subdir} 下没有 SKILL.md")
        return cand
    # GitHub archives wrap everything in one `<repo>-<sha>/` folder; otherwise use `base`.
    roots = [p for p in base.iterdir() if p.is_dir()] if base.is_dir() else []
    start = roots[0] if len(roots) == 1 else base
    if (start / "SKILL.md").is_file():
        return start
    if (base / "SKILL.md").is_file():
        return base
    # Bounded search for a nested skill (e.g. monorepo/skills/<name>/SKILL.md).
    hits: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        depth = len(Path(dirpath).relative_to(start).parts)
        if depth > 3:
            dirnames[:] = []
            continue
        if "SKILL.md" in filenames:
            hits.append(Path(dirpath))
    if not hits:
        raise SkillImportError("该来源不包含 SKILL.md，无法作为技能导入")
    hits.sort(key=lambda p: len(p.relative_to(start).parts))
    return hits[0]


def _copy_tree(src: Path, dst: Path) -> int:
    copied = 0
    for item in src.iterdir():
        if item.name in _SKIP_DIRS:
            continue
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target, ignore=shutil.ignore_patterns(*_SKIP_DIRS, *[f"*{s}" for s in _SKIP_SUFFIXES]))
        elif item.is_file() and item.suffix.lower() not in _SKIP_SUFFIXES:
            shutil.copy2(item, target)
        copied += 1
    return copied


def import_skill(
    ref: str,
    *,
    name: str = "",
    overwrite: bool = False,
    with_deps: bool = False,
) -> dict[str, Any]:
    """Import a local folder or GitHub repo as a Pix skill. Returns install metadata."""
    parsed = parse_skill_ref(ref)
    root = skills_root()
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="pix_skill_", dir=str(root)))
    try:
        if parsed.kind == "local":
            src = (parsed.path or Path()).expanduser()
            if not src.is_dir():
                raise SkillImportError(f"本地目录不存在: {src}")
            skill_src = _find_skill_root(src, parsed.subdir) if parsed.subdir else src
            if not (skill_src / "SKILL.md").is_file():
                raise SkillImportError(f"{src} 下没有 SKILL.md，不是可导入的技能目录")
        else:
            skill_src = _find_skill_root(_materialize_github(parsed, staging), parsed.subdir)

        meta = _frontmatter(skill_src / "SKILL.md")
        final_name = _normalize_name(name or meta.get("name", ""), parsed.repo or skill_src.name)
        target = root / final_name
        if target.exists() and not overwrite:
            raise SkillImportError(f"技能 {final_name} 已存在；如需覆盖请选择“覆盖安装”")
        payload = staging / "payload"
        payload.mkdir()
        _copy_tree(skill_src, payload)
        if not (payload / "SKILL.md").is_file():
            raise SkillImportError("复制后缺少 SKILL.md")
        if target.exists():
            shutil.rmtree(target)
        payload.replace(target)

        deps: dict[str, Any] = {"requested": bool(with_deps)}
        if with_deps and (target / "package.json").is_file():
            deps.update(_install_node_deps(target))

        record = {
            "source": parsed.raw,
            "kind": parsed.kind,
            "revision": parsed.revision if parsed.kind == "github" else "",
            "description": meta.get("description", "")[:500],
            "version": meta.get("version", "") or meta.get("metadata.version", ""),
            "installed_at": time.time(),
        }
        items = _read_registry()
        items[final_name] = record
        _write_registry(items)
        return {"ok": True, "name": final_name, "path": str(target), "record": record,
                "files": sum(1 for _ in target.rglob("*") if _.is_file()), "deps": deps}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _install_node_deps(target: Path) -> dict[str, Any]:
    """Optional `npm install` inside the skill (some skills ship Node scripts)."""
    node = shutil.which("node")
    npm = shutil.which("npm")
    if not node or not npm:
        return {"ok": False, "reason": "node/npm 不可用"}
    cli = Path(node).resolve().parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    argv = [node, str(cli), "install", "--no-audit", "--no-fund"] if cli.is_file() else [npm, "install", "--no-audit", "--no-fund"]
    try:
        proc = subprocess.run(argv, cwd=str(target), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": str(exc)}
    return {"ok": proc.returncode == 0, "log": (proc.stderr or proc.stdout or "")[-1500:]}


def remove_imported_skill(name: str) -> bool:
    """Delete an imported skill directory (only when it carries an import record)."""
    target_name = _normalize_name(name, name)
    items = _read_registry()
    if target_name not in items:
        return False
    target = skills_root() / target_name
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    items.pop(target_name, None)
    _write_registry(items)
    return True
