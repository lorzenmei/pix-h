"""Repair the known broken AI draft of dsh-shell-wallpaper without touching settings."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import config_store
import dsh_web_plugins
import ext_store

log = logging.getLogger(__name__)
PLUGIN_ID = "dsh-shell-wallpaper"
_UPSTREAM = {
    "npm": PLUGIN_ID,
    "version": "0.4.4",
    "integrity": "sha512-1V1IvnuNkPgtksNbgQkIPNIR89SGsrNq1OpIMXV+ZYisotER7n6U6kXz+uQ8EETBjQ6eALzJNBTSg2lJBidSSA==",
}
_LEGACY_SOURCE_SHA256 = "91db81ba69ce67bd8e063dc10ec4a1c9818cc1253ef77f0157049fe23e7a5659"
_LEGACY_BUNDLE_SHA256 = "d5cb6b0cf125556f8ed53dc5a0973168e537670943a5419e5b6d72e0f8b22039"
_LEGACY_REV = "d5cb6b0cf125"


def _read(path: Path, limit: int) -> bytes:
    if not ext_store._market_plain_path(path, directory=False):
        return b""
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    return data if len(data) <= limit else b""


def repair_shell_wallpaper(plugins_root: Path) -> bool:
    """Replace only the identified legacy source and bundle with the reviewed Pix port.

    A locally edited plugin or a different source/version is left untouched. The
    installed ID, enabled state, and separately stored settings are retained.
    """
    folder = plugins_root.absolute() / PLUGIN_ID
    manifest_path, source_path, bundle_path = (folder / name for name in ("manifest.json", "client.tsx", "compiled.mjs"))
    try:
        with ext_store._MARKET_ASSETS_LOCK:
            manifest_bytes = _read(manifest_path, 16 * 1024)
            if not manifest_bytes:
                return False
            manifest = ext_store._market_object(manifest_bytes)
            if (manifest.get("id") != PLUGIN_ID or manifest.get("adapted_from") != _UPSTREAM
                    or manifest.get("rev") != _LEGACY_REV or manifest.get("level") != 2
                    or manifest.get("builtin") is not False):
                return False
            old_source = _read(source_path, 32 * 1024)
            old_bundle = _read(bundle_path, 32 * 1024)
            if (hashlib.sha256(old_source.replace(b"\r\n", b"\n")).hexdigest() != _LEGACY_SOURCE_SHA256
                    or hashlib.sha256(old_bundle.replace(b"\r\n", b"\n")).hexdigest() != _LEGACY_BUNDLE_SHA256):
                return False
            backup = folder / ".pix-wallpaper-legacy.json"
            if ext_store._market_plain_path(backup, directory=False):
                return False
            source = Path(config_store.asset_path(f"web_plugins/{PLUGIN_ID}.tsx")).read_text(encoding="utf-8")
            audit = dsh_web_plugins.audit_tsx_plugin(manifest, source)
            if not audit["ok"]:
                log.warning("Could not compile Pix wallpaper replacement: %s", audit["errors"])
                return False
            compiled = audit["compiled_js"].encode("utf-8")
            rev = hashlib.sha256(compiled).hexdigest()[:12]
            updated = {**manifest, "version": "1.0.1", "rev": rev, "bundle_url": f"/plugins/{PLUGIN_ID}.mjs?rev={rev}"}
            legacy = {"manifest": manifest, "client_tsx": old_source.decode("utf-8"),
                      "compiled_js": old_bundle.decode("utf-8")}
            ext_store._market_commit([
                (backup, None, ext_store._market_json_bytes(legacy, indent=2)),
                (source_path, old_source, source.encode("utf-8")),
                (bundle_path, old_bundle, compiled),
                (manifest_path, manifest_bytes, ext_store._market_json_bytes(updated, indent=2)),
            ])
            return True
    except (OSError, ValueError):
        log.warning("Could not repair the installed wallpaper plugin", exc_info=True)
        return False


_PET_TARGET_VERSION = "1.2.0"


def repair_dsh_pet(plugins_root: Path) -> bool:
    """Upgrade legacy dsh-pet installs (static sidebar-only or v1.1 cartoon fish) to v1.2 anime chibi whale-maid."""
    asset = Path(config_store.asset_path("web_plugins/dsh-pet.tsx"))
    if not asset.is_file() or not plugins_root.is_dir():
        return False
    upgraded_any = False
    try:
        source = asset.read_text(encoding="utf-8")
    except OSError:
        return False
    for folder in sorted(plugins_root.iterdir()):
        if not folder.is_dir():
            continue
        manifest_path, source_path, bundle_path = (folder / name for name in ("manifest.json", "client.tsx", "compiled.mjs"))
        backup = folder / ".pix-pet-legacy.json"
        try:
            with ext_store._MARKET_ASSETS_LOCK:
                manifest_bytes = _read(manifest_path, 16 * 1024)
                if not manifest_bytes:
                    continue
                manifest = ext_store._market_object(manifest_bytes)
                adapted = manifest.get("adapted_from")
                if not isinstance(adapted, dict) or adapted.get("npm") != "dsh-pet" or manifest.get("builtin") is True:
                    continue
                slots = manifest.get("slots") if isinstance(manifest.get("slots"), list) else []
                old_source = _read(source_path, 128 * 1024)
                old_bundle = _read(bundle_path, 256 * 1024)
                if not old_source:
                    continue
                next_manifest = {
                    **manifest,
                    "version": _PET_TARGET_VERSION,
                    "description": "蓝色大肥鱼（Q版鲸娘女仆）动态桌宠 (DSH)：支持全窗口悬浮、拖拽抛掷碰撞反弹、自主巡游、戳摸互动、玩魔方、喂零食、打盹、右键快捷菜单与会话忙闲/钱包联动。",
                    "slots": ["shell.overlay", "sidebar.right.tab"],
                }
                audit = dsh_web_plugins.audit_tsx_plugin(next_manifest, source)
                if not audit["ok"]:
                    log.warning("Could not compile Pix dsh-pet replacement: %s", audit["errors"])
                    continue
                compiled = audit["compiled_js"].encode("utf-8")
                rev = hashlib.sha256(compiled).hexdigest()[:12]
                if manifest.get("version") == _PET_TARGET_VERSION and manifest.get("rev") == rev and "shell.overlay" in slots:
                    continue
                pid = str(manifest.get("id") or folder.name)
                next_manifest["rev"] = rev
                next_manifest["bundle_url"] = f"/plugins/{pid}.mjs?rev={rev}"
                ops: list[tuple[Path, bytes | None, bytes | None]] = []
                if not ext_store._market_plain_path(backup, directory=False):
                    legacy = {
                        "manifest": manifest,
                        "client_tsx": old_source.decode("utf-8", errors="replace"),
                        "compiled_js": old_bundle.decode("utf-8", errors="replace"),
                    }
                    ops.append((backup, None, ext_store._market_json_bytes(legacy, indent=2)))
                ops.extend([
                    (source_path, old_source, source.encode("utf-8")),
                    (bundle_path, old_bundle or None, compiled),
                    (manifest_path, manifest_bytes, ext_store._market_json_bytes(next_manifest, indent=2)),
                ])
                ext_store._market_commit(ops)
                upgraded_any = True
        except (OSError, ValueError):
            log.warning("Could not upgrade installed dsh-pet plugin in %s", folder, exc_info=True)
    return upgraded_any
