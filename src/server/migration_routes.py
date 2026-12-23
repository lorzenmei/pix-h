"""Help → local data migration: inspect, export and restore a portable zip."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import tempfile
import zipfile

from aiohttp import web

import config_store
import migration

_NO_STORE = {"Cache-Control": "no-store"}
_PREFIX = "/api/migration"
_LOG = logging.getLogger(__name__)


def register_migration_routes(app: web.Application) -> None:
    async def info(_req: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(migration.inspect), headers=_NO_STORE)

    async def export(_req: web.Request) -> web.StreamResponse:
        try:
            path = await asyncio.to_thread(migration.export_zip)
        except migration.ExportLimitError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=413, headers=_NO_STORE)
        except FileNotFoundError:
            _LOG.exception("A migration export source disappeared")
            return web.json_response({"ok": False, "error": "打包时有源文件被移动或删除，请重试。"},
                                     status=409, headers=_NO_STORE)
        except OSError as exc:
            _LOG.exception("Migration export I/O failure")
            return web.json_response({"ok": False, "error": f"迁移包读写失败: {exc.strerror or exc}"},
                                     status=500, headers=_NO_STORE)
        except Exception:
            _LOG.exception("Could not generate migration package")
            return web.json_response({"ok": False, "error": "迁移包生成失败，请重试。"},
                                     status=500, headers=_NO_STORE)
        return web.FileResponse(path, headers={
            **_NO_STORE,
            "Content-Disposition": f'attachment; filename="{path.name}"',
            "Content-Type": "application/zip",
        })

    async def restore(req: web.Request) -> web.Response:
        mode = req.query.get("mode", "merge")
        if mode not in ("merge", "replace"):
            return web.json_response({"ok": False, "error": "mode 必须是 merge 或 replace"},
                                     status=400, headers=_NO_STORE)
        upload_dir = Path(config_store.PIX_DIR) / "migration_imports"
        upload_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="upload-", suffix=".zip", dir=upload_dir)
        path = Path(name)
        total = 0
        try:
            with open(fd, "wb") as out:
                async for chunk in req.content.iter_chunked(1024 * 1024):
                    total += len(chunk)
                    if total > migration.MAX_UPLOAD:
                        raise ValueError("迁移包过大")
                    out.write(chunk)
            if total == 0:
                raise ValueError("迁移包为空")
            result = await asyncio.to_thread(migration.import_zip, path, mode)
            return web.json_response(result, headers=_NO_STORE)
        except zipfile.BadZipFile:
            return web.json_response({"ok": False, "error": "迁移包损坏或未下载完整，请重新生成。"},
                                     status=400, headers=_NO_STORE)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400, headers=_NO_STORE)
        except OSError as exc:
            return web.json_response({"ok": False, "error": f"迁移包读写失败: {exc}"},
                                     status=500, headers=_NO_STORE)
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    app.router.add_get(f"{_PREFIX}/info", info)
    app.router.add_get(f"{_PREFIX}/export", export)
    app.router.add_post(f"{_PREFIX}/import", restore)
