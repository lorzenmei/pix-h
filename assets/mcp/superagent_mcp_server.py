#!/usr/bin/env python3
"""pix SuperAgent Router MCP server (stdio, JSON-RPC 2.0, 纯标准库)。

Router (前台) 专用: 唯一职责是派活与查岗, 不亲自干活。
工具:
- submit_plan(batchId, tasks)             一次性提交本轮完整任务计划
- spawn_worker(name, task, model?)        派生长时 Worker (独立会话+全套工具+隔离上下文)
- list_workers()                          各 Worker 状态/进展 (查岗视角)
- send_to_worker(worker, message)         向指定 Worker 转达消息 (筛选后的)
与 UI 进程桥接: 控制目录 ~/.pi/pix/superagent/ 的文件协议 (与 pix Subagent 同模式)。
plan/spawn/send 可传 requestId；超时沿用相同 ID 和参数重试。ipc-requests 保存永久认领/回执，
进程在认领与回执间崩溃时返回 outcome_unknown，不自动重做可能已生效的操作。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import uuid
from pathlib import Path

PROTOCOL_VERSION = "2024-11-05"


def _ctrl_dir() -> Path:
    d = Path(os.environ.get("PIX_SUPERAGENT_DIR", str(Path.home() / ".pi" / "pix" / "superagent")))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _is_superagent_enabled() -> bool:
    env_cfg = os.environ.get("PIX_CONFIG_FILE")
    cfg_path = Path(env_cfg) if env_cfg else (_ctrl_dir().parent / "config.json")
    try:
        if cfg_path.is_file():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "superagent_enabled" in data:
                return bool(data["superagent_enabled"])
    except Exception:
        pass
    return True


def _write(p: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, p)
        if hasattr(os, "O_DIRECTORY"):
            dfd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _fingerprint(req: dict) -> str:
    fields = ("kind", "name", "task", "cwd", "model", "worker", "message")
    payload = {k: req.get(k) for k in fields}
    payload.update({k: req[k] for k in ("batchId", "taskKey", "stage", "dependsOn", "writePaths", "acceptance", "retryGuidance", "tasks")
                    if k in req})
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _receipt_path(cdir: Path, rid: str) -> Path:
    key = hashlib.sha256(rid.encode("utf-8")).hexdigest()
    return cdir / "ipc-requests" / f"{key}.ack.json"


def _submit(args: dict, req: dict) -> tuple[str, dict | None]:
    rid = args.get("requestId", args.get("request_id"))
    if rid is None:
        rid = f"{req['kind']}-{uuid.uuid4().hex}"
    if not isinstance(rid, str) or not rid.strip() or len(rid) > 256:
        raise ValueError("requestId 必须为 1~256 字符的非空字符串")
    # Every attempt has its own transport file; duplicate attempts cannot clobber
    # each other's acknowledgements. The stable ID lives in the request body.
    p = _ctrl_dir() / f"req-{uuid.uuid4().hex}.json"
    _write(p, dict(req, id=rid, ts=time.time()))
    ack = _read_ack(p, timeout_s=10.0)
    if ack is not None:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    # On timeout leave the durable request available to a temporarily absent UI.
    return rid, ack


def _read_ack(p: Path, timeout_s: float = 10.0) -> dict | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("accepted") is not None:
                    return data
                rid = str(data.get("id") or "")
                receipt = json.loads(_receipt_path(p.parent, rid).read_text(encoding="utf-8"))
                if (isinstance(receipt, dict)
                        and receipt.get("id") == rid
                        and receipt.get("fingerprint") == _fingerprint(data)
                        and isinstance(receipt.get("ack"), dict)
                        and receipt["ack"].get("id") == rid
                        and receipt["ack"].get("accepted") is not None):
                    return receipt["ack"]
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    return None


_LAST_CLEANUP_TS = 0.0


def _cleanup_old(days: float = 7.0) -> None:
    global _LAST_CLEANUP_TS
    now = time.time()
    if now - _LAST_CLEANUP_TS < 300.0:
        return
    _LAST_CLEANUP_TS = now
    cdir = _ctrl_dir()
    ephemeral_cutoff = now - 300.0
    # Pending requests and the ID journal must outlive client timeouts/restarts.
    for pattern in ("inspect-*.json", "req-*.json"):
        for p in cdir.glob(pattern):
            try:
                if p.stat().st_mtime < ephemeral_cutoff:
                    if pattern == "req-*.json":
                        req = json.loads(p.read_text(encoding="utf-8"))
                        if (isinstance(req, dict) and req.get("kind") in ("plan", "spawn", "send")
                                and req.get("accepted") is None
                                and not _receipt_path(cdir, str(req.get("id") or "")).is_file()):
                            continue
                    p.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
    worker_cutoff = now - days * 86400
    for p in cdir.glob("worker-*.json"):
        try:
            if p.stat().st_mtime < worker_cutoff:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def tool_spawn_worker(args: dict) -> str:
    if not _is_superagent_enabled():
        return json.dumps(
            {"ok": False, "error": "SuperAgent 已在高级设置中关闭; 请改用进程内 subagent_spawn / subagent_run。"},
            ensure_ascii=False,
        )
    name = str(args.get("name") or "").strip()
    task = str(args.get("task") or "").strip()
    if not task:
        return json.dumps({"ok": False, "error": "task 为空"}, ensure_ascii=False)
    if len(task) > 16000:
        return json.dumps({"ok": False, "error": "task 过长"}, ensure_ascii=False)
    _cleanup_old()
    rid, ack = _submit(args, {"kind": "spawn", "name": name,
                              "task": task, "cwd": str(args.get("cwd") or "").strip(),
                              "model": args.get("model"),
                              **{k: args[k] for k in ("batchId", "taskKey", "stage", "dependsOn", "writePaths", "acceptance", "retryGuidance")
                                 if k in args}})
    if ack is None:
        return json.dumps({"ok": False, "requestId": rid, "errorCode": "ack_timeout",
                           "error": "SuperAgent 回执超时；请求可能仍会执行，请使用相同 requestId 重试或查岗"},
                          ensure_ascii=False)
    if ack.get("accepted") is False:
        return json.dumps({"ok": False, "requestId": rid,
                           "errorCode": ack.get("errorCode"),
                           "error": str(ack.get("error") or "派发被拒"),
                           **{k: ack[k] for k in ("batchId", "workerId", "status", "dispatched") if k in ack}},
                          ensure_ascii=False)
    reused = bool(ack.get("reused"))
    status = ack.get("status")
    queued = bool(ack.get("queued") or status == "queued")
    phase = ack.get("phase")
    if phase == "waiting_stage":
        note = "已登记后续阶段，等待前序交付；未占用 Worker 执行名额"
    else:
        note = ("任务已排队，尚未启动" if queued else {"running": "任务已开始后台执行",
                "done": "任务已执行完毕"}.get(status, "新任务已受理，当前状态可查岗"))
    if reused:
        note = "已复用空闲同类 Worker；" + note
    return json.dumps({"ok": True, "requestId": rid, "dispatched": ack.get("dispatched", True),
                       "workerId": ack.get("workerId"), "name": ack.get("name"),
                       "batchId": ack.get("batchId"), "status": status, "queued": queued, "phase": phase,
                       "reused": reused, "note": note},
                      ensure_ascii=False)


def tool_submit_plan(args: dict) -> str:
    if not _is_superagent_enabled():
        return json.dumps(
            {"ok": False, "error": "SuperAgent 已在高级设置中关闭; 请改用进程内 subagent_spawn / subagent_run。"},
            ensure_ascii=False,
        )
    batch_id = args.get("batchId")
    if not isinstance(batch_id, str) or not batch_id.strip():
        return json.dumps({"ok": False, "errorCode": "batch_required", "error": "batchId 必填"},
                          ensure_ascii=False)
    tasks = args.get("tasks")
    if ("cwd" in args or not isinstance(tasks, list) or not tasks
            or any(not isinstance(t, dict) or t.keys() - _PLAN_TASK_PROPERTIES.keys()
                   or not all(isinstance(t.get(k), str) and t[k].strip() for k in ("name", "task"))
                   for t in tasks)):
        return json.dumps({"ok": False, "batchId": batch_id, "errorCode": "invalid_plan",
                           "error": "tasks 必须为非空任务数组，每项须提供 name 和 task，不可覆盖批次工作目录"},
                          ensure_ascii=False)
    _cleanup_old()
    rid, ack = _submit(args, {"kind": "plan", "batchId": batch_id, "tasks": tasks})
    if ack is None:
        return json.dumps({"ok": False, "requestId": rid, "batchId": batch_id, "errorCode": "ack_timeout",
                           "error": "SuperAgent 回执超时；计划可能仍会受理，请使用相同 requestId 重试或查岗"},
                          ensure_ascii=False)
    return json.dumps({"ok": bool(ack.get("accepted")), "requestId": rid, "batchId": batch_id,
                       **{k: ack[k] for k in ("batchId", "workers", "error", "errorCode") if k in ack}},
                      ensure_ascii=False)


def tool_list_workers(_args: dict) -> str:
    out = []
    for p in sorted(_ctrl_dir().glob("worker-*.json"),
                    key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return json.dumps({"ok": True, "workers": out[:8]}, ensure_ascii=False, indent=2)


def tool_send_to_worker(args: dict) -> str:
    worker = str(args.get("worker") or "").strip()
    message = str(args.get("message") or "").strip()
    if not worker or not message:
        return json.dumps({"ok": False, "error": "worker 与 message 必填"}, ensure_ascii=False)
    rid, ack = _submit(args, {"kind": "send", "worker": worker, "message": message})
    if ack is None or ack.get("accepted") is False:
        return json.dumps({"ok": False, "requestId": rid, "dispatched": False,
                           "route": (ack or {}).get("route"),
                           "errorCode": (ack or {}).get("errorCode") or (
                               "ack_timeout" if ack is None else None),
                           "error": str((ack or {}).get("error") or
                                        "回执超时；请求可能仍会执行，请使用相同 requestId 重试或查岗")},
                          ensure_ascii=False)
    route = ack.get("route")
    note = ("补充指令已送达在途任务；没有派发新任务" if route == "delivered"
            else "补充指令已提交，尚未确认送达；没有派发新任务")
    return json.dumps({"ok": True, "requestId": rid, "dispatched": False,
                       "route": route, "workerId": ack.get("workerId"), "note": note},
                      ensure_ascii=False)


_PLAN_TASK_PROPERTIES = {
    "name": {"type": "string", "minLength": 1, "description": "Worker 职责名"},
    "task": {"type": "string", "minLength": 1, "description": "自包含的子任务说明"},
    "taskKey": {"type": "string", "description": "批次内唯一的子任务标识"},
    "stage": {"type": "integer", "minimum": 1, "maximum": 16,
              "description": "执行阶段（默认 1）；前序阶段交付后再启动下一阶段"},
    "dependsOn": {"type": "array", "items": {"type": "string"},
                  "description": "阶段屏障之外额外需要的前置 taskKey"},
    "writePaths": {"type": "array", "items": {"type": "string"},
                   "description": "预计写入的具体文件路径（相对于批次工作目录；只读任务传空列表）"},
    "acceptance": {"type": "array", "items": {"type": "string"}, "description": "拟运行的精确测试命令"},
    "retryGuidance": {"type": "string", "description": "定向补验时只处理的范围"},
}


TOOLS = {
    "submit_plan": (
        "原子提交本轮完整任务计划。batchId 必须来自本轮最新 Router 提示；工作目录由批次绑定。"
        "按真实依赖划分阶段；同阶段可并行，后续阶段登记后等待前序交付。",
        tool_submit_plan,
        {
            "type": "object",
            "properties": {
                "batchId": {"type": "string", "minLength": 1},
                "requestId": {"type": "string", "description": "可选幂等请求 ID；超时须用同一 ID 和参数重试"},
                "tasks": {"type": "array", "minItems": 1, "items": {
                    "type": "object", "properties": _PLAN_TASK_PROPERTIES,
                    "required": ["name", "task"], "additionalProperties": False,
                }},
            },
            "required": ["batchId", "tasks"],
            "additionalProperties": False,
        },
    ),
    "spawn_worker": (
        "派生或复用长时后台 Worker (独立会话+全套工具+隔离上下文) 执行子任务。"
        "按真实前置关系划分阶段，并在每个阶段按文件或模块拆分可并行任务；允许在同一阶段多次使用同一职责名（例如两个 backend-worker）。后续阶段只登记，不占用当前执行名额。"
        "完整计划优先使用 submit_plan；单项兼容派发使用 spawn_worker，不能用 send_to_worker 代替。"
        "传入当前用户轮次最新提示中的 batchId，不能用历史消息或查岗结果中的 batchId。"
        "存在可复用的空闲同类 Worker 时自动复用；同类忙碌、排队或仍属于未完成批次时自动递增编号。"
        "task 必须自包含 (Worker 看不到本对话上下文, 需包含目标、相关文件路径与验收标准)。",
        tool_spawn_worker,
        {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": (
                        "Worker 粗粒度大类标识名 (如 'ui-worker', 'calibration-worker', "
                        "'document-worker', 'backend-worker', 'test-worker'；"
                        "空闲同类自动复用，忙碌同类支持 'ui-worker2' 或自动递增编号)"
                    ),
                },
                "task": {
                    "type": "string",
                    "description": "自包含的完整子任务说明 (含背景、目标文件/目录、具体要求与验收方式)",
                },
                "requestId": {
                    "type": "string",
                    "description": "可选幂等请求 ID；超时重试必须沿用同一 ID 和参数，不能复用于新任务",
                },
                "batchId": {"type": "string", "description": "必须使用当前用户轮次最新 Router 提示中的本轮 batchId；不要沿用旧批次 ID"},
                "taskKey": {"type": "string", "description": "批次内唯一的子任务标识"},
                "stage": {"type": "integer", "minimum": 1, "maximum": 16,
                          "description": "并行执行阶段（默认 1）。同阶段任务可并行；前序阶段整体交付并合并后才启动下一阶段。"},
                "dependsOn": {"type": "array", "items": {"type": "string"},
                              "description": "仅列阶段屏障之外额外需要的前置 taskKey；不要引用后续阶段"},
                "writePaths": {"type": "array", "items": {"type": "string"},
                               "description": "预计写入的具体文件路径（只读任务传空列表）"},
                "acceptance": {"type": "array", "items": {"type": "string"},
                               "description": "拟运行的精确测试命令列表（可选）"},
                "retryGuidance": {"type": "string", "description": "定向补验时只处理的范围（可选）"},
                "cwd": {
                    "type": "string",
                    "description": "可选工作目录路径 (默认继承当前 SuperAgent 关联工程目录)",
                },
            },
            "required": ["name", "task"],
        },
    ),
    "list_workers": (
        "查看后台 Worker 的状态、回合数与最近活动。使用 submit_plan 提交新计划；查岗结果中的 batchId 仅表示已有任务所属的历史或在途批次。",
        tool_list_workers,
        {"type": "object", "properties": {}},
    ),
    "send_to_worker": (
        "只向正在执行同一任务的 Worker 转达补充指令或修正方向。不派发新任务，不复用或唤醒已结束 Worker，也不将任务登记到新批次。新任务请通过 submit_plan 或 spawn_worker 派发。",
        tool_send_to_worker,
        {
            "type": "object",
            "properties": {
                "worker": {"type": "string", "description": "目标 Worker 名称或 workerId"},
                "message": {"type": "string", "description": "要转达给该 Worker 的指令内容"},
                "requestId": {
                    "type": "string",
                    "description": "可选幂等请求 ID；超时重试必须沿用同一 ID 和参数",
                },
            },
            "required": ["worker", "message"],
        },
    ),
}


def handle(req: dict) -> dict | None:
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
            "serverInfo": {"name": "pix-superagent", "version": "1.0"}}}
    if method == "tools/list":
        if not _is_superagent_enabled():
            return {"jsonrpc": "2.0", "id": rid, "result": {"tools": []}}
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": n, "description": entry[0], "inputSchema": entry[2]}
            for n, entry in TOOLS.items()]}}
    if method == "tools/call":
        if not _is_superagent_enabled():
            return {"jsonrpc": "2.0", "id": rid, "result": {"isError": True,
                    "content": [{"type": "text", "text": "SuperAgent is disabled in Pix Advanced settings."}]}}
        name = (req.get("params") or {}).get("name", "")
        args = (req.get("params") or {}).get("arguments") or {}
        fn = TOOLS.get(name)
        if fn is None:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": f"未知工具 {name}"}}
        try:
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": fn[1](args)}], "isError": False}}
        except Exception as e:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": f"工具异常: {e}"}], "isError": True}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "notifications/initialized":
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
