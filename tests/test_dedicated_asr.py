"""Offline ASR settings, attachments, HTTP transport and portable MCP closure."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import audio_transcription as asr
import composer_models
import config_store as config
import model_capabilities as media
import plugin_runtime
import provider_model_tasks as catalog
import request_coordinator

PROVIDER = "speech-provider"
MODEL = "opaque/model-v2"
REF = {"provider": PROVIDER, "id": MODEL}
SELECT = {"modality": "audio", "model": REF}


def write_sound(path: Path, frames: int = 8000) -> None:
    # A local synthetic silence fixture, not a personal recording.
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\0" * frames)


@contextmanager
def stub_endpoint():
    state = {"calls": [], "catalog": "tasks", "post": 200, "text": "test transcript"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _respond(self, status, data):
            wire = json.dumps(data).encode()
            self.send_response(status)
            if 300 <= status < 400:
                self.send_header("Location", "/must-not-follow")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)

        def do_GET(self):
            state["calls"].append(("GET", self.path, self.headers, b""))
            kind = parse_qs(urlsplit(self.path).query).get("sub_type", [None])[0]
            rows = [{"id": MODEL}, {"id": "chat-model"}, {"id": "named-asr"}]
            if state["catalog"] == "tasks":
                rows[0]["task"] = "automatic_speech_recognition"
            elif state["catalog"] == "filtered":
                rows = {catalog.ASR: rows[:1], "chat": rows[1:]}.get(kind, rows)
            self._respond(302 if state["catalog"] == "redirect" else 200, {"data": rows})

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state["calls"].append(("POST", self.path, self.headers, body))
            self._respond(state["post"], {"text": state["text"]})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        state["url"] = f"http://127.0.0.1:{server.server_port}/v1"
        try:
            yield state
        finally:
            server.shutdown()
            thread.join(timeout=2)


def configure(endpoint, *, declared=False, filtered=False):
    config.save_custom_providers({PROVIDER: {"baseUrl": endpoint["url"], "api": "openai-completions",
                                             "pixTaskCatalog": "sub_type" if filtered else "",
                                             "models": [{"id": MODEL, **({"pixModelTask": catalog.ASR} if declared else {})},
                                                        {"id": "named-asr"}]}})
    config.save_json(config.AUTH_FILE, {PROVIDER: {"type": "api_key", "key": "fixture-secret"}})


def assert_no_legacy(*_args, **_kwargs):
    raise AssertionError("No request should fall through to the chat analyzer")


class DedicatedASRTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.patch = lambda obj, attr, value: stack.enter_context(patch.object(obj, attr, value))
        self.tmp_path = Path(stack.enter_context(TemporaryDirectory()))
        self.sound = self.tmp_path / "private filename.wav"
        write_sound(self.sound)
        self.endpoint = stack.enter_context(stub_endpoint())
        agent = self.tmp_path / "agent"
        pix = self.tmp_path / "home" / ".pi" / "pix"
        stack.enter_context(patch.dict(os.environ, PI_CODING_AGENT_DIR=str(agent)))
        for attr, path in (("PI_AGENT_DIR", agent), ("MODELS_FILE", agent / "models.json"),
                           ("AUTH_FILE", agent / "auth.json"), ("SETTINGS_FILE", agent / "settings.json"),
                           ("PIX_DIR", pix), ("PIX_CONFIG_FILE", pix / "config.json")):
            self.patch(config, attr, path)
        for var in ("PIX_REQUEST_COORDINATOR_URL", "PIX_REQUEST_COORDINATOR_TOKEN", "PIX_EXECUTION_RESOURCE_SETTINGS_FILE"):
            os.environ.pop(var, None)

    def test_selection_is_opt_in_and_attachment_uses_real_multipart(self):
        sound, endpoint = self.sound, self.endpoint
        configure(endpoint, declared=True)
        assert (PROVIDER, MODEL) not in {(row["provider"], row["id"]) for row in media.list_available_analyzer_models()}
        assert endpoint["calls"] == []
        # A verified model being present does not affect native audio without an opt-in.
        real_caps = media.get_model_capabilities
        self.patch(media, "get_model_capabilities",
                   lambda p, *args: {"audio_native": True} if p == "main" else real_caps(p, *args))
        blobs, _, _ = media.prepare_multimodal_attachments([{"path": sound}], "main", "chat")
        assert blobs[0]["mimeType"] == "audio/wav"
        assert endpoint["calls"] == []

        state = composer_models._save(SELECT)
        assert state["models"] == [{**REF, "modalities": ["audio"], "name": f"{MODEL} · ASR", "task": "asr"}]
        assert state["asrProviders"] == [PROVIDER]
        assert state["modalities"]["audio"]["model"] == REF
        assert "fixture-secret" not in json.dumps(state) and endpoint["url"] not in json.dumps(state)
        assert config.get_modality_default_model("audio") == (PROVIDER, MODEL)
        for change in ({"slot": "primary", "model": REF}, {"modality": "video", "model": REF}):
            with self.assertRaises(ValueError):
                composer_models._save(change)
        assert media.describe_attachment_handling(sound, {"audio_native": True})[1].startswith("ASR")
        self.patch(media, "resolve_modality_analyzer_candidates", assert_no_legacy)
        assert not media.analyze_media_with_subagent(sound, modality="video", prefer_provider=PROVIDER, prefer_model_id=MODEL)["ok"]
        blobs, sections, notices = media.prepare_multimodal_attachments([{"path": sound}], "main", "chat", user_query="hidden prompt")
        assert not blobs and not notices and "test transcript" in sections[0]
        result = media.analyze_media_with_subagent(sound, query="a different query")
        assert result["ok"] and result["meta"]["transcript_only"]  # Cached independent of query.
        [(method, path, headers, body)] = endpoint["calls"]
        assert (method, path, headers["Authorization"]) == ("POST", "/v1/audio/transcriptions", "Bearer fixture-secret")
        mime = BytesParser(policy=policy.default).parsebytes(f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body)
        model, recording = mime.iter_parts()
        assert model.get_param("name", header="content-disposition") == "model" and model.get_payload() == MODEL
        assert recording.get_filename() == "audio.wav" and recording.get_content_type() == "audio/wav"
        assert recording.get_payload(decode=True) == sound.read_bytes()
        assert b"hidden prompt" not in body and sound.name.encode() not in body
        assert composer_models._save({"modality": "audio", "model": None})["modalities"]["audio"]["model"] is None
        blobs, _, _ = media.prepare_multimodal_attachments([{"path": sound}], "main", "chat")
        assert blobs[0]["mimeType"] == "audio/wav" and len(endpoint["calls"]) == 1

    def test_scoped_remote_evidence_and_ignored_filters(self):
        sound, endpoint = self.sound, self.endpoint
        configure(endpoint, filtered=True)
        endpoint["catalog"] = "ignored"
        assert composer_models._save({"verify_asr": PROVIDER})["models"] == []
        with self.assertRaises(ValueError):
            composer_models._save(SELECT)
        endpoint["catalog"] = "filtered"
        state = composer_models._save({"verify_asr": PROVIDER})
        assert [row["id"] for row in state["models"]] == [MODEL]
        composer_models._save(SELECT)
        for path in (config.PIX_DIR / "provider_model_tasks.json", config.SETTINGS_FILE):
            assert "fixture-secret" not in path.read_text(encoding="utf-8")
        config.save_json(config.AUTH_FILE, {PROVIDER: {"key": "new-key"}})
        assert catalog.inventory().targets == {}
        self.patch(media, "resolve_modality_analyzer_candidates", assert_no_legacy)
        assert "no longer verified" in media.analyze_media_with_subagent(sound)["error"]
        endpoint["catalog"] = "ignored"
        composer_models._save({"verify_asr": PROVIDER})  # Revoked task evidence isn't a chat capability.
        assert "no longer verified" in media.analyze_media_with_subagent(sound, prefer_provider=PROVIDER, prefer_model_id=MODEL)["error"]
        assert not any(call[0] == "POST" for call in endpoint["calls"])

    def test_credential_rotated_in_broker_queue_prevents_upload(self):
        configure(self.endpoint, declared=True)
        composer_models._save(SELECT)

        @contextmanager
        def slot(*_args, **_kwargs):
            config.save_json(config.AUTH_FILE, {PROVIDER: {"key": "[REDACTED_SECRET]"}})
            yield None

        self.patch(request_coordinator, "request_slot", slot)
        assert "changed" in media.analyze_media_with_subagent(self.sound)["error"]
        assert self.endpoint["calls"] == []

    def test_catalog_unfiltered_metadata_and_redirects(self):
        endpoint = self.endpoint
        configure(endpoint)
        composer_models._save({"verify_asr": PROVIDER})
        assert list(catalog.inventory().targets) == [(PROVIDER, MODEL)]
        endpoint["catalog"] = "redirect"
        with self.assertRaisesRegex(ValueError, "unavailable"):
            composer_models._save({"verify_asr": PROVIDER})
        assert [call[1] for call in endpoint["calls"]] == ["/v1/models", "/v1/models"]


    def test_explicit_failure_has_no_retry_redirect_or_native_fallback(self):
        sound, endpoint = self.sound, self.endpoint
        configure(endpoint, declared=True)
        composer_models._save(SELECT)
        self.patch(media, "resolve_modality_analyzer_candidates", assert_no_legacy)
        self.patch(media, "get_model_capabilities", lambda *_: {"audio_native": True})
        for status, text, expected in ((302, "fixture", "HTTP 302"), (429, "fixture", "HTTP 429"),
                                       (200, "", "no transcript"), (503, "fixture-secret", "HTTP 503"),
                                       (200, "x" * (1024 * 1024), "No fallback")):
            with self.subTest(status=status, expected=expected):
                endpoint["calls"].clear()
                endpoint.update(post=status, text=text)
                blobs, sections, notices = media.prepare_multimodal_attachments([{"path": sound}], "main", "chat")
                assert not blobs and expected in notices[0] and "fixture-secret" not in sections[0]
                assert [call[1] for call in endpoint["calls"]] == ["/v1/audio/transcriptions"]


    def test_ambiguous_disabled_conflicting_or_changed_endpoint_fails_closed(self):
        sound, endpoint = self.sound, self.endpoint
        configure(endpoint, declared=True)
        composer_models._save(SELECT)
        providers = config.load_custom_providers()
        providers["other"] = {"baseUrl": endpoint["url"], "apiKey": "other-key", "models": [{"id": MODEL}]}
        config.save_custom_providers(providers)
        self.patch(media, "resolve_modality_analyzer_candidates", assert_no_legacy)
        assert "multiple providers" in media.analyze_media_with_subagent(sound, prefer_model_id=MODEL)["error"]
        config.set_models_enabled_batch({(PROVIDER, MODEL): False})
        assert not media.analyze_media_with_subagent(sound)["ok"]
        config.set_models_enabled_batch({(PROVIDER, MODEL): True})
        providers[PROVIDER]["baseUrl"] += "/another"
        config.save_custom_providers(providers)
        assert catalog.inventory().targets  # Current declaration exists but saved intent was pinned to the old route.
        assert not media.analyze_media_with_subagent(sound)["ok"]
        providers[PROVIDER]["models"][0]["task"] = "chat"
        config.save_custom_providers(providers)
        assert not catalog.inventory().targets
        assert endpoint["calls"] == []


    def test_no_upload_for_over_limit_source_or_precancelled_request(self):
        sound, endpoint = self.sound, self.endpoint
        configure(endpoint, declared=True)
        composer_models._save(SELECT)
        self.patch(asr, "SOURCE_LIMIT", 10)
        assert "100 MiB" in media.analyze_media_with_subagent(sound)["error"]
        event = Event()
        event.set()
        with self.assertRaises(request_coordinator.RequestCancelled):
            media.analyze_media_with_subagent(sound, cancel_event=event)
        assert endpoint["calls"] == []


    def test_ffmpeg_segments_are_validated_and_joined(self):
        sound, endpoint = self.sound, self.endpoint
        ffmpeg = media._find_ffmpeg_bin()
        if not ffmpeg:
            self.skipTest("ffmpeg required for real segment encoding test")
        configure(endpoint, declared=True)
        composer_models._save(SELECT)
        # Force small but genuine FFmpeg parts with a valid input file.
        write_sound(sound, 72000)
        self.patch(asr, "PART_LIMIT", 12000)
        self.patch(asr, "_SEGMENT_SECONDS", 1)
        self.patch(asr, "MAX_PARTS", 1)
        assert "segment limit" in media.analyze_media_with_subagent(sound)["error"]
        assert not endpoint["calls"]
        self.patch(asr, "MAX_PARTS", 12)
        result = media.analyze_media_with_subagent(sound)
        assert result["ok"] and result["meta"]["segments"] >= 2
        assert len(endpoint["calls"]) == result["meta"]["segments"]
        assert all(b"audio/mpeg" in call[3] and b'audio.mp3' in call[3] for call in endpoint["calls"])


    def test_deployed_and_web_host_artifacts_mcp(self):
        sound, endpoint, tmp_path = self.sound, self.endpoint, self.tmp_path
        configure(endpoint, declared=True)
        composer_models._save(SELECT)
        home = tmp_path / "home"
        self.patch(Path, "home", classmethod(lambda cls: home))
        self.patch(config, "IS_TEST_MODE", False)
        self.patch(plugin_runtime, "_is_sandbox_pix_dir", lambda: False)
        self.patch(plugin_runtime, "_INSTALLED_RESULT_CACHE", None)
        plugin_runtime.ensure_portable_plugins_installed()
        entry = config.load_json(config.PI_AGENT_DIR / "mcp.json", {})["mcpServers"]["pix-artifacts"]
        deployed = Path(entry["args"][-1]).parent
        assert all((deployed / module).is_file() for module in plugin_runtime._MEDIA_MCP_CORE)

        env = {**os.environ, "PYTHONPATH": "", "PIX_TEST_MODE": "0", "USERPROFILE": str(home), "HOME": str(home)}
        wire = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "analyze_media", "arguments": {"path": str(sound), "model": f"{PROVIDER}/{MODEL}"}}}
        commands = [[entry["command"], *entry["args"]], [sys.executable, str(ROOT / "pix_web_main.py"), "--mcp-artifacts"]]
        frozen = os.environ.get("PIX_ASR_TEST_HOST")
        if frozen:
            commands.append([str(Path(frozen).resolve()), "--mcp-artifacts"])
        for command in commands:
            if frozen and command == commands[-1] and (ffmpeg := media._find_ffmpeg_bin()):
                # The one-file host must be able to convert seekable MP4-based audio as well.
                m4a = sound.with_suffix(".m4a")
                subprocess.run([ffmpeg, "-loglevel", "error", "-i", str(sound), str(m4a)], check=True, timeout=10)
                wire["params"]["arguments"]["path"] = str(m4a)
            result = subprocess.run(command, cwd=tmp_path, env=env, input=json.dumps(wire) + "\n", text=True,
                                    capture_output=True, check=True, timeout=25)
            assert not result.stderr
            reply = json.loads(result.stdout)
            report = json.loads(reply["result"]["content"][0]["text"])
            assert report["ok"] and report["analysis"] == "test transcript"
