#!/usr/bin/env python3
"""pix Subagent MCP server (stdio, JSON-RPC 2.0, 纯标准库)。

模型可见的子代理委派工具 (设计对齐 DeepSeek Harness tool-subagent):
- dispatch_subagent(expert, task, label?) → 立即返回 started+childId, 不等待结果
- list_subagents() → 运行中/最近完成的子代理摘要
- list_subagent_experts() → 可用专家预设

与 pix UI 进程 (SubagentRuntime) 的桥接 = 控制目录 (~/.pi/pix/subagent/):
- dispatch: 写 req-<id>.json → UI 轮询受理 → 返回 childId 写回 req 文件 (受理回执)
- 结果回传: UI 写 done-<childId>.json → 本 server 经 list_subagents 读取
这种文件桥与 pix 已有 memory_inject/gpt_boost 状态文件模式一致, 无需引入 socket。

环境变量 PIX_SUBAGENT_DIR 可覆盖控制目录 (测试用)。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

PROTOCOL_VERSION = "2024-11-05"
# Scope list_subagents to this stdio client, not every chat sharing ~/.pi.
_DISPATCHES: dict[str, str] = {}
_CALLBACK_CHARS = 32_000
_MAX_RECORD_BYTES = 256 * 1024


def _ctrl_dir() -> Path:
    d = Path(os.environ.get("PIX_SUBAGENT_DIR", str(Path.home() / ".pi" / "pix" / "subagent")))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _req_path(rid: str) -> Path:
    return _ctrl_dir() / f"req-{rid}.json"


def _write_json(p: Path, data: dict) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(p))


def _read_json(p: Path, timeout_s: float = 10.0) -> dict | None:
    """轮询读取 (UI 进程受理后写回同文件)。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("accepted") is not None:
                return data
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    return None


def _cleanup_old(days: float = 2.0) -> None:
    cutoff = time.time() - days * 86400
    for p in _ctrl_dir().glob("*.json"):
        try:
            if p.name.startswith(("req-", "run-", "done-")) and p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 工具实现

def _subagents_enabled() -> bool:
    """读取 ~/.pi/pix/config.json 的 subagents_enabled 开关 (默认 True)。"""
    cfg_path = Path(os.environ.get("PIX_CONFIG_PATH", str(Path.home() / ".pi" / "pix" / "config.json")))
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "subagents_enabled" in data:
            return bool(data["subagents_enabled"])
    except (OSError, ValueError):
        pass
    return True


def tool_dispatch_subagent(args: dict) -> str:
    """委派子代理任务: 立即返回 (managed delegation — 不等待结果)。"""
    if not _subagents_enabled():
        return json.dumps(
            {"ok": False, "error": "Subagents are disabled in Pix Advanced settings."},
            ensure_ascii=False,
        )
    expert = str(args.get("expert") or "").strip()
    task = str(args.get("task") or "").strip()
    label = str(args.get("label") or "").strip()
    if not expert:
        return json.dumps({"ok": False, "error": "expert 为空"}, ensure_ascii=False)
    if not task:
        return json.dumps({"ok": False, "error": "task 为空"}, ensure_ascii=False)
    if len(task) > 16000:
        return json.dumps({"ok": False, "error": "task 过长 (>16000 字符)"}, ensure_ascii=False)

    _cleanup_old()
    rid = secrets.token_hex(16)
    req = {"id": rid, "piPid": os.getppid(), "expert": expert[:160], "task": task, "label": label[:160], "ts": time.time()}
    p = _req_path(rid)
    _write_json(p, req)
    ack = _read_json(p, timeout_s=10.0)
    if ack is None:
        try:
            p.unlink()
        except OSError:
            pass
        return json.dumps({"ok": False,
                           "error": "子代理运行时未受理 (pix 主进程可能未运行或繁忙)"},
                          ensure_ascii=False)
    if ack.get("accepted") is False:
        try:
            p.unlink()
        except OSError:
            pass
        return json.dumps({"ok": False, "error": str(ack.get("error") or "派发被拒绝")},
                          ensure_ascii=False)
    child_id = ack.get("childId")
    if not isinstance(child_id, str) or not re.fullmatch(r"sa-[0-9a-f]{6,12}", child_id):
        return json.dumps({"ok": False, "error": "Invalid subagent acknowledgement"})
    _DISPATCHES[child_id] = rid
    if len(_DISPATCHES) > 128:
        _DISPATCHES.pop(next(iter(_DISPATCHES)))
    return json.dumps({
        "ok": True, "status": "started", "childId": child_id,
        "expert": expert, "label": ack.get("label") or label or task[:24],
        "note": "子代理已启动，可用 list_subagents(childId) 查看进度与结果。",
    }, ensure_ascii=False)


