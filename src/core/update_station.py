"""pix 局域网自动更新。

- 基站只读共享 updates/ 中清单指定的安装包。
- 客户端区分无新版与连接/清单错误，下载后校验大小与 SHA256。
- 安装仅支持 Windows 单文件包；退出旧进程后原位替换，再重启。

清单格式 (updates/manifest.json, 由 scripts/publish_update.py 生成):
{
  "version": "0.9.27",
  "file": "pix_V0.9.27.exe",
  "sha256": "...",
  "size": 123456789,
  "notes": "..."       # 可选更新说明
}
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

import config_store


def updates_dir() -> Path:
    """更新包目录: 仓库根/updates(开发态) 或 exe 同级 updates(打包态基站)。"""
    portable_dir = os.environ.get("PORTABLE_EXECUTABLE_DIR", "").strip()
    if portable_dir:
        return Path(portable_dir) / "updates"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "updates"
    return Path(__file__).resolve().parent.parent.parent / "updates"


MANIFEST_NAME = "manifest.json"
_MANIFEST_LIMIT = 64 * 1024
_CHUNK_SIZE = 1024 * 1024
_VERSION = re.compile(r"[vV]?(\d{1,8}(?:\.\d{1,8}){1,3})([A-Za-z]?)")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
_PACKAGE = re.compile(r"(?:pix_V|Pix-[EH]_V)([0-9.]+[A-Za-z]?)\.exe", re.IGNORECASE)


class UpdateError(ValueError):
    """An update check, download, or installation could not proceed."""


def _version_key(value: str) -> tuple[int, ...]:
    m = _VERSION.fullmatch(value.strip())
    if m is None:
        raise UpdateError(f"Invalid version: {value}")
    numbers = tuple(map(int, m[1].split(".")))
    # Existing Pix releases also use letter-suffixed hotfixes (e.g. 0.9.42f).
    return (*numbers, *((0,) * (4 - len(numbers))), ord(m[2].lower()) if m[2] else 0)


def _validate_manifest(data: object) -> dict:
    if not isinstance(data, dict):
        raise UpdateError("Invalid update manifest")
    version, name, size, digest = (data.get(k) for k in ("version", "file", "size", "sha256"))
    match = _PACKAGE.fullmatch(name) if isinstance(name, str) and len(name) <= 64 else None
    if (not match or not isinstance(version, str) or _version_key(version) != _version_key(match[1])
            or type(size) is not int or not 0 < size <= 8 * 1024**3
            or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)):
        raise UpdateError("Invalid package name, version, size or SHA256 in the update manifest")
    notes = data.get("notes") or ""
    if not isinstance(notes, str):
        raise UpdateError("Invalid release notes in the update manifest")
    return {"version": version, "file": name, "size": size, "sha256": digest.lower(), "notes": notes[:4000]}


def _read_manifest_stream(stream) -> dict:
    raw = stream.read(_MANIFEST_LIMIT + 1)
    if len(raw) > _MANIFEST_LIMIT:
        raise UpdateError("Update manifest exceeds 64 KiB")
    return _validate_manifest(json.loads(raw.decode("utf-8-sig")))


def _station_package(root: Path, manifest: dict) -> Path:
    path = root / manifest["file"]
    if path.resolve().parent != root.resolve() or not path.is_file() or path.stat().st_size != manifest["size"]:
        raise UpdateError("Published update file is missing or no longer matches its manifest")
    return path


def read_manifest() -> dict | None:
    root = updates_dir()
    try:
        with (root / MANIFEST_NAME).open("rb") as stream:
            manifest = _read_manifest_stream(stream)
        _station_package(root, manifest)
        return manifest
    except (OSError, ValueError, RuntimeError):
        return None


def make_manifest(notes: str = "") -> dict | None:
    """扫描 updates/ 目录里最新的匹配 EXE 生成清单，兼容旧版文件名。"""
    d = updates_dir()
    candidates = []
    for path in d.glob("*.exe"):
        match = _PACKAGE.fullmatch(path.name)
        if not match or not path.is_file() or path.resolve().parent != d.resolve():
            continue
        version = match[1]
        try:
            candidates.append((_version_key(version), path.stat().st_mtime_ns, version, path))
        except UpdateError:
            continue
    if not candidates:
        return None
    _, _, version, path = max(candidates)
    h = hashlib.sha256()
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b""):
            h.update(chunk)
        after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise UpdateError("The package changed while generating its manifest")
    return _validate_manifest({"version": version, "file": path.name, "sha256": h.hexdigest(),
                               "size": before.st_size, "notes": notes})


def write_manifest(notes: str = "") -> dict | None:
    m = make_manifest(notes)
    if m is None:
        return None
    manifest = updates_dir() / MANIFEST_NAME
    temporary = manifest.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(manifest)
    finally:
        temporary.unlink(missing_ok=True)
    return m


def version_newer(remote: str, local: str) -> bool:
    try:
        return _version_key(remote) > _version_key(local)
    except UpdateError:
        return False


# ---------------------------------------------------------------- 基站端 HTTP

class _StationHandler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, *args):
        pass

    def _file(self, code: int, data: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def do_GET(self):
        path = self.path.split("?")[0]
        root = updates_dir()
        if path in ("/", "/updates/manifest.json"):
            m = read_manifest()
            if m is None:
                self._file(404, b'{"error":"no manifest"}', "application/json")
                return
            self._file(200, json.dumps(m, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if path.startswith("/updates/file/"):
            m = read_manifest()
            if m is None or path != f"/updates/file/{m['file']}":
                self._file(404, b"not found", "text/plain")
                return
            try:
                stream = _station_package(root, m).open("rb")
            except (OSError, ValueError, RuntimeError):
                self._file(404, b"not found", "text/plain")
                return
            with stream:
                if os.fstat(stream.fileno()).st_size != m["size"]:
                    self._file(409, b"package changed", "text/plain")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(m["size"]))
                self.end_headers()
                try:
                    remaining = m["size"]
                    while remaining and (chunk := stream.read(min(_CHUNK_SIZE, remaining))):
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except OSError:
                    pass
            return
        self._file(404, b"not found", "text/plain")


class UpdateStation:
    """局域网更新基站: 只读共享 updates/ 目录。"""

    def __init__(self, parent=None):
        self._parent = parent
        self._server: ThreadingHTTPServer | None = None
        self.port = 0

    @property
    def running(self) -> bool:
        return self._server is not None

    def start(self, port: int = 8519) -> tuple[bool, str]:
        self.stop()
        try:
            self._server = ThreadingHTTPServer(("0.0.0.0", port), _StationHandler)
        except (OSError, OverflowError) as e:
            return False, str(e)
        self._server.daemon_threads = True
        self.port = self._server.server_port
        threading.Thread(target=self._server.serve_forever,
                         kwargs={"poll_interval": 0.2}, daemon=True).start()
        return True, "started"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            self.port = 0


# ---------------------------------------------------------------- 客户端

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_station_url(text: str) -> str:
    value = text.strip()
    if "://" not in value:
        value = "http://" + value
    try:
        url = urlsplit(value)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment or url.port == 0
                or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value)):
            raise ValueError
    except ValueError as exc:
        raise UpdateError("Enter a valid HTTP or HTTPS update station URL") from exc
    return urlunsplit((url.scheme, url.netloc, url.path.rstrip("/"), "", ""))


def _open_station(url: str, timeout: float):
    # A LAN address should not accidentally be sent through a system/environment proxy.
    return build_opener(ProxyHandler({}), _NoRedirect()).open(url, timeout=timeout)


def client_check(base_url: str, timeout: float = 6.0, *, local_version: str | None = None) -> dict | None:
    """Only a valid up-to-date manifest returns None. Network/protocol errors raise UpdateError."""
    base = normalize_station_url(base_url)
    try:
        with _open_station(f"{base}/updates/{MANIFEST_NAME}", timeout) as resp:
            manifest = _read_manifest_stream(resp)
    except HTTPError as exc:
        with exc:
            if exc.code == 404:
                raise UpdateError("The station has no published update package (HTTP 404)") from exc
            raise UpdateError(f"The station returned HTTP {exc.code}") from exc
    except UpdateError:
        raise
    except (OSError, ValueError, HTTPException) as exc:
        raise UpdateError(str(exc)) from exc
    if local_version is None:
        from version import __version__
        local_version = __version__
    return manifest if _version_key(manifest["version"]) > _version_key(local_version) else None


def client_download(base_url: str, manifest: dict, dest_dir: Path, progress=None, *,
                    expected_sha256: str = "", stage: bool = False) -> tuple[Path | None, str]:
    """Download, validate and atomically publish a file; errors never leave a partial EXE."""
    temporary = None
    try:
        base = normalize_station_url(base_url)
        item = _validate_manifest(manifest)
        digest = expected_sha256.strip().lower()
        if urlsplit(base).scheme == "http" and not digest:
            raise UpdateError("HTTP updates require a SHA256 obtained independently from the publisher")
        if digest and (not _DIGEST.fullmatch(digest) or digest != item["sha256"]):
            raise UpdateError("The trusted SHA256 does not match the update manifest")
        dest_dir.mkdir(parents=True, exist_ok=True)
        hash_state = hashlib.sha256()
        size = item["size"]
        with tempfile.NamedTemporaryFile(dir=dest_dir, prefix=".pix-update-", suffix=".part", delete=False) as f:
            temporary = Path(f.name)
            with _open_station(f"{base}/updates/file/{item['file']}", 30) as resp:
                total = 0
                while chunk := resp.read(_CHUNK_SIZE):
                    total += len(chunk)
                    if total > size:
                        raise UpdateError(f"Downloaded file exceeds expected size ({size} bytes)")
                    hash_state.update(chunk)
                    f.write(chunk)
                    if progress:
                        progress(total)
                if total != size:
                    raise UpdateError(f"Size mismatch ({total} != {size} bytes)")
                if hash_state.hexdigest() != item["sha256"]:
                    raise UpdateError("SHA256 verification failed")
            f.flush()
            os.fsync(f.fileno())
        dest = temporary.with_suffix(".exe") if stage else dest_dir / item["file"]
        temporary.replace(dest)
        return dest, ""
    except HTTPError as exc:
        with exc:
            return None, f"Downloading the package returned HTTP {exc.code}"
    except (OSError, ValueError, HTTPException) as exc:
        return None, str(exc)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def installation_target() -> Path | None:
    """Never rename the Python interpreter or update an onedir package piecemeal."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    portable_file = os.environ.get("PORTABLE_EXECUTABLE_FILE", "").strip()
    if portable_file:
        p = Path(portable_file).resolve()
        if p.suffix.lower() == ".exe" and p.is_file():
            return p
    target = Path(sys.executable).resolve()
    extraction = getattr(sys, "_MEIPASS", "")
    if extraction and not Path(extraction).name.startswith("_MEI"):
        return None
    return target if extraction and target.suffix.lower() == ".exe" and target.is_file() else None


