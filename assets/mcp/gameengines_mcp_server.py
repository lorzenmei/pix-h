#!/usr/bin/env python3
"""pix Game Engines MCP server (stdio, JSON-RPC 2.0, 纯标准库, 零第三方依赖)。

Unity / Unreal Engine 接入框架 — 软件路径经 ~/.pi/pix/mcp/game_tools.json 配置:
{
  "tools": {
    "unity":       "C:\\Program Files\\Unity\\Hub\\Editor\\2022.3.62f3c1\\Editor\\Unity.exe",
    "unity_hub":   "C:\\Program Files\\Unity\\Hub\\Unity Hub.exe",
    "ue_editor":   "C:\\Program Files\\Epic Games\\UE_5.4\\Engine\\Binaries\\Win64\\UnrealEditor.exe",
    "ue_build":    "C:\\Program Files\\Epic Games\\UE_5.4\\Engine\\Build\\BatchFiles\\Build.bat"
  }
}
未配置的软件自动跳过; 环境变量 PIX_GAME_TOOLS 可覆盖配置文件路径。

工具:
- game_check_env   环境自检: Unity/UE 路径/版本/可用性 + 常见安装位置自动探测
- unity_batch      Unity 无头批处理: -batchmode -executeMethod <静态方法>
                   (创建工程/跑 Editor 脚本/构建/导出 AssetBundle 等)
- unity_projects   列出 Unity Hub 最近项目 (%APPDATA%/UnityHub/secondaryInstallPath.json 等)
- ue_python        UE5 远程 Python: 向正在运行的 UnrealEditor 实例 (需启用
                   "Python 远程执行" 插件, 默认端口 55557) 发送 Python 代码
- ue_cmdlet        UE5 命令行: UnrealEditor-Cmd <uproject> -run=<cmdlet> (无头)
- game_scaffold    生成工程脚手架: Unity Editor 脚本模板 / UE5 Python 自动化示例
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------- 配置

CONFIG_ENV = "PIX_GAME_TOOLS"
CONFIG_REL = Path("~/.pi/pix/mcp/game_tools.json")

_DEFAULT_UNITY_PATHS = [
    r"C:\Program Files\Unity\Hub\Editor",
]
_DEFAULT_UE_PATHS = [
    r"C:\Program Files\Epic Games",
    r"D:\Program Files\Epic Games",
    r"C:\Program Files\IDM Computer Solutions",  # 常见误装位置, 探测真实 UnrealEditor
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


def _run(cmd: list, timeout: int = 600, cwd: str | None = None) -> tuple[int, str]:
    """执行并收集 stdout+stderr (文本, 截断)。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           cwd=cwd, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (r.stdout or "") + (("\n[stderr] " + r.stderr) if r.stderr else "")
        return r.returncode, out[-8000:]
    except subprocess.TimeoutExpired:
        return -1, f"超时 ({timeout}s)"
    except OSError as e:
        return -1, str(e)


# ---------------------------------------------------------------- 探测

def detect_unity() -> dict:
    """扫描 Unity Hub 编辑器目录与配置的路径。"""
    info: dict = {"configured": "", "editors": []}
    tools = load_tools()
    cfg = str(tools.get("unity") or "")
    if cfg and Path(cfg).exists():
        info["configured"] = cfg
    roots = set(_DEFAULT_UNITY_PATHS)
    hub = str(tools.get("unity_hub") or "")
    if hub:
        roots.add(str(Path(hub).parent.parent))  # Hub/Editor 上一级
    for root in roots:
        rp = Path(root)
        if not rp.is_dir():
            continue
        for ed in sorted(rp.glob("*/Editor/Unity.exe")):
            ver = ed.parent.parent.name
            info["editors"].append({"version": ver, "exe": str(ed)})
    if cfg and not any(e["exe"] == cfg for e in info["editors"]) and Path(cfg).exists():
        info["editors"].append({"version": "(自定义)", "exe": cfg})
    return info


def detect_ue() -> dict:
    """扫描 UnrealEditor.exe: 配置路径 → 常见根目录两层 glob。"""
    info: dict = {"configured": "", "editors": []}
    tools = load_tools()
    cfg = str(tools.get("ue_editor") or "")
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


# ---------------------------------------------------------------- Unity

def unity_batch(exe: str, project: str, method: str, extra_args: list[str] | None = None,
                timeout: int = 1800) -> tuple[int, str]:
    """Unity 无头批处理。method 形如 'MyNamespace.MyEditorClass.MyStaticMethod'。

    常用: -buildTarget StandaloneWindows64 / -quit / -logFile <path>
    """
    project = str(Path(project).resolve())
    if not (Path(project) / "Assets").is_dir():
        return 1, f"不是 Unity 工程 (缺 Assets/): {project}"
    args = [exe, "-batchmode", "-nographics", "-executeMethod", method,
            "-projectPath", project, "-logFile", "-"]
    args += list(extra_args or [])
    return _run(args, timeout=timeout, cwd=project)


