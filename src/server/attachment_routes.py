"""Local file & clipboard attachment inspection, upload, and multimodal prompt preparation.

Mirrors the original desktop Pix composer attachment pipeline (`_add_attachment`,
`_refresh_attach_row`, `_build_prompt`) while remaining 100% Qt-free and
pure-stdlib safe when Pillow is absent (e.g. packaged PyInstaller builds).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import mimetypes
import os
from pathlib import Path
import re
import stat
import time
from typing import Any
from urllib.parse import quote

from aiohttp import web

import config_store
import model_capabilities

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".3gp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus", ".weba"}
OFFICE_EXTS = {".docx", ".xlsx", ".pptx"}
MAX_ATTACHMENTS = 8
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_UPLOAD_BYTES = 45 * 1024 * 1024
_MAX_TEXT_PREVIEW_BYTES = 256 * 1024
_MAX_DOC_PREVIEW_CHARS = 64 * 1024

_INLINE_ORIGINAL_BYTES = 512 * 1024
_FALLBACK_PREVIEW_MAX_BYTES = 2 * 1024 * 1024
_THUMB_MAX_EDGE = 800
_MAX_UPLOAD_B64_CHARS = 4 * ((MAX_UPLOAD_BYTES + 2) // 3)
_NO_STORE = {"Cache-Control": "no-store"}

_MIME_DEFAULT_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/json": ".json",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}

_WIN_RESERVED_STEMS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _guess_mime(path: Path, fallback_mime: str = "") -> str:
    norm = getattr(model_capabilities, "_normalize_mime", None)
    mime = norm(path) if callable(norm) else (mimetypes.guess_type(path.name)[0] or "application/octet-stream")
    if mime == "application/octet-stream" and fallback_mime:
        cleaned = fallback_mime.split(";", 1)[0].strip().lower()
        if re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", cleaned):
            return cleaned
    return mime


def _build_image_preview_url(path: Path, mime: str, size: int) -> str | None:
    """Build an inline data URI for image thumbnail/lightbox previews without requiring PIL."""
    if size <= 0 or size > MAX_IMAGE_BYTES:
        return None
    if size <= _INLINE_ORIGINAL_BYTES:
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    # For larger images (> 512KB), prefer a crisp Pillow thumbnail when available.
    try:
        from PIL import Image, ImageOps  # type: ignore[import-not-found]

        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((_THUMB_MAX_EDGE, _THUMB_MAX_EDGE))
            has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
            buf = io.BytesIO()
            if has_alpha:
                img.convert("RGBA").save(buf, format="PNG", optimize=True)
                out_mime = "image/png"
            else:
                img.convert("RGB").save(buf, format="JPEG", quality=82, optimize=True)
                out_mime = "image/jpeg"
            return f"data:{out_mime};base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"
    except Exception:
        pass

    # Pure-stdlib fallback when Pillow is unavailable or cannot decode the format.
    if size <= _FALLBACK_PREVIEW_MAX_BYTES:
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    return None


def _sanitize_upload_filename(raw_name: str, mime: str = "") -> str:
    """Strip directory traversal and unsafe characters, preserving a clean stem and extension."""
    cleaned = str(raw_name or "").replace("\x00", "").replace("\\", "/")
    parts = [seg.strip() for seg in cleaned.split("/") if seg.strip() and seg.strip() not in (".", "..")]
    base = parts[-1] if parts else ""

    # Remove any lingering dot-dot sequences and control/filesystem-unsafe characters.
    base = re.sub(r"\.{2,}", ".", base)
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")

    p = Path(base) if base else Path("")
    raw_stem = p.stem if base else ""
    raw_ext = p.suffix.lower() if base else ""

    stem = re.sub(r"[^\w\-]+", "_", raw_stem, flags=re.UNICODE).strip("._-")[:64]
    ext = re.sub(r"[^a-z0-9]+", "", raw_ext.lstrip("."))[:12]
    ext = f".{ext}" if ext else ""

    if not ext and mime:
        clean_mime = mime.split(";", 1)[0].strip().lower()
        ext = _MIME_DEFAULT_EXT.get(clean_mime) or (mimetypes.guess_extension(clean_mime) or "")
        ext = ext.lower() if re.fullmatch(r"\.[a-z0-9]{1,12}", ext.lower()) else ""

    if not stem:
        stem = "image" if (mime.lower().startswith("image/") or ext in IMAGE_EXTS) else "attachment"
    if stem.upper() in _WIN_RESERVED_STEMS:
        stem = f"_{stem}"

    return f"{stem}{ext}"


def _inspect_single_file(path: Path, *, caps: dict[str, bool], prewarm: bool = True) -> dict[str, Any]:
    resolved = path.resolve()
    size = resolved.stat().st_size
    is_image = resolved.suffix.lower() in IMAGE_EXTS
    mime = _guess_mime(resolved)
    _icon, mode_desc = model_capabilities.describe_attachment_handling(resolved, caps)
    badge = (mode_desc.split(" ", 1)[0] if mode_desc else "File").strip()

    if prewarm and not is_image:
        model_capabilities.prewarm_attachment_async(str(resolved))

    item: dict[str, Any] = {
        "path": str(resolved),
        "name": resolved.name,
        "size": size,
        "is_image": is_image,
        "mime": mime,
        "badge": badge,
        "mode_desc": mode_desc,
    }
    if is_image:
        preview_url = _build_image_preview_url(resolved, mime, size)
        if preview_url:
            item["preview_url"] = preview_url
    return item


def _inspect_paths_sync(paths: list[Any], provider: str, model: str) -> tuple[list[dict[str, Any]], list[str]]:
    caps = model_capabilities.get_model_capabilities(provider, model)
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()

    for raw in paths:
        if len(items) >= MAX_ATTACHMENTS:
            warnings.append(f"附件数量已达上限 ({MAX_ATTACHMENTS})，已跳过其余文件")
            break
        if not isinstance(raw, str) or not raw.strip():
            warnings.append("附件路径无效，已跳过")
            continue
        p = Path(raw.strip())
        try:
            if not p.is_file():
                warnings.append(f"附件不存在或不是文件: {raw}")
                continue
            resolved = p.resolve()
            key = os.path.normcase(str(resolved))
            if key in seen:
                continue
            size = resolved.stat().st_size
        except OSError:
            warnings.append(f"无法读取附件: {raw}")
            continue

        if resolved.suffix.lower() in IMAGE_EXTS and size > MAX_IMAGE_BYTES:
            warnings.append(f"图片超过 15MB，已跳过: {resolved.name}")
            continue

        seen.add(key)
        items.append(_inspect_single_file(resolved, caps=caps, prewarm=True))

    return items, warnings


def _decode_upload_base64(raw_b64: str) -> tuple[bytes, str]:
    extracted_mime = ""
    payload = raw_b64.strip()
    if payload.startswith("data:") and ";base64," in payload[:128]:
        header, payload = payload.split(";base64,", 1)
        extracted_mime = header[5:].split(";", 1)[0].strip().lower()

    # Fast pre-decode size bound before allocating stripped/decoded buffers.
    max_raw_chars = _MAX_UPLOAD_B64_CHARS + (_MAX_UPLOAD_B64_CHARS // 60) + 128
    if len(payload) > max_raw_chars:
        raise OverflowError("文件超过 45MB 上传上限")

    compact = re.sub(r"\s+", "", payload)
    if len(compact) > _MAX_UPLOAD_B64_CHARS + 4:
        raise OverflowError("文件超过 45MB 上传上限")

    try:
        raw_bytes = base64.b64decode(compact, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("无效的 Base64 文件内容") from exc

    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise OverflowError("文件超过 45MB 上传上限")
    return raw_bytes, extracted_mime


def _save_upload_sync(
    name: str,
    mime: str,
    raw_bytes: bytes,
    *,
    provider: str,
    model: str,
) -> dict[str, Any]:
    clipboard_dir = (config_store.PIX_DIR / "clipboard").resolve()
    clipboard_dir.mkdir(parents=True, exist_ok=True)

    safe_name = _sanitize_upload_filename(name, mime)
    ts = int(time.time() * 1000)
    digest = hashlib.sha256(raw_bytes).hexdigest()[:8]
    final_name = f"clip-{ts}-{digest}-{safe_name}"

    dest = (clipboard_dir / final_name).resolve()
    if dest.parent != clipboard_dir:
        raise ValueError("非法的附件文件名")

    dest.write_bytes(raw_bytes)
    caps = model_capabilities.get_model_capabilities(provider, model)
    return _inspect_single_file(dest, caps=caps, prewarm=True)


def prepare_prompt_file_attachments(
    paths: list[str],
    *,
    model: dict | None,
    user_query: str,
) -> tuple[list[dict], list[str], list[str]]:
    """Validate local file paths and run Pix's multimodal attachment preparation pipeline."""
    if not paths:
        return [], [], []
    if not isinstance(paths, (list, tuple)):
        return [], [], ["附件路径列表格式无效，已跳过"]

    atts: list[dict[str, Any]] = []
    notices: list[str] = []
    seen: set[str] = set()

    for raw in paths:
        if len(atts) >= MAX_ATTACHMENTS:
            notices.append(f"附件数量超过上限 ({MAX_ATTACHMENTS})，已跳过其余文件")
            break
        if not isinstance(raw, str) or not raw.strip():
            notices.append("跳过无效的附件路径")
            continue
        p = Path(raw.strip())
        try:
            if not p.is_file():
                notices.append(f"跳过不存在或非文件的附件: {raw}")
                continue
            resolved = p.resolve()
            key = os.path.normcase(str(resolved))
            if key in seen:
                continue
            size = resolved.stat().st_size
        except OSError as exc:
            notices.append(f"跳过无法读取的附件 {raw}: {exc}")
            continue

        is_image = resolved.suffix.lower() in IMAGE_EXTS
        if is_image and size > MAX_IMAGE_BYTES:
            notices.append(f"图片超过 15MB，已跳过: {resolved.name}")
            continue

        seen.add(key)
        atts.append({
            "path": str(resolved),
            "name": resolved.name,
            "is_image": is_image,
            "mime": _guess_mime(resolved),
        })

    if not atts:
        return [], [], notices

    provider = str((model or {}).get("provider") or "")
    model_id = str((model or {}).get("id") or "")
    eff_query = (user_query or "").strip() or "Analyze the attached media thoroughly and extract all key information."
    media_blocks, prompt_sections, prep_notices = model_capabilities.prepare_multimodal_attachments(
        atts,
        provider,
        model_id,
        model,
        user_query=eff_query,
        purpose="foreground",
    )
    return list(media_blocks), list(prompt_sections), notices + list(prep_notices)


