# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Pix Web Host (100% Qt-free, bundles React web-ui/dist + esbuild.exe)."""
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata

_SPEC_ROOT = Path(SPECPATH)
sys.path.insert(0, str(_SPEC_ROOT / "src" / "core"))
from version import __version__
sys.path.insert(0, str(_SPEC_ROOT / "scripts"))
from community_notices import collect as collect_notices

NAME = f"pix_web_V{__version__}"
# build_web.bat sets PIX_BUILD_ONEFILE=1 for the single-exe package.
_ONEFILE = str(os.environ.get("PIX_BUILD_ONEFILE") or "0").strip() == "1"

_DATAS = [
    (str(_SPEC_ROOT / "web-ui" / "dist"), "web-ui/dist"),
    (str(_SPEC_ROOT / "src/core/Rebuild.ps1"), "src/core"),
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
_DATAS.extend(collect_notices(_SPEC_ROOT))

# Native Python MCP runs out of the deployed directory, not PyInstaller's PYZ.
# Include modules imported by the deployed scheduler and SSH scripts as well.
_DATAS.append((str(_SPEC_ROOT / 'src/agents/scheduled_tasks_store.py'), 'src/agents'))
_DATAS.extend((str(_SPEC_ROOT / "src" / "core" / module), "src/core") for module in (
    "config_store.py", "model_capabilities.py", "request_coordinator.py", "media_executor.py",
    "provider_model_tasks.py", "audio_transcription.py", "ssh_remote_store.py", "ssh_remote_exec.py",
))

_BINARIES = []
_ESBUILD = _SPEC_ROOT / "web-ui" / "node_modules" / "@esbuild" / "win32-x64" / "esbuild.exe"
if _ESBUILD.is_file():
    _BINARIES.append((str(_ESBUILD), "bin"))

# Community builds use FFmpeg from the user's PATH. Do not pick up existing
# assets/bin caches, even when upgrading from a build that populated them.
for name in ('LICENSE', 'LICENSE_CN.md', 'THIRD_PARTY_NOTICES.md'):
    _DATAS.append((str(_SPEC_ROOT / name), 'notices'))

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
        "pix_web_server", "web_routes_extra", "desktop_preferences", "session_management", "session_library",
        "native_routes", "worker_routes", "blueprint_routes", "blueprint_drafts", "blueprint_context", "blueprint_templates", "blueprint_schedule", "conversation_hub", "bridge_services",
        "advanced_routes", "advisor_routes", "migration", "migration_routes", "composer_models", "neural_flow_routes", "pix_features_routes", "slash_routes",
        "engine_routes", "attachment_routes", "composer_add_routes", "draft_routes", "dsh_adapt_routes", "turn_changes_routes", "workspace_routes", "extension_routes", "model_settings_routes", "prompt_attachments", "bridge_tunnel", "tunnel_providers", "tunnel_routing", "dsh_web_market", "certifi", "superagent_metrics", "worker_rpc", "run_guards", "builtin_plugins", "builtin_plugins_bridges", "scheduler_runtime", "scheduler_routes", "ssh_remote_store", "ssh_remote_exec", "ssh_routes",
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
        # Never freeze optional PDF renderers or standalone media tools.
        "pymupdf4llm", "pymupdf_layout", "mupdf",
        "imageio_ffmpeg", "imageio",
    ],
    noarchive=False,
    optimize=0,
)

# Directory data collection also picks up local caches created by tests/compileall.
# Ship the MCP source files, not stale bytecode with developer-machine paths.
a.datas = [entry for entry in a.datas if "__pycache__" not in Path(entry[0]).parts]

for dest, _, _ in a.datas + a.binaries:
    path = Path(dest.lower())
    if (path.name in {'ffmpeg.exe', 'ffmpeg.exe.gz', 'ffprobe.exe', 'ffprobe.exe.gz'}
            or path.name.startswith(('ffmpeg-win-', 'mupdfcpp', '_mupdf.'))
            or {'fitz', 'pymupdf', 'imageio_ffmpeg'}.intersection(path.parts)):
        raise ValueError(f'Unexpected optional dependency in community package: {dest}')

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
