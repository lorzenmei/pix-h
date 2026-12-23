"""Single source of truth for Pix backend module search paths.

Keeps domain subpackages (`src/core`, `src/plugins`, `src/agents`, `src/server`,
`assets/mcp`) cleanly organized while allowing concise domain imports everywhere.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
SUBDIRS = (
    "src",
    "src/core",
    "src/plugins",
    "src/agents",
    "src/server",
    "assets/mcp",
)


def setup_paths(root: Path | None = None) -> Path:
    base = root or ROOT
    for sub in SUBDIRS:
        p = base / sub
        if p.is_dir():
            s = str(p)
            if s not in sys.path:
                sys.path.insert(0, s)
    return base
