"""Shared, process-local request policy and authenticated loopback broker.

Child protocol (JSON, Authorization: Bearer <token>, all routes authenticated):
  POST /acquire {request_id, account_key, model_key?, priority?, purpose?,
                 estimated_tokens?}
    -> {state: granted|queued|cancelled|expired|timed_out|shutdown,
        request_id, lease_id: string|null, wait_ms: integer}
  Repeat /acquire with the SAME request_id while queued (suggested 100-250ms).
  POST /release {lease_id, status?, headers?: {Retry-After: ...},
                 headersRetryAfter?: string|number, usage_tokens?}
  POST /renew {lease_id}   (every 20s; leases expire after 90s)
  POST /cancel {request_id}  (also releases an already granted request)
  GET /stats  (numeric counts, account_stats keyed only by SHA256 account hashes,
               and effective settings; no token, origin, lease/request/model IDs)

Parent APIs:
  ensure_request_coordinator() -> {url, token, settings_file}; starts broker lazily.
    Pass settings_file as PIX_EXECUTION_RESOURCE_SETTINGS_FILE to child processes.
    It is an atomically refreshed, secret-free temporary effective-policy JSON
    dictionary, removed at shutdown. Read it before estimating tokens/acquiring.
  request_coordinator_snapshot() -> metrics; NO initialization or config reads.
  refresh_request_coordinator_settings(settings=None) -> effective policy;
    None reloads config (including native Pi retry defaults), explicit mappings
    merge live. Active leases survive changed limits. No broker is started.
  Scheduler.reload_settings(settings) is the pure-policy equivalent.
  request_slot(...) detects inherited PIX_REQUEST_COORDINATOR_URL/TOKEN:
    Python MCP children use that parent broker over bounded loopback HTTP;
    controller Python without those variables uses the direct singleton.
    Invalid/unreachable explicit broker settings fail closed, never local-fallback.

Non-acquire mutations return {ok: bool}. Errors return {error: bounded_code}.
Account identity shared with JS: SHA256(UTF8(normalized_origin + NUL +
actual_credential)). Origin is scheme://lowercase-host[:nondefault-port], with
no path, query, userinfo or trailing slash. IPv6 hosts retain brackets. Models
and provider aliases NEVER partition account limits. model_key is optional
opaque metadata, not an extra independent account quota. No credentials,
prompts, source text, URLs or arbitrary headers are retained by the scheduler.

Only the standard library is required. Importing this module starts nothing.
"""
from __future__ import annotations

import atexit
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import queue
import random
import re
import secrets
import tempfile
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import urlsplit

DEFAULT_SETTINGS = {
    "account_concurrency": 4, "background_concurrency": 1,
    "global_concurrency": 8, "queue_timeout_seconds": 300, "max_queue": 128,
    "rpm": 0, "tpm": 0, "retry_max_attempts": 3, "retry_base_seconds": 2,
    "retry_max_seconds": 60, "background_workers": 2,
}
LEASE_TTL_SECONDS = 90.0
RENEW_INTERVAL_SECONDS = 20.0
_HEX_KEY = re.compile(r"^[0-9a-fA-F]{64}$")
_ID = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")


def _number(value: Any, default: float = 0, maximum: float = 1e12) -> float:
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return min(maximum, max(0.0, result)) if math.isfinite(result) else default


def normalize_origin(base_url: str) -> str:
    """Canonical origin; credentials must be provided separately, never in URLs."""
    try:
        parts = urlsplit(str(base_url).strip())
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise ValueError("invalid_base_url") from exc
    if scheme not in ("http", "https") or not host or parts.username is not None or parts.password is not None:
        raise ValueError("invalid_base_url")
    if ":" in host:
        try:
            host = "[" + ipaddress.IPv6Address(host).compressed + "]"
        except ValueError as exc:
            raise ValueError("invalid_base_url") from exc
    else:
        host = host.encode("idna").decode("ascii")
    suffix = "" if port is None or (scheme, port) in (("http", 80), ("https", 443)) else f":{port}"
    return f"{scheme}://{host}{suffix}"


def account_key(base_url: str, api_key: str) -> str:
    """Hash the actual credential, not its alias, environment variable name or model."""
    if not isinstance(api_key, str):
        raise ValueError("invalid_credential")
    return hashlib.sha256((normalize_origin(base_url) + "\0" + api_key).encode("utf-8")).hexdigest()


# Explicit name for callers that prefer a verb; both implement the wire identity.
make_account_key = account_key