def _preview_attachment_sync(raw_path: str) -> dict[str, Any]:
    """Read bounded preview metadata/content for a local attachment (mirrors Pix phone_bridge & lightbox)."""
    cleaned = str(raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("无效的文件路径")
    p = Path(cleaned)
    if not p.is_absolute():
        raise ValueError("仅支持预览绝对路径文件")
    try:
        resolved = p.resolve(strict=True)
        info = resolved.lstat()
    except OSError as exc:
        raise FileNotFoundError(f"文件不存在或无法访问: {cleaned}") from exc
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse or not stat.S_ISREG(info.st_mode):
        raise ValueError("不支持预览非常规文件")

    size = int(info.st_size)
    ext = resolved.suffix.lower()
    mime = _guess_mime(resolved)
    base = {
        "name": resolved.name,
        "path": str(resolved),
        "size": size,
        "mime": mime,
        "ext": ext,
    }
    media_url = f"/api/media?path={quote(str(resolved), safe='')}"

    if ext in IMAGE_EXTS or ext == ".svg":
        return {**base, "kind": "image", "media_url": media_url}
    if ext in VIDEO_EXTS:
        return {**base, "kind": "video", "media_url": media_url}
    if ext in AUDIO_EXTS:
        return {**base, "kind": "audio", "media_url": media_url}

    if ext == ".pdf":
        extractor = getattr(model_capabilities, "_extract_pdf_text_and_pages", None)
        if callable(extractor):
            try:
                text, _ = extractor(resolved, need_page_images=False, max_pages_img=0)
                if isinstance(text, str) and text.strip():
                    truncated = len(text) > _MAX_DOC_PREVIEW_CHARS
                    return {**base, "kind": "text", "content": text[:_MAX_DOC_PREVIEW_CHARS], "truncated": truncated}
            except Exception:
                pass
        return {**base, "kind": "binary"}

    if ext in OFFICE_EXTS:
        extractor = getattr(model_capabilities, "_extract_office_preview_and_images", None)
        if callable(extractor):
            try:
                text, _ = extractor(resolved, need_images=False)
                if isinstance(text, str) and text.strip():
                    truncated = len(text) > _MAX_DOC_PREVIEW_CHARS
                    return {**base, "kind": "text", "content": text[:_MAX_DOC_PREVIEW_CHARS], "truncated": truncated}
            except Exception:
                pass
        return {**base, "kind": "binary"}

    with resolved.open("rb") as fp:
        sample = fp.read(_MAX_TEXT_PREVIEW_BYTES)
    if b"\x00" in sample[:8192]:
        return {**base, "kind": "binary"}
    return {
        **base,
        "kind": "text",
        "content": sample.decode("utf-8", errors="replace"),
        "truncated": size > _MAX_TEXT_PREVIEW_BYTES,
    }


def register_attachment_routes(app: web.Application) -> None:
    """Register composer attachment inspection, preview, and browser/clipboard upload endpoints."""

    async def inspect_attachments(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"error": "无效的 JSON 请求体"}, status=400, headers=_NO_STORE)

        if not isinstance(body, dict) or not isinstance(body.get("paths"), list):
            return web.json_response({"error": "缺少有效的 paths 数组"}, status=400, headers=_NO_STORE)

        provider = str(body.get("provider") or "").strip()
        model = str(body.get("model") or "").strip()
        items, warnings = await asyncio.to_thread(_inspect_paths_sync, body["paths"], provider, model)
        return web.json_response({"items": items, "warnings": warnings}, headers=_NO_STORE)

    async def upload_attachment(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"error": "文件超过 45MB 上传上限"}, status=413, headers=_NO_STORE)
        except ValueError:
            return web.json_response({"error": "无效的 JSON 请求体"}, status=400, headers=_NO_STORE)

        if not isinstance(body, dict):
            return web.json_response({"error": "无效的上传请求"}, status=400, headers=_NO_STORE)

        name = body.get("name")
        data_b64 = body.get("data_base64")
        if not isinstance(name, str) or not isinstance(data_b64, str):
            return web.json_response({"error": "缺少有效的 name 或 data_base64"}, status=400, headers=_NO_STORE)

        mime = str(body.get("mime") or "").strip()
        provider = str(body.get("provider") or "").strip()
        model = str(body.get("model") or "").strip()

        try:
            raw_bytes, extracted_mime = await asyncio.to_thread(_decode_upload_base64, data_b64)
            eff_mime = mime or extracted_mime
            item = await asyncio.to_thread(
                _save_upload_sync, name, eff_mime, raw_bytes, provider=provider, model=model
            )
        except OverflowError as exc:
            return web.json_response({"error": str(exc)}, status=413, headers=_NO_STORE)
        except (ValueError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)

        return web.json_response({"item": item}, headers=_NO_STORE)

    async def preview_attachment(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except ValueError:
            return web.json_response({"error": "无效的 JSON 请求体"}, status=400, headers=_NO_STORE)
        if not isinstance(body, dict) or not isinstance(body.get("path"), str):
            return web.json_response({"error": "缺少有效的文件路径"}, status=400, headers=_NO_STORE)
        try:
            data = await asyncio.to_thread(_preview_attachment_sync, body["path"])
        except FileNotFoundError as exc:
            return web.json_response({"error": str(exc)}, status=404, headers=_NO_STORE)
        except (ValueError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=_NO_STORE)
        return web.json_response(data, headers=_NO_STORE)

    app.router.add_post("/api/attachments/inspect", inspect_attachments)
    app.router.add_post("/api/attachments/upload", upload_attachment)
    app.router.add_post("/api/attachments/preview", preview_attachment)
