"""Read bounded, untrusted text evidence from an exact public npm DSH bundle."""
from __future__ import annotations

from base64 import b64decode, b64encode
from concurrent.futures import Future
from hashlib import sha512
from hmac import compare_digest
from http.client import HTTPException
import json
import re
import tarfile
from threading import BoundedSemaphore, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import zlib

from dsh_market_discovery import NPM_REGISTRY, _NoRedirect, _manifest_identity, _safe_package_path

# Better Sidebar 0.32.1 ships a ~5.5 MiB archive with 543 entries, dsh-theme-holo
# ships ~19 MiB of webm/wav/png, and dsh-pet 0.4.9 ships ~66.4 MiB (~75 MiB
# unpacked, 1,207 entries) of pet sprite/media assets. Binary assets never become
# evidence, so the envelope limits accommodate rich media bundles while the
# per-member and evidence-text limits below stay tight.
_MAX_COMPRESSED = 128 * 1024 * 1024
_MAX_UNPACKED = 256 * 1024 * 1024
_MAX_MEMBER = 8 * 1024 * 1024
_MAX_ENTRIES = 4096
_MAX_TEXT = 128 * 1024
_MAX_EVIDENCE_BYTES = 512 * 1024
_MAX_EVIDENCE_FILES = 24
_SOCKET_TIMEOUT = 15
_PRIMARY_DEADLINE = 25
_DEADLINE = 180
_FALLBACK_REGISTRY = "https://registry.npmmirror.com"
_DOWNLOAD_SLOTS = BoundedSemaphore(4)
_EVIDENCE_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, str]]] = {}
_EVIDENCE_CACHE_TTL = 15 * 60
_EVIDENCE_CACHE_MAX = 16
_README = re.compile(r"readme(?:(?:[._-][a-z]{2,3}(?:[-_][a-z0-9]{2,8})?)?"
                     r"\.(?:md|mdx|markdown|txt))?", re.IGNORECASE | re.ASCII)
_SOURCE = re.compile(r"(?:(?:src|lib|dist)/(?:(?:client|server|host)/)?)?"
                     r"(?:index|main|client|service|plugin|native)\.[cm]?[jt]sx?")
_DECLARATION = re.compile(r"(?:(?:src|lib|dist)/)?(?:types/)?(?:(?:client|server|host)/)?"
                          r"(?:index|main|client|service|plugin|native)\.d\.[cm]?ts")
_CODE_SUFFIX = re.compile(r"\.[cm]?[jt]sx?$", re.IGNORECASE)


def _check_time(until: float) -> None:
    if monotonic() >= until:
        raise TimeoutError("DSH package evidence timed out")


def _archive_identity(record: dict) -> tuple[str, str, str, str, bytes]:
    if (type(record) is not dict or record.get("dsh_origin") != "npm-exact"
            or record.get("source_type") != "dsh-market" or record.get("source") != {"type": "npm"}):
        raise ValueError("DSH evidence requires an exact official npm record")
    name, version, patch = _manifest_identity(record)
    if name != record.get("npm_name"):
        raise ValueError("DSH npm record names do not match")
    integrity = record.get("dist_integrity")
    if not isinstance(integrity, str) or not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", integrity):
        raise ValueError("DSH npm record has no SHA-512 integrity")
    digest = b64decode(integrity[7:], validate=True)
    if b64encode(digest).decode("ascii") != integrity[7:]:
        raise ValueError("Noncanonical DSH npm integrity")
    return name, version, patch.removeprefix("./"), integrity, digest


_MIRROR_CDN_HOSTS = frozenset({"registry.npmmirror.com", "cdn.npmmirror.com"})


