"""Offline unit tests for attachment inspection, clipboard upload, and prompt preparation."""
from __future__ import annotations

import base64
import builtins
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import attachment_routes as routes
import config_store
import model_capabilities


def _make_png(width: int = 2, height: int = 2, rgba: tuple[int, int, int, int] = (16, 163, 127, 255)) -> bytes:
    """Create a valid minimal RGBA PNG using only Python stdlib."""
    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(payload, zlib.crc32(kind)) & 0xFFFFFFFF
        return struct.pack("!I4s", len(payload), kind) + payload + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\x00" + bytes(rgba) * width
    idat = zlib.compress(row * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class AttachmentRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = self.base / "pix"
        self.profile.mkdir(parents=True, exist_ok=True)
        self.enterContext(
            patch.multiple(config_store, PIX_DIR=self.profile, PIX_CONFIG_FILE=self.profile / "config.json")
        )
        # Allow > 15 MiB JSON bodies in test server so route-level size rejection is exercised.
        self.app = web.Application(client_max_size=26 * 1024 * 1024)
        routes.register_attachment_routes(self.app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(self.app)))

    async def test_inspect_png_and_python_file_with_warnings(self):
        png_path = self.base / "sample.png"
        png_bytes = _make_png(4, 4)
        png_path.write_bytes(png_bytes)

        py_path = self.base / "helper.py"
        py_path.write_text("print('hello pix')\n", encoding="utf-8")

        oversized_png = self.base / "huge.png"
        with open(oversized_png, "wb") as f:
            f.truncate(routes.MAX_IMAGE_BYTES + 1)

        missing_path = self.base / "does_not_exist.txt"

        with patch.object(model_capabilities, "prewarm_attachment_async") as mock_prewarm:
            resp = await self.client.post(
                "/api/attachments/inspect",
                json={
                    "paths": [
                        str(png_path),
                        str(py_path),
                        str(png_path),  # duplicate should be ignored
                        str(missing_path),
                        str(self.base),  # directory should be warned/skipped
                        str(oversized_png),
                    ],
                    "provider": "openai",
                    "model": "gpt-4o",
                },
            )
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            data = await resp.json()

        items = data["items"]
        warnings = data["warnings"]
        self.assertEqual(len(items), 2)

        img_item = items[0]
        self.assertEqual(Path(img_item["path"]).resolve(), png_path)
        self.assertEqual(img_item["name"], "sample.png")
        self.assertEqual(img_item["size"], len(png_bytes))
        self.assertTrue(img_item["is_image"])
        self.assertEqual(img_item["mime"], "image/png")
        self.assertEqual(img_item["badge"], "Native")
        self.assertIn("Native Vision", img_item["mode_desc"])
        self.assertTrue(img_item["preview_url"].startswith("data:image/png;base64,"))
        self.assertEqual(base64.b64decode(img_item["preview_url"].split(",", 1)[1]), png_bytes)

        py_item = items[1]
        self.assertEqual(Path(py_item["path"]).resolve(), py_path)
        self.assertEqual(py_item["name"], "helper.py")
        self.assertFalse(py_item["is_image"])
        self.assertEqual(py_item["badge"], "File")
        self.assertEqual(py_item["mode_desc"], "File Attachment")
        self.assertNotIn("preview_url", py_item)

        # prewarm should only run for non-image attachments.
        mock_prewarm.assert_called_once_with(str(py_path))

        # Missing path, directory, and >15MiB image all produce warnings.
        self.assertEqual(len(warnings), 3)
        self.assertTrue(any("does_not_exist.txt" in w for w in warnings))
        self.assertTrue(any("15MB" in w and "huge.png" in w for w in warnings))

    async def test_inspect_enforces_max_attachments_and_stdlib_preview_fallback(self):
        # Create > MAX_ATTACHMENTS files
        files = []
        for idx in range(routes.MAX_ATTACHMENTS + 2):
            p = self.base / f"note_{idx}.txt"
            p.write_text(f"note {idx}", encoding="utf-8")
            files.append(str(p))

        resp = await self.client.post("/api/attachments/inspect", json={"paths": files})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(len(data["items"]), routes.MAX_ATTACHMENTS)
        self.assertTrue(any(str(routes.MAX_ATTACHMENTS) in w for w in data["warnings"]))

        # Verify pure-stdlib fallback when PIL cannot be imported for a 600KB PNG
        med_png = self.base / "medium.png"
        padded_png = _make_png(2, 2) + (b"\x00" * (600 * 1024))
        med_png.write_bytes(padded_png)

        real_import = builtins.__import__

        def block_pil(name, *args, **kwargs):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("PIL disabled in test")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=block_pil):
            resp2 = await self.client.post(
                "/api/attachments/inspect",
                json={"paths": [str(med_png)], "provider": "openai", "model": "gpt-4o"},
            )
            self.assertEqual(resp2.status, 200)
            data2 = await resp2.json()
            self.assertEqual(len(data2["items"]), 1)
            self.assertTrue(data2["items"][0]["preview_url"].startswith("data:image/png;base64,"))

    async def test_upload_saves_to_clipboard_and_strips_traversal(self):
        png_bytes = _make_png(3, 3)
        b64 = base64.b64encode(png_bytes).decode("ascii")

        resp = await self.client.post(
            "/api/attachments/upload",
            json={
                "name": "../../outside/../../pasted.png",
                "mime": "image/png",
                "data_base64": b64,
                "provider": "openai",
                "model": "gpt-4o",
            },
        )
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        item = (await resp.json())["item"]

        saved = Path(item["path"]).resolve()
        clipboard_dir = (self.profile / "clipboard").resolve()
        self.assertEqual(saved.parent, clipboard_dir)
        self.assertTrue(saved.is_file())
        self.assertTrue(saved.name.startswith("clip-"))
        self.assertTrue(saved.name.endswith("pasted.png"))
        self.assertNotIn("..", saved.name)
        self.assertNotIn("/", saved.name)
        self.assertNotIn("\\", saved.name)
        self.assertEqual(saved.read_bytes(), png_bytes)
        self.assertTrue(item["is_image"])
        self.assertTrue(item["preview_url"].startswith("data:image/png;base64,"))

        # Ensure nothing leaked outside clipboard_dir
        self.assertFalse((self.profile / "pasted.png").exists())
        self.assertFalse((self.base / "pasted.png").exists())

        # Windows-style traversal + bare dot-dot filename also stay strictly inside clipboard_dir
        resp_win = await self.client.post(
            "/api/attachments/upload",
            json={
                "name": "..\\..\\Windows\\..\\..",
                "mime": "text/plain",
                "data_base64": base64.b64encode(b"safe content").decode("ascii"),
            },
        )
        self.assertEqual(resp_win.status, 200)
        saved_win = Path((await resp_win.json())["item"]["path"]).resolve()
        self.assertEqual(saved_win.parent, clipboard_dir)
        self.assertEqual(saved_win.read_bytes(), b"safe content")

    async def test_upload_rejects_oversized_and_invalid_base64(self):
        # > 15 MiB payload rejected with 413
        too_big = base64.b64encode(b"a" * (routes.MAX_UPLOAD_BYTES + 1)).decode("ascii")
        payload = json.dumps({"name": "too_big.bin", "data_base64": too_big}).encode("utf-8")
        resp_big = await self.client.post(
            "/api/attachments/upload",
            data=io.BytesIO(payload),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(resp_big.status, 413)
        self.assertEqual(resp_big.headers.get("Cache-Control"), "no-store")

        # Invalid base64 rejected with 400
        resp_bad = await self.client.post(
            "/api/attachments/upload",
            json={"name": "bad.txt", "data_base64": "%%%not-base64%%%"},
        )
        self.assertEqual(resp_bad.status, 400)

    def test_prepare_prompt_file_attachments_vision_true_vs_false(self):
        png_path = self.base / "ui.png"
        png_path.write_bytes(_make_png(4, 4))

        txt_path = self.base / "notes.txt"
        txt_path.write_text("hello attachment world", encoding="utf-8")

        missing_path = self.base / "missing.md"

        vision_caps = {
            "text": True,
            "image": True,
            "pdf_native": False,
            "audio_native": False,
            "video_native": False,
        }
        with patch.object(model_capabilities, "get_model_capabilities", return_value=vision_caps):
            media_blocks, prompt_sections, notices = routes.prepare_prompt_file_attachments(
                [str(png_path), str(txt_path), str(missing_path)],
                model={"provider": "openai", "id": "gpt-4o"},
                user_query="Explain the screenshot and notes",
            )

        self.assertEqual(len(media_blocks), 1)
        self.assertEqual(media_blocks[0]["type"], "image")
        self.assertEqual(media_blocks[0]["mimeType"], "image/png")
        self.assertTrue(len(media_blocks[0]["data"]) > 0)
        self.assertTrue(any(str(txt_path) in sec for sec in prompt_sections))
        self.assertEqual(len(notices), 1)
        self.assertIn("missing.md", notices[0])

        text_only_caps = {
            "text": True,
            "image": False,
            "pdf_native": False,
            "audio_native": False,
            "video_native": False,
        }
        with (
            patch.object(model_capabilities, "get_model_capabilities", return_value=text_only_caps),
            patch.object(
                model_capabilities,
                "analyze_media_with_subagent",
                return_value={
                    "ok": True,
                    "analyzer_model": "mock-vision-subagent",
                    "analysis": "Detected green 4x4 square icon.",
                },
            ) as mock_subagent,
        ):
            media_blocks2, prompt_sections2, notices2 = routes.prepare_prompt_file_attachments(
                [str(png_path), str(txt_path)],
                model={"provider": "deepseek", "id": "deepseek-chat"},
                user_query="What is in the image?",
            )

        self.assertEqual(media_blocks2, [])
        self.assertEqual(notices2, [])
        mock_subagent.assert_called_once()
        self.assertTrue(any("Detected green 4x4 square icon." in sec for sec in prompt_sections2))
        self.assertTrue(any(str(txt_path) in sec for sec in prompt_sections2))

    async def test_preview_attachment_text_image_binary_and_guards(self):
        txt_path = self.base / "demo.py"
        txt_path.write_bytes(b"print('preview ok')\n")

        big_txt = self.base / "big.log"
        big_txt.write_text("a" * (routes._MAX_TEXT_PREVIEW_BYTES + 128), encoding="utf-8")

        png_path = self.base / "shot.png"
        png_path.write_bytes(_make_png(4, 4))

        bin_path = self.base / "blob.bin"
        bin_path.write_bytes(b"\x00\x01\x02\x03binary-data")

        resp_txt = await self.client.post("/api/attachments/preview", json={"path": str(txt_path)})
        self.assertEqual(resp_txt.status, 200)
        self.assertEqual(resp_txt.headers.get("Cache-Control"), "no-store")
        data_txt = await resp_txt.json()
        self.assertEqual(data_txt["kind"], "text")
        self.assertEqual(data_txt["content"], "print('preview ok')\n")
        self.assertFalse(data_txt["truncated"])

        resp_big = await self.client.post("/api/attachments/preview", json={"path": str(big_txt)})
        self.assertEqual(resp_big.status, 200)
        data_big = await resp_big.json()
        self.assertEqual(data_big["kind"], "text")
        self.assertTrue(data_big["truncated"])
        self.assertEqual(len(data_big["content"]), routes._MAX_TEXT_PREVIEW_BYTES)

        resp_png = await self.client.post("/api/attachments/preview", json={"path": str(png_path)})
        self.assertEqual(resp_png.status, 200)
        data_png = await resp_png.json()
        self.assertEqual(data_png["kind"], "image")
        self.assertTrue(data_png["media_url"].startswith("/api/media?path="))

        resp_bin = await self.client.post("/api/attachments/preview", json={"path": str(bin_path)})
        self.assertEqual(resp_bin.status, 200)
        self.assertEqual((await resp_bin.json())["kind"], "binary")

        # Guards: relative path, directory, and missing file are rejected.
        self.assertEqual((await self.client.post("/api/attachments/preview", json={"path": "relative.txt"})).status, 400)
        self.assertEqual((await self.client.post("/api/attachments/preview", json={"path": str(self.base)})).status, 400)
        self.assertEqual((await self.client.post("/api/attachments/preview", json={"path": str(self.base / "nope.txt")})).status, 404)

    def test_large_mp4_without_ffmpeg_falls_back_cleanly_instead_of_blowing_rpc(self):
        import model_capabilities
        from unittest.mock import patch

        big_mp4 = self.base / "demo_large.mp4"
        with open(big_mp4, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42moov")
            f.seek(model_capabilities.MAX_NATIVE_VIDEO_RAW_BYTES + 1024)
            f.write(b"\x00")

        small_mp4 = self.base / "demo_small.mp4"
        small_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x08moov")

        broken_mp4 = self.base / "demo_broken.mp4"
        broken_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42truncated_no_atom")

        native_model = {"provider": "google", "id": "gemini-2.5-pro", "input": ["text", "image", "video"]}
        with patch.object(model_capabilities, "_find_ffmpeg_bin", return_value=None):
            # 1) Oversized MP4 without ffmpeg must NOT inline giant base64; must degrade gracefully with notice + path
            media, sections, notices = routes.prepare_prompt_file_attachments(
                [str(big_mp4)], model=native_model, user_query="analyze video",
            )
            self.assertEqual(media, [])
            self.assertTrue(any("demo_large.mp4" in s for s in sections))
            self.assertTrue(any("ffmpeg" in n for n in notices))

            # 2) Small valid MP4 with moov atom attaches natively
            media_s, sections_s, notices_s = routes.prepare_prompt_file_attachments(
                [str(small_mp4)], model=native_model, user_query="analyze video",
            )
            self.assertEqual(len(media_s), 1)
            self.assertEqual(media_s[0]["mimeType"], "video/mp4")
            self.assertEqual(notices_s, [])

            # 3) Corrupted MP4 without moov does not crash; degrades cleanly with notice
            media_b, sections_b, notices_b = routes.prepare_prompt_file_attachments(
                [str(broken_mp4)], model=native_model, user_query="analyze video",
            )
            self.assertEqual(media_b, [])
            self.assertTrue(any("demo_broken.mp4" in s for s in sections_b))
            self.assertTrue(any("moov" in n or "失败" in n for n in notices_b))

    async def test_chunked_jsonl_reader_handles_oversized_lines_and_strips_user_ws_media(self):
        import asyncio
        import pix_web_server

        # StreamReader default limit is only 64KB; verify _iter_jsonl_lines handles a 2MB single line effortlessly!
        reader = asyncio.StreamReader(limit=64 * 1024)
        big_payload = json.dumps({"type": "message_start", "message": {"role": "user", "content": [{"type": "image", "mimeType": "video/mp4", "data": "A" * (2 * 1024 * 1024)}]}})
        reader.feed_data((big_payload + "\n").encode("utf-8"))
        reader.feed_eof()

        lines = [ln async for ln in pix_web_server.AsyncPiSession._iter_jsonl_lines(reader)]
        self.assertEqual(len(lines), 1)
        parsed = json.loads(lines[0].decode("utf-8"))
        stripped = pix_web_server.AsyncPiSession._strip_large_ws_media(parsed)
        self.assertEqual(stripped["message"]["content"][0]["data"], "")
        self.assertEqual(stripped["message"]["content"][0]["mimeType"], "video/mp4")


if __name__ == "__main__":
    unittest.main()
