"""Portable Pix data migration: export a checked zip, restore it on another machine.

The package intentionally contains conversation history and Pix application data, but
never credentials. Both data roots are resolved at call time because PI_AGENT_DIR can
be overridden by the environment.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
import threading
import time
import zipfile

import config_store

FORMAT = "pix-migration"
FORMAT_VERSION = 1
MAX_ENTRIES = 200_000
MAX_UNCOMPRESSED = 8 * 1024 * 1024 * 1024
MAX_UPLOAD = 4 * 1024 * 1024 * 1024
_LOCK = threading.Lock()
CHECKPOINT_PREFIX = "pix/turn_changes"


class ExportLimitError(ValueError):
    """The selected data would exceed the migration import limits."""

EXCLUDED = [
    "API Keys / auth.json",
    "models.json（可能包含接入密钥）",
    "settings.json（可能包含 env 密钥与机器路径）",
    "SSH 主机密钥（Windows DPAPI 绑定当前电脑）",
    "插件包、扩展可执行代码、缓存、日志、剪贴板附件",
    "回合检查点（文件快照）",
]


def _version() -> str:
    try:
        from version import __version__
        return str(__version__)
    except Exception:
        return ""


def scope_items() -> list[tuple[str, Path, str]]:
    """(archive prefix, source path, human label), resolved for the current data roots."""
    agent = Path(config_store.PI_AGENT_DIR)
    pix = Path(config_store.PIX_DIR)
    return [
        ("agent/sessions", agent / "sessions", "历史对话"),
        ("agent/skills", agent / "skills", "用户技能"),
        ("agent/prompts", agent / "prompts", "提示词模板"),
        ("pix/config.json", pix / "config.json", "Pix 配置与工程列表"),
        ("pix/drafts.json", pix / "drafts.json", "未发送草稿"),
        ("pix/scheduled_tasks.json", pix / "scheduled_tasks.json", "定时任务"),
        ("pix/memory.db", pix / "memory.db", "工程记忆"),
        ("pix/knowledge", pix / "knowledge", "旧知识库备份"),
        ("pix/algorithm_feedback.db", pix / "algorithm_feedback.db", "算法反馈"),
        ("pix/subagent", pix / "subagent", "子智能体记录"),
        (CHECKPOINT_PREFIX, pix / "turn_changes", "回合检查点"),
    ]


def _walk_files(root: Path):
    def is_junction(info):
        return getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)

    try:
        info = root.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISREG(info.st_mode):
        yield root, info.st_size
        return
    if not stat.S_ISDIR(info.st_mode) or is_junction(info):
        return
    folders = [root]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # transient files may disappear while Pix is running
                    if stat.S_ISREG(info.st_mode):
                        yield Path(entry.path), info.st_size
                    elif stat.S_ISDIR(info.st_mode) and not is_junction(info):
                        folders.append(entry.path)
        except FileNotFoundError:
            continue


def _inventory(scope) -> list[dict]:
    items = []
    for prefix, source, label in scope:
        count = size = 0
        for _, length in _walk_files(source):
            count += 1
            size += length
        if count:
            items.append({"prefix": prefix, "label": label, "files": count, "bytes": size})
    return items


def _export_scope() -> list[tuple[str, Path, str]]:
    # The restore allowlist still recognizes checkpoint data from older packages.
    return [row for row in scope_items() if row[0] != CHECKPOINT_PREFIX]


def inspect() -> dict:
    items = _inventory(_export_scope())
    return {
        "format": FORMAT,
        "formatVersion": FORMAT_VERSION,
        "version": _version(),
        "items": items,
        "files": sum(item["files"] for item in items),
        "bytes": sum(item["bytes"] for item in items),
        "limits": {"files": MAX_ENTRIES - 2, "bytes": MAX_UNCOMPRESSED},
        "excluded": EXCLUDED,
    }


_SENSITIVE_CONFIG_KEYS = {
    "apikey", "api_key", "app_secret", "client_secret", "access_token", "refresh_token",
    "id_token", "cpolar_authtoken", "phone_bridge_token", "private_key", "secret_key",
    "password", "passwd", "token", "secret", "accesstoken", "refreshtoken", "idtoken",
    "clientsecret", "privatekey", "secretkey",
}


def _sanitize_config(value):
    if isinstance(value, dict):
        return {key: _sanitize_config(item) for key, item in value.items()
                if str(key).lower() not in _SENSITIVE_CONFIG_KEYS}
    if isinstance(value, list):
        return [_sanitize_config(item) for item in value]
    return value


def _sanitized_config_bytes(path: Path) -> bytes:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        value = {}
    return json.dumps(_sanitize_config(value), ensure_ascii=False, indent=2).encode("utf-8")


def _cleanup_exports(directory: Path, keep: int = 5) -> None:
    try:
        files = sorted(directory.glob("pix-migration-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def _check_export_limits(count: int, size: int) -> None:
    if count > MAX_ENTRIES - 2:
        raise ExportLimitError(f"迁移包文件数超过导入上限（{MAX_ENTRIES - 2:,} 个数据文件）")
    if size > MAX_UNCOMPRESSED:
        raise ExportLimitError(f"迁移数据超过导入上限（解压后 {MAX_UNCOMPRESSED / 1024**3:g} GiB）")


def _write_export(temp: Path, scope) -> None:
    entries: list[dict] = []
    included: list[str] = []
    total = 0
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for prefix, source, label in scope:
            count_before = len(entries)
            for path, _ in _walk_files(source):
                _check_export_limits(len(entries) + 1, total)
                arc = f"data/{prefix}" + (f"/{path.relative_to(source).as_posix()}" if path != source else "")
                digest = hashlib.sha256()
                size = 0
                if prefix == "pix/config.json":
                    data = _sanitized_config_bytes(path)
                    size = len(data)
                    _check_export_limits(len(entries) + 1, total + size)
                    zf.writestr(arc, data)
                    digest.update(data)
                else:
                    # The streamed size isn't known to zipfile up front; use ZIP64 even
                    # for a single large file. Hash exactly the bytes written to the ZIP.
                    with path.open("rb") as src, zf.open(arc, "w", force_zip64=True) as out:
                        for chunk in iter(lambda: src.read(1024 * 1024), b""):
                            size += len(chunk)
                            _check_export_limits(len(entries) + 1, total + size)
                            digest.update(chunk)
                            out.write(chunk)
                total += size
                entries.append({"path": arc, "size": size, "sha256": digest.hexdigest()})
            if len(entries) > count_before:
                included.append(f"{label}: {prefix}")
        manifest = {
            "format": FORMAT,
            "formatVersion": FORMAT_VERSION,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "pixVersion": _version(),
            "included": included,
            "excluded": EXCLUDED,
            "counts": {"files": len(entries), "bytes": total},
            "files": entries,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("README.txt", _readme(manifest))
        _check_export_limits(len(entries), sum(info.file_size for info in zf.infolist()))


def export_zip(dest: Path | None = None) -> Path:
    """Publish a complete ZIP only after checking the destination's import limits."""
    default_dest = dest is None
    if dest is None:
        directory = Path(config_store.PIX_DIR) / "migration_exports"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        dest = directory / f"pix-migration-{stamp}.zip"
    dest = Path(dest)
    scope = _export_scope()
    with _LOCK:
        summary = _inventory(scope)
        _check_export_limits(sum(item["files"] for item in summary), sum(item["bytes"] for item in summary))
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".pix-migration-", suffix=".part")
        os.close(fd)
        temp = Path(tmp_name)
        try:
            _write_export(temp, scope)
            if temp.stat().st_size > MAX_UPLOAD:
                raise ExportLimitError(f"迁移包超过导入上限（ZIP 文件 {MAX_UPLOAD / 1024**3:g} GiB）")
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
        if default_dest:
            _cleanup_exports(dest.parent)
    return dest


