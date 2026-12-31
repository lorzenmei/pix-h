"""Pix Web Host standalone entrypoint (browser mode & Electron sidecar)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
sys.path.insert(0, str(_ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402

setup_paths(_ROOT)


def main() -> int:
    parser = argparse.ArgumentParser(description="Pix Web Host (DSH-Aligned React UI)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3088)
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open browser")
    mcp = parser.add_mutually_exclusive_group()
    for service in ("artifacts", "scheduler", "computer-use", "ssh"):
        mcp.add_argument(f"--mcp-{service}", dest="mcp", action="store_const",
                         const=service, help=argparse.SUPPRESS)
    parser.add_argument("--check-startup", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--workstation", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.workstation:
        import workstation
        return workstation.main()

    if args.check_startup:
        # Exercise the frozen boot hooks and the normal host imports without listening
        # on a port, starting Pi or using the desktop user's plugin registry.
        import os
        import tempfile
        with tempfile.TemporaryDirectory(prefix="pix-host-check-") as tmp:
            os.environ.update(HOME=tmp, USERPROFILE=tmp, PIX_TEST_MODE="1", PIX_ALLOW_REAL_ENV="0",
                              PI_CODING_AGENT_DIR=str(Path(tmp) / "agent"))
            import pix_web_server
            import dsh_bundle
            import semantic_version
            dsh_bundle.parse_patch("- insert: [{id: demo, name: demo}]")
            if not semantic_version.NpmSpec("^1.0.0").match(semantic_version.Version("1.2.3")):
                raise RuntimeError("DSH version check failed")
            print(f"PIX_HOST_CHECK_OK semantic_version={semantic_version.__version__}", flush=True)
        return 0

    if args.mcp:
        # Keep imports explicit so PyInstaller includes each stdio entry point.
        if args.mcp == "scheduler":
            import scheduler_mcp_server as server
        elif args.mcp == "computer-use":
            import computer_use_mcp_server as server
        elif args.mcp == "ssh":
            import ssh_mcp_server as server
        else:
            import artifacts_mcp_server as server
        server.main()
        return 0

    import pix_web_server

    pix_web_server.run_web_server(
        host=args.host,
        port=args.port,
        open_browser=not args.no_open,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