class _MirrorRedirect(HTTPRedirectHandler):
    """Allow HTTPS redirects solely within npmmirror's own CDN hosts; SHA-512 is verified afterward."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or (target.hostname or "").lower() not in _MIRROR_CDN_HOSTS:
            return None
        return Request(newurl, headers={"Accept-Encoding": "identity"})


def _download(url: str, until: float, *, allow_mirror_redirect: bool = False) -> bytearray:
    redirect_handler = _MirrorRedirect() if allow_mirror_redirect else _NoRedirect()
    opener = build_opener(ProxyHandler({}), redirect_handler)
    request = Request(url, headers={"Accept-Encoding": "identity"})
    archive = bytearray()
    _check_time(until)
    try:
        with opener.open(request, timeout=_SOCKET_TIMEOUT) as stream:
            if stream.status != 200 or stream.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
                raise ValueError("Unexpected response for npm archive")
            size = stream.headers.get("Content-Length")
            if size is not None and (not re.fullmatch(r"[0-9]{1,20}", size) or int(size) > _MAX_COMPRESSED):
                raise ValueError(f"Compressed npm archive exceeds size limit ({_MAX_COMPRESSED // (1024 * 1024)} MiB)")
            while True:
                _check_time(until)
                chunk = stream.read1(min(64 * 1024, _MAX_COMPRESSED + 1 - len(archive)))
                if not chunk:
                    break
                archive.extend(chunk)
                if len(archive) > _MAX_COMPRESSED:
                    raise ValueError(f"Compressed npm archive exceeds size limit ({_MAX_COMPRESSED // (1024 * 1024)} MiB)")
            if size is not None and len(archive) != int(size):
                raise OSError("Incomplete npm archive response")
    except HTTPError as exc:
        exc.close()
        raise OSError(f"Official npm archive request failed: HTTP {exc.code}") from None
    except HTTPException as exc:
        raise OSError("Invalid response from the official npm registry") from exc
    except (TimeoutError, OSError) as exc:
        # registry.npmjs.org is slow from mainland China; name the cause instead of a bare timeout.
        raise OSError(
            "下载 npm 归档失败（网络中断或 socket 超时）: "
            f"{exc}。请检查网络/代理后重试，或改用「粘贴源码」方式改造。"
        ) from exc
    return archive


def _download_with_deadline(url: str, until: float, *, allow_mirror_redirect: bool = False) -> bytearray:
    # A socket timeout is not a total timeout (DNS, trickled HTTP headers).
    # Bound those waits for the caller, and cap outstanding network workers.
    _check_time(until)
    if not _DOWNLOAD_SLOTS.acquire(blocking=False):
        raise OSError("Too many pending npm archive requests")
    result: Future[bytearray] = Future()

    def run() -> None:
        try:
            result.set_result(_download(url, until, allow_mirror_redirect=allow_mirror_redirect))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _DOWNLOAD_SLOTS.release()

    try:
        Thread(target=run, name="dsh-npm-evidence", daemon=True).start()
    except RuntimeError as exc:
        _DOWNLOAD_SLOTS.release()
        raise OSError("Could not start npm archive request") from exc
    try:
        return result.result(timeout=max(0, until - monotonic()))
    except TimeoutError:
        raise TimeoutError(
            "DSH package evidence timed out：下载 npm 归档超时（registry.npmjs.org 在当前网络下过慢）。"
            "请检查网络/代理后重试，或改用「粘贴源码」方式改造。"
        ) from None


def _inflate(archive: bytearray, until: float) -> bytearray:
    gzip = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = bytearray()
    try:
        for offset in range(0, len(archive), 64 * 1024):
            _check_time(until)
            raw.extend(gzip.decompress(archive[offset:offset + 64 * 1024], _MAX_UNPACKED + 1 - len(raw)))
            if len(raw) > _MAX_UNPACKED or gzip.unconsumed_tail:
                raise ValueError("Unpacked npm archive exceeds size limit")
            if gzip.eof and (gzip.unused_data or offset + 64 * 1024 < len(archive)):
                raise ValueError("Unexpected bytes after npm gzip archive")
    except zlib.error as exc:
        raise ValueError("Invalid gzip npm archive") from exc
    if not gzip.eof:
        raise ValueError("Truncated gzip npm archive")
    return raw


def _tar_entries(raw: bytearray, until: float) -> dict[str, tuple[int, int]]:
    # Only ordinary npm tar members (with optional USTAR prefixes). PAX extended
    # headers (typeflag 'x', e.g. `PaxHeader/<name>`) are emitted by npm for
    # long or non-ASCII member names; they are skipped as metadata and never
    # interpreted (no path/size overrides), so the real member that follows is
    # used as-is. GNU long-name ('L'), sparse and link entries are rejected.
    entries: dict[str, tuple[int, int]] = {}
    seen: set[str] = set()
    paths: dict[str, tuple[str, bool]] = {}
    offset = 0
    block = tarfile.BLOCKSIZE
    for count in range(_MAX_ENTRIES + 1):
        _check_time(until)
        header = bytes(raw[offset:offset + block])
        if header == bytes(block):
            tail = memoryview(raw)[offset:]
            if len(tail) >= 2 * block and len(tail) % block == 0 and raw.count(0, offset) == len(tail):
                return entries
            raise ValueError("Invalid npm tar terminator")
        if count == _MAX_ENTRIES:
            raise ValueError("Too many npm archive entries")
        if len(header) != block:
            raise ValueError("Truncated npm tar")
        typeflag = header[156:157]
        if typeflag == b"x":
            # PAX extended header: bounded, unread metadata for the next member.
            try:
                pax_size = int(header[124:136].split(b"\0", 1)[0].strip() or b"0", 8)
            except ValueError as exc:
                raise ValueError("Invalid npm tar header") from exc
            if not 0 <= pax_size <= 64 * 1024:
                raise ValueError("Oversized npm PAX header")
            offset += block + ((pax_size + block - 1) // block) * block
            if offset > len(raw):
                raise ValueError("Truncated npm PAX header")
            continue
        if typeflag not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            raise ValueError("Truncated npm tar or unsupported archive entry type")
        try:
            member = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        except (tarfile.TarError, ValueError) as exc:
            raise ValueError("Invalid npm tar header") from exc
        name = member.name
        directory = member.isdir()
        if not _safe_package_path(name) or not (name.startswith("package/") or (directory and name == "package")):
            raise ValueError("Unsafe npm archive path")
        if member.linkname or not 0 <= member.size <= _MAX_MEMBER or (directory and member.size != 0):
            raise ValueError("Unsafe or oversized npm archive member")
        start = offset + block
        offset = start + ((member.size + block - 1) // block) * block
        if offset > len(raw):
            raise ValueError("Truncated npm archive member")
        if name in seen:
            raise ValueError("Duplicate npm archive path")
        seen.add(name)
        # Include implicit directories to reject file/directory and case collisions.
        for prefix in (name[:i] for i, ch in enumerate(name) if ch == "/"):
            if paths.setdefault(prefix.casefold(), (prefix, True)) != (prefix, True):
                raise ValueError("Conflicting npm archive paths")
        path = (name, directory)
        if paths.setdefault(name.casefold(), path) != path:
            raise ValueError("Conflicting npm archive paths")
        if not directory:
            entries[name[len("package/"):]] = (start, member.size)
    raise ValueError("Truncated npm archive")


def _read_text(raw: bytearray, entry: tuple[int, int]) -> str:
    offset, size = entry
    if size > _MAX_TEXT:
        raise ValueError("Oversized npm evidence text")
    text = raw[offset:offset + size].decode("utf-8-sig")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        raise ValueError("Invalid npm evidence text")
    return text


def _entry_points(manifest: dict) -> set[str]:
    candidates = [manifest.get(key) for key in ("main", "module", "types", "typings")]
    exports = manifest.get("exports")
    if isinstance(exports, str):
        candidates.append(exports)
    elif isinstance(exports, dict):
        for target in (exports, *(exports.get(key) for key in (".", "./client", "./client/api", "./client/service"))):
            if isinstance(target, dict):
                candidates.extend(target.get(key) for key in ("types", "default", "import", "require"))
            else:
                candidates.append(target)
    paths = set()
    for candidate in candidates:
        if isinstance(candidate, str):
            path = candidate.removeprefix("./")
            if _safe_package_path(path) and "node_modules" not in path.split("/") and _CODE_SUFFIX.search(path):
                paths.add(path)
    return paths


def _extract_evidence(raw: bytearray, identity: tuple[str, str, str], until: float) -> dict[str, str]:
    entries = _tar_entries(raw, until)
    patch = identity[2]
    if patch == "package.json" or "package.json" not in entries or patch not in entries:
        raise ValueError("npm archive is missing package.json or its declared DSH patch")
    manifest_text = _read_text(raw, entries["package.json"])
    try:
        manifest = json.loads(manifest_text)
    except RecursionError as exc:
        raise ValueError("npm archive manifest is too deeply nested") from exc
    name, version, declared_patch = _manifest_identity(manifest)
    if (name, version, declared_patch.removeprefix("./")) != identity:
        raise ValueError("npm archive manifest does not match the exact DSH record")
    files = {"package.json": manifest_text, patch: _read_text(raw, entries[patch])}
    left = _MAX_EVIDENCE_BYTES - sum(entries[path][1] for path in files)
    if left < 0 or len(files) > _MAX_EVIDENCE_FILES:
        raise ValueError("Required npm declarations exceed evidence limits")
    entry_points = _entry_points(manifest)

    def rank(path: str) -> tuple[int, str]:
        if _README.fullmatch(path):
            return (0, path)
        if path in entry_points or _DECLARATION.fullmatch(path):
            return (1, path)
        if _SOURCE.fullmatch(path):
            return (2, path)
        return (3, path)

    for priority, path in sorted(map(rank, entries)):
        _check_time(until)
        if priority == 3 or len(files) >= _MAX_EVIDENCE_FILES:
            break
        entry = entries[path]
        if path not in files and entry[1] <= min(left, _MAX_TEXT):
            try:
                files[path] = _read_text(raw, entry)
            except ValueError:
                continue  # Ineligible binary/invalid UTF-8 optional documentation or source.
            left -= entry[1]
    return files


def read_package_evidence(record: dict) -> dict:
    """Use a trusted discovery record, never a directory row or raw user input.

    Returns UTF-8 text keyed by package-relative path. All content remains
    untrusted data, even after integrity and package identity are checked.
    """
    until = monotonic() + _DEADLINE
    name, version, patch, integrity, digest = _archive_identity(record)
    cache_key = (name, version, integrity)
    cached = _EVIDENCE_CACHE.get(cache_key)
    if cached is not None and monotonic() < cached[0]:
        return {"package_name": name, "version": version, "integrity": integrity, "files": dict(cached[1])}
    # Do not consult dist.tarball, repository, exports or any caller-provided URL.
    leaf = name.rsplit("/", 1)[-1]
    rel = f"/{quote(name, safe='@/')}/-/{leaf}-{quote(version, safe='')}.tgz"
    primary_url = NPM_REGISTRY + rel
    mirror_url = _FALLBACK_REGISTRY + rel
    try:
        archive = _download_with_deadline(primary_url, min(until, monotonic() + _PRIMARY_DEADLINE))
    except (TimeoutError, OSError):
        # Official npmjs.org can stall on large media bundles (e.g. dsh-pet ~66 MiB);
        # fall back to npmmirror (bounded CDN redirect) while still verifying the official SHA-512 digest below.
        archive = _download_with_deadline(mirror_url, until, allow_mirror_redirect=True)
    _check_time(until)
    if not compare_digest(sha512(archive).digest(), digest):
        raise ValueError("SHA-512 integrity mismatch for npm archive")
    files = _extract_evidence(_inflate(archive, until), (name, version, patch), until)
    _check_time(until)
    if len(_EVIDENCE_CACHE) >= _EVIDENCE_CACHE_MAX:
        _EVIDENCE_CACHE.pop(next(iter(_EVIDENCE_CACHE)), None)
    _EVIDENCE_CACHE[cache_key] = (monotonic() + _EVIDENCE_CACHE_TTL, dict(files))
    return {"package_name": name, "version": version, "integrity": integrity, "files": files}

