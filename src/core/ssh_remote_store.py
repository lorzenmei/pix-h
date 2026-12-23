"""Pix Native Plugin `pix-remote-ssh`: host profiles, SSH command parser, secret storage & audit log.

Pure Python standard library (zero third-party deps) so both the Web Host and the standalone
`ssh_mcp_server.py` MCP subprocess can import it directly.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import shlex
import threading
import time
import uuid
from typing import Any

import config_store

PLUGIN_ID = "pix-remote-ssh"
_LOCK = threading.RLock()
_HISTORY_MAX = 200
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:@%+-]+$")

_DANGEROUS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+)?rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$|\*)"), "recursive delete on root filesystem"),
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+)?rm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+/(?:\s|$|\*)"), "recursive delete on root filesystem"),
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:mkfs(?:\.[a-z0-9]+)?|fdisk|parted|wipefs)\b"), "disk formatting / partitioning"),
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+)?dd\s+.*\bof=/dev/(?:sd|nvme|vd|hd|mmcblk)"), "raw block device overwrite"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:"), "fork bomb"),
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:shutdown|reboot|poweroff|halt|init\s+[06])\b"), "system power state change"),
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo\s+)?chmod\s+-R\s+000\s+/"), "recursive permission wipe"),
)


def _hosts_file() -> Path:
    return config_store.PIX_DIR / "ssh_hosts.json"


def _history_file() -> Path:
    return config_store.PIX_DIR / "ssh_history.json"


# ---- Secret protection (Windows DPAPI via ctypes; fallback obfuscation elsewhere) ----

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def protect_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    raw = plaintext.encode("utf-8")
    if os.name == "nt":
        try:
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buf = ctypes.create_string_buffer(raw, len(raw))
            blob_in = _DATA_BLOB(len(raw), buf)
            blob_out = _DATA_BLOB()
            if crypt32.CryptProtectData(ctypes.byref(blob_in), "pix-ssh", None, None, None, 0x01, ctypes.byref(blob_out)):
                try:
                    enc = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                    return "dpapi:" + base64.b64encode(enc).decode("ascii")
                finally:
                    kernel32.LocalFree(blob_out.pbData)
        except Exception:  # noqa: BLE001
            pass
    return "b64:" + base64.b64encode(raw).decode("ascii")


def unprotect_secret(encoded: str) -> str:
    if not encoded or not isinstance(encoded, str):
        return ""
    if encoded.startswith("dpapi:") and os.name == "nt":
        try:
            raw = base64.b64decode(encoded[6:])
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buf = ctypes.create_string_buffer(raw, len(raw))
            blob_in = _DATA_BLOB(len(raw), buf)
            blob_out = _DATA_BLOB()
            if crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)):
                try:
                    return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
                finally:
                    kernel32.LocalFree(blob_out.pbData)
        except Exception:  # noqa: BLE001
            return ""
    if encoded.startswith("b64:"):
        try:
            return base64.b64decode(encoded[4:]).decode("utf-8")
        except Exception:  # noqa: BLE001
            return ""
    return encoded


def detect_dangerous_command(command: str) -> str | None:
    """Return a human-readable warning if `command` looks destructive, else None."""
    text = str(command or "").strip()
    for pat, reason in _DANGEROUS_PATTERNS:
        if pat.search(text):
            return reason
    return None


def _validate_ssh_token(value: str, label: str) -> str:
    val = str(value or "").strip()
    if not val or val.startswith("-") or not _SAFE_TOKEN_RE.fullmatch(val):
        raise ValueError(f"无效的 SSH {label}: {value!r}")
    return val


def parse_ssh_command(spec: str) -> dict[str, Any]:
    """Parse inputs like `ssh root@192.168.0.101`, `ssh -p 2222 -i ~/.ssh/k u@h`, or `u@h:2222`."""
    raw = str(spec or "").strip()
    if not raw:
        raise ValueError("SSH 连接目标不能为空")
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        tokens = raw.split()
    if not tokens:
        raise ValueError("SSH 连接目标不能为空")
    if tokens[0].lower() in ("ssh", "ssh.exe"):
        tokens = tokens[1:]

    port = 22
    identity_file = ""
    explicit_user = ""
    target = ""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-p", "-i", "-l", "-J", "-F", "-o") and i + 1 < len(tokens):
            val = tokens[i + 1]
            if tok == "-p":
                try:
                    port = int(val)
                except ValueError as exc:
                    raise ValueError(f"无效端口: {val}") from exc
            elif tok == "-i":
                identity_file = val
            elif tok == "-l":
                explicit_user = val
            i += 2
            continue
        if tok.startswith("-p") and len(tok) > 2 and tok[2:].isdigit():
            port = int(tok[2:])
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if not target:
            target = tok
        i += 1

    if not target:
        raise ValueError(f"无法从 {spec!r} 中解析主机地址")

    user = explicit_user
    host_part = target
    if "@" in target:
        u, host_part = target.rsplit("@", 1)
        if not user:
            user = u

    # Support host:port (IPv4/hostname; ignore IPv6 bracketless colons)
    if host_part.startswith("[") and "]:" in host_part:
        hp, pstr = host_part[1:].rsplit("]:", 1)
        if pstr.isdigit():
            host_part, port = hp, int(pstr)
    elif host_part.count(":") == 1:
        hp, pstr = host_part.split(":", 1)
        if pstr.isdigit():
            host_part, port = hp, int(pstr)

    host = _validate_ssh_token(host_part, "主机名")
    user = _validate_ssh_token(user or "root", "用户名")
    if not (1 <= port <= 65535):
        raise ValueError(f"端口号超出范围: {port}")
    return {
        "user": user,
        "host": host,
        "port": port,
        "identity_file": identity_file,
        "name": f"{user}@{host}" if port == 22 else f"{user}@{host}:{port}",
    }


def _normalize_host_record(raw: dict[str, Any]) -> dict[str, Any]:
    host_id = str(raw.get("id") or uuid.uuid4().hex[:10])
    host = str(raw.get("host") or "").strip()
    user = str(raw.get("user") or "root").strip() or "root"
    port = int(raw.get("port") or 22)
    name = str(raw.get("name") or "").strip() or (f"{user}@{host}" if port == 22 else f"{user}@{host}:{port}")
    auth_mode = str(raw.get("auth_mode") or "auto").strip().lower()
    if auth_mode not in ("auto", "key", "password"):
        auth_mode = "auto"
    strict_host_key = str(raw.get("strict_host_key") or "accept-new").strip().lower()
    if strict_host_key not in ("accept-new", "yes", "no"):
        strict_host_key = "accept-new"
    tags_in = raw.get("tags")
    tags = [str(t).strip() for t in tags_in if str(t).strip()] if isinstance(tags_in, list) else []
    return {
        "id": host_id,
        "name": name,
        "host": host,
        "port": max(1, min(65535, port)),
        "user": user,
        "auth_mode": auth_mode,
        "identity_file": str(raw.get("identity_file") or "").strip(),
        "password_enc": str(raw.get("password_enc") or ""),
        "default_cwd": str(raw.get("default_cwd") or "~").strip() or "~",
        "local_project": str(raw.get("local_project") or "").strip(),
        "tags": tags[:12],
        "strict_host_key": strict_host_key,
        "connect_timeout": max(3, min(60, int(raw.get("connect_timeout") or 10))),
        "notes": str(raw.get("notes") or "")[:1000],
        "is_default": bool(raw.get("is_default", False)),
        "created_at": float(raw.get("created_at") or time.time()),
        "last_connected_at": raw.get("last_connected_at"),
        "last_status": str(raw.get("last_status") or "unknown"),
        "last_error": str(raw.get("last_error") or ""),
        "last_snapshot": raw.get("last_snapshot") if isinstance(raw.get("last_snapshot"), dict) else None,
    }


def public_host(rec: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe host view without ever exposing plaintext or encrypted passwords."""
    out = dict(rec)
    enc = out.pop("password_enc", "")
    out["has_password"] = bool(enc)
    out["ssh_command"] = (
        f"ssh {out['user']}@{out['host']}"
        if int(out.get("port") or 22) == 22
        else f"ssh -p {out['port']} {out['user']}@{out['host']}"
    )
    return out