def _settings(values: Mapping[str, Any] | None) -> dict[str, int | float]:
    if values is not None and not isinstance(values, Mapping):
        raise ValueError("invalid_settings")
    result = dict(DEFAULT_SETTINGS)
    for name, default in result.items():
        value = (values or {}).get(name, default)
        parsed = _number(value, default, 2_147_483_647 if name in ("rpm", "tpm") else 1e9)
        if name in ("account_concurrency", "background_concurrency", "global_concurrency", "max_queue"):
            parsed = max(1, int(parsed))
        elif name == "queue_timeout_seconds":
            parsed = max(0.01, parsed)
        elif name not in ("retry_base_seconds", "retry_max_seconds"):
            parsed = int(parsed)
        result[name] = parsed
    return result


@dataclass
class _Request:
    request_id: str
    account_key: str
    model_key: str
    purpose: str
    priority: int
    estimated_tokens: int
    created: float
    sequence: int
    lease_id: str | None = None
    expires: float = 0.0
    reservation: list[float] | None = None


@dataclass
class _Account:
    cooldown_until: float = 0.0
    # [grant_time, estimated or actual tokens]; only populated for explicit limits.
    history: deque[list[float]] = field(default_factory=deque)


class Scheduler:
    """Thread-safe nonblocking policy engine, independent of HTTP and wall sleeps.

    A queued acquire is polled by request_id. Selection ages each priority level
    every ten seconds, so old workers/background work overtake new foreground
    work. Background has a global ceiling (also leaving foreground capacity when
    global_concurrency > background_concurrency). RPM/TPM are aggregate per
    account across every provider alias and model, and disabled when zero.
    """

    def __init__(self, settings: Mapping[str, Any] | None = None, *,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 random_source: Callable[[], float] = random.random,
                 lease_ttl: float = LEASE_TTL_SECONDS) -> None:
        self.settings = _settings(settings)
        self.clock, self.wall_clock, self.random_source = clock, wall_clock, random_source
        self.lease_ttl = max(0.01, _number(lease_ttl, LEASE_TTL_SECONDS, 3600))
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._queued: OrderedDict[str, _Request] = OrderedDict()
        self._active: dict[str, _Request] = {}
        self._requests: dict[str, _Request] = {}
        self._accounts: dict[str, _Account] = {}
        self._finished: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._sequence = 0
        self._closed = False
        self._shutdown_event = threading.Event()

    @staticmethod
    def _validate(request_id: str, account: str, model: str, purpose: str, priority: Any) -> int:
        if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
            raise ValueError("invalid_request_id")
        if not isinstance(account, str) or not _HEX_KEY.fullmatch(account):
            raise ValueError("invalid_account_key")
        if not isinstance(model, str) or len(model) > 256 or any(ord(c) < 32 for c in model):
            raise ValueError("invalid_model_key")
        if purpose not in ("foreground", "worker", "background"):
            raise ValueError("invalid_purpose")
        if priority is None:
            return {"foreground": 0, "worker": 1, "background": 2}[purpose]
        if isinstance(priority, str) and priority in ("foreground", "worker", "background"):
            return {"foreground": 0, "worker": 1, "background": 2}[priority]
        if isinstance(priority, (int, float)) and priority in (0, 1, 2):
            return int(priority)
        raise ValueError("invalid_priority")

    def _finish(self, request: _Request, state: str, now: float) -> None:
        self._queued.pop(request.request_id, None)
        self._requests.pop(request.request_id, None)
        if request.lease_id:
            self._active.pop(request.lease_id, None)
        self._finished[request.request_id] = (state, now)
        while len(self._finished) > max(128, self.settings["max_queue"] * 2):
            self._finished.popitem(last=False)
        self._changed.notify_all()

    def _sweep(self, now: float) -> None:
        for request in list(self._active.values()):
            if request.expires <= now:
                self._finish(request, "expired", now)
        for request in list(self._queued.values()):
            if now - request.created >= self.settings["queue_timeout_seconds"]:
                self._finish(request, "timed_out", now)
        for key, (_, finished_at) in list(self._finished.items()):
            if now - finished_at > max(90, self.settings["queue_timeout_seconds"]):
                del self._finished[key]
        used = {r.account_key for r in self._requests.values()}
        for key, account in list(self._accounts.items()):
            while account.history and account.history[0][0] <= now - 60:
                account.history.popleft()
            if key not in used and not account.history and account.cooldown_until <= now:
                del self._accounts[key]

    def _eligible(self, request: _Request, now: float) -> bool:
        if len(self._active) >= self.settings["global_concurrency"]:
            return False
        if request.purpose == "background" and sum(r.purpose == "background" for r in self._active.values()) >= self.settings["background_concurrency"]:
            return False
        if sum(r.account_key == request.account_key for r in self._active.values()) >= self.settings["account_concurrency"]:
            return False
        account = self._accounts[request.account_key]
        if account.cooldown_until > now:
            return False
        rpm, tpm = self.settings["rpm"], self.settings["tpm"]
        if rpm and len(account.history) >= rpm:
            return False
        if tpm and sum(item[1] for item in account.history) + request.estimated_tokens > tpm:
            return False
        return True

    def _dispatch(self, now: float) -> None:
        if self._closed:
            return
        ordered = sorted(self._queued.values(), key=lambda r: (r.priority - (now - r.created) / 10, r.sequence))
        granted = False
        for request in ordered:
            if not self._eligible(request, now):
                continue
            del self._queued[request.request_id]
            request.lease_id = secrets.token_hex(16)
            request.expires = now + self.lease_ttl
            if self.settings["rpm"] or self.settings["tpm"]:
                request.reservation = [now, float(request.estimated_tokens)]
                self._accounts[request.account_key].history.append(request.reservation)
            self._active[request.lease_id] = request
            granted = True
        if granted:
            self._changed.notify_all()

    def _response(self, request_id: str, now: float) -> dict[str, Any]:
        request = self._requests.get(request_id)
        if request is None:
            state = self._finished.get(request_id, ("shutdown" if self._closed else "cancelled", now))[0]
            return {"state": state, "request_id": request_id, "lease_id": None, "wait_ms": 0}
        return {"state": "granted" if request.lease_id else "queued", "request_id": request_id,
                "lease_id": request.lease_id, "wait_ms": max(0, int((now - request.created) * 1000))}

    def acquire(self, request_id: str, account_key: str, model_key: str = "", priority: Any = None,
                purpose: str = "foreground", estimated_tokens: Any = 0) -> dict[str, Any]:
        rank = self._validate(request_id, account_key, model_key, purpose, priority)
        account_key = account_key.lower()
        estimate = int(_number(estimated_tokens))
        with self._changed:
            now = self.clock()
            self._sweep(now)
            if self._closed:
                return {"state": "shutdown", "request_id": request_id, "lease_id": None, "wait_ms": 0}
            existing = self._requests.get(request_id)
            if existing and (existing.account_key != account_key or existing.model_key != model_key):
                raise ValueError("request_id_conflict")
            if not existing and request_id not in self._finished:
                if self.settings["tpm"] and estimate > self.settings["tpm"]:
                    raise ValueError("estimate_exceeds_tpm")
                # Dispatch older requests before deciding whether the queue is full.
                self._dispatch(now)
                if len(self._queued) >= self.settings["max_queue"]:
                    raise ValueError("queue_full")
                self._sequence += 1
                request = _Request(request_id, account_key, model_key, purpose, rank, estimate, now, self._sequence)
                self._queued[request_id] = request
                self._requests[request_id] = request
                self._accounts.setdefault(account_key, _Account())
            self._dispatch(now)
            return self._response(request_id, now)

    def _retry_after(self, headers: Any) -> float:
        value = None
        if hasattr(headers, "items"):
            for key, candidate in headers.items():
                if str(key).lower() == "retry-after":
                    value = candidate
                    break
        if value is not None:
            text = str(value)[:128].strip()
            try:
                seconds = float(text)
            except (ValueError, OverflowError):
                try:
                    seconds = parsedate_to_datetime(text).timestamp() - self.wall_clock()
                except (ValueError, TypeError, OverflowError, OSError):
                    seconds = float("nan")
            if math.isfinite(seconds):
                return min(300.0, max(0.0, seconds))
        return 5.0 + _number(self.random_source(), 0, 1)

    def release(self, lease_id: str, status: Any = None, headers: Any = None,
                usage_tokens: Any = None, headersRetryAfter: Any = None) -> bool:
        with self._changed:
            now = self.clock()
            self._sweep(now)
            request = self._active.get(lease_id) if isinstance(lease_id, str) else None
            if request is None:
                self._dispatch(now)
                return False
            account = self._accounts[request.account_key]
            if str(status) == "429":
                if headersRetryAfter is not None:
                    headers = {"Retry-After": headersRetryAfter}
                account.cooldown_until = max(account.cooldown_until, now + self._retry_after(headers))
            if usage_tokens is not None and request.reservation is not None:
                request.reservation[1] = _number(usage_tokens)
            self._finish(request, "released", now)
            self._dispatch(now)
            return True

    def renew(self, lease_id: str) -> bool:
        with self._changed:
            now = self.clock()
            self._sweep(now)
            request = self._active.get(lease_id) if isinstance(lease_id, str) else None
            if request:
                request.expires = now + self.lease_ttl
            self._dispatch(now)
            return request is not None

    def cancel(self, request_id: str) -> bool:
        with self._changed:
            now = self.clock()
            self._sweep(now)
            request = self._requests.get(request_id) if isinstance(request_id, str) else None
            if request:
                self._finish(request, "cancelled", now)
            elif (isinstance(request_id, str) and _ID.fullmatch(request_id)
                  and request_id not in self._finished):
                # /cancel can beat a delayed /acquire on another HTTP thread.
                # Retain bounded intent so abandoned requests cannot resurrect.
                self._finished[request_id] = ("cancelled", now)
                while len(self._finished) > max(128, self.settings["max_queue"] * 2):
                    self._finished.popitem(last=False)
                self._changed.notify_all()
            self._dispatch(now)
            return request is not None

    def tick(self) -> None:
        """Expire stale owners and dispatch; useful for deterministic fake clocks."""
        with self._changed:
            now = self.clock()
            self._sweep(now)
            self._dispatch(now)

    def wait_for_change(self, timeout: float = 0.1) -> None:
        # Condition.wait releases the policy lock while sleeping.
        with self._changed:
            if not self._closed:
                self._changed.wait(timeout=max(0, min(timeout, 1)))

    def reload_settings(self, settings: Mapping[str, Any] | None = None) -> dict[str, int | float]:
        """Merge effective policy live, without revoking existing active leases.

        Lowered ceilings gate subsequent grants; queued work is reconsidered
        immediately. Existing cooldowns and explicit quota reservations survive.
        Newly enabled RPM/TPM starts tracking future grants, never inventing
        historical usage for requests admitted while those limits were unknown.
        This pure engine never reads configuration files itself.
        """
        if settings is not None and not isinstance(settings, Mapping):
            raise ValueError("invalid_settings")
        with self._changed:
            self.settings = _settings({**self.settings, **(settings or {})})
            now = self.clock()
            self._sweep(now)
            self._dispatch(now)
            self._changed.notify_all()
            return dict(self.settings)

    def stats(self) -> dict[str, Any]:
        """Detached counts and hashed account identities only; no request/model IDs."""
        with self._changed:
            now = self.clock()
            self._sweep(now)
            self._dispatch(now)
            accounts = {
                key: {"active": 0, "leases": 0, "queued": 0, "background_active": 0,
                      "cooldown_remaining_ms": max(0, int((account.cooldown_until - now) * 1000))}
                for key, account in self._accounts.items()
            }
            for request in self._active.values():
                row = accounts[request.account_key]
                row["active"] += 1
                row["leases"] += 1
                row["background_active"] += request.purpose == "background"
            for request in self._queued.values():
                accounts[request.account_key]["queued"] += 1
            return {"active": len(self._active), "leases": len(self._active),
                    "queued": len(self._queued),
                    "background_active": sum(r.purpose == "background" for r in self._active.values()),
                    "accounts": len(self._accounts), "account_stats": accounts,
                    "cooldowns": sum(a.cooldown_until > now for a in self._accounts.values()),
                    "closed": self._closed, "settings": dict(self.settings),
                    "lease_ttl_seconds": self.lease_ttl,
                    "renew_interval_seconds": RENEW_INTERVAL_SECONDS}

    def shutdown(self) -> None:
        with self._changed:
            self._closed = True
            self._shutdown_event.set()
            now = self.clock()
            for request in list(self._requests.values()):
                self._finish(request, "shutdown", now)
            self._accounts.clear()
            self._changed.notify_all()


