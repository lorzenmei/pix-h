# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Pix Web Host (100% Qt-free, bundles React web-ui/dist + esbuild.exe)."""
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata

_SPEC_ROOT = Path(SPECPATH)
sys.path.insert(0, str(_SPEC_ROOT / "src" / "core"))
from version import __version__

NAME = f"pix_web_V{__version__}"
# build_web.bat sets PIX_BUILD_ONEFILE=1 for the single-exe package.
_ONEFILE = str(os.environ.get("PIX_BUILD_ONEFILE") or "0").strip() == "1"

_DATAS = [
    (str(_SPEC_ROOT / "web-ui" / "dist"), "web-ui/dist"),
    (str(_SPEC_ROOT / "assets" / "extensions"), "assets/extensions"),
    (str(_SPEC_ROOT / "assets" / "web_plugins"), "assets/web_plugins"),
    (str(_SPEC_ROOT / "src" / "dsh_sidecar"), "src/dsh_sidecar"),
    (str(_SPEC_ROOT / "assets" / "skills"), "assets/skills"),
    (str(_SPEC_ROOT / "assets" / "phone"), "assets/phone"),
    (str(_SPEC_ROOT / "assets" / "mcp"), "assets/mcp"),
    (str(_SPEC_ROOT / "assets" / "uml"), "assets/uml"),
    (str(_SPEC_ROOT / "assets" / "pix.ico"), "assets"),
    # Base PNG for the Electron tray/taskbar unread badge (nativeImage resizes PNG cleanly; .ico does not).
    (str(_SPEC_ROOT / "assets" / "pix.png"), "assets"),
    (str(_SPEC_ROOT / "skills_catalog.json"), "."),
]

_DATAS += copy_metadata('semantic-version')

# Native Python MCP runs out of the deployed directory, not PyInstaller's PYZ.
# Ship only the core source closure needed by its media/ASR tool.
_DATAS.extend((str(_SPEC_ROOT / "src" / "core" / module), "src/core") for module in (
    "config_store.py", "model_capabilities.py", "request_coordinator.py", "media_executor.py",
    "provider_model_tasks.py", "audio_transcription.py",
))

_BINARIES = []
_ESBUILD = _SPEC_ROOT / "web-ui" / "node_modules" / "@esbuild" / "win32-x64" / "esbuild.exe"
if _ESBUILD.is_file():
    _BINARIES.append((str(_ESBUILD), "bin"))

# Bundle standalone ffmpeg.exe into bin/ so large MP4/audio compaction works offline on any Windows PC
_FFMPEG = _SPEC_ROOT / "assets" / "bin" / "ffmpeg.exe"
if not _FFMPEG.is_file():
    try:
        import imageio_ffmpeg, shutil as _shutil
        _src_ff = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if _src_ff.is_file():
            _FFMPEG.parent.mkdir(parents=True, exist_ok=True)
            _shutil.copy2(_src_ff, _FFMPEG)
    except Exception:
        pass
# Ship it gzipped (100 MB -> ~40 MB) and let the host expand it once into ~/.pi/pix/bin on
# first use; a raw ".exe" next to it (dev tree) is bundled as-is.
_FFMPEG_GZ = _SPEC_ROOT / "assets" / "bin" / "ffmpeg.exe.gz"
if _FFMPEG.is_file():
    import gzip as _gzip
    import shutil as _shutil2

    if not _FFMPEG_GZ.is_file() or _FFMPEG_GZ.stat().st_mtime < _FFMPEG.stat().st_mtime:
        _FFMPEG_GZ.parent.mkdir(parents=True, exist_ok=True)
        with _FFMPEG.open("rb") as _src, _FFMPEG_GZ.open("wb") as _dst:
            with _gzip.GzipFile(fileobj=_dst, mode="wb", compresslevel=9, mtime=0) as _gz:
                _shutil2.copyfileobj(_src, _gz, 1 << 20)
if _FFMPEG_GZ.is_file():
    _DATAS.append((str(_FFMPEG_GZ), "bin"))