def apply_update(new_exe: Path, sha256: str) -> None:
    """Arm the detached installer. The caller must then shut down Pix normally."""
    import base64
    import ctypes

    target = installation_target()
    if target is None:
        raise UpdateError("Automatic installation requires the Windows single-file Pix package")
    if (new_exe.is_symlink() or new_exe.resolve().parent != target.parent or new_exe == target
            or not re.fullmatch(r"\.pix-update-[A-Za-z0-9_]+\.exe", new_exe.name)
            or not new_exe.is_file() or not _DIGEST.fullmatch(sha256)):
        raise UpdateError("Invalid staged update package")
    try:
        script = Path(config_store.asset_path("install_lan_update.ps1")).read_text(encoding="utf-8-sig")
        result = config_store.PIX_DIR / "lan_update_result.json"
        result.parent.mkdir(parents=True, exist_ok=True)
        result.unlink(missing_ok=True)
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1",
                   PIX_LAN_UPDATE_TARGET=str(target), PIX_LAN_UPDATE_STAGE=str(new_exe.resolve()),
                   PIX_LAN_UPDATE_SHA256=sha256, PIX_LAN_UPDATE_PID=str(os.getpid()),
                   PIX_LAN_UPDATE_RESULT=str(result.resolve()))
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        # PyInstaller alters the DLL search directory inherited by external tools.
        set_dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
        set_dll_directory(None)
        try:
            with result.with_suffix(".log").open("wb") as log:
                subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                 env=env, cwd=target.parent, close_fds=True, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        finally:
            set_dll_directory(str(sys._MEIPASS))
    except OSError as exc:
        raise UpdateError(f"Unable to start the Windows update installer: {exc}") from exc


def take_install_result() -> dict | None:
    """A restarted single-file build acknowledges the result and retires its own backup."""
    target = installation_target()
    if target is None:
        return None
    path = config_store.PIX_DIR / "lan_update_result.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if (not isinstance(data, dict) or type(data.get("ok")) is not bool
                or not isinstance(data.get("target"), str) or Path(data["target"]).resolve() != target):
            return None
        if data["ok"] and isinstance(data.get("backup"), str):
            backup = Path(data["backup"])
            if (backup.parent.resolve() == target.parent and not backup.is_symlink()
                    and re.fullmatch(r"\.pix-backup-[0-9a-f]{32}\.exe", backup.name)):
                try:
                    backup.unlink(missing_ok=True)
                except OSError:
                    pass  # Pix has started; retain the backup if it is still locked.
        path.unlink(missing_ok=True)
        return data
    except (OSError, ValueError, RuntimeError):
        return None