def _readme(manifest: dict) -> str:
    return (
        "Pix 本地数据迁移包\n"
        f"版本: {manifest.get('pixVersion') or 'unknown'}\n"
        f"创建时间: {manifest.get('createdAt')}\n\n"
        "在另一台电脑上打开 Pix → 帮助 → 打包 / 迁移本地数据 → 导入本文件。\n"
        "导入前会先备份当前数据；默认合并，不覆盖已有对话。\n\n"
        "本包不包含回合检查点（用于查看工程文件变更和撤销的快照）。\n"
        "本包也不包含 API Key、auth.json、models.json、settings.json、SSH 密钥、插件代码或缓存。\n"
        "config.json 中的 token / secret 字段已移除。\n"
        "导入后请在电脑 B 重新登录 / 配置模型，并按需重新添加工程目录。\n"
        "本包包含对话内容与本地数据，请妥善保管。\n"
    )


def _is_file_prefix(prefix: str) -> bool:
    return prefix.endswith((".json", ".db"))


def _target_for(arc: str) -> Path | None:
    for prefix, source, _label in scope_items():
        exact = f"data/{prefix}"
        if _is_file_prefix(prefix) and arc == exact:
            return source
        if arc.startswith(exact + "/"):
            relative = arc[len(exact) + 1:]
            if relative:
                return source / relative
    return None


def _safe_relative(arc: str) -> PurePosixPath:
    path = PurePosixPath(arc)
    if path.is_absolute() or ".." in path.parts or not arc.startswith("data/"):
        raise ValueError("迁移包包含不安全的文件路径")
    return path


def _check_target(target: Path) -> None:
    for _prefix, source, _label in scope_items():
        base = source.parent if _is_file_prefix(_prefix) else source
        try:
            target.resolve().relative_to(base.resolve())
            return
        except (OSError, ValueError):
            continue
    raise ValueError("迁移包包含越界路径")


