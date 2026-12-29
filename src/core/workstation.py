"""Local Windows workstation kits. No HTTP endpoint, shell commands or project imports."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import zipfile

CHUNK = 2 ** 20
ARCHIVE = "workstation.zip"
SOURCE_UNAVAILABLE = (PermissionError, FileNotFoundError, NotADirectoryError, IsADirectoryError)
SECRET = {".ssh", ".aws", ".gnupg", ".azure", ".kube", ".npmrc", ".pypirc", ".netrc",
          ".git-credentials", "auth.json", "credentials.json", "id_rsa", "id_ed25519", "id_ecdsa"}
CACHE = {"node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def linked(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024


def secret(name):
    s = name.casefold()
    return (s in SECRET or s == ".env" or s.startswith(".env.") or s.endswith((".pem", ".pfx", ".key", ".p12")))


def portable(name):
    # Reject aliases and NTFS streams as well as traversal; never extract symlinks.
    for part in name.split("/"):
        if (not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                or re.search(r'[\x00-\x1f<>:"\\|?*]', part)):
            raise ValueError(f"不安全或不兼容的文件名 / Invalid name: {name}")
    return name


def environment(folder, target):
    # Read distribution filenames only. Never run the old interpreter, pip or .pth files.
    site = folder / "Lib" / "site-packages"
    packages = []
    version = ""
    cfg = folder / "pyvenv.cfg"
    if cfg.is_file() and not linked(cfg.lstat()):
        with cfg.open(encoding="utf-8", errors="replace") as stream:
            match = re.search(r"(?m)^version(?:_info)?\s*=\s*(\d+\.\d+(?:\.\d+)?)", stream.read(16384))
            if match:
                version = match[1]
    if site.is_dir() and not linked(site.parent.lstat()) and not linked(site.lstat()):
        for item in site.glob("*.dist-info"):
            if match := re.fullmatch(r"([\w.]+)-([\w.+!]+)\.dist-info", item.name, re.ASCII):
                packages.append(f"{match[1]}=={match[2]}")
    return dict(path=target, python=version, packages=sorted(packages))


def inventory():
    apps = set()
    if sys.platform == "win32":
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
                try:
                    with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                                        0, winreg.KEY_READ | view) as key:
                        for i in range(winreg.QueryInfoKey(key)[0]):
                            try:
                                with winreg.OpenKey(key, winreg.EnumKey(key, i)) as sub:
                                    name = str(winreg.QueryValueEx(sub, "DisplayName")[0]).split("\0")[0][:200]
                                    try:
                                        v = str(winreg.QueryValueEx(sub, "DisplayVersion")[0]).split("\0")[0][:60]
                                    except OSError:
                                        v = ""
                                    apps.add((name, v))
                            except OSError:
                                continue
                except OSError:
                    continue
    vscode = Path.home() / ".vscode/extensions"
    extensions = sorted(p.name for p in vscode.iterdir() if p.is_dir()) if vscode.is_dir() else []
    npm = Path(os.environ.get("APPDATA", Path.home())) / "npm/node_modules"
    packages = []
    for pattern in ("*/package.json", "@*/*/package.json"):
        for path in npm.glob(pattern):
            try:
                with path.open(encoding="utf-8") as f:
                    data = json.loads(f.read(CHUNK))
                if isinstance(data, dict) and isinstance(data.get("name"), str) and isinstance(data.get("version"), str):
                    packages.append(data["name"] + "@" + data["version"])
            except (OSError, ValueError):
                continue
    return {"software": sorted(apps), "extensions": extensions, "npm": sorted(packages), "environments": []}


class DigestStream:
    """Non-seekable output: hash the actual ZIP bytes, including ZIP64 descriptors."""
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def write(self, data):
        self.digest.update(data)
        return self.stream.write(data)

    def flush(self):
        self.stream.flush()
        os.fsync(self.stream.fileno())


def copy_stream(source, target, tick):
    while block := source.read(CHUNK):
        target.write(block)
        tick(len(block))


def pack(roots, out, fast, pix, report, take_more=None):
    out = Path(out).resolve(strict=True)
    sources = []
    rejected = []

    def register(raw, *, late=False):
        path = Path(raw)
        if not path.is_absolute() or linked(path.lstat()):
            raise ValueError(f"请选择真实目录 / Select a real directory: {path}")
        path = path.resolve(strict=True)
        if (not path.is_dir() or not path.name or Path.home().resolve().is_relative_to(path)
                or any(secret(part) for part in path.parts) or (late and path.is_relative_to(work))
                or out.is_relative_to(path) or any(path.is_relative_to(x) or x.is_relative_to(path) for x in sources)):
            raise ValueError(f"不能选整盘、用户根目录、敏感或重叠目录，输出须在源目录外 / Invalid or overlapping folder: {path}")
        portable(path.name)
        sources.append(path)

    def receive(final):
        batch = take_more(final)
        for raw in batch:
            try:
                register(raw, late=True)
            except (OSError, ValueError) as exc:
                # A bad late selection must not discard hours of already written data.
                rejected.append(str(exc))
        return bool(batch)

    for root in roots:
        register(root)
    if not sources:
        raise ValueError("请选择来源 / No sources")
    recipe = dict(format="pix-workstation-1", fast=fast, roots={}, files=0, size=0, skipped=0, pix=pix,
                  unavailable=0, unavailableExamples=[],
                  **inventory())
    work = Path(tempfile.mkdtemp(prefix=".partial-", dir=out))
    try:
        checked = hashlib.sha256()
        with (work / ARCHIVE).open("x+b") as raw, (work / "excluded.jsonl").open("x", encoding="utf8") as log:
            sink = DigestStream(raw)
            with zipfile.ZipFile(sink, "w", strict_timestamps=False) as z:
                def progress(n):
                    recipe["size"] += n
                    report("pack", recipe["size"], recipe["files"], recipe["skipped"])

                def exclude(arc, reason):
                    log.write(json.dumps([reason, arc], ensure_ascii=False) + "\n")
                    recipe["skipped"] += 1

                def unavailable(arc, exc):
                    code = getattr(exc, "winerror", None) or exc.errno
                    exclude(arc, f"unavailable:{type(exc).__name__}:{code}")
                    recipe["unavailable"] += 1
                    if len(recipe["unavailableExamples"]) < 3:
                        recipe["unavailableExamples"].append(arc)

                def add(path, name, info):
                    # Probe the source before writing even a ZIP header. Never swallow
                    # output errors or leave a zero-byte/partial copy of a locked file.
                    with ExitStack() as stack:
                        try:
                            entry = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                            src = stack.enter_context(path.open("rb"))
                            first = src.read(CHUNK)
                        except SOURCE_UNAVAILABLE as exc:
                            if name == "pix-data.zip":
                                raise
                            unavailable(name, exc)
                            return
                        start = recipe["size"]
                        with z.open(entry, "w", force_zip64=True) as dest:
                            if first:
                                dest.write(first)
                                progress(len(first))
                            if len(first) == CHUNK:
                                copy_stream(src, dest, progress)
                        after = path.lstat()
                        if (info.st_size != recipe["size"] - start or info.st_mtime_ns != after.st_mtime_ns
                                or linked(after) or not os.path.samestat(os.fstat(src.fileno()), after)):
                            raise ValueError(f"源文件已变化 / Source changed: {path}")
                    recipe["files"] += 1

                def walk(directory, prefix):
                    try:
                        names = os.listdir(directory)
                    except SOURCE_UNAVAILABLE as exc:
                        unavailable(prefix + "/", exc)
                        return
                    z.mkdir(portable(prefix) + "/")
                    for name in names:
                        progress(0)
                        path = directory / name
                        arc = f"{prefix}/{name}"
                        try:
                            info = path.lstat()
                        except SOURCE_UNAVAILABLE as exc:
                            unavailable(arc, exc)
                            continue
                        reason = None
                        if linked(info):
                            reason = "link/reparse"
                        elif secret(path.name):
                            reason = "sensitive-name"
                        elif stat.S_ISDIR(info.st_mode):
                            try:
                                venv = (path / "pyvenv.cfg").is_file()
                            except SOURCE_UNAVAILABLE as exc:
                                # An inaccessible marker does not imply that the directory is unreadable.
                                unavailable(arc + " [venv inventory]", exc)
                                venv = False
                            if venv:
                                try:
                                    recipe["environments"].append(environment(path, arc))
                                except SOURCE_UNAVAILABLE as exc:
                                    unavailable(arc + " [venv inventory]", exc)
                            if fast and (venv or path.name.casefold() in CACHE):
                                reason = "environment/cache"
                            else:
                                walk(path, arc)
                        elif stat.S_ISREG(info.st_mode):
                            add(path, portable(arc), info)
                        else:
                            reason = "special-file"
                        if reason:
                            exclude(arc, reason)

                written = verified = 0
                while True:
                    while written < len(sources):
                        path = sources[written]
                        prefix = f"data/{written + 1:02}-{path.name}"
                        recipe["roots"][prefix] = str(path)
                        walk(path, prefix)
                        written += 1
                    if pix and "pix-data.zip" not in z.NameToInfo:
                        import migration
                        report("pix", recipe["size"], recipe["files"], recipe["skipped"])
                        package = migration.export_zip(work / "pix-data.zip")
                        add(package, "pix-data.zip", package.stat())
                        package.unlink()
                    if take_more is None:
                        break
                    if receive(False):
                        continue
                    # ZIP stays append-only. Read back just the new contiguous bytes,
                    # resuming both SHA-256 states if more roots arrive during verification.
                    sink.flush()
                    raw.seek(verified)
                    _readback(raw, checked, report)
                    verified = raw.tell()
                    if checked.digest() != sink.digest.digest():
                        raise ValueError("SHA-256 不匹配 / SHA-256 mismatch")
                    if not receive(True):
                        report("seal", verified, 0, 0)
                        break
                if rejected:
                    recipe["rejected"] = rejected
                log.flush()
                z.write(log.name, "excluded.jsonl")
                z.writestr("recipe.json", json.dumps(recipe, ensure_ascii=False, indent=2))
        del z  # Release the central directory before re-opening large kits for verification.
        if not recipe["unavailable"]:
            (work / "excluded.jsonl").unlink()
        (work / "SHA256.txt").write_text(sink.digest.hexdigest(), encoding="ascii")
        result = verify(work, report, _prefix=(verified, checked) if take_more else None)
        final = out / ("Pix-Workstation-" + time.strftime("%Y%m%d-%H%M%S") + "-" + work.name[-8:])
        work.rename(final)
        return dict(result, path=str(final))
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _readback(src, digest, report, stage="verify"):
    archive_size = os.fstat(src.fileno()).st_size
    while block := src.read(CHUNK):
        digest.update(block)
        report(stage, src.tell(), 0, 0, archive_size)


def verify(folder, report, destination=None, *, _prefix=None):
    folder = Path(folder)
    archive = folder / ARCHIVE
    checksum = folder / "SHA256.txt"
    if any(linked(p.lstat()) or not p.is_file() for p in (archive, checksum)) or checksum.stat().st_size != 64:
        raise ValueError("迁移包不完整 / Incomplete kit")
    expected = checksum.read_text(encoding="ascii")
    offset, digest = _prefix or (0, hashlib.sha256())
    with archive.open("rb") as src:
        src.seek(offset)
        _readback(src, digest, report, "seal" if _prefix else "verify")
        if digest.hexdigest() != expected:
            raise ValueError("SHA-256 不匹配，勿上交旧机 / SHA-256 mismatch")
        with zipfile.ZipFile(src) as z:
            if z.getinfo("recipe.json").file_size > 32 * CHUNK:
                raise ValueError("清单过大 / Recipe too large")
            if any(i.compress_type != zipfile.ZIP_STORED or i.compress_size != i.file_size for i in z.infolist()):
                raise ValueError("不支持的压缩方式 / Expected stored ZIP entries")
            recipe = json.loads(z.read("recipe.json"))
            if recipe.get("format") != "pix-workstation-1" or "excluded.jsonl" not in z.NameToInfo:
                raise ValueError("不是工作站迁移包 / Not a workstation kit")
            files = size = 0
            for item in z.infolist():
                name = portable(item.orig_filename.removesuffix("/"))
                if not (name.startswith("data/") or name in {"recipe.json", "excluded.jsonl", "pix-data.zip"}):
                    raise ValueError(f"无效条目 / Invalid entry: {name}")
                if not item.is_dir() and name not in {"recipe.json", "excluded.jsonl"}:
                    files += 1
                    size += item.file_size
            if (files != recipe["files"] or size != recipe["size"] or recipe["pix"] != ("pix-data.zip" in z.NameToInfo)):
                raise ValueError("清单不一致 / Inconsistent recipe")
            result = dict(path=str(folder), files=files, size=size, skipped=int(recipe["skipped"]), sha256=expected,
                          environments=len(recipe["environments"]), pix=bool(recipe["pix"]),
                          unavailable=int(recipe.get("unavailable", 0)),
                          unavailableExamples=[s for s in recipe.get("unavailableExamples", [])[:3] if isinstance(s, str)],
                          rejected=[s for s in recipe.get("rejected", []) if isinstance(s, str)])
            if destination is None:
                return result
            restore_size = sum(i.file_size for i in z.infolist())
            if shutil.disk_usage(destination).free < restore_size:
                raise OSError("目标磁盘空间不足 / Insufficient free space")
            work = Path(tempfile.mkdtemp(prefix=".partial-", dir=destination))
            try:
                done = count = 0

                def progress(n):
                    nonlocal done
                    done += n
                    report("restore", done, count, result["skipped"], restore_size)

                for item in z.infolist():
                    dest = work / item.filename
                    if item.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(item) as inp, dest.open("xb") as output:
                        copy_stream(inp, output, progress)
                    os.utime(dest, (time.time(), time.mktime((*item.date_time, 0, 0, -1))))
                    count += 1
                # Only provide the trusted, locally shipped script, never execute kit contents.
                asset = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2])) / "src/core/Rebuild.ps1"
                shutil.copyfile(asset, work / "Rebuild.ps1")
                final = work.with_name("Pix-Restored-" + work.name[-8:])
                work.rename(final)
                return dict(result, path=str(final))
            except BaseException:
                shutil.rmtree(work, ignore_errors=True)
                raise


def main():
    last, phase = 0.0, ""
    cancelled = threading.Event()

    def report(stage, size, files, skipped, total=None):
        nonlocal last, phase
        if cancelled.is_set():
            raise InterruptedError("已取消 / Cancelled")
        if time.monotonic() - last > 0.35 or phase != stage:
            last, phase = time.monotonic(), stage
            print(json.dumps(dict(stage=stage, size=size, files=files, skipped=skipped, total=total)), flush=True)

    incoming = queue.Queue()

    def listen():
        # Only one reader. A separate buffer avoids holding stdin's lock on shutdown.
        try:
            with open(sys.stdin.fileno(), "rb", closefd=False) as pipe:
                for line in pipe:
                    incoming.put(json.loads(line))
        finally:
            cancelled.set()
            incoming.put(None)

    def take_more(final):
        print(json.dumps({"pullRoots": True, "final": final}), flush=True)
        batch = incoming.get()
        if batch is None or cancelled.is_set():
            raise InterruptedError("已取消 / Cancelled")
        return batch

    try:
        req = json.loads(sys.stdin.buffer.readline())
        threading.Thread(target=listen, daemon=True).start()
        if req["action"] == "pack":
            result = pack(req["roots"], req["out"], req["fast"], req["pix"], report,
                          take_more if req.get("liveRoots") else None)
        else:
            result = verify(req["folder"], report, req.get("out"))
        print(json.dumps(dict(result=result)), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps(dict(error=str(exc) or type(exc).__name__)), flush=True)
        return 1