def _load_hosts_raw() -> list[dict[str, Any]]:
    data = config_store.load_json(_hosts_file(), {"hosts": []})
    items = data.get("hosts") if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []
    return [_normalize_host_record(x) for x in items if isinstance(x, dict) and x.get("host")]


def _save_hosts_raw(hosts: list[dict[str, Any]]) -> None:
    p = _hosts_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    config_store.save_json(p, {"version": 1, "hosts": hosts})


def list_hosts(*, include_secrets: bool = False) -> list[dict[str, Any]]:
    with _LOCK:
        hosts = _load_hosts_raw()
        return hosts if include_secrets else [public_host(h) for h in hosts]


def get_host(identifier: str = "", *, project_path: str = "", include_secrets: bool = False) -> dict[str, Any] | None:
    """Resolve host by id, name, user@host, bound project_path, default flag, or first entry."""
    with _LOCK:
        hosts = _load_hosts_raw()
        if not hosts:
            return None
        key = str(identifier or "").strip()
        picked: dict[str, Any] | None = None
        if key:
            low = key.lower()
            for h in hosts:
                if (h["id"].lower() == low or h["name"].lower() == low
                        or h["host"].lower() == low
                        or f"{h['user']}@{h['host']}".lower() == low):
                    picked = h
                    break
        if picked is None and project_path:
            norm_proj = os.path.normcase(os.path.normpath(project_path))
            for h in hosts:
                lp = h.get("local_project") or ""
                if lp and os.path.normcase(os.path.normpath(lp)) == norm_proj:
                    picked = h
                    break
        if picked is None and not key:
            picked = next((h for h in hosts if h.get("is_default")), hosts[0])
        if picked is None:
            return None
        return picked if include_secrets else public_host(picked)


