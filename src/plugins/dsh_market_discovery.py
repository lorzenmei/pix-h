"""Metadata-only discovery for community DSH plugins. Never load package contents."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import zlib

COMMUNITY_MARKET = "@dsh-market/plugin"
MARKET_ADAPTER = "pix-dsh-market-v1"
MARKET_VERSION = "0.4.25"
OFFICIAL_MARKET = "@deepseek-ai/dsh-experimental-plugin-market-bundle"
LEGACY_MARKET = "@deepseek-ai/dsh-market"


def market_requirements(package: str) -> list[str]:
    """Known host gaps, keyed by exact npm identity, not by display name."""
    if package == COMMUNITY_MARKET:
        return ["DSH Profile 管理", "AI 代装", "自动更新"]
    if package == OFFICIAL_MARKET:
        return ["动态 Cordis 配置", "plugin manager", "remote", "profile 管理"]
    return []


NPM_REGISTRY = "https://registry.npmjs.org"
DSH_COMMUNITY_INDEX = "https://cdn.jsdelivr.net/npm/dsh-plugin-catalog/index.json"
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_INDEX_BYTES = 12 * 1024 * 1024  # The live format-1 index is already about 5.1 MB.
_SOCKET_TIMEOUT = 12
_MANIFEST_DEADLINE = 20
_INDEX_DEADLINE = 90

_NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", re.ASCII)
_PROFILE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", re.ASCII)
_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRE_ID = rf"(?:{_NUMBER}|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)"
_BUILD_ID = r"[0-9a-zA-Z-]+"
_VERSION = re.compile(
    rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-{_PRE_ID}(?:\.{_PRE_ID})*)?"
    rf"(?:\+{_BUILD_ID}(?:\.{_BUILD_ID})*)?", re.ASCII,
)
_LOCALE = re.compile(r"[a-zA-Z]{2,8}(?:[-_][a-zA-Z0-9]{1,8})*")


@dataclass(frozen=True)
class DshPluginRef:
    package_name: str
    version: str | None = None
    profile: str | None = None


def _valid_package(value: object) -> bool:
    return (isinstance(value, str) and len(value) <= 214
            and value not in {"node_modules", "favicon.ico"} and bool(_NPM_NAME.fullmatch(value)))


def _valid_version(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 128 and bool(_VERSION.fullmatch(value))


def _validate_ref(ref: DshPluginRef) -> None:
    if not isinstance(ref, DshPluginRef) or not _valid_package(ref.package_name):
        raise ValueError("Invalid DSH npm package name")
    if ref.version is not None and not _valid_version(ref.version):
        raise ValueError("DSH npm package version must be exact SemVer")
    if ref.profile is not None and (not isinstance(ref.profile, str) or not _PROFILE.fullmatch(ref.profile)):
        raise ValueError("Invalid DSH profile name")


def parse_dsh_plugin_ref(text: str) -> DshPluginRef:
    """Parse a bare npm reference or the DSH/Pix add command, without a shell."""
    if not isinstance(text, str) or len(text) > 1024 or not re.fullmatch(r"[\x20-\x7e\t]+", text):
        raise ValueError("Invalid DSH plugin reference")
    parts = text.split()
    profile = None
    if len(parts) == 1:
        spec = parts[0]
    elif (len(parts) == 6 and parts[0] in ("dsh", "pix")
          and parts[1:3] == ["plugin", "--profile"] and parts[4] == "add"):
        profile, spec = parts[3], parts[5]
    else:
        raise ValueError("Expected an npm reference or dsh/pix plugin --profile NAME add PACKAGE")
    # A leading @ belongs to the scope; the next @ (if any) delimits the exact version.
    start = int(spec.startswith("@"))
    package, separator, version = spec[start:].partition("@")
    ref = DshPluginRef(spec[:start] + package, version if separator else None, profile)
    _validate_ref(ref)
    return ref


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_json(url: str, max_bytes: int, deadline: int) -> object:
    # No environment proxies, authentication handlers, .npmrc or profile files.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip"})
    until = monotonic() + deadline
    raw = bytearray()
    wire_bytes = 0
    with opener.open(request, timeout=_SOCKET_TIMEOUT) as stream:
        encoding = stream.headers.get("Content-Encoding", "identity").strip().lower()
        if encoding not in {"identity", "gzip"}:
            raise ValueError("Unsupported DSH metadata content encoding")
        gzip = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
        # read1 checks the elapsed limit even when a response trickles in.
        read = getattr(stream, "read1", stream.read)
        while True:
            if monotonic() >= until:
                raise TimeoutError("DSH metadata response timed out")
            block = read(min(64 * 1024, max_bytes + 1 - wire_bytes))
            if not block:
                break
            wire_bytes += len(block)
            if wire_bytes > max_bytes:
                raise ValueError("DSH metadata exceeds the size limit")
            try:
                raw.extend(gzip.decompress(block, max_bytes + 1 - len(raw)) if gzip else block)
            except zlib.error as exc:
                raise ValueError("Invalid gzip DSH metadata") from exc
            if len(raw) > max_bytes:
                raise ValueError("DSH metadata exceeds the size limit")
            if gzip and gzip.unused_data:
                raise ValueError("Unexpected bytes after gzip DSH metadata")
        if gzip and not gzip.eof:
            raise ValueError("Truncated gzip DSH metadata")
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except RecursionError as exc:
        raise ValueError("DSH metadata is too deeply nested") from exc


def _safe_package_path(path: object) -> bool:
    return (isinstance(path, str) and 0 < len(path) <= 256
            and not any(c in '\\:<>"|?*' or not c.isprintable() for c in path)
            and all(part and not part.endswith((" ", ".")) for part in path.split("/")))


def _manifest_identity(manifest: object) -> tuple[str, str, str]:
    if not isinstance(manifest, dict):
        raise ValueError("Invalid npm manifest")
    name, version = manifest.get("name"), manifest.get("version")
    if not _valid_package(name) or not _valid_version(version):
        raise ValueError("Invalid name or version in npm manifest")
    dsh = manifest.get("dsh")
    bundle = dsh.get("bundle") if isinstance(dsh, dict) else None
    patch = bundle.get("patch") if isinstance(bundle, dict) else None
    # DshBundleManifest requires a package-relative patch string, not a particular
    # extension. DSH's overlay loader parses it as YAML regardless of its filename.
    if not isinstance(patch, str) or not _safe_package_path(patch.removeprefix("./")):
        raise ValueError("npm manifest does not declare a valid dsh.bundle.patch")
    return name, version, patch


def fetch_npm_manifest(ref: DshPluginRef) -> dict:
    """Resolve one version using public npm metadata; never request dist.tarball."""
    _validate_ref(ref)  # Direct callers can construct a DshPluginRef without using the parser.
    name_segment = quote(ref.package_name, safe="")
    version_segment = quote(ref.version if ref.version is not None else "latest", safe="")
    url = f"{NPM_REGISTRY}/{name_segment}/{version_segment}"
    try:
        manifest = _fetch_json(url, _MAX_MANIFEST_BYTES, _MANIFEST_DEADLINE)
    except HTTPError:
        # HTTPError subclasses OSError. An explicit registry response is not a socket failure.
        raise
    except OSError:
        # Retry once on transient socket/read timeout to registry.npmjs.org.
        manifest = _fetch_json(url, _MAX_MANIFEST_BYTES, _MANIFEST_DEADLINE)
    _check_requested_manifest(ref, manifest)
    return manifest


def _check_requested_manifest(ref: DshPluginRef, manifest: object) -> tuple[str, str, str]:
    name, version, patch = _manifest_identity(manifest)
    if name != ref.package_name or (ref.version is not None and version != ref.version):
        raise ValueError("npm manifest identity does not match the requested package/version")
    return name, version, patch


def _declared_entry(manifest: dict, subpath: str) -> str:
    # Match the sidecar's explicit entry selection; no filesystem-based fallbacks.
    exports = manifest.get("exports")
    target = exports.get(subpath) if isinstance(exports, dict) else None
    if isinstance(target, dict):
        target = next((target[key] for key in ("default", "import", "browser", "node")
                       if isinstance(target.get(key), str)), None)
    if target is None and subpath == ".":
        target = manifest.get("main")
    if target is None:
        return ""
    if not isinstance(target, str) or not _safe_package_path(target.removeprefix("./")):
        raise ValueError(f"Invalid npm entry for {subpath}")
    return target.removeprefix("./")


def market_client_plan(version: str | None) -> dict:
    if version not in (None, '', MARKET_VERSION):
        raise ValueError(f'当前仅适配 {COMMUNITY_MARKET}@{MARKET_VERSION}')
    return {'package': COMMUNITY_MARKET, 'version': MARKET_VERSION, 'adapter': MARKET_ADAPTER,
            'host_entry': '', 'client_entry': 'lib/client.js', 'dependencies': [],
            'runtime_verified': False, 'compatibility': 'limited_adapter',
            'missing_capabilities': market_requirements(COMMUNITY_MARKET),
            'limitations': ['仅加载固定版本社区客户端，安装时核对归档与脚本摘要。',
                            '使用 Pix 目录及管理器，不运行上游 Node 服务、AI 代装或 npm 安装脚本。']}


def npm_preflight(ref: DshPluginRef, manifest: dict) -> dict:
    """Inspect declared metadata only. No archive, dependency resolution or runtime probes."""
    name, version, patch = _check_requested_manifest(ref, manifest)
    host = _declared_entry(manifest, ".")
    client = _declared_entry(manifest, "./client")
    dependencies = set()
    for field in ("dependencies", "optionalDependencies", "peerDependencies"):
        deps = manifest.get(field, {})
        if not isinstance(deps, dict) or not all(
            _valid_package(key) and isinstance(spec, str) and spec.strip() for key, spec in deps.items()
        ):
            raise ValueError(f"Invalid npm {field}")
        dependencies.update(deps)  # Never echo arbitrary dependency URLs or script bodies.
    limitations = ["仅检查 npm 声明，未验证入口文件或运行状态。"]
    if not host and not client:
        limitations.append("组合包：安装后才检查静态 insert、子包版本和服务依赖；不执行动态 YAML 表达式。")
    missing = market_requirements(name)
    if missing:
        limitations.append("Pix 当前缺少宿主能力：" + "、".join(missing))
    scripts = manifest.get("scripts", {})
    if isinstance(scripts, dict):
        hooks = [key for key in ("preinstall", "install", "postinstall", "prepare") if key in scripts]
        if hooks:
            limitations.append("声明了 npm 生命周期脚本：" + ", ".join(hooks))
    if manifest.get("deprecated"):
        limitations.append("此版本已被 npm 发布者标记为弃用。")
    return {"version": version, "bundle_patch": patch, "host_entry": host, "client_entry": client,
            "dependencies": sorted(dependencies), "missing_capabilities": missing,
            "runtime_verified": False, "compatibility": "needs_adaptation" if missing else "unverified",
            "limitations": limitations}


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(c if c.isprintable() else " " for c in value[:limit]).strip()


def _localized(value: object, limit: int) -> tuple[str, dict[str, str]]:
    if not isinstance(value, dict):
        return _text(value, limit), {}
    translations = {}
    for locale, label in value.items():
        if isinstance(locale, str) and len(locale) <= 35 and _LOCALE.fullmatch(locale):
            clean = _text(label, limit)
            if clean:
                translations[locale] = clean
    primary = translations.get("en") or translations.get("zh") or next(iter(translations.values()), "")
    return primary, translations


def _record(name: str, versions: list[dict], origin: str, *, title: object = None,
            description: object = None, author: object = None) -> dict:
    # The full, exact npm name (including scope) determines identity; remote IDs are ignored.
    leaf = name.rsplit("/", 1)[-1][:20].replace(".", "-")
    plugin_id = f"dsh-npm-{leaf}-{sha256(name.encode('ascii')).hexdigest()[:32]}"
    title_text, titles = _localized(title, 150)
    description_text, descriptions = _localized(description, 1000)
    author_name = _text(author, 100) or "npm community"
    return {
        "id": plugin_id, "name": name, "npm_name": name,
        "title": title_text or name, "description": description_text,
        "title_i18n": titles, "description_i18n": descriptions,
        "version": versions[0]["version"], "versions": versions, "source": {"type": "npm"},
        "source_type": "dsh-market", "category": "dsh", "dsh_origin": origin,
        "author_nickname": author_name, "author_ip": "", "author_tag": author_name,
        "installed": False, "enabled": False, "compatible_status": "needs_adaptation",
        "tags": [origin],
    }


def community_market_record(manifest: dict) -> dict:
    """Normalize a manifest returned by fetch_npm_manifest, without trusting executable fields."""
    name, version, patch = _manifest_identity(manifest)
    author = manifest.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    record = _record(name, [{"version": version, "source": {"type": "npm"}}], "npm-exact",
                     title=manifest.get("title"), description=manifest.get("description"), author=author)
    # Metadata for the caller's independent reviewed-package policy, not a claim we fetched the archive.
    dist = manifest.get("dist")
    integrity = dist.get("integrity") if isinstance(dist, dict) else None
    if isinstance(integrity, str) and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", integrity):
        record["dist_integrity"] = integrity
    record["dsh"] = {"bundle": {"patch": patch}}
    return record


def _index_versions(value: object) -> list[dict]:
    versions = []
    seen: set[str] = set()
    for item in value if isinstance(value, list) else ():
        if not isinstance(item, dict):
            continue
        version, source = item.get("version"), item.get("source")
        if (not _valid_version(version) or version in seen or not isinstance(source, dict)
                or source.get("type") != "npm"):
            continue
        entry = {"version": version, "source": {"type": "npm"}}
        if type(item.get("publishTimestamp")) is int and 0 <= item["publishTimestamp"] <= 253402300799:
            entry["publishTimestamp"] = item["publishTimestamp"]
        versions.append(entry)
        seen.add(version)
    return versions


def parse_dsh_index(document: object) -> list[dict]:
    """Normalize the complete format-1 discovery index before any caller filtering/pagination."""
    if (not isinstance(document, dict) or type(document.get("format")) is not int or document["format"] != 1
            or not isinstance(document.get("plugins"), list)):
        raise ValueError("Expected a DSH community format-1 index")
    records = []
    seen: set[str] = set()
    for item in document["plugins"]:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not _valid_package(name) or name in seen:
            continue
        versions = _index_versions(item.get("versions"))
        if not versions:
            continue
        record = _record(name, versions, "community-index",
                         title=item.get("title"), description=item.get("description"))
        metadata = item.get("metadata")
        if isinstance(metadata, dict):
            record["catalog_category"] = _text(metadata.get("category"), 64)
            for key in ("labels", "keywords"):
                values = metadata.get(key)
                if isinstance(values, list):
                    record[f"catalog_{key}"] = [value for value in (_text(x, 64) for x in values[:32]) if value]
        records.append(record)
        seen.add(name)
    return records


def fetch_dsh_community_index() -> list[dict]:
    """Fetch only the fixed public format-1 discovery index, not any file it advertises."""
    return parse_dsh_index(_fetch_json(DSH_COMMUNITY_INDEX, _MAX_INDEX_BYTES, _INDEX_DEADLINE))
