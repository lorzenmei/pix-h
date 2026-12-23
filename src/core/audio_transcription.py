"""Bounded audio-only multipart transcription using a single verified endpoint."""
from __future__ import annotations

from http.client import HTTPException
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request
from uuid import uuid4

import provider_model_tasks as catalog
import request_coordinator

PART_LIMIT = 3_200_000
SOURCE_LIMIT = 100 * 1024 * 1024
MAX_PARTS = 12
MAX_TRANSCRIPT_CHARS = 256_000
TIME_LIMIT = 240
_SEGMENT_SECONDS = 600
_DIRECT = {"audio/mpeg": "mp3", "audio/wav": "wav", "audio/flac": "flac"}
_DEMUXER = {**_DIRECT, "audio/mp4": "mov", "audio/aac": "aac", "audio/ogg": "ogg",
            "audio/opus": "ogg", "audio/webm": "matroska"}


class _InvalidAudio(ValueError):
    pass


def _multipart(model: str, audio: bytes, mime: str) -> tuple[bytes, str]:
    boundary = "pix-audio-" + uuid4().hex
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{model}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.{_DIRECT[mime]}"\r\n'
            f'Content-Type: {mime}\r\n\r\n').encode()
    return head + audio + f"\r\n--{boundary}--\r\n".encode(), boundary


def _bounded_read(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(PART_LIMIT + 1)
    if not 0 < len(data) <= PART_LIMIT:
        raise _InvalidAudio("An audio segment was empty or exceeded 3.2 MB.")
    return data


def _chunks(path: Path, cancel_event, deadline) -> list[tuple[bytes, str]]:
    import model_capabilities as media

    original = path.stat()
    mime = media._normalize_mime(path)
    if mime not in _DEMUXER or not 0 < original.st_size <= SOURCE_LIMIT:
        raise _InvalidAudio("Speech-to-text needs a supported, nonempty audio file of at most 100 MiB.")
    if mime in _DIRECT and original.st_size <= PART_LIMIT:
        parts = [(_bounded_read(path), mime)]
    else:
        ffmpeg = media._find_ffmpeg_bin("ffmpeg")
        if not ffmpeg:
            raise _InvalidAudio("Install ffmpeg to convert or split this file, or use MP3, WAV or FLAC up to 3.2 MB.")
        media._check_execution(cancel_event, deadline)
        expires = min(deadline, time.monotonic() + 60)
        with tempfile.TemporaryDirectory(prefix="pix_asr_") as folder:
            # 32 kbps × 600 s < 3.2 MB. Allow a sentinel segment to detect an
            # overlong recording rather than silently uploading only its start.
            cmd = [ffmpeg, "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file,pipe",
                   "-f", _DEMUXER[mime], "-i", str(path.resolve()), "-map", "0:a:0", "-vn",
                   "-ac", "1", "-ar", "16000", "-b:a", "32k",
                   "-t", str((MAX_PARTS + 1) * _SEGMENT_SECONDS), "-f", "segment", "-segment_format", "mp3",
                   "-segment_time", str(_SEGMENT_SECONDS), str(Path(folder) / "part_%02d.mp3")]
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                try:
                    while proc.poll() is None:
                        media._check_execution(cancel_event, deadline)
                        if time.monotonic() >= expires:
                            raise _InvalidAudio("Audio conversion timed out. Split the recording and try again.")
                        try:
                            proc.wait(timeout=.1)
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    if proc.poll() is None:
                        proc.kill()
                if proc.returncode:
                    raise _InvalidAudio("Could not decode the entire audio file.")
            files = sorted(Path(folder).glob("part_*.mp3"))
            if not 0 < len(files) <= MAX_PARTS:
                raise _InvalidAudio("The recording exceeded the audio segment limit. Split it and try again.")
            parts = [(_bounded_read(part), "audio/mpeg") for part in files]
    current = path.stat()
    if (original.st_size, original.st_mtime_ns) != (current.st_size, current.st_mtime_ns):
        raise _InvalidAudio("The audio file changed during preparation.")
    return parts


def transcribe(path: Path, target: catalog.Target, *, cancel_event=None, deadline=None,
               purpose: str = "foreground") -> dict:
    import model_capabilities as media

    started = time.monotonic()
    end = min(deadline, started + TIME_LIMIT) if deadline is not None else started + TIME_LIMIT
    base, key = target.endpoint.base, target.endpoint.key
    result = {"ok": False, "file": str(path), "filename": path.name, "modality": "audio",
              "analyzer_model": target.model, "analyzer_provider": target.provider}
    if media.classify_file_kind(path) != "audio":
        return {**result, "error": "Speech-to-text requires an audio file."}
    texts = []
    text_chars = 0
    try:
        media._check_execution(cancel_event, end)
        parts = _chunks(path, cancel_event, end)  # Validate all parts before the first upload.
        for chunk, mime in parts:
            media._check_execution(cancel_event, end)
            body, boundary = _multipart(target.model, chunk, mime)
            req = Request(base + "/audio/transcriptions", data=body, headers={
                "Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "application/json",
            })
            with request_coordinator.request_slot(base, key, provider=target.provider, model=target.model,
                                                  purpose=purpose, cancel_event=cancel_event, deadline=end) as lease:
                try:
                    media._check_execution(cancel_event, end)
                    # Recheck after a potentially long broker queue; never swap endpoints.
                    if catalog.inventory().targets.get((target.provider, target.model)) != target:
                        return {**result, "error": "The verified speech-to-text endpoint or model changed. No fallback was used."}
                    data, headers, status = catalog.open_json(req, min(45, max(.001, end - time.monotonic())))
                    lease.report(status=status, headers=headers)
                except HTTPError as exc:
                    try:
                        lease.report(status=exc.code, headers=exc.headers)
                    finally:
                        exc.close()
                    return {**result, "error": f"Transcription endpoint returned HTTP {exc.code}. No fallback was used."}
            media._check_execution(cancel_event, end)
            text = data.get("text")
            if not isinstance(text, str) or not text.strip():
                return {**result, "error": "Transcription endpoint returned no transcript. No fallback was used."}
            text = text.strip()
            text_chars += len(text)
            if text_chars > MAX_TRANSCRIPT_CHARS:
                return {**result, "error": "The transcript exceeded the text limit. Split the recording and try again."}
            texts.append(text)
    except (request_coordinator.RequestCancelled, request_coordinator.RequestTimeout):
        raise
    except _InvalidAudio as exc:
        return {**result, "error": str(exc)}
    except (request_coordinator.CoordinatorUnavailable, request_coordinator.CoordinatorShutdown):
        return {**result, "error": "The request coordinator is unavailable. No fallback was used."}
    except (HTTPException, OSError, ValueError, TypeError, OverflowError, RecursionError):
        return {**result, "error": "Could not complete speech-to-text at the configured endpoint. No fallback was used."}
    transcript = texts[0] if len(texts) == 1 else "\n\n".join(f"[Segment {i}]\n{text}" for i, text in enumerate(texts, 1))
    return {**result, "ok": True, "analysis": transcript, "meta": {
        "backend": "openai-audio-transcriptions", "transcript_only": True, "segments": len(texts),
        "elapsed_seconds": round(time.monotonic() - started, 1),
    }}