def upsert_host(payload: dict[str, Any]) -> dict[str, Any]:
    """Create or update a host profile. Accepts `spec` (e.g. `ssh root@192.168.0.101`) or explicit fields."""
    data = dict(payload or {})
    if data.get("spec"):
        parsed = parse_ssh_command(str(data["spec"]))
        for k in ("user", "host", "port", "identity_file"):
            if not data.get(k) and parsed.get(k):
                data[k] = parsed[k]
        if not data.get("name"):
            data["name"] = parsed["name"]

    host = _validate_ssh_token(str(data.get("host") or ""), "主机名")
    user = _validate_ssh_token(str(data.get("user") or "root"), "用户名")
    port = int(data.get("port") or 22)
    if not (1 <= port <= 65535):
        raise ValueError(f"端口号超出范围: {port}")

    with _LOCK:
        hosts = _load_hosts_raw()
        existing_idx = -1
        req_id = str(data.get("id") or "").strip()
        if req_id:
            for idx, h in enumerate(hosts):
                if h["id"] == req_id:
                    existing_idx = idx
                    break
        if existing_idx < 0:
            for idx, h in enumerate(hosts):
                if h["host"] == host and h["user"] == user and int(h["port"]) == port:
                    existing_idx = idx
                    break

        base = dict(hosts[existing_idx]) if existing_idx >= 0 else {"id": uuid.uuid4().hex[:10], "created_at": time.time()}
        base["host"] = host
        base["user"] = user
        base["port"] = port
        for k in ("name", "auth_mode", "identity_file", "default_cwd", "local_project", "tags", "strict_host_key", "connect_timeout", "notes"):
            if k in data and data[k] is not None:
                base[k] = data[k]
        if "password" in data:
            pw = str(data.get("password") or "")
            if pw:
                base["password_enc"] = protect_secret(pw)
                if not data.get("auth_mode"):
                    base["auth_mode"] = "password"
            elif data.get("clear_password"):
                base["password_enc"] = ""
        if data.get("is_default") or not hosts:
            for h in hosts:
                h["is_default"] = False
            base["is_default"] = True

        rec = _normalize_host_record(base)
        if existing_idx >= 0:
            hosts[existing_idx] = rec
        else:
            hosts.append(rec)
        _save_hosts_raw(hosts)
        return public_host(rec)


