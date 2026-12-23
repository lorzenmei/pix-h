"""Pix unified entrypoint (100% Qt-free: Web Browser & Electron Desktop).

Usage:
  python main.py                 Launch Electron Desktop (or browser Web UI if Electron is not installed)
  python main.py --web           Start Web Host and open in default browser (http://127.0.0.1:3088)
  python main.py --web --port N  Custom Web Host port
  python main.py plugin ...      DSH-compatible plugin CLI
  python main.py --selfcheck-imports  Verify runtime dependencies, skills, sandbox & esbuild
"""
from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

from src.bootstrap_paths import setup_paths

_ROOT = Path(__file__).resolve().parent
setup_paths(_ROOT)


def _import_web_server():
    try:
        return importlib.import_module("pix_web_server")
    except ModuleNotFoundError as exc:
        venv_py = _ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if os.environ.get("PIX_VENV_REEXEC") != "1" and venv_py.is_file():
            env = {**os.environ, "PIX_VENV_REEXEC": "1"}
            proc = subprocess.Popen([str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
            try:
                raise SystemExit(proc.wait())
            except KeyboardInterrupt:
                proc.terminate()
                raise SystemExit(proc.wait()) from None
            finally:
                if proc.poll() is None:
                    proc.terminate()
        raise


def _dispatch_headless_cli() -> bool:
    if len(sys.argv) < 2:
        return False
    flag = sys.argv[1]
    if flag == "--selfcheck-imports":
        config_store = importlib.import_module("config_store")
        dsh_web_plugins = importlib.import_module("dsh_web_plugins")
        plugin_runtime = importlib.import_module("plugin_runtime")

        mods = [
            "aiohttp", "config_store", "sessions_store", "memory_store", "pi_backend",
            "model_capabilities", "pricing", "ext_store", "uml_parser", "uml_svg", "mermaid_engine", "ide_opener",
            "codex_migrator", "algorithm_feedback", "changelog", "update_station",
            "plugin_bus", "plugin_runtime", "plugin_market", "dsh_compat",
            "dsh_market_discovery", "dsh_package_source", "dsh_web_plugins", "dsh_sidecar",
            "subagent_manager", "superagent_core", "pix_web_server",
            "slash_routes", "pix_features_routes", "ssh_remote_store", "ssh_remote_exec", "ssh_routes",
            "skill_import",
        ]
        lines: list[str] = []
        bad = 0
        for m in mods:
            try:
                importlib.import_module(m)
                lines.append(f"{m}: OK")
            except Exception as exc:  # noqa: BLE001
                bad += 1
                lines.append(f"{m}: FAIL {type(exc).__name__}: {exc}")
        for name, ok in plugin_runtime.portability_report().items():
            if not ok:
                bad += 1
            lines.append(f"skill:{name}: {'OK' if ok else 'MISSING'}")
        sandbox_ok = Path(config_store.asset_path("mcp/sandbox_runner.py")).is_file()
        if not sandbox_ok:
            bad += 1
        lines.append(f"sandbox_runner: {'OK' if sandbox_ok else 'MISSING'}")
        esbuild_ok = dsh_web_plugins._find_esbuild() is not None
        lines.append(f"esbuild: {'OK' if esbuild_ok else 'NOT FOUND (run npm install in web-ui/)'}")
        model_capabilities = importlib.import_module("model_capabilities")
        ffmpeg_bin = model_capabilities._find_ffmpeg_bin("ffmpeg")
        lines.append(f"ffmpeg: {'OK (' + ffmpeg_bin + ')' if ffmpeg_bin else 'OPTIONAL (install FFmpeg on PATH for media conversion)'}")
        lines.append("SELFCHECK: " + ("PASS" if bad == 0 else f"{bad} FAILED"))
        print("\n".join(lines))
        return True

    mcp_map = {
        "--mcp-scheduler": "scheduler_mcp_server",
        "--mcp-computer-use": "computer_use_mcp_server",
        "--mcp-artifacts": "artifacts_mcp_server",
        "--mcp-subagent": "subagent_mcp_server",
        "--mcp-superagent": "superagent_mcp_server",
        "--mcp-ssh": "ssh_mcp_server",
    }
    if flag in mcp_map:
        mod = importlib.import_module(mcp_map[flag])
        mod.main()
        return True

    if flag == "--run-py" and len(sys.argv) >= 3:
        target = Path(sys.argv[2]).resolve()
        sys.argv = [str(target), *sys.argv[3:]]
        ns = {"__name__": "__main__", "__file__": str(target)}
        exec(compile(target.read_text(encoding="utf-8"), str(target), "exec"), ns)
        return True

    if flag == "--web":
        pix_web_server = _import_web_server()

        port = 3088
        open_browser = "--no-open" not in sys.argv[2:]
        if "--port" in sys.argv[2:]:
            idx = sys.argv.index("--port")
            if idx + 1 < len(sys.argv):
                port = int(sys.argv[idx + 1])
        pix_web_server.run_web_server(port=port, open_browser=open_browser)
        return True

    return False


def _launch_default() -> int:
    version_mod = importlib.import_module("version")
    portable_exe = _ROOT / version_mod.ELECTRON_EXE_NAME
    if portable_exe.is_file():
        return subprocess.call([str(portable_exe)])

    # Fall back to the unpacked/development Electron shell, then the browser.
    unpacked = _ROOT / "dist_electron" / "win-unpacked"
    for filename in ("Pix-H.exe", "Pix.exe"):
        unpacked_exe = unpacked / filename
        if unpacked_exe.is_file():
            return subprocess.call([str(unpacked_exe)])
    electron_dir = _ROOT / "desktop-electron"
    electron_exe = electron_dir / "node_modules" / "electron" / "dist" / "electron.exe"
    if electron_exe.is_file():
        return subprocess.call([str(electron_exe), str(electron_dir)])
    pix_web_server = _import_web_server()
    pix_web_server.run_web_server(port=3088, open_browser=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["plugin"]:
        dsh_plugin_command = importlib.import_module("dsh_plugin_command")
        raise SystemExit(dsh_plugin_command.run_plugin_command(sys.argv[1:]))
    if _dispatch_headless_cli():
        raise SystemExit(0)
    raise SystemExit(_launch_default())