def _record(path: Path, child_id: str, rid: str) -> dict:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return {}
        with path.open("rb") as stream:
            raw = stream.read(_MAX_RECORD_BYTES + 1)
        data = json.loads(raw) if len(raw) <= _MAX_RECORD_BYTES else None
        if isinstance(data, dict) and data.get("childId") == child_id and data.get("requestId") == rid:
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def tool_list_subagents(args: dict) -> str:
    """Bound aggregate result text; a focused call can retrieve any one callback."""
    running, done = [], []
    ctrl = _ctrl_dir()
    remaining = _CALLBACK_CHARS
    for child_id, rid in reversed(_DISPATCHES.items()):
        if args.get("childId") and args["childId"] != child_id:
            continue
        data = _record(ctrl / f"done-{child_id}.json", child_id, rid) or _record(ctrl / f"run-{child_id}.json", child_id, rid)
        if not data:
            continue
        bucket = running if data.get("status") == "running" else done
        if len(bucket) >= (8 if bucket is running else 10):
            continue
        item = {k: data[k] for k in ("childId", "expert", "label", "status", "model", "error", "turns", "elapsed",
                                      "callbackTruncated", "storageTruncated") if k in data}
        result = data.get("result")
        if isinstance(result, str):
            if len(result) <= remaining:
                item["result"] = result
                remaining -= len(result)
            else:
                item["notice"] = "Result omitted for size. Call list_subagents with this childId."
        bucket.append(item)
    return json.dumps({"ok": True, "running": running, "recent": done}, ensure_ascii=False, indent=2)


def tool_list_experts(_args: dict) -> str:
    """可用专家预设清单 (含描述/模型/工具白名单)。"""
    experts_file = Path(os.environ.get(
        "PIX_SUBAGENTS_FILE", str(Path.home() / ".pi" / "pix" / "subagents.json")))
    experts = {}
    try:
        data = json.loads(experts_file.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            experts = data
    except (OSError, ValueError):
        pass
    if not experts:
        # UI 端 load_experts 合并内置; server 侧读不到时给内置提示
        return json.dumps({"ok": True, "experts": "(使用 pix 内置专家; 由 UI 进程合并)",
                           "hint": "直接按专家名派发即可"}, ensure_ascii=False)
    out = [{"name": n, "description": s.get("description", ""),
            "model": s.get("model", "auto"), "tools": s.get("tools", [])}
           for n, s in experts.items()]
    return json.dumps({"ok": True, "experts": out}, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- MCP 协议

TOOLS = {
    "dispatch_subagent": (
        "委派子任务给专家子代理 (独立会话+独立模型+受限工具)。立即返回 childId, 不等待结果; "
        "用 list_subagents(childId) 获取结果。适用: 独立可并行的子任务 (代码审查/数据分析/文档撰写)。"
        "注意: 子代理看不到当前对话上下文, task 必须自包含。",
        tool_dispatch_subagent,
    ),
    "list_subagents": (
        "查看运行中与最近完成的子代理 (状态/耗时/结果摘要)", tool_list_subagents,
    ),
    "list_subagent_experts": (
        "列出可用的专家子代理预设 (名称/描述/模型/工具)", tool_list_experts,
    ),
}


def handle(req: dict) -> dict | None:
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        requested = (req.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": requested,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "pix-subagent", "version": "1.0"}}}
    if method.startswith("notifications/"):
        return None
    if method == "tools/list":
        schemas = {
            "dispatch_subagent": {"properties": {k: {"type": "string"} for k in ("expert", "task", "label")},
                                  "required": ["expert", "task"]},
            "list_subagents": {"properties": {"childId": {"type": "string"}}},
        }
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": {"type": "object", **schemas.get(n, {"properties": {}})}}
            for n, (d, _) in TOOLS.items()]}}
    if method == "tools/call":
        name = (req.get("params") or {}).get("name", "")
        args = (req.get("params") or {}).get("arguments") or {}
        fn = TOOLS.get(name)
        if fn is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"未知工具 {name}"}}
        try:
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": fn[1](args)}], "isError": False}}
        except Exception as e:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": f"工具异常: {e}"}], "isError": True}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"未知方法 {method}"}}


def main() -> None:
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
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
