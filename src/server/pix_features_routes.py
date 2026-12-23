"""Routes for ported Pix desktop capabilities (UML SVG, Codex sync, Changelog, Setup Wizard, LAN Update Station, Algorithm Feedback)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aiohttp import web

import algorithm_feedback
import changelog
import codex_migrator
import config_store
import pi_backend
import base64
import ide_opener
import uml_parser
import uml_svg
import update_station
from version import __version__

_NO_STORE = {"Cache-Control": "no-store"}
_STATION_KEY = web.AppKey("pix_update_station", update_station.UpdateStation)


def register_pix_features_routes(app: web.Application) -> None:
    station = update_station.UpdateStation()
    app[_STATION_KEY] = station

    async def _cleanup_station(_app: web.Application) -> None:
        await asyncio.to_thread(station.stop)

    app.on_cleanup.append(_cleanup_station)

    # ---- Offline Official Mermaid v11 bundle + UML rendering ----
    async def api_uml_mermaid_js(_req: web.Request) -> web.StreamResponse:
        gz = Path(config_store.asset_path("uml/mermaid.min.js.gz"))
        if gz.is_file():
            return web.Response(
                body=await asyncio.to_thread(gz.read_bytes),
                headers={
                    "Content-Type": "application/javascript; charset=utf-8",
                    "Content-Encoding": "gzip",
                    "Cache-Control": "public, max-age=86400",
                },
            )
        plain = Path(config_store.asset_path("uml/mermaid.min.js"))
        if plain.is_file():
            return web.FileResponse(plain, headers={"Cache-Control": "public, max-age=86400"})
        return web.Response(status=404, text="// mermaid bundle not found")

    async def api_uml_render(req: web.Request) -> web.Response:
        body = await req.json()
        code = str(body.get("code") or "")
        lang = str(body.get("lang") or "")
        if len(code) > 200_000:
            return web.json_response({"ok": False, "error": "diagram too large"}, status=400)
        if uml_parser.is_mermaid_diagram(code, lang):
            def _render_mmd() -> dict[str, Any] | None:
                try:
                    import hashlib, mermaid_engine
                    out_dir = config_store.PIX_DIR / "uml_cache"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    key = hashlib.sha256(f"mmd11|{code.strip()}".encode("utf-8")).hexdigest()[:20]
                    out_png = out_dir / f"{key}.png"
                    if not (out_png.is_file() and out_png.stat().st_size > 64):
                        if not mermaid_engine.render_mermaid_to_png(code.strip(), out_png):
                            return None
                    if out_png.is_file() and out_png.stat().st_size > 64:
                        b64 = base64.b64encode(out_png.read_bytes()).decode("ascii")
                        return {"ok": True, "kind": "mermaid", "data_uri": f"data:image/png;base64,{b64}", "svg": ""}
                except Exception:
                    return None
                return None
            mmd_res = await asyncio.to_thread(_render_mmd)
            if mmd_res:
                return web.json_response(mmd_res)
        res = await asyncio.to_thread(uml_svg.render_uml_payload, code, lang)
        if not res:
            return web.json_response({"ok": False})
        return web.json_response(res)

    # ---- Clickable filepath IDE opener (VS Code / Cursor / JetBrains with :line:col) ----
    async def api_open_file(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        raw_path = str((body or {}).get("path") or "").strip()
        proj = str((body or {}).get("project") or "").strip()
        if not raw_path:
            return web.json_response({"ok": False, "error": "missing path"}, status=400)
        res = await asyncio.to_thread(ide_opener.open_file_in_ide, raw_path, project_root=proj)
        return web.json_response(res, status=200 if res.get("ok") else 404, headers=_NO_STORE)

    # ---- Reveal/open a local file or its folder from chat links (exe links are never executed) ----
    async def api_reveal_path(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "invalid options"}, status=400)
        raw_path = str(body.get("path") or "").strip()
        proj = str(body.get("project") or "").strip()
        if not raw_path:
            return web.json_response({"ok": False, "error": "missing path"}, status=400)
        res = await asyncio.to_thread(ide_opener.reveal_local_path, raw_path, project_root=proj,
                                      open_document=body.get("reveal_only") is not True)
        return web.json_response(res, status=200 if res.get("ok") else 404, headers=_NO_STORE)

    # ---- Codex migrator ----
    async def api_codex_detect(_req: web.Request) -> web.Response:
        data = await asyncio.to_thread(codex_migrator.detect_codex_data)
        return web.json_response(data, headers=_NO_STORE)

    async def api_codex_sync(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "invalid options"}, status=400)
        allowed = {
            "sync_agents_md", "sync_providers_models", "sync_settings",
            "sync_skills", "sync_mcps", "sync_projects", "sync_sessions",
            "incremental_sessions", "include_projectless", "selected_project_paths",
        }
        opts = {k: body[k] for k in allowed if k in body}
        result = await asyncio.to_thread(codex_migrator.sync_selective, opts)
        return web.json_response({"ok": True, "result": result}, headers=_NO_STORE)

    # ---- Changelog ----
    async def api_changelog(req: web.Request) -> web.Response:
        force = req.query.get("force") == "1"
        entries = await asyncio.to_thread(changelog.load, force)
        return web.json_response({"entries": entries, "latest": changelog.latest_line()}, headers=_NO_STORE)

    # ---- Setup Wizard ----
    async def api_setup_status(_req: web.Request) -> web.Response:
        def _inspect() -> dict[str, Any]:
            pi_argv = pi_backend.resolve_pi_argv()
            auth = config_store.read_auth()
            has_auth = isinstance(auth, dict) and any(
                isinstance(v, dict) and bool(v.get("key") or v.get("access"))
                for v in auth.values()
            )
            custom = config_store.load_custom_providers()
            has_custom = any(
                isinstance(v, dict) and (bool(v.get("apiKey")) or bool(v.get("models")))
                for v in custom.values()
            )
            default_model = config_store.get_default_model()
            return {
                "pi_installed": pi_argv is not None,
                "pi_path": " ".join(pi_argv) if pi_argv else "",
                "node_installed": pi_backend.has_node(),
                "npm_installed": pi_backend.has_npm(),
                "has_providers": bool(has_auth or has_custom),
                "has_default_model": default_model is not None,
                "default_model": {"provider": default_model[0], "id": default_model[1]} if default_model else None,
            }

        return web.json_response(await asyncio.to_thread(_inspect), headers=_NO_STORE)

    async def api_setup_install_pi(_req: web.Request) -> web.Response:
        argv = pi_backend.npm_install_argv()
        if not argv:
            return web.json_response(
                {"ok": False, "error": "未检测到 npm，请先安装 Node.js LTS。", "log": ""},
                status=400,
            )
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                raw, _ = await asyncio.wait_for(proc.communicate(), timeout=180.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return web.json_response({"ok": False, "error": "安装超时 (180s)", "log": ""}, status=504)
            log_text = raw.decode("utf-8", errors="replace")[-16_000:]
            pi_argv = await asyncio.to_thread(pi_backend.resolve_pi_argv)
            return web.json_response({
                "ok": proc.returncode == 0 and pi_argv is not None,
                "code": proc.returncode,
                "log": log_text,
                "pi_installed": pi_argv is not None,
                "pi_path": " ".join(pi_argv) if pi_argv else "",
            })
        except OSError as exc:
            return web.json_response({"ok": False, "error": str(exc), "log": ""}, status=500)

    # ---- LAN Update Station ----
    async def api_update_status(_req: web.Request) -> web.Response:
        def _read() -> dict[str, Any]:
            cfg = config_store.load_pix_config()
            manifest = update_station.read_manifest()
            return {
                "version": __version__,
                "running": station.running,
                "port": station.port,
                "updates_dir": str(update_station.updates_dir()),
                "manifest": manifest,
                "station_url": str(cfg.get("update_station_url") or ""),
            }

        return web.json_response(await asyncio.to_thread(_read), headers=_NO_STORE)

    async def api_update_start(req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        raw_port = body.get("port") if isinstance(body, dict) else None
        try:
            port = int(raw_port) if raw_port is not None else int(config_store.load_pix_config().get("update_station_port") or 8519)
        except (TypeError, ValueError):
            port = 8519
        ok, msg = await asyncio.to_thread(station.start, port)
        return web.json_response({"ok": ok, "message": msg, "running": station.running, "port": station.port}, headers=_NO_STORE)

    async def api_update_stop(_req: web.Request) -> web.Response:
        await asyncio.to_thread(station.stop)
        return web.json_response({"ok": True, "running": False, "port": 0}, headers=_NO_STORE)

    async def api_update_check(req: web.Request) -> web.Response:
        body = await req.json()
        raw_url = str(body.get("url") or "").strip() if isinstance(body, dict) else ""
        try:
            base = update_station.normalize_station_url(raw_url)
            config_store.update_pix_config(lambda cur: cur.__setitem__("update_station_url", base))
            manifest = await asyncio.to_thread(update_station.client_check, base, 6.0, local_version=__version__)
            return web.json_response({"ok": True, "url": base, "update_available": manifest is not None, "manifest": manifest}, headers=_NO_STORE)
        except update_station.UpdateError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    # ---- Algorithm Feedback ----
    async def api_feedback_list(req: web.Request) -> web.Response:
        proj = req.query.get("project", "").strip()
        if not proj or config_store.is_projectless(proj) or config_store.is_virtual_project(proj):
            return web.json_response({"items": []}, headers=_NO_STORE)
        try:
            items = await asyncio.to_thread(algorithm_feedback.list_algorithm_feedback, proj, 20)
        except (OSError, ValueError):
            items = []
        return web.json_response({"items": items}, headers=_NO_STORE)

    async def api_feedback_save(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "invalid body"}, status=400)
        proj = str(body.get("project") or "").strip()
        score = body.get("score")
        comment = str(body.get("comment") or "")
        evolution = body.get("evolution")
        task_context = body.get("task_context")
        try:
            rec = await asyncio.to_thread(
                algorithm_feedback.save_algorithm_feedback,
                proj, evolution, score, comment, task_context,
            )
            return web.json_response({"ok": True, "record": rec}, headers=_NO_STORE)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)

    app.router.add_get("/api/uml/mermaid.min.js", api_uml_mermaid_js)
    app.router.add_post("/api/uml/render", api_uml_render)
    # ---- Open external http(s)/mailto URL in system default browser ----
    async def api_open_external(req: web.Request) -> web.Response:
        import os, re, webbrowser
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        raw = str((body or {}).get("url") or "").strip()
        if not raw or any(ord(c) < 32 or ord(c) == 127 for c in raw) or not re.match(r"^(?:https?://|mailto:)", raw, re.I):
            return web.json_response({"ok": False, "error": "unsupported url"}, status=400)
        def _open() -> bool:
            try:
                if os.name == "nt":
                    os.startfile(raw)  # type: ignore[attr-defined]
                    return True
            except OSError:
                pass
            return bool(webbrowser.open_new_tab(raw))
        ok = await asyncio.to_thread(_open)
        return web.json_response({"ok": ok}, status=200 if ok else 500, headers=_NO_STORE)

    app.router.add_post("/api/open-file", api_open_file)
    app.router.add_post("/api/reveal-path", api_reveal_path)
    app.router.add_post("/api/open-external", api_open_external)
    app.router.add_get("/api/codex/detect", api_codex_detect)
    app.router.add_post("/api/codex/sync", api_codex_sync)
    app.router.add_get("/api/changelog", api_changelog)
    app.router.add_get("/api/setup/status", api_setup_status)
    app.router.add_post("/api/setup/install-pi", api_setup_install_pi)
    app.router.add_get("/api/update-station/status", api_update_status)
    app.router.add_post("/api/update-station/start", api_update_start)
    app.router.add_post("/api/update-station/stop", api_update_stop)
    app.router.add_post("/api/update-station/check", api_update_check)
    app.router.add_get("/api/neural-flow/feedback", api_feedback_list)
    app.router.add_post("/api/neural-flow/feedback", api_feedback_save)