def list_unity_projects() -> list[dict]:
    """从 Unity Hub 配置枚举最近工程。"""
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
                elif isinstance(v, (int, float)):
                    out.append({"path": k, "last_opened": v})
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


# ---------------------------------------------------------------- UE5

def ue_python_send(code: str, host: str = "127.0.0.1", port: int = 55557,
                   timeout: float = 30.0) -> tuple[int, str]:
    """向运行中的 UnrealEditor 发送 Python (需引擎内启用 Remote Execution 插件)。

    协议: multiline 命令 JSON + 等待 result。引擎侧设置:
    项目设置 → Python → Remote Execution = On (Multicast Group 绑定本机网卡)。
    """
    payload = {"type": "multiline", "content": code}
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        return 1, (f"无法连接 UE 远程执行 ({host}:{port}): {e}\n"
                   "请确认 UnrealEditor 已打开且: 项目设置 → Python → Remote Execution 已启用\n"
                   "并在 Engine/Config 或项目 Config/DefaultEngine.ini 设置:\n"
                   "  [/Script/PythonScriptPlugin.PythonScriptPluginSettings]\n"
                   "  bRemoteExecution=True")
    try:
        s.settimeout(timeout)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks: list[str] = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                s.settimeout(min(2.0, max(0.1, deadline - time.time())))
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data.decode("utf-8", "replace"))
                text = "".join(chunks)
                if '"result"' in text or '"status"' in text:
                    break
            except socket.timeout:
                break
        return 0, ("".join(chunks) or "(无返回)")[-8000:]
    finally:
        s.close()


def ue_cmdlet(ue_cmd: str, uproject: str, runlet: str, extra: list[str] | None = None,
              timeout: int = 1800) -> tuple[int, str]:
    """UnrealEditor-Cmd <uproject> -run=<cmdlet> 无头执行 (如 DumpAssetRegistry)。"""
    if not str(uproject).endswith(".uproject") or not Path(uproject).exists():
        return 1, f"不是 .uproject: {uproject}"
    args = [ue_cmd, str(Path(uproject).resolve()), f"-run={runlet}",
            "-unattended", "-nopause", "-nosplash"] + list(extra or [])
    return _run(args, timeout=timeout)


# ---------------------------------------------------------------- 脚手架

UNITY_EDITOR_SCRIPT = '''using UnityEngine;
using UnityEditor;

public static class PixBatch
{
    public static void Hello()
    {
        Debug.Log("[pix] unity_batch OK, Unity " + Application.unityVersion);
    }
}
'''

UE_PY_SAMPLE = '''import unreal
log = unreal.log
log("[pix] ue_python OK, engine " + unreal.SystemLibrary.get_engine_version())
'''


# ---------------------------------------------------------------- MCP 工具实现

def tool_check_env(_args: dict) -> dict:
    u, e = detect_unity(), detect_ue()
    lines = []
    lines.append(f"Unity: {len(u['editors'])} 个编辑器" + (f", 已配置: {u['configured']}" if u["configured"] else " (未配置, 已自动探测)"))
    for it in u["editors"][:5]:
        lines.append(f"  - Unity {it['version']}: {it['exe']}")
    lines.append(f"Unreal Engine: {len(e['editors'])} 个" + (f", 已配置: {e['configured']}" if e["configured"] else " (未配置, 已自动探测)"))
    for it in e["editors"][:5]:
        lines.append(f"  - {it['version']}: {it['exe']}")
    if not e["editors"]:
        lines.append("  提示: 未发现 UE5。你给的 uedit64.exe 是 UltraEdit(文本编辑器), 不是虚幻引擎;")
        lines.append("  UE5 特征文件是 UnrealEditor.exe, 通常在 C:\\Program Files\\Epic Games\\UE_5.x\\Engine\\Binaries\\Win64\\")
    projects = list_unity_projects()
    lines.append(f"Unity Hub 最近工程: {len(projects)} 个")
    for p in projects[:6]:
        lines.append(f"  - {p['name']}: {p['path']}")
    return {"content": [{"type": "text", "text": "\n".join(lines)}]}


def tool_unity_batch(args: dict) -> dict:
    tools = load_tools()
    exe = str(args.get("unity_exe") or tools.get("unity") or "")
    u = detect_unity()
    if not exe and u["editors"]:
        exe = u["editors"][0]["exe"]
    if not exe or not Path(exe).exists():
        return {"content": [{"type": "text", "text": "未找到 Unity.exe — 请在 game_tools.json 配置 unity 路径 (game_check_env 可看探测结果)"}]}, 1
    code, out = unity_batch(exe, str(args.get("project") or ""), str(args.get("method") or ""),
                            args.get("extra_args"), int(args.get("timeout") or 1800))
    text = f"exit={code}\n{out}" if code == 0 else f"失败 exit={code}\n{out}"
    return {"content": [{"type": "text", "text": text[:8000]}]}


