"""游戏引擎探测/配置助手: main_window 注册流程与 MCP server 共用的探测逻辑。

实现移自 assets/mcp/gameengines_mcp_server.py 的纯函数, 供主窗口直接 import
(MCP server 以独立解释器运行, 不能被 UI 进程导入)。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_ENV = "PIX_GAME_TOOLS"
CONFIG_REL = Path("~/.pi/pix/mcp/game_tools.json")

_DEFAULT_UNITY_PATHS = [r"C:\Program Files\Unity\Hub\Editor"]
_DEFAULT_UE_PATHS = [
    r"C:\Program Files\Epic Games",
    r"D:\Program Files\Epic Games",
]


def load_tools() -> dict:
    p = Path(os.environ.get(CONFIG_ENV, str(CONFIG_REL.expanduser())))
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data.get("tools") or {}
    except (OSError, ValueError):
        pass
    return {}


def save_tools(tools: dict) -> None:
    p = Path(os.environ.get(CONFIG_ENV, str(CONFIG_REL.expanduser()))).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"tools": tools}, ensure_ascii=False, indent=2), encoding="utf-8")


def detect_unity() -> dict:
    info: dict = {"configured": "", "editors": []}
    cfg = str(load_tools().get("unity") or "")
    if cfg and Path(cfg).exists():
        info["configured"] = cfg
    for root in _DEFAULT_UNITY_PATHS:
        rp = Path(root)
        if not rp.is_dir():
            continue
        for ed in sorted(rp.glob("*/Editor/Unity.exe")):
            info["editors"].append({"version": ed.parent.parent.name, "exe": str(ed)})
    if cfg and not any(e["exe"] == cfg for e in info["editors"]) and Path(cfg).exists():
        info["editors"].append({"version": "(自定义)", "exe": cfg})
    return info


def detect_ue() -> dict:
    info: dict = {"configured": "", "editors": []}
    cfg = str(load_tools().get("ue_editor") or "")
    if cfg and Path(cfg).exists():
        info["configured"] = cfg
    for root in _DEFAULT_UE_PATHS:
        rp = Path(root)
        if not rp.is_dir():
            continue
        for ed in sorted(rp.glob("UE_*/Engine/Binaries/Win64/UnrealEditor.exe")):
            ver = ed.parts[ed.parts.index(rp.name)] if rp.name in ed.parts else ""
            # 版本号取 UE_5.8 目录名(5.8 起 parent.parent.parent 是 "Engine")
            for part in ed.parts:
                if part.upper().startswith("UE_"):
                    ver = part
                    break
            info["editors"].append({"version": ver, "exe": str(ed)})
    if cfg and not any(e["exe"] == cfg for e in info["editors"]) and Path(cfg).exists():
        info["editors"].append({"version": "(自定义)", "exe": cfg})
    return info


def list_unity_projects() -> list[dict]:
    out: list[dict] = []
    appdata = os.path.expandvars(r"%APPDATA%\UnityHub")
    for name in ("secondaryInstallPath.json", "editors-v2.json"):
        p = Path(appdata) / name
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict) and v.get("lastOpened"):
                    out.append({"path": k, "last_opened": v.get("lastOpened")})
    seen: set[str] = set()
    uniq = []
    for it in sorted(out, key=lambda x: str(x.get("last_opened")), reverse=True):
        pp = str(it["path"])
        if pp in seen:
            continue
        seen.add(pp)
        proj = Path(pp)
        if (proj / "Assets").is_dir():
            uniq.append({"path": str(proj), "name": proj.name})
    return uniq[:20]