def update_host_status(
    host_id: str,
    *,
    status: str | None = None,
    error: str | None = None,
    connected: bool = False,
    snapshot: dict[str, Any] | None = None,
) -> None:
    with _LOCK:
        hosts = _load_hosts_raw()
        for h in hosts:
            if h["id"] == host_id:
                if status is not None:
                    h["last_status"] = status
                if error is not None:
                    h["last_error"] = error[:400]
                if connected:
                    h["last_connected_at"] = time.time()
                if snapshot is not None:
                    h["last_snapshot"] = snapshot
                _save_hosts_raw(hosts)
                return


def set_default_host(host_id: str, *, local_project: str | None = None) -> dict[str, Any]:
    with _LOCK:
        hosts = _load_hosts_raw()
        found = None
        for h in hosts:
            if h["id"] == host_id:
                h["is_default"] = True
                if local_project is not None:
                    h["local_project"] = local_project
                found = h
            else:
                h["is_default"] = False
        if found is None:
            raise ValueError(f"未找到 SSH 主机: {host_id}")
        _save_hosts_raw(hosts)
        return public_host(found)


def delete_host(host_id: str) -> bool:
    with _LOCK:
        hosts = _load_hosts_raw()
        kept = [h for h in hosts if h["id"] != host_id]
        if len(kept) == len(hosts):
            return False
        if kept and not any(h.get("is_default") for h in kept):
            kept[0]["is_default"] = True
        _save_hosts_raw(kept)
        return True


def parse_local_ssh_config(config_path: Path | None = None) -> list[dict[str, Any]]:
    """Parse `~/.ssh/config` into importable host entries (skipping wildcards)."""
    path = config_path or (Path.home() / ".ssh" / "config")
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw_line in lines:
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = re.split(r"\s+|=", line, maxsplit=1)
        if len(parts) < 2:
            continue
        key, val = parts[0].strip().lower(), parts[1].strip().strip('"')
        if key == "host":
            aliases = [a for a in val.split() if a and "*" not in a and "?" not in a and not a.startswith("!")]
            if aliases:
                current = {"name": aliases[0], "host": aliases[0], "user": "root", "port": 22, "identity_file": ""}
                blocks.append(current)
            else:
                current = None
        elif current is not None:
            if key == "hostname":
                current["host"] = val
            elif key == "user":
                current["user"] = val
            elif key == "port" and val.isdigit():
                current["port"] = int(val)
            elif key == "identityfile":
                current["identity_file"] = val
    return [b for b in blocks if b.get("host")]


def import_local_ssh_config(config_path: Path | None = None) -> list[dict[str, Any]]:
    imported = []
    for entry in parse_local_ssh_config(config_path):
        try:
            imported.append(upsert_host({**entry, "tags": ["ssh-config"]}))
        except ValueError:
            continue
    return imported


def append_history(
    *,
    host_id: str,
    host_label: str,
    command: str,
    cwd: str,
    exit_code: int,
    duration_ms: int,
    source: str = "ui",
    output_preview: str = "",
) -> dict[str, Any]:
    entry = {
        "id": uuid.uuid4().hex[:10],
        "ts": time.time(),
        "host_id": host_id,
        "host_label": host_label,
        "command": str(command)[:1000],
        "cwd": str(cwd or "~")[:300],
        "exit_code": int(exit_code),
        "duration_ms": int(duration_ms),
        "source": "ai" if source == "ai" else "ui",
        "output_preview": str(output_preview or "")[:1200],
    }
    with _LOCK:
        data = config_store.load_json(_history_file(), {"items": []})
        items = data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else []
        items.insert(0, entry)
        del items[_HISTORY_MAX:]
        p = _history_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        config_store.save_json(p, {"items": items})
    return entry


def list_history(host_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        data = config_store.load_json(_history_file(), {"items": []})
        items = data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else []
        if host_id:
            items = [it for it in items if isinstance(it, dict) and it.get("host_id") == host_id]
        return items[: max(1, min(_HISTORY_MAX, int(limit or 50)))]