def tool_unity_projects(_args: dict) -> dict:
    ps = list_unity_projects()
    text = "\n".join(f"- {p['name']}: {p['path']}" for p in ps) or "(未从 Unity Hub 发现工程)"
    return {"content": [{"type": "text", "text": text}]}


def tool_ue_python(args: dict) -> dict:
    code = str(args.get("code") or "")
    if not code.strip():
        return {"content": [{"type": "text", "text": "code 为空"}]}
    code, out = ue_python_send(code, str(args.get("host") or "127.0.0.1"),
                               int(args.get("port") or 55557), float(args.get("timeout") or 30))
    return {"content": [{"type": "text", "text": f"exit={code}\n{out}"}]}


def tool_ue_cmdlet(args: dict) -> dict:
    tools = load_tools()
    exe = str(args.get("ue_cmd") or tools.get("ue_cmd") or "")
    if not exe:
        ed = detect_ue()
        exe = str(Path(ed["editors"][0]["exe"]).with_name("UnrealEditor-Cmd.exe")) if ed["editors"] else ""
    if not exe or not Path(exe).exists():
        return {"content": [{"type": "text", "text": "未找到 UnrealEditor-Cmd.exe — 请配置 ue_cmd 路径"}]}
    code, out = ue_cmdlet(exe, str(args.get("uproject") or ""), str(args.get("run") or "HelloWorld"),
                          args.get("extra_args"), int(args.get("timeout") or 1800))
    return {"content": [{"type": "text", "text": f"exit={code}\n{out}"[:8000]}]}


def tool_scaffold(args: dict) -> dict:
    kind = str(args.get("kind") or "unity_script")
    dest = Path(str(args.get("dest") or "")).expanduser()
    if kind == "unity_script":
        if dest.is_dir():
            dest = dest / "PixBatch.cs"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(UNITY_EDITOR_SCRIPT, encoding="utf-8")
        return {"content": [{"type": "text", "text":
            f"已生成 {dest}\n用法: 放入工程 Assets/Editor/ 下, 然后 unity_batch method=PixBatch.Hello"}]}
    if kind == "ue_python":
        if dest.is_dir():
            dest = dest / "pix_ue_sample.py"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(UE_PY_SAMPLE, encoding="utf-8")
        return {"content": [{"type": "text", "text":
            f"已生成 {dest}\n用法: UE_python 工具发送同样代码, 或在引擎内 Output Log 执行"}]}
    return {"content": [{"type": "text", "text": f"未知 kind: {kind} (unity_script|ue_python)"}]}


TOOLS = {
    "game_check_env": ("环境自检: 探测 Unity/UE 安装, 列出 Unity Hub 最近工程", tool_check_env),
    "unity_batch": ("Unity 无头批处理: project=工程路径 method=命名空间.类.方法 extra_args=[...]", tool_unity_batch),
    "unity_projects": ("列出 Unity Hub 最近工程", tool_unity_projects),
    "ue_python": ("UE5 远程 Python (需引擎开启 Remote Execution): code=python代码 port=55557", tool_ue_python),
    "ue_cmdlet": ("UE5 无头 cmdlet: uproject=.uproject路径 run=cmdlet名", tool_ue_cmdlet),
    "game_scaffold": ("生成工程脚手架: kind=unity_script|ue_python dest=目录或文件", tool_scaffold),
}


# ---------------------------------------------------------------- stdio JSON-RPC

def handle(req: dict) -> dict | None:
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "pix-game-engines", "version": "1.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": n, "description": d,
             "inputSchema": {"type": "object"}} for n, (d, _) in TOOLS.items()]}}
    if method == "tools/call":
        name = (req.get("params") or {}).get("name", "")
        args = (req.get("params") or {}).get("arguments") or {}
        fn = TOOLS.get(name)
        if fn is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"未知工具 {name}"}}
        try:
            result = fn[1](args)
            extra = result[1] if isinstance(result, tuple) else None
            if extra is not None and isinstance(extra, int) and extra != 0:
                result = result[0]
                result.setdefault("isError", True)
            return {"jsonrpc": "2.0", "id": rid, "result": result}
        except Exception as e:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": f"工具异常: {e}"}], "isError": True}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "notifications/initialized":
        return None
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"未知方法 {method}"}}


def main() -> None:
    # MCP stdio is UTF-8, including on a Windows system with a legacy code page.
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
