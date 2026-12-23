"""Web Host REST + Streaming WebSocket routes for Pix Native Plugin `pix-remote-ssh`."""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from aiohttp import WSMsgType, web

import config_store
import ssh_remote_exec as remote_exec
import ssh_remote_store as store

_NO_STORE = {"Cache-Control": "no-store"}
_CWD_MARKER = "__PIX_CWD__:"


def _plugin_enabled() -> bool:
    return config_store.get_market_native_enabled(store.PLUGIN_ID)


def _disabled_response() -> web.Response:
    return web.json_response(
        {"ok": False, "error": "SSH 远程开发插件已在插件市场中停用，请先启用。"},
        status=403,
        headers=_NO_STORE,
    )


def register_ssh_routes(app: web.Application) -> None:
    async def api_hosts(_req: web.Request) -> web.Response:
        enabled = _plugin_enabled()
        hosts = await asyncio.to_thread(store.list_hosts)
        binaries = await asyncio.to_thread(remote_exec.find_ssh_binaries)
        cfg_entries = await asyncio.to_thread(store.parse_local_ssh_config)
        return web.json_response({
            "ok": True,
            "enabled": enabled,
            "binaries": binaries,
            "hosts": hosts,
            "ssh_config_count": len(cfg_entries),
        }, headers=_NO_STORE)

    async def api_upsert_host(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        try:
            body = await req.json()
            rec = await asyncio.to_thread(store.upsert_host, body if isinstance(body, dict) else {})
            result: dict[str, Any] = {"ok": True, "host": rec}
            if isinstance(body, dict) and body.get("test_now"):
                result["test"] = await asyncio.to_thread(remote_exec.test_connection, rec["id"])
                result["host"] = result["test"].get("host") or rec
            return web.json_response(result, headers=_NO_STORE)
        except (ValueError, OSError, RuntimeError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_delete_host(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        ok = await asyncio.to_thread(store.delete_host, hid)
        if not ok:
            return web.json_response({"ok": False, "error": "主机不存在"}, status=404, headers=_NO_STORE)
        return web.json_response({"ok": True}, headers=_NO_STORE)

    async def api_set_default(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            body = await req.json()
        except ValueError:
            body = {}
        try:
            lp = body.get("local_project") if isinstance(body, dict) and "local_project" in body else None
            rec = await asyncio.to_thread(store.set_default_host, hid, local_project=lp)
            return web.json_response({"ok": True, "host": rec}, headers=_NO_STORE)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404, headers=_NO_STORE)

    async def api_test_host(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            res = await asyncio.to_thread(remote_exec.test_connection, hid)
            return web.json_response(res, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_inspect_host(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        cwd = req.query.get("cwd", "").strip()
        try:
            res = await asyncio.to_thread(remote_exec.inspect_host, hid, cwd=cwd)
            return web.json_response(res, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_exec_host(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            body = await req.json()
            res = await asyncio.to_thread(
                remote_exec.exec_remote,
                hid,
                str(body.get("command") or ""),
                cwd=str(body.get("cwd") or ""),
                timeout=int(body.get("timeout") or 90),
                source="ui",
                confirm_dangerous=bool(body.get("confirm_dangerous", False)),
            )
            return web.json_response(res, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_install_key(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            res = await asyncio.to_thread(remote_exec.install_ssh_key, hid)
            return web.json_response(res, status=200 if res.get("ok") else 400, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_list_files(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        path = req.query.get("path", "").strip()
        try:
            res = await asyncio.to_thread(remote_exec.list_remote_dir, hid, path)
            return web.json_response(res, status=200 if res.get("ok") else 400, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_read_file(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        path = req.query.get("path", "").strip()
        offset = int(req.query.get("offset", "1") or "1")
        limit = int(req.query.get("limit", "400") or "400")
        try:
            res = await asyncio.to_thread(remote_exec.read_remote_file, hid, path, offset=offset, limit=limit)
            return web.json_response(res, status=200 if res.get("ok") else 400, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_write_file(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            body = await req.json()
            res = await asyncio.to_thread(
                remote_exec.write_remote_file,
                hid,
                str(body.get("path") or ""),
                str(body.get("content") or ""),
                source="ui",
            )
            return web.json_response(res, status=200 if res.get("ok") else 400, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_sync_project(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            body = await req.json()
            extra = body.get("extra_excludes") if isinstance(body, dict) else None
            res = await asyncio.to_thread(
                remote_exec.sync_project_to_remote,
                hid,
                local_dir=str(body.get("local_dir") or "") if isinstance(body, dict) else "",
                remote_dir=str(body.get("remote_dir") or "") if isinstance(body, dict) else "",
                extra_excludes=extra if isinstance(extra, list) else None,
                source="ui",
            )
            return web.json_response(res, status=200 if res.get("ok") else 400, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_transfer_file(req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        hid = req.match_info["id"]
        try:
            body = await req.json()
            res = await asyncio.to_thread(
                remote_exec.transfer_file,
                hid,
                str(body.get("direction") or ""),
                str(body.get("local_path") or ""),
                str(body.get("remote_path") or ""),
                source="ui",
            )
            return web.json_response(res, status=200 if res.get("ok") else 400, headers=_NO_STORE)
        except (ValueError, RuntimeError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    async def api_history(req: web.Request) -> web.Response:
        host_id = req.query.get("host_id", "").strip()
        limit = int(req.query.get("limit", "50") or "50")
        items = await asyncio.to_thread(store.list_history, host_id, limit)
        return web.json_response({"ok": True, "items": items}, headers=_NO_STORE)

    async def api_import_config(_req: web.Request) -> web.Response:
        if not _plugin_enabled():
            return _disabled_response()
        imported = await asyncio.to_thread(store.import_local_ssh_config)
        return web.json_response({"ok": True, "count": len(imported), "hosts": store.list_hosts()}, headers=_NO_STORE)

    # ---- Real-time Streaming Remote Console WebSocket (/ws/ssh/{id})
    async def ws_ssh_console(req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25)
        await ws.prepare(req)
        hid = req.match_info["id"]
        if not _plugin_enabled():
            await ws.send_json({"type": "error", "message": "SSH 远程开发插件已停用"})
            await ws.close()
            return ws
        host_rec = store.get_host(hid, include_secrets=True)
        if host_rec is None:
            await ws.send_json({"type": "error", "message": f"未找到 SSH 主机: {hid}"})
            await ws.close()
            return ws

        cur_cwd = str(host_rec.get("default_cwd") or "~")
        active_proc: dict[str, asyncio.subprocess.Process | None] = {"proc": None}
        active_task: dict[str, asyncio.Task | None] = {"task": None}

        async def _send(payload: dict[str, Any]) -> None:
            if not ws.closed:
                await ws.send_json(payload)

        await _send({"type": "ready", "host": store.public_host(host_rec), "cwd": cur_cwd})

        async def _run_command(cmd: str, cwd: str, confirm_dangerous: bool) -> None:
            nonlocal cur_cwd
            danger = store.detect_dangerous_command(cmd)
            if danger and not confirm_dangerous:
                await _send({"type": "blocked", "command": cmd, "reason": danger})
                return

            fresh = store.get_host(hid, include_secrets=True) or host_rec
            eff_cwd = str(cwd or cur_cwd or "~").strip() or "~"
            wrapped = (
                f"cd {remote_exec._posix_path_expr(eff_cwd)} 2>/dev/null || true; "
                f"{cmd}\n"
                f"__pix_rc=$?\n"
                f"printf '\\n{_CWD_MARKER}%s\\n' \"$(pwd)\"\n"
                f"exit $__pix_rc"
            )
            t0 = time.monotonic()
            preview_chunks: list[str] = []
            new_cwd = eff_cwd
            await _send({"type": "start", "command": cmd, "cwd": eff_cwd})
            try:
                with remote_exec.ssh_auth_env(fresh) as (env, askpass_mode):
                    argv = remote_exec.build_ssh_argv(fresh, wrapped, use_password=askpass_mode)
                    proc = await asyncio.create_subprocess_exec(
                        *argv,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                        creationflags=remote_exec._creation_flags() if os.name == "nt" else 0,
                    )
                    active_proc["proc"] = proc

                    async def _pump(stream: asyncio.StreamReader | None, kind: str) -> None:
                        nonlocal new_cwd
                        if stream is None:
                            return
                        while True:
                            line_b = await stream.readline()
                            if not line_b:
                                break
                            line = line_b.decode("utf-8", errors="replace")
                            if kind == "stdout" and _CWD_MARKER in line:
                                idx = line.find(_CWD_MARKER)
                                before = line[:idx]
                                after = line[idx + len(_CWD_MARKER):].strip()
                                if after:
                                    new_cwd = after
                                if before:
                                    preview_chunks.append(before)
                                    await _send({"type": "stdout", "data": before})
                                continue
                            if len(preview_chunks) < 40:
                                preview_chunks.append(line)
                            await _send({"type": kind, "data": line})

                    await asyncio.gather(_pump(proc.stdout, "stdout"), _pump(proc.stderr, "stderr"))
                    rc = await proc.wait()
            except asyncio.CancelledError:
                proc = active_proc.get("proc")
                if proc is not None and proc.returncode is None:
                    proc.terminate()
                await _send({"type": "exit", "code": 130, "cwd": cur_cwd, "aborted": True, "duration_ms": int((time.monotonic() - t0) * 1000)})
                return
            except Exception as exc:  # noqa: BLE001
                await _send({"type": "error", "message": str(exc)})
                return
            finally:
                active_proc["proc"] = None

            cur_cwd = new_cwd
            dur = int((time.monotonic() - t0) * 1000)
            if rc == 0:
                store.update_host_status(fresh["id"], status="online", error="", connected=True)
            elif rc == 255:
                store.update_host_status(fresh["id"], status="error", error="".join(preview_chunks)[-240:] or "SSH 连接失败")
            store.append_history(
                host_id=fresh["id"],
                host_label=fresh["name"],
                command=cmd,
                cwd=eff_cwd,
                exit_code=rc,
                duration_ms=dur,
                source="ui",
                output_preview="".join(preview_chunks),
            )
            await _send({"type": "exit", "code": rc, "cwd": cur_cwd, "duration_ms": dur})

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                mtype = str(data.get("type") or "")
                if mtype == "exec":
                    cmd = str(data.get("command") or "").strip()
                    if not cmd:
                        continue
                    prev = active_task.get("task")
                    if prev is not None and not prev.done():
                        await _send({"type": "error", "message": "上一条命令仍在运行，请先等待完成或点击中断。"})
                        continue
                    active_task["task"] = asyncio.create_task(
                        _run_command(cmd, str(data.get("cwd") or cur_cwd), bool(data.get("confirm_dangerous", False)))
                    )
                elif mtype == "abort":
                    proc = active_proc.get("proc")
                    if proc is not None and proc.returncode is None:
                        proc.terminate()
                    task = active_task.get("task")
                    if task is not None and not task.done():
                        task.cancel()
        finally:
            proc = active_proc.get("proc")
            if proc is not None and proc.returncode is None:
                proc.terminate()
            task = active_task.get("task")
            if task is not None and not task.done():
                task.cancel()
        return ws

    app.router.add_get("/api/ssh/hosts", api_hosts)
    app.router.add_post("/api/ssh/hosts", api_upsert_host)
    app.router.add_delete("/api/ssh/hosts/{id}", api_delete_host)
    app.router.add_post("/api/ssh/hosts/{id}/default", api_set_default)
    app.router.add_post("/api/ssh/hosts/{id}/test", api_test_host)
    app.router.add_get("/api/ssh/hosts/{id}/inspect", api_inspect_host)
    app.router.add_post("/api/ssh/hosts/{id}/exec", api_exec_host)
    app.router.add_post("/api/ssh/hosts/{id}/install-key", api_install_key)
    app.router.add_get("/api/ssh/hosts/{id}/files", api_list_files)
    app.router.add_get("/api/ssh/hosts/{id}/file", api_read_file)
    app.router.add_post("/api/ssh/hosts/{id}/file", api_write_file)
    app.router.add_post("/api/ssh/hosts/{id}/sync", api_sync_project)
    app.router.add_post("/api/ssh/hosts/{id}/transfer", api_transfer_file)
    app.router.add_get("/api/ssh/history", api_history)
    app.router.add_post("/api/ssh/import-config", api_import_config)
    app.router.add_get("/ws/ssh/{id}", ws_ssh_console)
