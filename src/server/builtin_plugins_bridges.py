"""MCP file-bridge consumers for pix-h (Qt-free port of Pix `setup_subagent_bridge` / `setup_superagent_bridge`).

The MCP servers (`dispatch_subagent`, `spawn_worker`/`submit_plan`/`send_to_worker`) write a
request file under ~/.pi/pix/<subagent|superagent>/ and poll it for ~10 s for an ack. The Qt
app answered from a QFileSystemWatcher in the GUI; the Web host answers from an asyncio poll
loop here. Both directories and formats are byte-compatible with Pix.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable

import config_store

log = logging.getLogger(__name__)

POLL_INTERVAL_S = 2.5
SUBAGENT_REQUEST_MAX_AGE_S = 30.0
SUBAGENT_MAX_CONCURRENT = 4
SUBAGENT_MAX_TURNS = 20
SUBAGENT_CALLBACK_CHARS = 32_000
SUBAGENT_LOCAL_CHARS = 256 * 1024


def _atomic_write(path: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _subagent_dir() -> Path:
    return Path(os.environ.get("PIX_SUBAGENT_DIR", str(config_store.PIX_DIR / "subagent")))


def _superagent_dir() -> Path:
    return Path(os.environ.get("PIX_SUPERAGENT_DIR", str(Path.home() / ".pi" / "pix" / "superagent")))


# ====================================================================================
# SuperAgent — durable at-most-once dispatch journal (ported verbatim from Pix)
# ====================================================================================

class _SuperAgentRequestJournal:
    """Durable at-most-once dispatch, independent of transport-file lifetime."""

    def __init__(self, ctrl: Path):
        self.directory = ctrl / "ipc-requests"
        self._pending: dict[str, dict] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _sync_directory(path: Path) -> None:
        if hasattr(os, "O_DIRECTORY"):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    @classmethod
    def _write(cls, path: Path, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)
            cls._sync_directory(path.parent)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def dispatch(self, req: dict, fallback_id: str, execute: Callable[[], dict]) -> dict:
        with self._lock:
            return self._dispatch(req, fallback_id, execute)

    def _dispatch(self, req: dict, fallback_id: str, execute: Callable[[], dict]) -> dict:
        rid = str(req.get("id") or req.get("requestId") or fallback_id)
        key = hashlib.sha256(rid.encode("utf-8")).hexdigest()
        # Must match superagent_mcp_server._fingerprint (includes `tasks`).
        fields = ("kind", "name", "task", "cwd", "model", "worker", "message")
        payload = {k: req.get(k) for k in fields}
        payload.update({k: req[k] for k in ("batchId", "taskKey", "stage", "dependsOn", "writePaths",
                                             "acceptance", "retryGuidance", "tasks") if k in req})
        fingerprint = hashlib.sha256(json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._sync_directory(self.directory.parent)
        claim = self.directory / f"{key}.claim.json"
        receipt = self.directory / f"{key}.ack.json"
        unknown = {"id": rid, "accepted": False, "errorCode": "outcome_unknown",
                   "error": "请求已认领，执行结果尚未确认；请查岗，勿换新 ID 重试"}
        record = {"id": rid, "fingerprint": fingerprint}
        try:
            with claim.open("x", encoding="utf-8") as out:
                json.dump(record, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            self._sync_directory(self.directory)
        except FileExistsError:
            saved = _read_json(claim)
            if not isinstance(saved, dict) or not saved.get("fingerprint"):
                return unknown
            if saved != record:
                return {"id": rid, "accepted": False, "errorCode": "request_id_conflict",
                        "error": "同一 requestId 不可用于不同请求"}
            if key not in self._pending:
                saved_ack = _read_json(receipt)
                if (isinstance(saved_ack, dict) and saved_ack.get("id") == rid
                        and saved_ack.get("fingerprint") == fingerprint
                        and isinstance(saved_ack.get("ack"), dict)
                        and saved_ack["ack"].get("id") == rid
                        and saved_ack["ack"].get("accepted") is not None):
                    return saved_ack["ack"]
                return unknown
        else:
            try:
                self._pending[key] = dict(execute(), id=rid)
            except Exception:  # noqa: BLE001 — side effects may already have happened
                log.warning("superagent request outcome unknown: %s", rid, exc_info=True)
                self._pending[key] = unknown
        ack = self._pending[key]
        self._write(receipt, dict(record, ack=ack))
        del self._pending[key]
        return ack


# ====================================================================================
# superagent-bridge
# ====================================================================================

def install_superagent_bridge(host) -> None:
    ctrl = _superagent_dir()
    journal = _SuperAgentRequestJournal(ctrl)
    runtime_holder: dict[str, Any] = {"rt": None}

    def runtime():
        if runtime_holder["rt"] is None:
            from superagent_runtime import SuperAgentRuntime

            rt = SuperAgentRuntime()

            def record_event(event: str, payload: dict) -> None:
                if event == "superagent_notice":
                    host.notify(str(payload.get("text") or ""), str(payload.get("color") or "#c9a227"),
                                str(payload.get("parentSessionFile") or ""))
                    return
                if event == "superagent_manager_report":
                    for text in payload.get("interventions", ()):
                        rt.record_board_event(f"Manager: {text}"[:500])
                elif event == "superagent_worker_settled":
                    rt.record_board_event(f"Worker [{payload['name']}] · {payload['status']}")
                elif event == "superagent_batch_summarized":
                    rt.record_board_event(f"Batch {payload['batchId']} · {payload['outcome']}")
                host.bus.emit(event, payload)

            rt.set_notifier(record_event)
            rt.recover_batches()
            runtime_holder["rt"] = rt
        return runtime_holder["rt"]

    def win_cwd() -> str:
        for hub in list(host.active_hubs):
            cur = getattr(hub, "current", None)
            if cur is not None and getattr(cur, "cwd", ""):
                return str(cur.cwd)
        return str(config_store.get_projectless_dir())

    def execute(req: dict, rt) -> dict:
        kind = req.get("kind")
        if not config_store.get_superagent_enabled():
            return {"accepted": False, "errorCode": "superagent_disabled", "error": "SuperAgent 已在高级设置中关闭"}
        if kind == "plan":
            batch_id = str(req.get("batchId") or "")
            batch = rt._batches.get(batch_id)
            if batch is None:
                # The MCP tool may submit a plan without a pre-opened batch: open one.
                if not batch_id:
                    return {"accepted": False, "errorCode": "batch_required", "error": "缺少 batchId"}
                cwd = str(req.get("cwd") or "").strip() or win_cwd()
                goal = str(req.get("userGoal") or req.get("goal") or "MCP plan")
                batch = rt.begin_batch(goal, cwd, planning=True, make_current=False)
                if batch.batch_id != batch_id:
                    return {"accepted": False, "errorCode": "batch_mismatch",
                            "error": f"batchId 不匹配 (已创建 {batch.batch_id})"}
            res = rt.submit_plan(batch_id, req.get("tasks"))
            rt.close_dispatch(batch_id, outcome="" if res.get("ok") else "blocked")
            if not res.get("ok"):
                return {"accepted": False, "errorCode": res.get("errorCode") or "plan_rejected", "error": res.get("error", "")}
            return {"accepted": True, "batchId": batch_id, "workers": res.get("workers")}
        if kind == "spawn":
            cwd = str(req.get("cwd") or "").strip() or win_cwd()
            metadata = {k: req[k] for k in ("taskKey", "stage", "dependsOn", "writePaths", "acceptance", "retryGuidance") if k in req}
            try:
                res = rt.spawn_worker(str(req.get("name") or ""), str(req.get("task") or ""), cwd,
                                      req.get("model") or None, batch_id=str(req.get("batchId") or "") or None,
                                      metadata=metadata or None)
            except Exception as exc:  # noqa: BLE001 — validation errors surface as a rejected ack
                return {"accepted": False, "errorCode": "spawn_rejected", "error": str(exc)[:300]}
            if not res.get("ok"):
                return {"accepted": False, "errorCode": res.get("errorCode") or ("batch_required" if "batch" in str(res.get("error", "")).lower() else "spawn_failed"),
                        "error": res.get("error", "")}
            return {"accepted": True, "dispatched": True, **{k: res.get(k) for k in
                    ("workerId", "name", "reused", "batchId", "status", "queued", "phase") if res.get(k) is not None}}
        if kind == "send":
            res = rt.route_message(str(req.get("message") or ""), source="worker", target_worker=str(req.get("worker") or ""))
            if not res.get("ok"):
                return {"accepted": False, "dispatched": False, "route": res.get("route"),
                        "workerId": res.get("workerId"),
                        "errorCode": res.get("errorCode") or "delivery_failed", "error": res.get("error", "")}
            return {"accepted": True, "dispatched": True, "route": res.get("route"), "workerId": res.get("workerId")}
        return {"accepted": False, "errorCode": "unknown_kind", "error": f"未知请求类型: {kind}"}

    async def poll_superagent() -> None:
        if not config_store.get_superagent_enabled():
            return
        try:
            ctrl.mkdir(parents=True, exist_ok=True)
            entries = list(ctrl.iterdir())
        except OSError:
            return
        for p in entries:
            name = p.name
            try:
                if name.startswith("inspect-") and name.endswith(".json"):
                    req = _read_json(p)
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass
                    if req:
                        await asyncio.to_thread(runtime().inspect_worker, str(req.get("workerId") or req.get("worker") or ""))
                    continue
                if not (name.startswith("req-") and name.endswith(".json")):
                    continue
                req = _read_json(p)
                if not req or req.get("kind") not in ("plan", "spawn", "send") or req.get("accepted") is not None:
                    continue
                if time.time() - p.stat().st_mtime > SUBAGENT_REQUEST_MAX_AGE_S and not _read_json(
                        journal.directory / f"{hashlib.sha256(str(req.get('id') or '').encode()).hexdigest()}.claim.json"):
                    continue  # stale, never claimed: leave for the MCP side to time out
                rt = runtime()

                def run() -> dict:
                    return execute(req, rt)

                ack = await asyncio.to_thread(journal.dispatch, req, name[4:-5], run)
                await asyncio.to_thread(_atomic_write, p, dict(req, **ack))
            except Exception:  # noqa: BLE001 — one bad request must not stop the loop
                log.warning("superagent bridge skipped %s", name, exc_info=True)

    host.bus.on("kill_all_subagents", lambda _p: _kill_all(runtime_holder))

    return poll_superagent


def _kill_all(runtime_holder: dict) -> None:
    rt = runtime_holder.get("rt")
    if rt is None:
        return
    try:
        rt.flush_all_snapshots()
        rt.kill_all()
    except Exception:  # noqa: BLE001
        pass


# ====================================================================================
# subagent-bridge — MCP `dispatch_subagent` → managed one-shot pi subprocess
# ====================================================================================

def install_subagent_bridge(host) -> None:
    ctrl = _subagent_dir()
    runs: dict[str, dict] = {}
    lock = threading.Lock()

    async def poll_subagent() -> None:
        if not config_store.get_subagents_enabled():
            await _reject_all(ctrl, "Subagents are disabled in Pix Advanced settings.")
            return
        try:
            entries = list(ctrl.glob("req-*.json"))
        except OSError:
            return
        for p in entries:
            try:
                req = _read_json(p)
                if not req or req.get("accepted") is not None:
                    continue
                try:
                    age = time.time() - p.stat().st_mtime
                except OSError:
                    continue
                if age > SUBAGENT_REQUEST_MAX_AGE_S:
                    continue
                if len(runs) >= SUBAGENT_MAX_CONCURRENT:
                    continue  # let it wait for a slot; MCP times out at 10 s and retries
                rid = str(req.get("id") or p.stem[4:])
                child_id = f"sa-{hashlib.sha256(rid.encode()).hexdigest()[:12]}"
                result = await asyncio.to_thread(_start_child, ctrl, runs, lock, req, child_id)
                await asyncio.to_thread(_atomic_write, p, dict(req, **result))
            except Exception:  # noqa: BLE001
                log.warning("subagent bridge skipped %s", p.name, exc_info=True)

    host.bus.on("kill_all_subagents", lambda _p: _kill_children(runs, lock))
    return poll_subagent


async def _reject_all(ctrl: Path, message: str) -> None:
    try:
        for p in ctrl.glob("req-*.json"):
            req = _read_json(p)
            if req and req.get("accepted") is None and time.time() - p.stat().st_mtime <= SUBAGENT_REQUEST_MAX_AGE_S:
                await asyncio.to_thread(_atomic_write, p, dict(req, accepted=False, error=message))
    except OSError:
        pass


def _subagent_parent(pid: object) -> tuple[str, str]:
    # The stdio MCP server is a child of Pi. Never infer the parent from the
    # currently visible tab, a shared project, or model-supplied arguments.
    if type(pid) is int and pid > 0:
        for hub in list(HOST_REF[0].active_hubs):
            for session in list(getattr(hub, "sessions", ())):
                proc = getattr(session, "_proc", None)
                if proc and proc.pid == pid and proc.returncode is None:
                    return session.session_file, session.cwd
    return "", ""


def _callback_output(output: str) -> str:
    if len(output) <= SUBAGENT_CALLBACK_CHARS:
        return output
    notice = "\n\n[Result truncated. Open Subagent Inspector for the saved output.]"
    head = output[:SUBAGENT_CALLBACK_CHARS - len(notice)]
    paragraph = max(head.rfind("\n\n"), head.rfind("\r\n\r\n"))
    return (head[:paragraph] if paragraph >= len(head) - 4096 else head) + notice


def _publish_child(ctrl: Path, run: dict) -> None:
    """Publish running/settled snapshots; only the smaller callback crosses the bridge."""
    secrets = config_store.load_known_local_secrets() if config_store.get_sensitive_filter_enabled() else []
    def clean(text: str) -> str:
        return config_store.redact_sensitive_text(text, secrets)

    # Redact before any cut, including credentials that straddle the boundary.
    output = clean(run["result"])
    summary = run_summary(run)
    for key in ("expert", "label", "model"):
        summary[key] = clean(summary[key] or "")[:160]
    summary.update(error=clean(run["error"])[:500], callbackTruncated=len(output) > SUBAGENT_CALLBACK_CHARS,
                   storageTruncated=bool(run.get("storageTruncated")) or len(output) > SUBAGENT_LOCAL_CHARS)
    child_id = run["childId"]
    folder = ctrl / "agents"
    updated = run.get("finished", run["started"])
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _atomic_write(folder / f"{child_id}.json", {
            **summary, "id": child_id, "name": summary["label"], "role": summary["expert"],
            "parentSessionFile": run["parentSessionFile"], "task": clean(run["task"])[:8000],
            "lastOutput": output[:SUBAGENT_LOCAL_CHARS], "maxTurns": run["maxTurns"],
            "elapsedMs": int((updated - run["started"]) * 1000), "updatedAt": int(updated * 1000),
        })
    except OSError:
        # A failed inspector write must not suppress the existing callback.
        log.warning("Could not write subagent snapshot %s", child_id)
    if "finished" not in run:
        _atomic_write(ctrl / f"run-{child_id}.json", {**summary, "requestId": run["requestId"]})
        return
    callback = {**summary, "result": _callback_output(output)}
    _atomic_write(ctrl / f"done-{child_id}.json", {**callback, "requestId": run["requestId"]})
    HOST_REF[0].bus.emit("subagent_settled", callback)


def _start_child(ctrl: Path, runs: dict, lock: threading.Lock, req: dict, child_id: str) -> dict:
    """Run a one-shot pi RPC process for `req` in a daemon thread; return the ack immediately."""
    import subagent_manager
    import pi_backend

    experts = subagent_manager.load_experts()
    expert = str(req.get("expert") or "worker")
    spec = experts.get(expert) or experts.get("worker") or {}
    task = str(req.get("task") or "").strip()
    label = str(req.get("label") or expert)
    if not task:
        return {"accepted": False, "error": "task is required"}
    default_model = config_store.get_default_model() or ("", "")
    model = subagent_manager.resolve_model(spec.get("model", "auto"), default_model)
    launch = subagent_manager.build_subagent_launch_args(spec, model, task)
    argv = pi_backend.resolve_pi_argv()
    if not argv:
        return {"accepted": False, "error": "未找到 pi CLI"}

    parent_file, cwd = _subagent_parent(req.get("piPid"))
    cwd = cwd or str(config_store.get_projectless_dir())
    max_turns = int(spec.get("maxTurns") or SUBAGENT_MAX_TURNS)

    run = {"childId": child_id, "expert": expert, "label": label, "task": task, "model": model,
           "maxTurns": max_turns, "status": "running", "turns": 0, "result": "", "started": time.time(),
           "parentSessionFile": parent_file, "requestId": req.get("id"), "error": ""}
    _publish_child(ctrl, run)
    with lock:
        runs[child_id] = run

    def worker() -> None:
        from pi_backend import build_rpc_args
        try:
            args = build_rpc_args(argv, launch["system_prompt"], ["--no-session", "--tools", ",".join(launch["tools"])],
                                  mcp_enabled=False, skills_mode="off", codemode_mode="off")
            if model.get("id"):
                prov = model.get("provider") or "custom"
                args += ["--provider", prov, "--model", model["id"]]
            _run_child_process(argv, args, cwd, run, max_turns)
        except Exception as exc:  # noqa: BLE001
            run["status"] = "error"
            run["error"] = str(exc)[:500]
        finally:
            run["finished"] = time.time()
            with lock:
                runs.pop(child_id, None)
            try:
                (ctrl / f"run-{child_id}.json").unlink(missing_ok=True)
            except OSError:
                pass
            _publish_child(ctrl, run)

    threading.Thread(target=worker, name=f"pix-subagent-{child_id}", daemon=True).start()
    return {"accepted": True, "childId": child_id, "label": label}


def run_summary(run: dict) -> dict:
    return {"childId": run["childId"], "expert": run["expert"], "label": run["label"], "status": run["status"],
            "model": (run.get("model") or {}).get("id"), "turns": run.get("turns", 0),
            "elapsed": round(time.time() - run.get("started", time.time()), 1)}


def _run_child_process(argv: list[str], args: list[str], cwd: str, run: dict, max_turns: int) -> None:
    """Drive `pi --mode rpc` synchronously: one prompt, count turns, capture the final assistant text."""
    import subprocess

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([argv[0], *args, "--mode", "rpc"], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            creationflags=flags)
    try:
        proc.stdin.write(json.dumps({"id": "sub-1", "type": "prompt", "message": run["task"]}) + "\n")
        proc.stdin.flush()
        deadline = time.monotonic() + 900
        for line in proc.stdout:
            if time.monotonic() > deadline or run.get("status") == "aborted":
                break
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            et = rec.get("type")
            if et == "agent_start":
                run["turns"] += 1
                if run["turns"] > max_turns:
                    try:
                        proc.stdin.write(json.dumps({"id": "sub-abort", "type": "abort"}) + "\n")
                        proc.stdin.flush()
                    except OSError:
                        pass
                    run["error"] = f"超过回合上限 ({max_turns})"
            elif et == "message_end" and isinstance(rec.get("message"), dict) and rec["message"].get("role") == "assistant":
                content = rec["message"].get("content")
                text = ""
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    text = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                if text.strip():
                    if len(text) > SUBAGENT_LOCAL_CHARS:
                        text = config_store.redact_sensitive_text(text)
                    run["result"] = text[:SUBAGENT_LOCAL_CHARS]
                    run["storageTruncated"] = len(text) > SUBAGENT_LOCAL_CHARS
            elif et == "agent_settled":
                break
        if run["status"] == "running":
            run["status"] = "error" if run.get("error") else "done"
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                proc.kill()


def _kill_children(runs: dict, lock: threading.Lock) -> None:
    with lock:
        for run in runs.values():
            if run.get("status") == "running":
                run["status"] = "aborted"


HOST_REF: list = [None]  # set by install_bridges


def start_bridges(host) -> None:
    """Start the polling bridge task once an asyncio event loop is running (idempotent)."""
    if getattr(host, "closing", False):
        return
    existing = getattr(host, "bridge_task", None)
    if existing is not None and not existing.done():
        return
    loop_fn = getattr(host, "_bridge_loop", None)
    if not callable(loop_fn):
        return
    host.bridge_task = asyncio.get_running_loop().create_task(loop_fn())


def install_bridges(host) -> None:
    HOST_REF[0] = host
    polls = [install_superagent_bridge(host), install_subagent_bridge(host)]

    async def loop() -> None:
        while not host.closing:
            for poll in polls:
                try:
                    await poll()
                except Exception:  # noqa: BLE001 — the bridge must never stop
                    log.warning("bridge poll failed", exc_info=True)
            await asyncio.sleep(POLL_INTERVAL_S)

    host._bridge_loop = loop
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        # create_web_app() is called synchronously before asyncio.run(); app.on_startup invokes start_bridges(host).
        host.bridge_task = None
        return
    host.bridge_task = running.create_task(loop())
