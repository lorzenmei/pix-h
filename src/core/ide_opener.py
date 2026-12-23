"""Qt-free IDE file opener supporting VS Code, Cursor, Windsurf, JetBrains IDEs, Sublime & Notepad++.

Ported from Pix `main_devmerge` commit `c729e8e`: resolves relative paths against the active
project, parses `:line[:col]` / `#L<n>` suffixes, and opens the file at the exact line in the
user's installed IDE (falling back to the OS default handler).
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import unquote, urlsplit

import config_store

_JETBRAINS_EDITORS: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("pycharm", "PyCharm", ("PyCharm*",), ("pycharm64.exe", "pycharm.exe", "pycharm.cmd", "pycharm.bat", "pycharm")),
    ("clion", "CLion", ("CLion*",), ("clion64.exe", "clion.exe", "clion.cmd", "clion.bat", "clion")),
    ("idea", "IntelliJ IDEA", ("IntelliJ IDEA*", "IDEA*"), ("idea64.exe", "idea.exe", "idea.cmd", "idea.bat", "idea")),
    ("webstorm", "WebStorm", ("WebStorm*",), ("webstorm64.exe", "webstorm.exe", "webstorm.cmd", "webstorm.bat", "webstorm")),
    ("goland", "GoLand", ("GoLand*",), ("goland64.exe", "goland.exe", "goland.cmd", "goland.bat", "goland")),
    ("rider", "Rider", ("Rider*", "JetBrains Rider*"), ("rider64.exe", "rider.exe", "rider.cmd", "rider.bat", "rider")),
    ("phpstorm", "PhpStorm", ("PhpStorm*",), ("phpstorm64.exe", "phpstorm.exe", "phpstorm.cmd", "phpstorm.bat", "phpstorm")),
    ("rustrover", "RustRover", ("RustRover*",), ("rustrover64.exe", "rustrover.exe", "rustrover.cmd", "rustrover.bat", "rustrover")),
    ("datagrip", "DataGrip", ("DataGrip*",), ("datagrip64.exe", "datagrip.exe", "datagrip.cmd", "datagrip.bat", "datagrip")),
)
_JETBRAINS_KEYS = frozenset(row[0] for row in _JETBRAINS_EDITORS)
_LINE_SUFFIX_RE = re.compile(r"^(.*?)(?::(\d+)(?::(\d+)|-\d+)?|#[Ll](\d+)(?:[Cc:](\d+))?(?:-[Ll]?\d+)?)$")
_SANDBOX_ROOT = "/mnt/data/"


def _chat_workspace(project: str) -> str:
    if config_store.is_projectless(project) or config_store.is_virtual_project(project):
        return str(config_store.get_projectless_dir())
    return config_store.get_project_main_folder(project)


def _path_candidate(raw_path: str, project_root: str = "") -> tuple[Path | None, int | None, int | None]:
    """Normalize a user/model supplied path WITHOUT requiring it to exist.

    Handles `file:///C:/...`, URL-encoded characters, `:line[:col]` / `#L12` suffixes and paths
    relative to the active project (chat links are often relative to the repo root, not to the
    web server's working directory).
    """
    s = str(raw_path or "").strip()
    if len(s) >= 2 and (s[0], s[-1]) in {('"', '"'), ("'", "'"), ("<", ">")}:
        s = s[1:-1]
    if not s or any(ord(c) < 32 for c in s):
        return None, None, None
    try:
        if s.lower().startswith("file://"):
            url = urlsplit(s)
            if url.netloc and url.netloc.lower() != "localhost":
                authority = url.netloc
                s = authority + url.path if re.fullmatch(r"[A-Za-z]:", authority) else "//" + authority + url.path
            else:
                s = url.path
            if url.fragment:
                s += "#" + url.fragment
        elif s.lower().startswith("pix-file:///"):
            s = s[len("pix-file:///"):]
        elif s.lower().startswith("sandbox:/mnt/data/"):
            s = s[len("sandbox:"):]
        elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", s) and not re.match(r"^[A-Za-z]:[/\\]", s):
            if not _LINE_SUFFIX_RE.fullmatch(s):
                return None, None, None
        s = unquote(s)
        if os.name == "nt":
            s = re.sub(r"^/([A-Za-z]:[/\\])", r"\1", s)
        else:
            s = s.replace("\\", "/")
        if not s or any(ord(c) < 32 for c in s):
            return None, None, None
    except ValueError:
        return None, None, None
    line_no: int | None = None
    col_no: int | None = None
    m = _LINE_SUFFIX_RE.match(s)
    if m:
        candidate = m.group(1)
        if candidate and not (os.name == "nt" and len(candidate) == 1):
            s = candidate
            raw_ln = m.group(2) or m.group(4)
            if raw_ln and raw_ln.isdigit():
                line_no = int(raw_ln)
            raw_col = m.group(3) or m.group(5)
            if raw_col:
                col_no = int(raw_col)
    # A hosted GPT sandbox is not a directory on the user's machine. Try only a
    # real matching artifact in the workspace, never fall back to its root.
    sandbox = s.startswith(_SANDBOX_ROOT)
    try:
        p = Path(s)
        if sandbox and not (p.is_absolute() and p.is_file()):
            p = Path(s[len(_SANDBOX_ROOT):])
            if not project_root or p.anchor or ".." in p.parts:
                return None, line_no, col_no
        if not p.is_absolute() and project_root:
            p = Path(project_root) / p
        resolved = p.resolve()
        if sandbox and not resolved.is_file():
            resolved = _find_current_file(resolved, project_root, exact_only=True)
        return resolved, line_no, col_no
    except (OSError, ValueError, RuntimeError):
        return None, line_no, col_no


def parse_file_location(raw_path: str, project_root: str = "") -> tuple[Path | None, int | None, int | None]:
    """Parse `path[:line[:col]]` or `path#L12`, resolving relative paths against `project_root`."""
    resolved, line_no, col_no = _path_candidate(raw_path, project_root=project_root)
    return (resolved if resolved is not None and resolved.exists() else None), line_no, col_no


def _probe_jetbrains_editor(dir_globs: tuple[str, ...], exe_names: tuple[str, ...]) -> str | None:
    if os.name == "nt":
        roots = [
            Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs")),
            Path(os.path.expandvars(r"%ProgramFiles%\JetBrains")),
            Path(os.path.expandvars(r"%ProgramFiles(x86)%\JetBrains")),
        ]
        bin_exes = [e for e in exe_names if e.endswith(".exe")]
        for root in roots:
            if not root.is_dir():
                continue
            for pat in dir_globs:
                try:
                    dirs = sorted(root.glob(pat), key=lambda x: x.name.lower(), reverse=True)
                except OSError:
                    dirs = []
                for d in dirs:
                    bin_dir = d / "bin"
                    if not bin_dir.is_dir():
                        continue
                    for exe_nm in bin_exes:
                        cand = bin_dir / exe_nm
                        if cand.is_file():
                            return str(cand)
        tb_scripts = Path(os.path.expandvars(r"%LOCALAPPDATA%\JetBrains\Toolbox\scripts"))
        if tb_scripts.is_dir():
            for exe_nm in exe_names:
                cand = tb_scripts / exe_nm
                if cand.is_file():
                    return str(cand)
    for exe_nm in exe_names:
        hit = shutil.which(exe_nm)
        if hit:
            return hit
    return None


def probe_editor(key: str) -> str | None:
    k = (key or "").strip().lower()
    if k in ("code", "vscode", "vs code"):
        if os.name == "nt":
            for cand in (
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
                os.path.expandvars(r"%ProgramFiles%\Microsoft VS Code\Code.exe"),
                os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft VS Code\Code.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code Insiders\Code - Insiders.exe"),
            ):
                if cand and Path(cand).is_file():
                    return cand
        return shutil.which("code") or shutil.which("code.cmd")
    if k == "cursor":
        if os.name == "nt":
            for cand in (
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\cursor\Cursor.exe"),
                os.path.expandvars(r"%ProgramFiles%\Cursor\Cursor.exe"),
            ):
                if cand and Path(cand).is_file():
                    return cand
        return shutil.which("cursor") or shutil.which("cursor.cmd")
    if k == "windsurf":
        if os.name == "nt":
            for cand in (
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Windsurf\Windsurf.exe"),
                os.path.expandvars(r"%ProgramFiles%\Windsurf\Windsurf.exe"),
            ):
                if cand and Path(cand).is_file():
                    return cand
        return shutil.which("windsurf") or shutil.which("windsurf.cmd")
    for jb_key, _label, globs, exes in _JETBRAINS_EDITORS:
        if k == jb_key:
            return _probe_jetbrains_editor(globs, exes)
    if k == "subl":
        if os.name == "nt":
            for cand in (
                os.path.expandvars(r"%ProgramFiles%\Sublime Text\sublime_text.exe"),
                os.path.expandvars(r"%ProgramFiles%\Sublime Text 3\sublime_text.exe"),
            ):
                if cand and Path(cand).is_file():
                    return cand
        return shutil.which("subl") or shutil.which("sublime_text")
    if k == "notepad++":
        if os.name == "nt":
            for cand in (
                os.path.expandvars(r"%ProgramFiles%\Notepad++\notepad++.exe"),
                os.path.expandvars(r"%ProgramFiles(x86)%\Notepad++\notepad++.exe"),
            ):
                if cand and Path(cand).is_file():
                    return cand
        return shutil.which("notepad++")
    return None


def _pick_editor_for_file(file_path: Path) -> tuple[str, str] | None:
    pref = str(config_store.load_pix_config().get("preferred_editor") or "").strip().lower()
    order: list[str] = []
    if pref:
        order.append(pref)
    ext = file_path.suffix.lower()
    if ext in (".py", ".pyi"):
        order.extend(["pycharm", "code", "cursor", "windsurf"])
    elif ext in (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".cmake"):
        order.extend(["clion", "code", "cursor", "windsurf"])
    elif ext in (".java", ".kt"):
        order.extend(["idea", "code", "cursor"])
    elif ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".css", ".html"):
        order.extend(["code", "cursor", "webstorm", "windsurf"])
    elif ext == ".go":
        order.extend(["goland", "code", "cursor"])
    elif ext == ".rs":
        order.extend(["rustrover", "code", "cursor"])
    else:
        order.extend(["code", "cursor", "pycharm", "windsurf", "subl", "notepad++"])
    seen: set[str] = set()
    for key in order:
        if key in seen:
            continue
        seen.add(key)
        exe = probe_editor(key)
        if exe:
            return key, exe
    return None


def open_file_in_ide(raw_path: str, *, project_root: str = "") -> dict[str, Any]:
    """Open `raw_path` (supporting `:line[:col]` / `#L<n>`) in the best detected IDE or OS default."""
    target, line_no, col_no = parse_file_location(raw_path, project_root=_chat_workspace(project_root))
    if target is None:
        return {"ok": False, "error": "文件不存在", "path": raw_path}
    return _open_resolved_file(target, line_no, col_no)


def _open_resolved_file(target: Path, line_no: int | None, col_no: int | None) -> dict[str, Any]:
    if target.suffix.lower() in _EXECUTABLE_SUFFIXES and target.is_file():
        return {"ok": _reveal_in_file_manager(target), "kind": "executable", "path": str(target)}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if target.is_file() and (line_no or target.suffix.lower() not in _SYSTEM_OPEN_SUFFIXES):
        picked = _pick_editor_for_file(target)
        if picked is not None:
            key, exe = picked
            target_str = str(target)
            if key in ("code", "vscode", "vs code", "cursor", "windsurf"):
                loc = f"{target_str}:{line_no}:{col_no}" if (line_no and col_no) else (f"{target_str}:{line_no}" if line_no else target_str)
                argv = [exe, "--reuse-window", "--goto", loc]
            elif key in _JETBRAINS_KEYS:
                argv = [exe]
                if line_no:
                    argv += ["--line", str(line_no)]
                    if col_no:
                        argv += ["--column", str(col_no)]
                argv.append(target_str)
            elif key == "subl":
                loc = f"{target_str}:{line_no}:{col_no}" if (line_no and col_no) else (f"{target_str}:{line_no}" if line_no else target_str)
                argv = [exe, loc]
            elif key == "notepad++":
                argv = [exe, f"-n{line_no}", target_str] if line_no else [exe, target_str]
            else:
                argv = [exe, target_str]
            try:
                if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
                    argv = ["cmd.exe", "/c", *argv]
                subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
                return {"ok": True, "editor": key, "path": target_str, "line": line_no}
            except OSError:
                pass
    # OS default fallback
    try:
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "editor": "system", "path": str(target), "line": line_no}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "path": str(target)}


# ---------------------------------------------------------------- reveal / open a local link

_EXECUTABLE_SUFFIXES = frozenset({
    ".exe", ".msi", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".wsh", ".scr", ".lnk", ".reg", ".hta", ".jar", ".app", ".url", ".scf", ".msix", ".appx",
})
_SYSTEM_OPEN_SUFFIXES = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".rtf",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".mov", ".webm", ".mp3", ".wav",
    ".step", ".stp", ".stl", ".dxf", ".zip", ".7z", ".rar", ".gz",
})
_SEARCH_SUBDIRS = ("dist", "release", "build", "out", "output", "bin", "target", "showcase")


def _open_directory(directory: Path) -> bool:
    try:
        if os.name == "nt":
            os.startfile(str(directory))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", str(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, AttributeError):
        return False


def _reveal_in_file_manager(target: Path) -> bool:
    """Show the file in Explorer/Finder without executing it (safe for .exe links in chat)."""
    try:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            # Explorer parses /select, and the path as separate operands. Quoting
            # the entire switch (list2cmdline with a spaced path) opens Documents.
            explorer = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "explorer.exe")
            subprocess.Popen(f'"{explorer}" /select,"{target}"', executable=explorer,
                             creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except OSError:
        pass
    return _open_directory(target.parent)


def _nearest_existing_ancestor(candidate: Path) -> Path | None:
    cur = candidate.parent
    for _ in range(12):
        if cur.parent == cur:
            break
        if cur.is_dir():
            return cur
        cur = cur.parent
    return None


def _version_stem_prefix(name: str) -> str:
    """`Glove-Plus_V2.0.2.exe` -> `Glove-Plus` so a rebuilt/renamed version can still be found."""
    stem = Path(name).stem
    stripped = re.sub(r"[-_. ]?[vV]?\d+(?:[._-]\d+)*$", "", stem).strip(" ._-")
    return stripped if len(stripped) >= 3 else ""


def _find_current_file(candidate: Path, project_root: str, *, exact_only: bool = False) -> Path | None:
    """Find the file where it actually lives now (project root, common build dirs, renamed version)."""
    import glob as globmod

    dirs: list[Path] = []
    for d in (candidate.parent, Path(project_root) if project_root else None,
              *(Path(project_root) / sub for sub in _SEARCH_SUBDIRS if project_root)):
        if d is None:
            continue
        try:
            if d.is_dir() and d not in dirs:
                dirs.append(d)
        except OSError:
            continue
    for d in dirs:
        exact = d / candidate.name
        try:
            if exact.is_file():
                return exact
        except OSError:
            pass
    if exact_only:
        return None
    prefix = _version_stem_prefix(candidate.name)
    if not prefix:
        return None
    best: Path | None = None
    best_mtime = -1.0
    for d in dirs:
        try:
            hits = list(d.glob(f"{globmod.escape(prefix)}*{globmod.escape(candidate.suffix)}"))[:50]
        except OSError:
            continue
        for hit in hits:
            try:
                if not hit.is_file():
                    continue
                mt = hit.stat().st_mtime
            except OSError:
                continue
            if mt > best_mtime:
                best, best_mtime = hit, mt
    return best


def reveal_local_path(raw_path: str, *, project_root: str = "", open_document: bool = True,
                     dry_run: bool = False) -> dict[str, Any]:
    """Resolve a chat link to its current location and open/reveal it safely.

    - directory -> open the folder
    - executable/script -> select it in Explorer (never launch it)
    - ordinary document -> open with the best IDE / OS default, falling back to reveal
    - missing file -> find the rebuilt/renamed sibling, else open the nearest existing folder
    """
    workspace = _chat_workspace(project_root)
    candidate, line_no, col_no = _path_candidate(raw_path, project_root=workspace)
    if candidate is None:
        return {"ok": False, "error": "无效路径", "path": str(raw_path or "")}
    fallback = False
    target = candidate if candidate.exists() else _find_current_file(candidate, workspace)
    if target is None:
        ancestor = _nearest_existing_ancestor(candidate)
        if config_store.is_virtual_project(project_root) or config_store.is_projectless(project_root):
            # Don't silently open the general-chat default folder for an unknown file.
            if ancestor == Path(workspace).resolve():
                ancestor = None
        if ancestor is None:
            return {"ok": False, "error": "文件不存在", "path": str(candidate)}
        target, fallback = ancestor, True
    kind = "folder" if target.is_dir() else ("executable" if target.suffix.lower() in _EXECUTABLE_SUFFIXES else "file")
    if dry_run:
        return {"ok": True, "kind": kind, "path": str(target), "exists": not fallback,
                "fallback": fallback, "line": line_no, "column": col_no, "dry_run": True}
    try:
        if target.is_dir():
            ok = _open_directory(target)
            return {"ok": ok, "kind": "folder", "path": str(target), "exists": not fallback,
                    "fallback": fallback, "line": line_no, "column": col_no}
        if open_document and target.suffix.lower() not in _EXECUTABLE_SUFFIXES:
            opened = _open_resolved_file(target, line_no, col_no)
            if opened.get("ok"):
                return {**opened, "kind": "file", "exists": not fallback, "fallback": fallback}
        ok = _reveal_in_file_manager(target)
        return {"ok": ok, "kind": kind, "path": str(target), "revealed": ok,
                "exists": not fallback, "fallback": fallback, "line": line_no, "column": col_no}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "path": str(target)}