class RequestCancelled(RuntimeError):
    """The caller cancelled while waiting for a slot."""


class RequestTimeout(TimeoutError):
    """The queue timeout or caller's absolute monotonic deadline elapsed."""


class CoordinatorShutdown(RuntimeError):
    """The coordinator was shut down while the caller was waiting."""


class CoordinatorUnavailable(RuntimeError):
    """An explicitly configured parent broker is invalid or unreachable."""


class _RemoteScheduler:
    """Small fail-closed stdlib transport; NEVER creates a local policy engine."""

    def __init__(self, url: str, token: str, cancel_event: threading.Event | None,
                 deadline: float | None) -> None:
        try:
            parts = urlsplit(url)
            if (parts.scheme != "http" or parts.hostname != "127.0.0.1"
                    or not parts.port or parts.username is not None or parts.password is not None
                    or parts.path not in ("", "/") or parts.query or parts.fragment
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token)):
                raise ValueError
            self.port = parts.port
        except (TypeError, ValueError):
            raise CoordinatorUnavailable("invalid_request_coordinator_environment") from None
        self._token = token
        self._cancel_event, self._deadline = cancel_event, deadline
        self._shutdown_event = threading.Event()

    def _post(self, path: str, body: dict[str, Any], *, acquiring: bool = False) -> dict[str, Any]:
        timeout = 0.5
        if acquiring:
            if self._cancel_event is not None and self._cancel_event.is_set():
                raise RequestCancelled("request_cancelled")
            if self._deadline is not None:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    raise RequestTimeout("request_deadline")
                timeout = min(timeout, remaining)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            payload = json.dumps(body, allow_nan=False, separators=(",", ":"))
            connection.request("POST", path, body=payload, headers={
                "Authorization": "Bearer " + self._token, "Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read(4097)
            if len(raw) > 4096 or response.status != 200:
                raise CoordinatorUnavailable("request_coordinator_rejected")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError
            return result
        except (OSError, http.client.HTTPException, ValueError, TypeError, RecursionError):
            if acquiring and self._cancel_event is not None and self._cancel_event.is_set():
                raise RequestCancelled("request_cancelled") from None
            if acquiring and self._deadline is not None and time.monotonic() >= self._deadline:
                raise RequestTimeout("request_deadline") from None
            raise CoordinatorUnavailable("request_coordinator_unavailable") from None
        finally:
            connection.close()

    def acquire(self, request_id: str, account_key: str, model_key: str = "",
                priority: Any = None, purpose: str = "foreground", estimated_tokens: Any = 0) -> dict[str, Any]:
        Scheduler._validate(request_id, account_key, model_key, purpose, priority)
        result = self._post("/acquire", {"request_id": request_id, "account_key": account_key,
            "model_key": model_key, "priority": priority, "purpose": purpose,
            "estimated_tokens": int(_number(estimated_tokens))}, acquiring=True)
        state, lease_id = result.get("state"), result.get("lease_id")
        if (result.get("request_id") != request_id
                or state not in ("granted", "queued", "cancelled", "expired", "timed_out", "shutdown")
                or (state == "granted" and (not isinstance(lease_id, str) or not _ID.fullmatch(lease_id)))):
            raise CoordinatorUnavailable("invalid_request_coordinator_response")
        return result

    def release(self, lease_id: str, status: Any = None, headers: Any = None,
                usage_tokens: Any = None) -> bool:
        body: dict[str, Any] = {"lease_id": lease_id}
        try:
            code = int(status)
            if 0 <= code <= 999:
                body["status"] = code
        except (TypeError, ValueError, OverflowError):
            pass
        if hasattr(headers, "items"):
            for key, value in headers.items():
                if str(key).lower() == "retry-after":
                    body["headersRetryAfter"] = str(value)[:128]
                    break
        if usage_tokens is not None:
            body["usage_tokens"] = _number(usage_tokens)
        try:
            return self._post("/release", body).get("ok") is True
        except CoordinatorUnavailable:
            # Cleanup/report failure must not mask the provider's exception.
            # Parent TTL still bounds any orphaned grant.
            return False

    def renew(self, lease_id: str) -> bool:
        try:
            return self._post("/renew", {"lease_id": lease_id}).get("ok") is True
        except CoordinatorUnavailable:
            return False

    def cancel(self, request_id: str) -> bool:
        try:
            return self._post("/cancel", {"request_id": request_id}).get("ok") is True
        except CoordinatorUnavailable:
            return False

    def wait_for_change(self, timeout: float = 0.1) -> None:
        self._shutdown_event.wait(max(0, min(timeout, 0.1)))


class Lease:
    """A slot owned by a Python call. report() completes/releases it exactly once."""

    def __init__(self, scheduler: Scheduler | _RemoteScheduler, lease_id: str, request_id: str) -> None:
        self.lease_id, self.request_id = lease_id, request_id
        self._scheduler = scheduler
        self._done = threading.Event()
        self._lock = threading.Lock()

    def report(self, status: Any = None, headers: Any = None, usage_tokens: Any = None) -> bool:
        with self._lock:
            if self._done.is_set():
                return False
            self._done.set()
        # A remote release performs network I/O: never hold the lease lock here.
        return self._scheduler.release(self.lease_id, status, headers, usage_tokens)

    def renew(self) -> bool:
        return not self._done.is_set() and self._scheduler.renew(self.lease_id)

    def _keepalive(self) -> None:
        next_renew = time.monotonic() + RENEW_INTERVAL_SECONDS
        while not self._done.is_set() and not self._scheduler._shutdown_event.is_set():
            if time.monotonic() >= next_renew:
                if not self.renew():
                    break
                next_renew = time.monotonic() + RENEW_INTERVAL_SECONDS
            # Scheduler shutdown/release wakes this condition; no policy lock is
            # held during its wait. A short ceiling also observes local report().
            self._scheduler.wait_for_change(min(0.1, max(0, next_renew - time.monotonic())))
        # Renewal failure must not suppress a later final usage/429 report.


def report(lease: Lease, status: Any = None, headers: Any = None, usage_tokens: Any = None) -> bool:
    """Module-level equivalent of lease.report(). No raw response is retained."""
    return lease.report(status=status, headers=headers, usage_tokens=usage_tokens)


_singleton_lock = threading.RLock()
_scheduler: Scheduler | None = None
_broker: _Broker | None = None


def _load_settings() -> Mapping[str, Any]:
    try:
        try:
            from . import config_store
        except ImportError:
            import config_store
        getter = getattr(config_store, "get_execution_resource_settings", None)
        values = getter() if getter else {}
        return values if isinstance(values, Mapping) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _get_scheduler() -> Scheduler:
    global _scheduler
    with _singleton_lock:
        current = _scheduler
    if current is not None:
        return current
    # Config may touch disk. Never hold a coordination lock during I/O.
    candidate = Scheduler(_load_settings())
    with _singleton_lock:
        if _scheduler is None:
            _scheduler = candidate
        return _scheduler


@contextmanager
def request_slot(base_url: str, api_key: str, provider: str = "", model: str = "",
                 purpose: str = "foreground", estimated_tokens: Any = 0,
                 cancel_event: threading.Event | None = None,
                 deadline: float | None = None) -> Iterator[Lease]:
    """Use direct parent policy, or its inherited broker in Python children.

    When PIX_REQUEST_COORDINATOR_URL/TOKEN is configured, use authenticated
    bounded loopback HTTP and NEVER create a second independent local Scheduler.
    Partial/invalid/unreachable broker configuration fails closed. With neither
    environment variable set, controller calls stay direct (no HTTP).

    deadline is an absolute time.monotonic() timestamp. Cancellation is checked
    at most 100ms apart while queued; cancellation never runs provider I/O here.
    provider is deliberately ignored for account identity. Model names are
    hashed so even potentially sensitive custom names never enter scheduler state.
    """
    if deadline is not None:
        try:
            deadline = float(deadline)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("invalid_deadline") from exc
        if not math.isfinite(deadline):
            raise ValueError("invalid_deadline")
    key = account_key(base_url, api_key)
    model_key = hashlib.sha256(str(model).encode("utf-8")).hexdigest() if model else ""
    remote_url = os.environ.get("PIX_REQUEST_COORDINATOR_URL", "")
    remote_token = os.environ.get("PIX_REQUEST_COORDINATOR_TOKEN", "")
    scheduler: Scheduler | _RemoteScheduler
    if "PIX_REQUEST_COORDINATOR_URL" in os.environ or "PIX_REQUEST_COORDINATOR_TOKEN" in os.environ:
        scheduler = _RemoteScheduler(remote_url, remote_token, cancel_event, deadline)
    else:
        scheduler = _get_scheduler()
    request_id = secrets.token_hex(16)
    lease: Lease | None = None
    attempted = False
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise RequestCancelled("request_cancelled")
            if deadline is not None and time.monotonic() >= deadline:
                raise RequestTimeout("request_deadline")
            attempted = True
            result = scheduler.acquire(request_id, key, model_key=model_key,
                                       purpose=purpose, estimated_tokens=estimated_tokens)
            state = result["state"]
            if state == "granted":
                if cancel_event is not None and cancel_event.is_set():
                    raise RequestCancelled("request_cancelled")
                if deadline is not None and time.monotonic() >= deadline:
                    raise RequestTimeout("request_deadline")
                lease = Lease(scheduler, result["lease_id"], request_id)
                threading.Thread(target=lease._keepalive, name="pix-request-renew", daemon=True).start()
                yield lease
                return
            if state in ("timed_out", "expired"):
                raise RequestTimeout("request_" + state)
            if state == "shutdown":
                raise CoordinatorShutdown("request_coordinator_shutdown")
            if state == "cancelled":
                raise RequestCancelled("request_cancelled")
            remaining = 0.1 if deadline is None else min(0.1, max(0, deadline - time.monotonic()))
            if cancel_event is not None:
                # Event.wait wakes immediately on cancellation, without holding
                # a policy lock. Resource availability is repolled within 100ms.
                cancel_event.wait(remaining)
            else:
                scheduler.wait_for_change(remaining)
    finally:
        if lease is not None:
            lease.report()
        elif attempted:
            scheduler.cancel(request_id)


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        # BaseServer would log a traceback, which can contain untrusted metadata.
        pass


class _Broker:
    def __init__(self, scheduler: Scheduler) -> None:
        self.scheduler = scheduler
        self.token = secrets.token_urlsafe(32)
        self.stopped = threading.Event()
        broker = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            server_version = "PixCoordinator"
            sys_version = ""

            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(3)

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _reply(self, code: int, data: dict[str, Any]) -> None:
                # Closing with an unread body can reset the socket on Windows
                # before the client receives even a small 401 response. Drain
                # bounded bodies even for unusual GET-with-body clients.
                if not getattr(self, "_body_consumed", False):
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        if 0 < length <= 65536 and not self.headers.get("Transfer-Encoding"):
                            self.rfile.read(length)
                    except (ValueError, OSError):
                        pass
                    self._body_consumed = True
                payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
                self.close_connection = True

            def _authorized(self) -> bool:
                supplied = self.headers.get("Authorization", "").encode("utf-8")
                expected = ("Bearer " + broker.token).encode("ascii")
                if self.client_address[0] != "127.0.0.1" or not hmac.compare_digest(supplied, expected):
                    self._reply(401, {"error": "unauthorized"})
                    return False
                # Browser pages must not be able to use this as a cross-origin service.
                if self.headers.get("Origin"):
                    self._reply(403, {"error": "origin_not_allowed"})
                    return False
                return True

            def do_GET(self) -> None:
                if not self._authorized():
                    return
                if self.path != "/stats":
                    self._reply(404, {"error": "not_found"})
                    return
                self._reply(200, broker.scheduler.stats())

            def do_POST(self) -> None:
                if not self._authorized():
                    return
                if self.path not in ("/acquire", "/release", "/renew", "/cancel"):
                    self._reply(404, {"error": "not_found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._reply(400, {"error": "invalid_length"})
                    return
                if length < 1 or length > 16384 or self.headers.get("Transfer-Encoding"):
                    self._reply(413, {"error": "invalid_body_size"})
                    return
                try:
                    raw = self.rfile.read(length)
                    self._body_consumed = True
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError("invalid_body")
                    if self.path == "/acquire":
                        result = broker.scheduler.acquire(
                            body.get("request_id"), body.get("account_key"),
                            model_key=body.get("model_key", ""), priority=body.get("priority"),
                            purpose=body.get("purpose", "foreground"),
                            estimated_tokens=body.get("estimated_tokens", 0))
                    elif self.path == "/release":
                        ok = broker.scheduler.release(
                            body.get("lease_id"), status=body.get("status"),
                            headers=body.get("headers"), usage_tokens=body.get("usage_tokens"),
                            headersRetryAfter=body.get("headersRetryAfter"))
                        result = {"ok": ok}
                    elif self.path == "/renew":
                        result = {"ok": broker.scheduler.renew(body.get("lease_id"))}
                    else:
                        result = {"ok": broker.scheduler.cancel(body.get("request_id"))}
                except (ValueError, TypeError, UnicodeError, RecursionError):
                    # Never echo client-controlled data, including validation messages.
                    self._reply(400, {"error": "invalid_request"})
                    return
                self._reply(200, result)

        self._policy_dir = tempfile.TemporaryDirectory(prefix="pix-request-policy-")
        self.settings_file = os.path.join(self._policy_dir.name, "settings.json")
        self._policy_updates: queue.Queue[Any] = queue.Queue()
        try:
            self._write_policy()
            self.server = _HTTPServer(("127.0.0.1", 0), Handler)
        except BaseException:
            self._policy_dir.cleanup()
            raise
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1},
                                       name="pix-request-broker", daemon=True)
        self.reaper = threading.Thread(target=self._reap, name="pix-request-reaper", daemon=True)
        self.publisher = threading.Thread(target=self._publish_loop,
                                          name="pix-request-policy", daemon=True)
        self.thread.start()
        self.reaper.start()
        self.publisher.start()

    def _write_policy(self) -> None:
        # Copy policy briefly under its lock; all file I/O occurs after release.
        with self.scheduler._lock:
            settings = dict(self.scheduler.settings)
        path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._policy_dir.name,
                                             prefix=".settings-", suffix=".tmp", delete=False) as stream:
                path = stream.name
                json.dump(settings, stream, allow_nan=False, separators=(",", ":"))
            for attempt in range(10):
                try:
                    os.replace(path, self.settings_file)
                    break
                except PermissionError:
                    # Windows readers may briefly hold a non-delete-shared
                    # handle. Retry off-lock without ever exposing partial JSON.
                    if attempt == 9:
                        raise
                    time.sleep(0.01)
        finally:
            if path is not None:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass

    def _publish_loop(self) -> None:
        # One publisher serializes writes, without holding an admission or
        # singleton lock across I/O. Every update reads the latest live policy.
        while True:
            item = self._policy_updates.get()
            if item is None:
                return
            done, errors = item
            try:
                if not self.stopped.is_set():
                    self._write_policy()
            except OSError as exc:
                errors.append(exc)
            finally:
                done.set()

    def publish_policy(self) -> None:
        if self.stopped.is_set():
            return
        done, errors = threading.Event(), []
        self._policy_updates.put((done, errors))
        while not done.wait(0.1):
            if self.stopped.is_set():
                return
        if errors:
            raise errors[0]

    def connection_info(self) -> dict[str, str]:
        return {"url": self.url, "token": self.token, "settings_file": self.settings_file}

    def _reap(self) -> None:
        while not self.stopped.wait(0.25):
            self.scheduler.tick()

    def close(self) -> None:
        self.stopped.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.reaper.join(timeout=3)
        self._policy_updates.put(None)
        self.publisher.join(timeout=3)
        self._policy_dir.cleanup()


def ensure_request_coordinator() -> dict[str, str]:
    """Lazily start the one daemon loopback broker shared by all Pi children.

    Returns {url, token, settings_file}. Pass settings_file to children as
    PIX_EXECUTION_RESOURCE_SETTINGS_FILE for live policy/token-estimation changes.
    The file contains settings only, is atomically replaced on refresh, and is
    removed with its temporary directory at shutdown. The returned token is
    secret: pass it through the child's environment, never CLI/config/logs.
    """
    global _broker
    while True:
        scheduler = _get_scheduler()
        with _singleton_lock:
            existing = _broker
        if existing is not None:
            existing.publish_policy()
            return existing.connection_info()
        # Binding a socket and starting threads happen outside singleton/policy
        # locks. Concurrent starters close their unused candidates below.
        candidate = _Broker(scheduler)
        with _singleton_lock:
            if _scheduler is scheduler and _broker is None:
                _broker = candidate
            chosen = _broker
        if chosen is not candidate:
            candidate.close()
        if chosen is not None:
            chosen.publish_policy()
            return chosen.connection_info()


def request_coordinator_snapshot() -> dict[str, Any]:
    """Cheap in-memory metrics; never create a scheduler/server or read config.

    Before first use, initialized/running/broker_running are false and settings
    is empty. Once initialized, settings is the effective live policy, and
    account_stats maps SHA256 account identities to detached numeric counts.
    Tokens, origins, model names, lease/request IDs and payloads are omitted.
    """
    with _singleton_lock:
        scheduler, broker = _scheduler, _broker
    if scheduler is None:
        return {"initialized": False, "running": False, "broker_running": False,
                "active": 0, "leases": 0, "queued": 0, "background_active": 0,
                "accounts": 0, "account_stats": {}, "cooldowns": 0,
                "closed": False, "settings": {}, "lease_ttl_seconds": LEASE_TTL_SECONDS,
                "renew_interval_seconds": RENEW_INTERVAL_SECONDS}
    result = scheduler.stats()
    result.update(initialized=True, running=not result["closed"],
                  broker_running=bool(broker and broker.scheduler is scheduler and broker.thread.is_alive()))
    return result


def refresh_request_coordinator_settings(settings: Mapping[str, Any] | None = None) -> dict[str, int | float]:
    """Apply effective preferences to future grants, preserving active leases.

    Omit settings to read config_store.get_execution_resource_settings(), which
    supplies effective defaults including inherited native Pi retry policy. An
    explicit mapping merges into the existing policy. Returns a detached copy
    of the effective policy. Starts local policy if needed, NEVER the HTTP broker,
    and never writes configuration. Disk reads happen outside coordination locks.
    """
    values = _load_settings() if settings is None else settings
    if not isinstance(values, Mapping):
        raise ValueError("invalid_settings")
    scheduler = _get_scheduler()
    effective = scheduler.reload_settings(values)
    with _singleton_lock:
        broker = _broker
    if broker is not None and broker.scheduler is scheduler:
        broker.publish_policy()
    return effective


def shutdown_request_coordinator() -> None:
    """Release queued/active owners and stop HTTP; safe to repeat and restart."""
    global _broker, _scheduler
    with _singleton_lock:
        broker, scheduler = _broker, _scheduler
        _broker = None
        _scheduler = None
    if scheduler is not None:
        scheduler.shutdown()
    if broker is not None:
        broker.close()


atexit.register(shutdown_request_coordinator)
