#!/usr/bin/env python3
"""pix CAD MCP server v2 (stdio, JSON-RPC 2.0, 纯标准库, 零第三方依赖)。

多建模软件接入框架 — 各软件通过 ~/.pi/pix/mcp/cad_tools.json 配置路径:
{
  "tools": {
    "cad_assistant": "C:\\Program Files\\CAD Assistant\\CADAssistant.exe",
    "freecad":       "C:\\Program Files\\FreeCAD 1.0\\bin\\FreeCADCmd.exe",
    "blender":       "C:\\Program Files\\Blender Foundation\\Blender 4.1\\blender.exe",
    "openscad":      "C:\\Program Files\\OpenSCAD\\openscad.exe"
  }
}
未配置的软件自动跳过; 环境变量 PIX_CAD_TOOLS 可覆盖配置文件路径。

工具:
- cad_convert     格式转换。STL↔OBJ 纯标准库(总是可用); STEP/IGES/BREP 依次尝试
                  cadquery(OCCT) → FreeCAD 无头脚本 → CAD Assistant 2.x CLI
- cad_run_script  无头执行建模脚本: FreeCAD(FreeCADCmd) / Blender(--background) /
                  OpenSCAD(-o)。这是驱动各建模软件的通用「手」
- cad_inspect     模型检查: 网格面数/包围盒(标准库); STEP 体积需 cadquery/FreeCAD
- cad_formats     后端能力矩阵
- cad_check_env   环境自检: 各软件路径/可用性/安装指引
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
TOOLS_CONFIG = os.path.expanduser(os.environ.get("PIX_CAD_TOOLS", "~/.pi/pix/mcp/cad_tools.json"))
EXE = os.environ.get("CAD_ASSISTANT_EXE", "")          # 兼容旧配置
DEFAULT_TIMEOUT = 300
MESH_EXTS = {".stl", ".obj"}


def _load_tools_config() -> dict:
    try:
        with open(TOOLS_CONFIG, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("tools") if isinstance(data, dict) and isinstance(data.get("tools"), dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _exe(name: str) -> str:
    """取某软件的可执行路径: 配置文件 → 旧环境变量(cad_assistant) → PATH。"""
    cfg = _load_tools_config()
    p = str(cfg.get(name) or "")
    if p and os.path.isfile(p):
        return p
    if name == "cad_assistant" and EXE and os.path.isfile(EXE):
        return EXE
    w = shutil.which(name)
    return w or ""


def _run(argv: list, timeout: int = DEFAULT_TIMEOUT) -> tuple[int, str, str]:
    p = subprocess.run(argv, capture_output=True, timeout=timeout, text=True, errors="replace")
    return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()


# ---------------------------------------------------------------- STL / OBJ(标准库)

def _read_stl(path: str) -> list:
    with open(path, "rb") as f:
        data = f.read()
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + n * 50 == len(data) and n > 0:
            tris, off = [], 84
            for _ in range(n):
                # 记录布局: [0:12]法线 + [12:48]三顶点 + [48:50]属性; 从 off 读 48 字节取后 9 个浮点
                vals = struct.unpack("<12f", data[off:off + 48])
                tris.append((vals[3:6], vals[6:9], vals[9:12]))
                off += 50
            return tris
    tris, verts = [], []
    for line in data.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if s.startswith("vertex"):
            p = s.split()
            if len(p) >= 4:
                verts.append(tuple(float(x) for x in p[1:4]))
                if len(verts) == 3:
                    tris.append(tuple(verts))
                    verts = []
    if not tris:
        raise ValueError("STL 中未解析到三角面")
    return tris


def _read_obj(path: str):
    vs, tris = [], []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("v "):
                p = line.split()
                if len(p) >= 4:
                    vs.append(tuple(float(x) for x in p[1:4]))
            elif line.startswith("f "):
                idx = [int(t.split("/")[0]) - 1 for t in line.split()[1:4]]
                for i in idx:
                    if not (-len(vs) <= i < len(vs)):
                        raise ValueError("OBJ 面索引越界")
                if len(idx) == 3:
                    tris.append(tuple(vs[i] for i in idx))
    if not tris:
        raise ValueError("OBJ 中未解析到三角面")
    return vs, tris


def _write_stl(path: str, tris) -> None:
    with open(path, "wb") as f:
        f.write(b"pix cad mcp binary stl".ljust(80, b"\0"))
        f.write(struct.pack("<I", len(tris)))
        for tri in tris:
            (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = tri
            ux, uy, uz = x2 - x1, y2 - y1, z2 - z1
            vx, vy, vz = x3 - x1, y3 - y1, z3 - z1
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            f.write(struct.pack("<12f", nx, ny, nz, x1, y1, z1, x2, y2, z2, x3, y3, z3))
            f.write(struct.pack("<H", 0))


def _write_obj(path: str, tris) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write("# converted by pix cad mcp\n")
        for tri in tris:
            for p in tri:
                f.write("v %f %f %f\n" % p)
        for i, _tri in enumerate(tris):
            b = i * 3
            f.write(f"f {b + 1} {b + 2} {b + 3}\n")


def _bbox(tris) -> dict:
    xs = [p[0] for t in tris for p in t]
    ys = [p[1] for t in tris for p in t]
    zs = [p[2] for t in tris for p in t]
    return {"min": [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)],
            "max": [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)],
            "size": [round(max(xs) - min(xs), 4), round(max(ys) - min(ys), 4),
                     round(max(zs) - min(zs), 4)]}


# ---------------------------------------------------------------- 转换后端

def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def _convert_cadquery(inp: str, outp: str) -> str | None:
    try:
        from cadquery.occ_impl import importers, exporters          # noqa: F401
    except ImportError:
        return None
    import cadquery as cq                                           # noqa: F401
    ie = _ext(inp)
    if ie in (".step", ".stp"):
        shape = importers.importStep(inp)
    elif ie == ".stl":
        shape = importers.importStl(inp)
    elif ie == ".brep":
        shape = importers.importBREP(inp)
    else:
        return None
    exporters.export(shape, outp)
    if not (os.path.isfile(outp) and os.path.getsize(outp) > 0):
        raise RuntimeError("cadquery 导出为空")
    return "cadquery(OCCT) 转换完成"


def _convert_freecad(inp: str, outp: str) -> str | None:
    """FreeCAD 无头转换: FreeCADCmd + 临时脚本(Part 读写 STEP/IGES/BREP/STL)。"""
    exe = _exe("freecad")
    if not exe:
        return None
    oe = _ext(outp)
    export_fn = {".step": "exportStep", ".stp": "exportStep",
                 ".stl": "exportStl", ".brep": "exportBrep",
                 ".iges": "exportIges", ".igs": "exportIges"}.get(oe)
    if not export_fn:
        return None
    script = (f"import Part\n"
              f"shape = Part.read(r'''{inp}''')\n"
              f"shape.{export_fn}(r'''{outp}''')\n"
              f"print('OK')\n")
    fd, spath = tempfile.mkstemp(suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(script)
    try:
        rc, so, se = _run([exe, spath], timeout=300)
        if os.path.isfile(outp) and os.path.getsize(outp) > 0:
            return f"FreeCAD 转换完成"
        return None
    finally:
        os.unlink(spath)


def _convert_cadassistant(inp: str, outp: str) -> str | None:
    """CAD Assistant 2.x 命令行转换(1.x 无 CLI → 静默跳过)。"""
    exe = _exe("cad_assistant")
    if not exe:
        return None
    try:
        rc, so, se = _run([exe, "-c", "convert", inp, outp], timeout=300)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if os.path.isfile(outp) and os.path.getsize(outp) > 0:
        return "CAD Assistant CLI 转换完成"
    return None


def _convert(inp: str, outp: str) -> tuple[str, str]:
    """按可用后端链式尝试, 返回 (结果消息, 后端名)。"""
    backends = [("cadquery", _convert_cadquery),
                ("freecad", _convert_freecad),
                ("cad_assistant", _convert_cadassistant)]
    for name, fn in backends:
        msg = fn(inp, outp)
        if msg:
            return msg, name
    raise RuntimeError(
        f"没有可用后端完成 {_ext(inp)} → {_ext(outp)}。可用方案: "
        "① pip install cadquery (OCCT, 推荐); "
        "② 安装 FreeCAD 并在 pix 设置中配置路径; "
        "③ CAD Assistant 升级到 2.x; "
        "④ STL↔OBJ 无需任何后端(内建)。")


# ---------------------------------------------------------------- 工具实现

def tool_cad_convert(args: dict) -> str:
    inp = args.get("input_path", "")
    outp = args.get("output_path", "")
    if not inp or not outp:
        raise ValueError("需要 input_path 与 output_path")
    if not os.path.isfile(inp):
        raise FileNotFoundError(f"输入文件不存在: {inp}")
    ie, oe = _ext(inp), _ext(outp)
    if ie not in (".stl", ".obj", ".step", ".stp", ".iges", ".igs", ".brep"):
        raise ValueError(f"不支持的输入格式: {ie}")
    if oe not in (".stl", ".obj", ".step", ".stp", ".iges", ".igs", ".brep", ".amf", ".svg"):
        raise ValueError(f"不支持的输出格式: {oe}")
    if ie == oe:
        import shutil
        shutil.copyfile(inp, outp)
        return f"同格式, 已复制: {outp}"
    if ie in MESH_EXTS and oe in MESH_EXTS:
        if ie == ".stl":
            tris = _read_stl(inp)
            _write_obj(outp, tris)
        else:
            _vs, tris = _read_obj(inp)
            _write_stl(outp, tris)
        return f"内建网格转换完成 ({len(tris)} 个三角面)"
    msg, backend = _convert(inp, outp)
    return f"{msg} [后端: {backend}]"


def tool_cad_run_script(args: dict) -> str:
    """无头驱动建模软件: FreeCAD/Blender/OpenSCAD。

    - freecad : code 为 Python 脚本(可 import FreeCAD/Part), 用 FreeCADCmd 执行
    - blender : code 为 Python 脚本(可 import bpy), 用 blender --background --python 执行
    - openscad: code 为 .scad 源码, 需提供 output_path(.stl/.off 等)
    """
    software = str(args.get("software", "")).lower()
    code = str(args.get("code", ""))
    outp = str(args.get("output_path") or "")
    if software not in ("freecad", "blender", "openscad"):
        raise ValueError("software 必须是 freecad / blender / openscad")
    if not code:
        raise ValueError("code 不能为空")
    exe = _exe(software)
    if not exe:
        raise RuntimeError(f"未配置 {software} 的可执行路径 — 请在 pix「设置 → 接入 3D 建模工具」中配置")

    tmpdir = tempfile.mkdtemp(prefix="pix-cad-")
    timeout = int(args.get("timeout") or DEFAULT_TIMEOUT)
    if software == "openscad":
        if not outp:
            raise ValueError("OpenSCAD 需要 output_path(如 model.stl)")
        scad = os.path.join(tmpdir, "model.scad")
        with open(scad, "w", encoding="utf-8") as f:
            f.write(code)
        rc, so, se = _run([exe, "-o", outp, scad], timeout=timeout)
        ok = os.path.isfile(outp) and os.path.getsize(outp) > 0
        tail = (so + "\n" + se).strip()[-800:]
        if not ok:
            raise RuntimeError(f"OpenSCAD 未产出文件。\n{tail}")
        return f"OpenSCAD 完成: {outp}\n{tail[-400:]}"

    ext = ".py"
    script = os.path.join(tmpdir, "model" + ext)
    with open(script, "w", encoding="utf-8") as f:
        f.write(code)
    if software == "blender":
        argv = [exe, "--background", "--python", script]
    else:                                    # freecad / FreeCADCmd
        argv = [exe, script]
    rc, so, se = _run(argv, timeout=timeout)
    tail = (so + "\n" + se).strip()[-1200:]
    produced = [p for p in (outp,) if p and os.path.isfile(p)]
    note = f"\n已产出: {produced[0]}" if produced else ""
    if rc != 0 and not produced:
        raise RuntimeError(f"{software} 退出码 {rc}。\n{tail}")
    return f"{software} 执行完成 (rc={rc}){note}\n{tail[-800:]}"


def tool_cad_inspect(args: dict) -> str:
    path = str(args.get("path", ""))
    if not os.path.isfile(path):
        raise FileNotFoundError(f"文件不存在: {path}")
    size = os.path.getsize(path)
    ext = _ext(path)
    info = {"path": path, "size_bytes": size, "format": ext or "未知"}
    if ext == ".stl":
        tris = _read_stl(path)
        info["triangles"] = len(tris)
        info["bbox"] = _bbox(tris)
    elif ext == ".obj":
        vs, tris = _read_obj(path)
        info["vertices"] = len(vs)
        info["triangles"] = len(tris)
        if tris:
            info["bbox"] = _bbox(tris)
    elif ext in (".step", ".stp"):
        try:
            from cadquery.occ_impl import importers
            solid = importers.importStep(path).val()
            info["volume_mm3"] = round(solid.Volume(), 2)
            bb = solid.BoundingBox()
            info["bbox"] = {"size": [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)]}
        except ImportError:
            info["hint"] = "安装 cadquery 或 FreeCAD 可读取 STEP 的体积/包围盒"
    return json.dumps(info, ensure_ascii=False, indent=2)


def tool_cad_formats(_args: dict) -> str:
    return "\n".join([
        "能力矩阵:",
        "- STL ↔ OBJ            : 内建(标准库, 总是可用)",
        "- STEP/IGES/BREP → STL : cadquery → FreeCAD → CAD Assistant 2.x(按可用性)",
        "- STEP → STL/OBJ/SVG   : cadquery",
        "- 建模执行              : FreeCADCmd(Part/草稿) · Blender(bpy) · OpenSCAD(CSG→STL)",
        "- 注意                  : STL 是网格, 无法无损转回 STEP(需几何内核)",
    ])


def tool_cad_check_env(_args: dict) -> str:
    cfg = _load_tools_config()
    lines = ["各软件状态(配置文件: %s):" % TOOLS_CONFIG]
    for name, label in (("cad_assistant", "CAD Assistant"),
                        ("freecad", "FreeCAD (FreeCADCmd)"),
                        ("blender", "Blender"),
                        ("openscad", "OpenSCAD")):
        p = str(cfg.get(name) or "")
        exists = bool(p and os.path.isfile(p))
        lines.append(f"- {label}: {'✓ ' + p if exists else ('路径已配置但文件不存在: ' + p if p else '未配置')}")
    if EXE and not cfg.get("cad_assistant"):
        lines.append(f"  (兼容旧配置 CAD_ASSISTANT_EXE: {EXE}, 存在={os.path.isfile(EXE)})")
    lines.append("注: CAD Assistant 1.x 无命令行模式, CLI 转换需 2.x; FreeCAD/Blender/OpenSCAD 均为无头脚本模式")
    for mod, hint in (("cadquery", "pip install cadquery — STEP/IGES 转换与精确检查"),):
        try:
            __import__(mod)
            lines.append(f"- {mod}: 已安装 ({hint})")
        except ImportError:
            lines.append(f"- {mod}: 未安装 — {hint}")
    lines.append("- STL↔OBJ 内建转换: 总是可用")
    return "\n".join(lines)


# ---------------------------------------------------------------- 工具定义

TOOLS = [
    {
        "name": "cad_convert",
        "description": ("3D 模型格式转换。STL↔OBJ 总是可用(内建); STEP/IGES/BREP 按"
                        "cadquery → FreeCAD → CAD Assistant 2.x 的可用性自动选择后端。"
                        "先调用 cad_check_env 了解环境。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "输入模型文件路径"},
                "output_path": {"type": "string", "description": "输出模型文件路径(扩展名决定目标格式)"},
            },
            "required": ["input_path", "output_path"],
        },
    },
    {
        "name": "cad_run_script",
        "description": ("无头驱动建模软件执行脚本 — pix 的「手」。"
                        "software=freecad: Python 脚本(import FreeCAD, Part), 可读写 STEP/IGES/BREP/STL; "
                        "software=blender: Python 脚本(import bpy), 网格建模/渲染; "
                        "software=openscad: CSG 源码, 需 output_path(如 model.stl)。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "software": {"type": "string", "enum": ["freecad", "blender", "openscad"]},
                "code": {"type": "string", "description": "脚本源码(整段)"},
                "output_path": {"type": "string", "description": "预期产物路径(OpenSCAD 必填; 其它软件脚本自行写文件时可填用于回执)"},
                "timeout": {"type": "number", "description": "超时秒数, 默认 300"},
            },
            "required": ["software", "code"],
        },
    },
    {
        "name": "cad_inspect",
        "description": "检查 3D 模型文件: 格式/大小; STL 与 OBJ 给出三角面数和包围盒, STEP 需 cadquery/FreeCAD。",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "模型文件路径"}},
            "required": ["path"],
        },
    },
    {
        "name": "cad_formats",
        "description": "列出各后端支持的格式转换能力矩阵。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "cad_check_env",
        "description": "环境自检: 报告各建模软件路径/可用性/安装指引。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

_DISPATCH = {
    "cad_convert": tool_cad_convert,
    "cad_run_script": tool_cad_run_script,
    "cad_inspect": tool_cad_inspect,
    "cad_formats": tool_cad_formats,
    "cad_check_env": tool_cad_check_env,
}


# ---------------------------------------------------------------- MCP stdio 主循环

def _send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _on_call(rid, params: dict) -> None:
    name = params.get("name", "")
    args = params.get("arguments") or {}
    handler = _DISPATCH.get(name)
    if handler is None:
        _send({"jsonrpc": "2.0", "id": rid,
               "error": {"code": -32601, "message": f"unknown tool: {name}"}})
        return
    try:
        text = handler(args)
        _send({"jsonrpc": "2.0", "id": rid,
               "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as exc:                                 # noqa: BLE001
        _send({"jsonrpc": "2.0", "id": rid,
               "result": {"content": [{"type": "text", "text": f"错误: {exc}"}], "isError": True}})


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method", "")
        rid = msg.get("id")
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            _send({"jsonrpc": "2.0", "id": rid,
                   "result": {"protocolVersion": version,
                              "capabilities": {"tools": {"listChanged": False}},
                              "serverInfo": {"name": "pix-cad", "version": "2.0.0"}}})
        elif method.startswith("notifications/"):
            continue
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            _on_call(rid, msg.get("params") or {})
        elif method == "resources/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"resources": []}})
        elif rid is not None:
            _send({"jsonrpc": "2.0", "id": rid,
                   "error": {"code": -32601, "message": f"method not found: {method}"}})


if __name__ == "__main__":
    main()
