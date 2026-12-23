"""Regression tests for DSH plugin adaptation: large npm archives and truncated model JSON."""
from __future__ import annotations

import base64
from hashlib import sha512
import io
import json
from pathlib import Path
import sys
import tarfile
import time
import unittest
import unittest.mock
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import dsh_market_discovery as discovery  # noqa: E402
import dsh_package_source as source  # noqa: E402
import dsh_web_plugins  # noqa: E402
import model_capabilities  # noqa: E402

PKG = "@fixture/dsh-theme-with-assets"
VERSION = "1.0.10"


def _tarball(compressed_pad_mb: int = 0, entries: int = 0, *, pax: bool = False) -> tuple[dict, bytes, str]:
    """Build a DSH npm tarball whose bulk is binary media that must never become evidence."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT if pax else tarfile.USTAR_FORMAT) as tar:
        def add(name: str, data: bytes | str) -> None:
            if isinstance(data, str):
                data = data.encode("utf-8")
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        add("package.json", json.dumps({
            "name": PKG, "version": VERSION, "main": "lib/index.js", "types": "lib/types/index.d.ts",
            "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
        }).encode())
        add("cordis.patch.yml", b"plugins:\n  - name: theme\n")
        add("README.md", "# Theme\nA theme plugin with bundled media.\n")
        add("lib/types/index.d.ts", b"export declare function apply(ctx: unknown): void;\n")
        add("lib/index.js", b"export function apply(ctx) { ctx.slots.register({}, () => null); }\n")
        # Binary blobs that are incompressible (encrypted/deflate-resistant) and large,
        # mimicking dsh-theme-holo's webm assets: use a ChaCha-style keystream.
        import hashlib
        blob = b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(32 * 1024))[:1024 * 1024]
        assert len(zlib.compress(blob, 9)) > 900_000, "fixture blob must be incompressible"
        for i in range(compressed_pad_mb):
            # Non-ASCII member names force npm/GNU tar to emit PAX extended headers.
            add(f"assets/视频片段-{i}.webm" if pax else f"assets/video-{i}.webm", blob)
        for i in range(entries):
            add(f"locale/msg-{i}.json", b"{}")
    raw = buf.getvalue()
    archive = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    compressed = archive.compress(raw) + archive.flush()
    integrity = "sha512-" + base64.b64encode(sha512(compressed).digest()).decode()
    manifest = {
        "name": PKG, "version": VERSION,
        "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
        "dist": {"tarball": "https://registry.npmjs.org/ignored.tgz", "integrity": integrity},
    }
    return manifest, compressed, integrity


class LargeArchiveEvidenceTests(unittest.TestCase):
    """Packages like dsh-theme-holo (~19 MiB of webm/wav/png) used to fail with
    'Compressed npm archive exceeds size limit' before any text was read."""

    def test_archive_over_old_8mib_limit_yields_only_text_evidence(self):
        manifest, archive, integrity = _tarball(compressed_pad_mb=10)
        self.assertGreater(len(archive), 8 * 1024 * 1024, "fixture must exceed the old 8 MiB cap")
        record = discovery.community_market_record(manifest)
        self.assertEqual(record.get("dist_integrity"), integrity)
        with patch.object(source, "_download_with_deadline", return_value=bytearray(archive)):
            until = time.monotonic() + 30
            raw = source._inflate(bytearray(archive), until)
            files = source._extract_evidence(
                raw, source._archive_identity(record)[:3], until)
        self.assertEqual(
            sorted(files),
            sorted(["package.json", "cordis.patch.yml", "README.md", "lib/types/index.d.ts", "lib/index.js"]),
        )
        self.assertFalse(any(p.endswith(".webm") for p in files))

    def test_pax_extended_headers_are_skipped_not_interpreted(self):
        """dsh-theme-holo ships Chinese asset names; npm stores them in PAX 'x' records."""
        manifest, archive, integrity = _tarball()
        raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(archive)
        # Splice a real PAX extended header (typeflag 'x') in front of lib/index.js,
        # exactly as npm emits for non-ASCII member names.
        pax_payload = b"30 path=package/lib/index.js\n"
        info = tarfile.TarInfo("PaxHeader/lib/index.js")
        info.type = tarfile.XHDTYPE
        info.size = len(pax_payload)
        header = bytearray(info.tobuf(format=tarfile.USTAR_FORMAT, encoding="ascii"))
        padded = pax_payload + bytes((-len(pax_payload)) % tarfile.BLOCKSIZE)
        idx = raw.index(b"package/lib/index.js")
        block_start = idx - (idx % tarfile.BLOCKSIZE)
        raw_pax = raw[:block_start] + bytes(header) + padded + raw[block_start:]
        self.assertIn(b"PaxHeader/", raw_pax[:block_start + tarfile.BLOCKSIZE])
        record = discovery.community_market_record(manifest)
        files = source._extract_evidence(raw_pax, source._archive_identity(record)[:3], time.monotonic() + 30)
        self.assertIn("lib/index.js", files)
        self.assertEqual(files["lib/index.js"], "export function apply(ctx) { ctx.slots.register({}, () => null); }\n")

    def test_limits_still_reject_truly_oversized_archives_and_members(self):
        self.assertEqual(source._MAX_MEMBER, 8 * 1024 * 1024)
        self.assertGreaterEqual(source._MAX_COMPRESSED, 128 * 1024 * 1024)
        self.assertGreaterEqual(source._MAX_UNPACKED, 256 * 1024 * 1024)
        self.assertGreaterEqual(source._MAX_ENTRIES, 4096)

    def test_mirror_fallback_still_enforces_official_sha512_and_cdn_host_allowlist(self):
        manifest, archive, integrity = _tarball()
        record = discovery.community_market_record(manifest)
        source._EVIDENCE_CACHE.clear()
        calls: list[tuple[str, bool]] = []

        def fake_dl(url: str, until: float, *, allow_mirror_redirect: bool = False):
            calls.append((url, allow_mirror_redirect))
            if url.startswith(discovery.NPM_REGISTRY):
                raise TimeoutError("slow official npm")
            return bytearray(archive)

        with patch.object(source, "_download_with_deadline", side_effect=fake_dl):
            ev = source.read_package_evidence(record)
        self.assertEqual(ev["integrity"], integrity)
        self.assertIn("package.json", ev["files"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0][0].startswith("https://registry.npmjs.org/"))
        self.assertFalse(calls[0][1])
        self.assertTrue(calls[1][0].startswith("https://registry.npmmirror.com/"))
        self.assertTrue(calls[1][1])

        # Mirror redirect handler rejects foreign hosts and non-HTTPS targets.
        redir = source._MirrorRedirect()
        self.assertIsNotNone(redir.redirect_request(None, None, 302, "", {}, "https://cdn.npmmirror.com/packages/x.tgz"))
        self.assertIsNone(redir.redirect_request(None, None, 302, "", {}, "https://evil.example/x.tgz"))
        self.assertIsNone(redir.redirect_request(None, None, 302, "", {}, "http://cdn.npmmirror.com/packages/x.tgz"))

        # Second call with same integrity hits bounded evidence cache without redownloading.
        with patch.object(source, "_download_with_deadline", side_effect=AssertionError("should use cache")):
            ev2 = source.read_package_evidence(record)
        self.assertEqual(ev2["files"], ev["files"])
        source._EVIDENCE_CACHE.clear()

    def test_streaming_overflow_rejected(self):
        # Simulated streaming overflow: Content-Length within limits but body keeps growing.
        class _Stream:
            status = 200
            def __init__(self): self.sent = 0
            headers = {}
            def read1(self, n):
                self.sent += n
                return b"x" * n
            def __enter__(self): return self
            def __exit__(self, *a): return False
        opener = unittest.mock.Mock()
        opener.open.return_value = _Stream()
        with patch.object(source, "build_opener", return_value=opener), \
             patch.object(source, "_MAX_COMPRESSED", 256 * 1024):
            with self.assertRaisesRegex(ValueError, "exceeds size limit"):
                source._download("https://registry.npmjs.org/x/-/x-1.0.0.tgz", time.monotonic() + 30)

class TruncatedModelJsonTests(unittest.TestCase):
    """Models cut the `client_tsx` string at max_tokens; the adapter used to surface
    'Unterminated string starting at: line 9 column 17' as a hard failure."""

    FAKE_MODEL = {"provider": "fixture", "id": "fixture-long", "baseUrl": "http://x", "apiKey": "k"}

    def _truncated(self) -> str:
        return json.dumps({
            "manifest": {"id": "dsh-trunc", "name": "T", "description": "d", "slots": ["sidebar.right.tab"]},
            "client_tsx": "export function apply(ctx: any) { const A = () => <div>hello</div>; ctx.slots.regi",
        }, ensure_ascii=False)

    def _complete(self) -> str:
        return json.dumps({
            "manifest": {"id": "dsh-trunc", "name": "T", "description": "d", "slots": ["sidebar.right.tab"]},
            "client_tsx": "export function apply(ctx: any) { const A = () => <div className='dsw-surface-card'>ok</div>; ctx.slots.register({name:'sidebar.right.tab',id:'p',title:'T'}, A); }",
        }, ensure_ascii=False)

    def test_extract_json_tolerates_control_chars_and_trailing_truncation(self):
        body = "export function apply(ctx) { const t = 'line1\\nline2'; }"
        obj = dsh_web_plugins._extract_json(json.dumps(
            {"manifest": {"id": "dsh-a"}, "client_tsx": body, "skill_md": "a\nb"}, ensure_ascii=False))
        self.assertEqual(obj["manifest"]["id"], "dsh-a")
        self.assertEqual(obj["client_tsx"], body)
        self.assertEqual(obj["skill_md"], "a\nb")
        obj2 = dsh_web_plugins._extract_json(
            '{"manifest": {"id": "dsh-a", "name": "x"}, "client_tsx": "export function apply(ctx){}", "skill_md": "---\\nname: a\\ndesc')
        self.assertEqual(obj2["manifest"]["id"], "dsh-a")
        self.assertEqual(obj2["client_tsx"], "export function apply(ctx){}")
        self.assertNotIn("skill_md", obj2)
        with self.assertRaises(ValueError):
            dsh_web_plugins._extract_json("not json at all")
        # A reply cut inside client_tsx must be reported, never salvaged as an empty plugin.
        with self.assertRaisesRegex(ValueError, "不完整或无法解析"):
            dsh_web_plugins._extract_json(self._truncated())

    def test_truncation_signal_from_provider_raises_actionable_error(self):
        err = model_capabilities.AnalyzerOutputTruncated("max_output_tokens")
        self.assertIn("max_output_tokens", str(err))
        # Responses API: status=incomplete must be reported as truncated.
        body = json.dumps({"status": "incomplete", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "{\"manifest\":"}]},
        ], "incomplete_details": {"reason": "max_output_tokens"}})
        text, truncated = model_capabilities._parse_responses_body_or_sse_ex(body)
        self.assertTrue(truncated)
        self.assertTrue(text.startswith("{\"manifest\""))
        ok = json.dumps({"status": "completed", "output_text": "hello"})
        self.assertEqual(model_capabilities._parse_responses_body_or_sse_ex(ok), ("hello", False))


    def test_declared_max_tokens_clamps_budget_escalation(self):
        self.assertEqual(dsh_web_plugins._adapt_output_budget({"id": "x"}), (16384, 32768, 65536))
        self.assertEqual(dsh_web_plugins._adapt_output_budget({"id": "x", "maxTokens": 8192}), (16384,))


class AdaptFlowBudgetTests(unittest.TestCase):
    """Exercise the escalation/repair loop with the real flow (esbuild optional)."""

    FAKE_MODEL = {"provider": "fixture", "id": "fixture-long", "baseUrl": "http://x", "apiKey": "k"}

    def _truncated(self) -> str:
        return json.dumps({
            "manifest": {"id": "dsh-trunc", "name": "T", "description": "d", "slots": ["sidebar.right.tab"]},
            "client_tsx": "export function apply(ctx: any) { const A = () => <div>hello</div>; ctx.slots.regi",
        }, ensure_ascii=False)

    def _complete(self) -> str:
        return json.dumps({
            "manifest": {"id": "dsh-trunc", "name": "T", "description": "d", "slots": ["sidebar.right.tab"]},
            "client_tsx": "export function apply(ctx: any) { const A = () => <div className='dsw-surface-card'>ok</div>; ctx.slots.register({name:'sidebar.right.tab',id:'p',title:'T'}, A); }",
        }, ensure_ascii=False)

    def test_truncated_first_reply_escalates_budget_and_succeeds(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("local esbuild binary not available")
        budgets: list[int] = []
        replies = iter([self._truncated(), self._truncated(), self._complete()])

        def fake_call(model, prompt, media, *, max_tokens, timeout, **kw):
            budgets.append(max_tokens)
            return next(replies)

        progress: list[dict] = []
        with patch.object(dsh_web_plugins, "_pick_model", return_value=self.FAKE_MODEL), \
             patch.object(model_capabilities, "_call_analyzer_endpoint", side_effect=fake_call):
            res = dsh_web_plugins.adapt_dsh_to_tsx_plugin(
                "做一个右侧栏插件", on_progress=progress.append)
        self.assertTrue(res["audit"]["ok"], res["audit"])
        self.assertEqual(res["manifest"]["id"], "dsh-trunc")
        self.assertEqual(budgets, [16384, 32768, 65536])
        self.assertTrue(any(s["stage"] == "repair" and "输出预算" in s["message"] for s in progress))

    def test_repeated_truncation_reports_actionable_error_instead_of_crashing(self):
        with patch.object(dsh_web_plugins, "_pick_model", return_value=self.FAKE_MODEL), \
             patch.object(model_capabilities, "_call_analyzer_endpoint", return_value=self._truncated()):
            with self.assertRaisesRegex(ValueError, "不完整/无法解析的 JSON"):
                dsh_web_plugins.adapt_dsh_to_tsx_plugin("做一个右侧栏插件")


if __name__ == "__main__":
    unittest.main()