a = Analysis(
    ["pix_web_main.py"],
    pathex=["src", "src/core", "src/plugins", "src/agents", "src/server", "assets/mcp"],
    binaries=_BINARIES,
    datas=_DATAS,
    hiddenimports=[
        "bootstrap_paths",
        "aiohttp", "aiohttp.web", "aiohttp.http_websocket", "yarl", "multidict", "aiosignal", "frozenlist",
        "config_store", "sessions_store", "memory_store", "model_capabilities", "pi_backend", "thinking_catalog",
        "request_coordinator", "media_executor", "provider_model_tasks", "audio_transcription",
        "pricing", "ext_store", "git_repository", "git_operations", "turn_changes", "i18n", "version",
        "uml_parser", "uml_svg", "mermaid_engine", "ide_opener", "codex_migrator", "algorithm_feedback", "changelog", "update_station",
        "plugin_bus", "plugin_runtime", "plugin_market", "plugin_inventory", "dsh_market_adapter",
        "dsh_compat", "dsh_market_discovery", "dsh_package_source", "dsh_auto_adapt",
        "dsh_bundle", "dsh_gateway", "dsh_agent", "yaml", "semantic_version", "dsh_plugin_command", "dsh_web_plugins", "dsh_wallpaper_fix", "dsh_sidecar",
        "subagent_manager", "superagent_core", "scheduled_tasks_store", "gameengines_helper",
        "pix_web_server", "web_routes_extra", "desktop_preferences",
        "native_routes", "worker_routes", "blueprint_routes", "blueprint_drafts", "blueprint_context", "blueprint_templates", "blueprint_schedule", "conversation_hub", "bridge_services",
        "advanced_routes", "advisor_routes", "migration", "migration_routes", "composer_models", "neural_flow_routes", "pix_features_routes", "slash_routes",
        "engine_routes", "attachment_routes", "composer_add_routes", "draft_routes", "dsh_adapt_routes", "turn_changes_routes", "workspace_routes", "extension_routes", "model_settings_routes", "prompt_attachments", "bridge_tunnel", "dsh_web_market", "certifi", "superagent_metrics", "worker_rpc", "run_guards", "builtin_plugins", "builtin_plugins_bridges", "scheduler_runtime", "scheduler_routes", "ssh_remote_store", "ssh_remote_exec", "ssh_routes",
        "phone_bridge", "feishu_bridge", "lark_oapi.ws.client", "websockets.legacy.client", "pywebpush", "py_vapid",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6", "PyQt5", "PyQt6", "PySide2", "shiboken6",
        # semantic_version uses importlib.metadata on our Python 3.11+ host.
        # Its legacy fallback would pull in pyi_rth_pkgres without setuptools' vendored jaraco.
        "pkg_resources", "setuptools",
        "tkinter", "Cython", "pandas", "matplotlib", "numpy", "scipy",
        "pygame", "OpenGL", "PIL", "fitz", "pymupdf", "docx", "pptx", "openpyxl", "reportlab",
        "IPython", "jedi", "zmq", "notebook", "lark_oapi.api", "lark_oapi.client", "lark_oapi.event.dispatcher_handler",
        # The bundled ffmpeg lives in bin/ (see _BINARIES below). PyInstaller would otherwise also
        # collect imageio_ffmpeg's own 101 MB copy of the same binary, doubling the payload; the
        # runtime lookup falls back to it only when bin/ffmpeg.exe is absent.
        "imageio_ffmpeg", "imageio",
    ],
    noarchive=False,
    optimize=0,
)

# Directory data collection also picks up local caches created by tests/compileall.
# Ship the MCP source files, not stale bytecode with developer-machine paths.
a.datas = [entry for entry in a.datas if "__pycache__" not in Path(entry[0]).parts]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries if _ONEFILE else [],
    a.datas if _ONEFILE else [],
    [],
    exclude_binaries=not _ONEFILE,
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=["assets/pix.ico"],
)

if not _ONEFILE:
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name=NAME,
    )