def _backup_target(target: Path, backup_root: Path) -> None:
    if not target.exists():
        return
    roots = [("agent", Path(config_store.PI_AGENT_DIR)), ("pix", Path(config_store.PIX_DIR))]
    relative = None
    for name, root in roots:
        try:
            relative = Path(name) / target.resolve().relative_to(root.resolve())
            break
        except (OSError, ValueError):
            continue
    if relative is None:
        raise ValueError("无法备份目标路径")
    destination = backup_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        shutil.copytree(target, destination, symlinks=False)
    else:
        shutil.copy2(target, destination)


def _invalidate_caches() -> None:
    try:
        config_store._PIX_CFG_CACHE = None  # noqa: SLF001
    except Exception:
        pass
    try:
        Path(config_store.PIX_DIR, "sessions_meta_cache.json").unlink(missing_ok=True)
    except OSError:
        pass
    try:
        import sessions_store
        sessions_store._MEM_CACHE = None  # noqa: SLF001
        sessions_store._FULL_MSGS_CACHE.clear()  # noqa: SLF001
    except Exception:
        pass
    try:
        import memory_store
        memory_store._SCHEMA_READY.clear()  # noqa: SLF001
        memory_store._PEER_TAIL_CACHE.clear()  # noqa: SLF001
    except Exception:
        pass


def import_zip(zip_path: Path, mode: str = "merge") -> dict:
    """Validate and merge/replace a package. Current data is backed up first."""
    if mode not in ("merge", "replace"):
        raise ValueError("mode 必须是 merge 或 replace")
    zip_path = Path(zip_path)
    if not zip_path.is_file() or zip_path.stat().st_size > MAX_UPLOAD:
        raise ValueError("迁移包不存在或过大")
    backup_dir = Path(config_store.PIX_DIR) / "migration_backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    with _LOCK, zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ValueError("迁移包文件数量过多")
        if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED:
            raise ValueError("迁移包解压后过大")
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError("迁移包缺少有效的 manifest.json") from exc
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise ValueError("不是 Pix 迁移包")
        if manifest.get("formatVersion") != FORMAT_VERSION:
            raise ValueError("迁移包版本不受支持")
        files = manifest.get("files")
        if not isinstance(files, list):
            raise ValueError("迁移包文件清单无效")
        planned: list[tuple[str, Path, int, str]] = []
        seen: set[str] = set()
        for item in files:
            if not isinstance(item, dict):
                raise ValueError("迁移包文件清单无效")
            arc = str(item.get("path") or "")
            _safe_relative(arc)
            if arc in seen:
                raise ValueError("迁移包文件清单重复")
            seen.add(arc)
            target = _target_for(arc)
            if target is None:
                raise ValueError(f"迁移包包含未知路径: {arc}")
            _check_target(target)
            try:
                size = int(item.get("size"))
            except (TypeError, ValueError) as exc:
                raise ValueError("迁移包文件大小无效") from exc
            digest = str(item.get("sha256") or "")
            if size < 0 or len(digest) != 64:
                raise ValueError("迁移包文件校验信息无效")
            planned.append((arc, target, size, digest))

        with tempfile.TemporaryDirectory(prefix="pix-migration-", dir=Path(config_store.PIX_DIR)) as temp:
            staging = Path(temp)
            for arc, target, size, digest in planned:
                try:
                    info = zf.getinfo(arc)
                except KeyError as exc:
                    raise ValueError(f"迁移包缺少文件: {arc}") from exc
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise ValueError("迁移包不能包含符号链接")
                staged = staging / arc
                staged.parent.mkdir(parents=True, exist_ok=True)
                hasher = hashlib.sha256()
                written = 0
                with zf.open(info) as src, staged.open("wb") as out:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        written += len(chunk)
                        if written > size:
                            raise ValueError("迁移包文件大小校验失败")
                        hasher.update(chunk)
                        out.write(chunk)
                if written != size or hasher.hexdigest() != digest:
                    raise ValueError(f"迁移包文件校验失败: {arc}")

            included_prefixes: set[str] = set()
            for arc, _target, _size, _digest in planned:
                for prefix, _source, _label in scope_items():
                    exact = f"data/{prefix}"
                    if arc == exact or arc.startswith(exact + "/"):
                        included_prefixes.add(prefix)
                        break
            if mode == "replace":
                # Replace only categories actually present in this package. A package
                # without a knowledge base must not delete the target machine's knowledge.
                for prefix, source, _label in scope_items():
                    if prefix in included_prefixes and source.exists():
                        _backup_target(source, backup_dir)
                        if source.is_dir():
                            shutil.rmtree(source)
                        else:
                            source.unlink()
            imported = skipped = 0
            for arc, target, _size, _digest in planned:
                if mode == "merge" and target.exists():
                    _backup_target(target, backup_dir)
                    skipped += 1
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(staging / arc, target)
                imported += 1
    _invalidate_caches()
    return {
        "ok": True,
        "mode": mode,
        "imported": imported,
        "skipped": skipped,
        "backupDir": str(backup_dir) if backup_dir.exists() else "",
        "manifest": {
            "createdAt": manifest.get("createdAt"),
            "pixVersion": manifest.get("pixVersion"),
            "included": manifest.get("included", []),
            "excluded": manifest.get("excluded", []),
        },
    }
