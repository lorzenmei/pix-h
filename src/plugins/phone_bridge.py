"""手机监控端: 电脑端内置局域网 HTTP 服务 + 手机浏览器控制页(安卓/鸿蒙通用)。

路由(全部需要配对 token, 查询参数 ?token= 或请求头 X-Pix-Token; 静态资源除外):
- GET  /            移动端控制页(assets/phone/app.html)
- GET  /sw.js /manifest.webmanifest /icon-*.png   Web Push 静态资源(无鉴权)
- GET  /api/state   最近一次状态快照(JSON)
- GET  /api/threads 已配对的项目和非归档对话目录
- GET  /api/blueprint 只读桌面当前工程的草案和批次进度 (X-Pix-Target)
- GET  /api/messages?thread=...  按目录 ID 读历史文本，不改变桌面目标
- GET  /api/events  SSE 事件流: state(周期快照) / reply(指令回执) / notice
- POST /api/cmd     发送指令(复用飞书桥指令层: 直接发文字=任务, /status /stop /use ...)
- GET  /api/push/public-key              VAPID 公钥(b64url)
- POST /api/push/subscribe|unsubscribe   推送订阅管理

任务完成推送(方案C): 目标工程 从执行中→空闲 时, 经 pywebpush 向所有订阅设备发
Web Push(系统级通知, 息屏可达; 需 https 公网地址开启, 见 app.html 提示)。

线程模型: ThreadingHTTPServer 工作线程处理请求; 指令经 Signal(队列连接)投递到
主线程执行; 状态快照由主线程周期 publish, SSE 客户端各自一个队列消费;
推送发送在独立后台线程(网络 IO, 不阻塞状态循环)。
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import closing
from copy import deepcopy
import gzip
import hashlib
import hmac
import json
import os
import queue
import re
import shutil
import socket
import sqlite3
import ssl
import threading
import time
import urllib.request
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from host_events import Event

import config_store


_MIB = 1024 * 1024
_HISTORY_SMALL = 4 * _MIB
_HISTORY_WINDOWS = (6 * _MIB, 18 * _MIB, 24 * _MIB, 32 * _MIB)
_HISTORY_LIMIT = 200
_MOBILE_TURNS_CACHE: dict[tuple[str, int, bool], tuple[tuple, dict]] = {}
_MOBILE_TURNS_CACHE_LOCK = threading.Lock()
_MAX_UPLOAD_BYTES = 8 * _MIB
_MAX_COMMAND_BYTES = 12 * _MIB
_MAX_UPLOADS = 6
_MAX_STAGED_UPLOADS = 24
_MEDIA_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg",
    ".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".3gp",
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus", ".weba",
)
_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}


def _materialize_b64_media(b_data: str, b_mime: str) -> str | None:
    """将会话 JSONL 中内嵌的 base64 媒体块落盘为本地缓存文件并返回路径, 避免把数십 MB 的 base64 塞进 /api/messages JSON!"""
    if not b_data:
        return None
    clean_b64 = b_data.split(",", 1)[1] if "," in b_data[:128] else b_data
    mime_low = str(b_mime or "image/png").split(";", 1)[0].strip().lower()
    ext = _MIME_TO_EXT.get(mime_low)
    if not ext:
        sub = mime_low.rsplit("/", 1)[-1]
        ext = f".{sub}" if re.fullmatch(r"[a-z0-9]{1,8}", sub) else ".bin"
    digest = hashlib.sha256(clean_b64.encode("ascii", "ignore")).hexdigest()[:20]
    clip_dir = config_store.PIX_DIR / "clipboard" / "mobile_cache"
    out_file = clip_dir / f"mm-{digest}{ext}"
    if out_file.is_file() and out_file.stat().st_size > 0:
        return str(out_file)
    try:
        clip_dir.mkdir(parents=True, exist_ok=True)
        raw_bytes = base64.b64decode(clean_b64)
        out_file.write_bytes(raw_bytes)
        return str(out_file)
    except Exception:
        return None


def _get_mobile_image_bytes(p: Path, ctype: str, full_res: bool = False) -> tuple[bytes, str]:
    """针对手机端图片预览: 当原图 >140KB 且为位图 (.png/.jpg/.bmp/.webp) 时自动生成并缓存轻量级 JPEG 缩略图 (~50KB vs 4MB 原图)。"""
    ext = p.suffix.lower()
    if full_res or ext not in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
        return p.read_bytes(), ctype
    try:
        st = p.stat()
        if st.st_size <= 140 * 1024:
            return p.read_bytes(), ctype
        thumb_dir = config_store.PIX_DIR / "clipboard" / "mobile_thumbs"
        key_src = f"{os.path.normcase(str(p))}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8", "ignore")
        thumb_path = thumb_dir / f"th-{hashlib.sha1(key_src).hexdigest()[:16]}.jpg"
        if thumb_path.is_file() and thumb_path.stat().st_size > 0:
            return thumb_path.read_bytes(), "image/jpeg"
        from PIL import Image
        import io
        with Image.open(p) as im:
            im_conv = im.convert("RGB") if im.mode not in ("RGB", "L") else im.copy()
            max_side = 1200
            if max(im_conv.size) > max_side:
                im_conv.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im_conv.save(buf, format="JPEG", quality=78, optimize=True)
            jpg_bytes = buf.getvalue()
        if len(jpg_bytes) < st.st_size:
            thumb_dir.mkdir(parents=True, exist_ok=True)
            thumb_path.write_bytes(jpg_bytes)
            return jpg_bytes, "image/jpeg"
    except Exception:
        pass
    return p.read_bytes(), ctype


def _mobile_revision(st: os.stat_result) -> tuple:
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def _read_tail_messages(fp, size: int, max_bytes: int) -> tuple[list[dict], bool]:
    """Read one bounded snapshot, following the active branch, never guessing past a gap."""
    import sessions_store

    start = max(0, size - max_bytes)
    fp.seek(max(0, start - 1))
    on_boundary = not start or fp.read(1) == b"\n"
    raw = fp.read(size - start)
    if len(raw) != size - start:
        raise OSError("History changed during read")
    lines = raw.split(b"\n")
    del raw
    entries: list[dict] = []
    by_id: dict[str, tuple[int, dict]] = {}
    last_gap = -1
    for pos, line in enumerate(lines[:-1]):
        if (not on_boundary and pos == 0) or not line.strip():
            continue
        try:
            text = line.decode("utf-8")
            if len(text) > 32768:
                text = sessions_store._strip_large_data_fast(text, only_non_image=True)
            obj = json.loads(text)
        except (ValueError, RecursionError):
            # The non-newline-terminated record is excluded above. A corrupt
            # committed record is a gap, not permission to include siblings.
            last_gap = pos
            continue
        if not isinstance(obj, dict) or obj.get("type") == "session":
            continue
        entries.append(obj)
        if isinstance(eid := obj.get("id"), str) and eid:
            if eid in by_id:
                return [], True
            by_id[eid] = (pos, obj)

    partial = bool(start or last_gap >= 0)
    if any("parentId" in obj for obj in entries):
        chain = []
        leaf = entries[-1].get("id")
        node = by_id.get(leaf) if isinstance(leaf, str) else None
        if node is None:
            # A mixed/malformed tree with an unkeyed leaf has no provable active branch.
            return [], True
        while node is not None:
            pos, obj = node
            if pos <= last_gap or (chain and pos >= chain[-1][0]):
                partial = True
                break
            chain.append((pos, obj))
            parent = obj.get("parentId")
            if parent is None:
                # A well-formed root (including an explicit null parent) can
                # be trusted even if unrelated branches precede it.
                partial = "parentId" not in obj and partial
                break
            node = by_id.get(parent) if isinstance(parent, str) else None
            if node is None:
                partial = True
        entries = [obj for _, obj in reversed(chain)]
    elif partial:
        # An unkeyed suffix could be the end of a mixed tree. Only chronological
        # legacy files with a known start are safe to project without branch IDs.
        return [], True
    return [ent["message"] for ent in sessions_store.apply_context_edits(entries)
            if ent.get("type") == "message" and isinstance(ent.get("message"), dict)], partial


def _load_session_turns_for_mobile(f_path: str, limit: int = 15, *, include_media: bool = True) -> dict:
    """高效加载并缓存手机端对话回合列表 (零内联 base64、按需尾部读取、仅对展示回合做媒体路径提取)。"""
    import model_capabilities
    import sessions_store

    p = Path(f_path)
    cache_key = (os.path.normcase(os.path.normpath(f_path)), limit, include_media)
    with p.open("rb") as fp:
        st = os.fstat(fp.fileno())
        rev = _mobile_revision(st)
        with _MOBILE_TURNS_CACHE_LOCK:
            cached = _MOBILE_TURNS_CACHE.get(cache_key)
        if cached and cached[0] == rev:
            return cached[1]
        try:
            hdr = json.loads(fp.readline(64 * 1024))
        except (ValueError, RecursionError):
            hdr = {}
        sess_cwd = str(hdr.get("cwd") or "").strip() if isinstance(hdr, dict) and hdr.get("type") == "session" else ""
        window_idx = 0 if limit <= 20 else min(len(_HISTORY_WINDOWS) - 1, 2 + (limit - 21) // 50)
        read_budget = _HISTORY_SMALL if st.st_size <= _HISTORY_SMALL else _HISTORY_WINDOWS[window_idx]
        msgs, is_partial = _read_tail_messages(fp, st.st_size, read_budget)
        if window_idx == 0 and is_partial and sum(m.get("role") == "user" for m in msgs) <= limit:
            read_budget = _HISTORY_WINDOWS[1]
            msgs, is_partial = _read_tail_messages(fp, st.st_size, read_budget)
        # The last partial write is ignored, but never cache a torn window if
        # the file was rewritten, replaced or truncated while being read.
        now = p.stat()
        if ((now.st_dev, now.st_ino) != rev[:2] or now.st_size < st.st_size
                or (now.st_size == st.st_size and now.st_mtime_ns != st.st_mtime_ns)):
            raise OSError("History changed during read")

    turns: list[dict] = []
    cur_turn: dict | None = None
    for m in msgs:
        role = m.get("role")
        content = m.get("content")
        if role == "user":
            raw_u_full = sessions_store._text_of(content).strip()
            u_txt = raw_u_full
            if "\n\n附件文件:\n" in u_txt:
                u_txt = u_txt.split("\n\n附件文件:\n", 1)[0].strip()
            if "\n\nAttached files:\n" in u_txt:
                u_txt = u_txt.split("\n\nAttached files:\n", 1)[0].strip()
            u_imgs = [b for b in content if isinstance(b, dict) and b.get("type") == "image"] if isinstance(content, list) else []
            if cur_turn is not None and sessions_store.is_auto_continue_prompt(u_txt):
                continue
            if cur_turn is not None and not cur_turn.get("asst_text"):
                cur_turn["user_text"] = (cur_turn["user_text"] + "\n\n" + u_txt).strip()
                cur_turn["_raw_u"] = (cur_turn.get("_raw_u", "") + "\n" + raw_u_full).strip()
                if u_imgs:
                    cur_turn.setdefault("user_images", []).extend(u_imgs)
            else:
                if cur_turn is not None:
                    turns.append(cur_turn)
                cur_turn = {
                    "user_text": u_txt,
                    "_raw_u": raw_u_full,
                    "user_images": u_imgs,
                    "asst_text": "",
                    "steps": 0,
                    "tools": [],
                    "step_images": [],
                }
        elif role == "toolResult":
            if cur_turn is not None and isinstance(content, list):
                cur_turn["step_images"].extend(b for b in content if isinstance(b, dict) and b.get("type") == "image")
        elif role == "assistant":
            if cur_turn is None:
                cur_turn = {"user_text": "", "_raw_u": "", "user_images": [], "asst_text": "", "steps": 0, "tools": [], "step_images": []}
            stop_reason = m.get("stopReason")
            has_tool_call = any(isinstance(b, dict) and b.get("type") == "toolCall" for b in (content or [])) if isinstance(content, list) else False
            is_intermediate = (stop_reason == "toolUse") or has_tool_call
            if isinstance(content, list):
                msg_texts: list[str] = []
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "thinking":
                        cur_turn["steps"] += 1
                    elif bt == "toolCall":
                        cur_turn["steps"] += 1
                        tname = str(b.get("name") or "tool")
                        if len(cur_turn["tools"]) < 6 and tname not in cur_turn["tools"]:
                            cur_turn["tools"].append(tname)
                        targs = b.get("arguments") or {}
                        if isinstance(targs, dict) and (tname in ("read", "view_image") or "analyze_media" in tname):
                            cand_list = []
                            if targs.get("path") or targs.get("file_path"):
                                cand_list.append(str(targs.get("path") or targs.get("file_path")))
                            if isinstance(targs.get("paths"), list):
                                cand_list.extend(str(x) for x in targs["paths"] if x)
                            for cand_p in cand_list:
                                if cand_p.lower().endswith(_MEDIA_EXTS):
                                    cur_turn.setdefault("_cand_step_media", []).append(cand_p)
                    elif bt == "text":
                        t_s = str(b.get("text") or "").strip()
                        if not t_s or t_s.startswith("*(Turn completed after tool execution"):
                            continue
                        if is_intermediate or t_s.startswith(("Thinking Process:", "<think>")):
                            cur_turn["steps"] += 1
                        else:
                            msg_texts.append(t_s)
                if msg_texts:
                    joined = "\n\n".join(msg_texts).strip()
                    cur_turn["asst_text"] = (cur_turn["asst_text"] + "\n\n" + joined).strip() if cur_turn["asst_text"] else joined
    if cur_turn is not None:
        turns.append(cur_turn)

    # The oldest turn can begin outside this window (including earlier steers).
    # Never label its surviving fragment as a complete independent turn.
    if is_partial and turns:
        turns.pop(0)
    can_expand = is_partial and st.st_size > read_budget and read_budget < _HISTORY_WINDOWS[-1]
    has_more = limit < _HISTORY_LIMIT and (len(turns) > limit or can_expand)
    sliced = turns[-limit:]

    def image_paths(blocks):
        paths = []
        for block in blocks:
            p = str(block.get("path") or "")
            if not p or not Path(p).is_file():
                p = _materialize_b64_media(str(block.get("data") or ""), str(block.get("mimeType") or "image/png"))
            if p and p not in paths:
                paths.append(p)
        return paths

    # Probe paths and decode/cache media only for turns we actually return.
    out_turns: list[dict] = []
    for t in sliced:
        if not include_media:
            out_turns.append({k: t[k] for k in ('user_text', 'asst_text', 'steps', 'tools')})
            continue
        u_imgs = image_paths(t["user_images"][:8])
        raw_u = str(t.get("_raw_u") or "")
        for _ref_mk in ("\n\n---\n### Referenced Thread (", "\n---\n### Referenced Thread ("):
            if _ref_mk in raw_u:
                raw_u = raw_u.split(_ref_mk, 1)[0]
        u_txt = str(t.get("user_text") or "")
        for img_match in re.finditer(r"!\[.*?\]\(([^)\s]+)\)|\[Image:\s*([^\]]+)\]|📎\s*([^\r\n]+)", raw_u):
            raw_pth = (img_match.group(1) or img_match.group(2) or img_match.group(3) or "").strip()
            if raw_pth and raw_pth.lower().endswith(_MEDIA_EXTS) and Path(raw_pth).is_file() and raw_pth not in u_imgs:
                u_imgs.append(raw_pth)
        for auto_m in model_capabilities.extract_referenced_media_files(u_txt, sess_cwd):
            mp = str(auto_m.get("path") or "").strip()
            if mp and mp.lower().endswith(_MEDIA_EXTS) and Path(mp).is_file() and mp not in u_imgs:
                u_imgs.append(mp)

        s_imgs = image_paths(t["step_images"][-6:])
        for cand_p in (t.get("_cand_step_media") or []):
            resolved_p = cand_p
            if not Path(resolved_p).is_file() and sess_cwd:
                alt_p = Path(sess_cwd) / cand_p
                if alt_p.is_file():
                    resolved_p = str(alt_p)
            if resolved_p not in s_imgs and Path(resolved_p).is_file():
                s_imgs.append(resolved_p)

        asst_md = str(t.get("asst_text") or "")
        # The browser renders Markdown itself.

        out_turns.append({
            "user_text": u_txt,
            "user_images": u_imgs[:8],
            "asst_text": asst_md,
            "steps": int(t.get("steps") or 0),
            "tools": list(t.get("tools") or []),
            "step_images": s_imgs[-6:],
        })

    result = {"file": f_path, "cwd": sess_cwd, "file_rev": f"{st.st_mtime_ns}:{st.st_size}",
              "turns": out_turns, "limit": limit, "has_more": has_more,
              "history_limited": (is_partial or len(turns) > limit) and not has_more}
    with _MOBILE_TURNS_CACHE_LOCK:
        if len(_MOBILE_TURNS_CACHE) >= 24:
            _MOBILE_TURNS_CACHE.clear()
        _MOBILE_TURNS_CACHE[cache_key] = (rev, result)
    return result


def _ssl_ctx() -> ssl.SSLContext:
    """打包 exe 内 ssl 默认可能找不到 CA 证书包 → 显式用 certifi(存在时)。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def load_token() -> str:
    """Persist a pairing secret; retire short legacy codes when the bridge next starts."""
    import secrets

    def ensure_token(cfg):
        token = cfg.get('phone_bridge_token')
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', token):
            cfg['phone_bridge_token'] = secrets.token_hex(16)

    cfg = config_store.load_pix_config()
    token = cfg.get('phone_bridge_token')
    if isinstance(token, str) and re.fullmatch(r'[A-Za-z0-9_-]{16,128}', token):
        return token
    return config_store.update_pix_config(ensure_token)['phone_bridge_token']


def lan_ips() -> list[str]:
    """枚举本机局域网 IPv4(供拼接手机访问 URL)。"""
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return [ip for ip in ips if not ip.startswith("169.254.")] or ips


_CONNECTION_TIMEOUT = 5.0  # Socket I/O only; SSE heartbeat waits do not use the socket.
_SSE_HEARTBEAT = 15.0
_SSE_EVENT_LIMIT = 64


class _StateSnapshot:
    """Bridge-owned, never mutated after publication; encode lazily off the UI thread."""

    def __init__(self, version: int, state: dict):
        self.version = version
        self.state = state
        self._frame: bytes | None = None
        self._encode_lock = threading.Lock()

    def frame(self) -> bytes:
        with self._encode_lock:
            if self._frame is None:
                self._frame = ("event: state\ndata: " + json.dumps(
                    self.state, ensure_ascii=False) + "\n\n").encode("utf-8")
            return self._frame


class _Subscriber:
    """One latest state plus a bounded FIFO for replies/notices, never socket I/O."""

    def __init__(self):
        self._condition = threading.Condition()
        self._state: _StateSnapshot | None = None
        self._events: deque[bytes] = deque(maxlen=_SSE_EVENT_LIMIT)
        self._prefer_event = False
        self._closed = False

    def put_state(self, snapshot: _StateSnapshot) -> None:
        with self._condition:
            if not self._closed:
                self._state = snapshot
                self._condition.notify()

    def put_event(self, frame: bytes) -> None:
        with self._condition:
            if not self._closed:
                # Overflow drops the oldest notice/reply, never grows the queue.
                self._events.append(frame)
                self._condition.notify()

    def get(self, timeout: float) -> _StateSnapshot | bytes | None:
        with self._condition:
            if not self._condition.wait_for(
                    lambda: self._closed or self._state is not None or self._events,
                    timeout=timeout):
                raise queue.Empty
            if self._closed:
                return None
            # Alternate under contention: neither fresh states nor a steady
            # stream of replies can starve the other during slow socket writes.
            if self._state is not None and (not self._events or not self._prefer_event):
                snapshot, self._state = self._state, None
                self._prefer_event = True
                return snapshot
            self._prefer_event = False
            return self._events.popleft()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._state = None
            self._events.clear()
            self._condition.notify_all()


class _Server(ThreadingHTTPServer):
    """手机端 HTTP 服务: 禁止端口复用, 防止与残留实例双 bind 后静默抢流量。"""

    allow_reuse_address = False  # 默认 True 在 Windows 上会导致双 bind、流量被旧实例吃掉
    daemon_threads = True
    block_on_close = False  # A slow phone must not hold up application shutdown.

    def server_bind(self) -> None:
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        except (AttributeError, OSError):
            pass  # 非 Windows 平台无此选项
        super().server_bind()

    def verify_request(self, request, client_address):
        allowed = getattr(self.bridge, "accept_peer", None)
        return allowed is None or allowed(client_address[0])


def _blueprint_roots(project: str | None) -> frozenset[Path]:
    # Only current, exact project roots. Historical session folders and descendants don't qualify.
    if not project or not Path(project).is_absolute():
        return frozenset()
    try:
        if config_store.get_market_native_enabled('pix-blueprint'):
            registered = config_store.get_project(project)
            if registered and registered.get('path') == project:
                return frozenset(p for p in map(Path, config_store.project_folders(registered)) if p.is_absolute())
    except (OSError, TypeError, ValueError, AttributeError):
        pass  # Invalid project settings must not break publication of the phone's session target.
    return frozenset()


def _progress_json(path: Path, limit: int) -> dict:
    if path.is_symlink() or not path.is_file():
        return {}
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('oversized snapshot')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('invalid snapshot')
    return data


def _progress_title(value) -> str:
    return value[:80].strip().partition('\n')[0].partition('\r')[0] if isinstance(value, str) else ''


def _batch_progress(root: Path, batch: dict) -> dict:
    # Never instantiate the scheduler: recovery can rewrite state or start work.
    ids = batch['workerIds']
    nodes = []
    for wid in ids[:16]:
        if not isinstance(wid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', wid):
            continue
        try:
            worker = _progress_json(root / f'worker-{wid}.json', 512 * 1024)
        except (OSError, ValueError, RecursionError):
            continue
        if (worker.get('workerId') != wid or worker.get('batchId') != batch['batchId']
                or worker.get('cwd') != batch['cwd']):
            continue
        status = worker.get('status')
        if status not in ('queued', 'running', 'done', 'awaiting_answer', 'failed', 'aborted'):
            continue
        plan = worker.get('plan')
        stage = plan.get('stage') if isinstance(plan, dict) else None
        nodes.append({'name': _progress_title(worker.get('name')), 'status': status,
                      'stage': stage if type(stage) is int and 1 <= stage <= 16 else 1,
                      'review': status == 'done' and worker.get('needsReview') is True})
    # A finished batch keeps its totals even after the desktop clears worker cards.
    notice = batch.get('notice') or {}
    status = notice.get('outcome')
    if status not in ('completed', 'unverified', 'partial', 'blocked', 'aborted', 'save_failed'):
        active = {n['status'] for n in nodes}
        status = next((s for s in ('running', 'awaiting_answer', 'queued') if s in active), 'unknown')
        if not batch.get('dispatchClosed', True):
            status = 'planning'
    counts = {}
    for key in ('done', 'failed', 'aborted'):
        saved = notice.get(key + 'Count')
        counts[key] = (saved if type(saved) is int and 0 <= saved <= len(ids)
                       else sum(n['status'] == key for n in nodes))
    return {'title': _progress_title(batch.get('userGoal')), 'status': status, 'total': len(ids),
            'nodes': sorted(nodes, key=lambda n: n['stage']), **counts}


def _blueprint_progress(project: str, roots: frozenset[Path]) -> dict:
    # Do not use the desktop draft store here: even its list path creates/migrates tables.
    drafts = []
    path = config_store.PIX_DIR / 'blueprint_drafts.sqlite3'
    if not path.is_symlink() and path.is_file():
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            # Template-only libraries may not have a drafts table yet.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drafts'").fetchone():
                rows = db.execute('''SELECT substr(goal,1,80),taskCount FROM drafts WHERE project=?
                                     ORDER BY updatedAt DESC,rowid DESC LIMIT 6''', (project,))
                drafts = [{'title': _progress_title(goal), 'total': count} for goal, count in rows
                          if type(count) is int and 0 <= count <= 16]
    result = {'ok': True, 'drafts': drafts, 'batches': []}
    if config_store.get_superagent_enabled():
        root = Path(os.environ.get('PIX_SUPERAGENT_DIR') or config_store.PIX_DIR / 'superagent')
        board = _progress_json(root / 'board_state.json', 8 * _MIB)
        batches = [b for b in reversed(board.get('batches', [])) if isinstance(b, dict)
                   and b.get('batchId') and isinstance(b.get('workerIds'), list)
                   and isinstance(b.get('cwd'), str) and Path(b['cwd']) in roots]
        batches.sort(key=lambda b: bool(b.get('finishedAt')))
        result['batches'] = [_batch_progress(root, b) for b in batches[:6]]
    return result


# Public reachability checks use a per-process key unrelated to any user token.
# A cached page, another Pix host, or a provider login screen cannot pass a fresh check.
_PROBE_KEY = os.urandom(32)


def tunnel_probe_response(port: int, nonce: str) -> bytes:
    return hmac.digest(_PROBE_KEY, f'{port}:{nonce}'.encode('ascii'), 'sha256').hex().encode('ascii')


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        self.request.settimeout(_CONNECTION_TIMEOUT)
        super().setup()

    @property
    def bridge(self) -> "PhoneBridge":
        return self.server.bridge  # type: ignore[attr-defined]

    def log_message(self, *args):  # 静默默认访问日志
        pass

    # ---- 工具

    def _authed(self) -> bool:
        from urllib.parse import parse_qs, urlparse
        token = self.bridge.token
        if not token:
            return False
        qs = parse_qs(urlparse(self.path).query)
        got = (qs.get("token") or [""])[0].strip() or (self.headers.get("X-Pix-Token") or "").strip()
        return bool(got) and got.isascii() and token.isascii() and hmac.compare_digest(got, token)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        accept_enc = (self.headers.get("Accept-Encoding") or "").lower()
        use_gzip = len(body) > 1024 and "gzip" in accept_enc
        if use_gzip:
            body = gzip.compress(body, compresslevel=5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _static(self, fpath: str, ctype: str, asset_rel: str = "") -> None:
        body: bytes | None = None
        candidates = [fpath]
        if asset_rel:
            resolved = config_store.asset_path(asset_rel)
            if resolved not in candidates:
                candidates.append(resolved)
        for cand in candidates:
            if not cand:
                continue
            try:
                body = Path(cand).read_bytes()
                if asset_rel:
                    self.bridge._static_cache[asset_rel] = body
                break
            except OSError:
                continue
        if body is None and asset_rel:
            body = self.bridge._static_cache.get(asset_rel)
        if body is None:
            self._json(404, {"ok": False, "error": "not found"})
            return
        self._send(200, body, ctype)

    def _blueprint(self):
        from urllib.parse import parse_qs, urlparse
        if parse_qs(urlparse(self.path).query, keep_blank_values=True).keys() - {'token'}:
            self._json(400, {'ok': False, 'error': '不支持指定工程或批次。'})
            return
        target = self.headers.get('X-Pix-Target')
        stale = {'ok': False, 'error': '桌面会话已变化，请重新打开。'}

        def current_project():
            snapshot = self.bridge._snapshot()
            if self.bridge.running and target and snapshot and snapshot.state.get('target') == target:
                return snapshot.state.get('active_project')
            return None

        project = current_project()
        if not project:
            self._json(409, stale)
            return
        try:
            roots = _blueprint_roots(project)
            if not roots:
                self._json(403, {'ok': False, 'error': '请在桌面打开已登记的工程并启用蓝图。'})
                return
            result = _blueprint_progress(project, roots)
            if (current_project() != project or _blueprint_roots(project) != roots or not self._authed()
                    or (result.get('batches') and not config_store.get_superagent_enabled())):
                self._json(409, stale)
                return
            self._json(200, result)
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, RecursionError):
            self._json(503, {'ok': False, 'error': '暂时无法读取蓝图进度，请稍后刷新。'})

    # ---- 路由

    def do_GET(self):
        path = self.path.split("?")[0]
        probe = re.fullmatch(r'/api/tunnel-check/([0-9a-f]{32})', path)
        if probe:
            self._send(200, tunnel_probe_response(self.bridge.port, probe[1]), 'text/plain')
            return
        if path in ("/", "/index.html"):
            self._static(self.bridge.html_path, "text/html; charset=utf-8", asset_rel="phone/app.html")
            return
        # Web Push 静态资源(无鉴权): SW 注册/清单/图标由浏览器直接拉取, 不带 token
        if path == "/sw.js":
            self._static(config_store.asset_path("phone/sw.js"),
                         "application/javascript; charset=utf-8", asset_rel="phone/sw.js")
            return
        if path == "/manifest.webmanifest":
            self._static(config_store.asset_path("phone/manifest.webmanifest"),
                         "application/manifest+json", asset_rel="phone/manifest.webmanifest")
            return
        if path in ("/icon-192.png", "/icon-512.png"):
            rel_ic = f"phone/icon-{path[6:-4]}.png"
            self._static(config_store.asset_path(rel_ic), "image/png", asset_rel=rel_ic)
            return
        if not self._authed():
            self._json(401, {"ok": False, "error": "token 不匹配"})
            return
        if path == "/api/state":
            snapshot = self.bridge._snapshot()
            self._json(200, snapshot.state if snapshot and snapshot.state else
                       {"ok": False, "hint": "waiting"})
            return
        if path == '/api/blueprint':
            self._blueprint()
            return
        if path == '/api/threads':
            try:
                projects, _ = self.bridge.thread_catalog()
            except (OSError, ValueError, RuntimeError):
                self._json(503, {'ok': False, 'error': 'Could not load the conversation list. Please retry.'})
                return
            self._json(200, {'ok': True, 'projects': projects})
            return
        if path == "/api/push/public-key":
            self._json(200, {"ok": True, "key": self.bridge.vapid_public_b64()})
            return
        if path in ("/api/image", "/api/media"):
            from urllib.parse import parse_qs, urlparse
            import mimetypes
            qs = parse_qs(urlparse(self.path).query)
            raw_path = (qs.get("path") or [""])[0].strip()
            if not raw_path:
                self._json(400, {"ok": False, "error": "missing path"})
                return
            p = Path(raw_path).resolve()
            if not any(p.is_relative_to(root) for root in self.bridge.media_roots):
                self._json(403, {'error': 'outside active workspace'})
                return
            if not p.is_file():
                self._json(404, {"ok": False, "error": "media not found"})
                return
            ext = p.suffix.lower()
            allowed_exts = (
                ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg",
                ".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".3gp",
                ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus", ".weba",
            )
            if ext not in allowed_exts:
                self._json(403, {"ok": False, "error": "unsupported media type"})
                return
            mime_map = {
                ".mp4": "video/mp4",
                ".m4v": "video/mp4",
                ".mov": "video/quicktime",
                ".webm": "video/webm",
                ".mkv": "video/x-matroska",
                ".avi": "video/x-msvideo",
                ".3gp": "video/3gpp",
                ".mp3": "audio/mpeg",
                ".wav": "audio/wav",
                ".m4a": "audio/mp4",
                ".aac": "audio/aac",
                ".ogg": "audio/ogg",
                ".oga": "audio/ogg",
                ".flac": "audio/flac",
                ".opus": "audio/opus",
                ".weba": "audio/webm",
            }
            ctype = mime_map.get(ext) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            try:
                file_size = p.stat().st_size
                range_hdr = (self.headers.get("Range") or "").strip()
                if range_hdr.startswith("bytes="):
                    r_spec = range_hdr[6:].split(",", 1)[0].strip()
                    start_s, end_s = (r_spec.split("-", 1) + [""])[:2]
                    if start_s == "" and end_s:
                        suffix_len = min(file_size, int(end_s))
                        start_b = max(0, file_size - suffix_len)
                        end_b = file_size - 1
                    else:
                        start_b = int(start_s) if start_s else 0
                        end_b = int(end_s) if end_s else (file_size - 1)
                    start_b = max(0, min(start_b, max(0, file_size - 1)))
                    end_b = max(start_b, min(end_b, max(0, file_size - 1)))
                    chunk_len = (end_b - start_b + 1) if file_size > 0 else 0
                    with open(p, "rb") as fp:
                        fp.seek(start_b)
                        chunk = fp.read(chunk_len)
                    self.send_response(206)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start_b}-{end_b}/{file_size}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Cache-Control", "private, max-age=86400")
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                full_res = (qs.get("full") or ["0"])[0] == "1"
                img_bytes, eff_ctype = _get_mobile_image_bytes(p, ctype, full_res=full_res)
                self.send_response(200)
                self.send_header("Content-Type", eff_ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("Cache-Control", "private, max-age=86400")
                self.end_headers()
                self.wfile.write(img_bytes)
            except OSError as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/file":
            from urllib.parse import parse_qs, quote, urlparse
            import mimetypes
            qs = parse_qs(urlparse(self.path).query)
            raw_path = (qs.get("path") or [""])[0].strip()
            cwd_raw = (qs.get("cwd") or [""])[0].strip()
            download = (qs.get("download") or ["0"])[0] == "1"
            if not raw_path:
                self._json(400, {"ok": False, "error": "missing path"})
                return
            line_num = None
            clean_p = raw_path.split("#", 1)[0]
            if "#" in raw_path:
                m_frag = re.match(r"^[Ll](\d+)", raw_path.split("#", 1)[1].strip())
                if m_frag:
                    line_num = int(m_frag.group(1))
            m_line = re.search(r":(\d+)(?:[:\-]\d+)?$", clean_p)
            if m_line and not Path(clean_p).exists():
                line_num = line_num if line_num is not None else int(m_line.group(1))
                clean_p = clean_p[:m_line.start()]
            cand = Path(clean_p)
            if not cand.is_absolute() and cwd_raw and not config_store.is_projectless(cwd_raw):
                cand = Path(cwd_raw) / cand
            try:
                p = cand.resolve()
            except OSError:
                self._json(400, {"ok": False, "error": "invalid path"})
                return
            if not any(p.is_relative_to(root) for root in self.bridge.media_roots):
                self._json(403, {"ok": False, "error": "outside active workspace"})
                return
            if not p.exists():
                self._json(404, {"ok": False, "exists": False, "full_path": str(p), "error": "File not found"})
                return
            full_str = str(p).replace("\\", "/")
            if p.is_dir():
                entries = []
                for it in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:200]:
                    sz = it.stat().st_size if it.is_file() else 0
                    entries.append({"name": it.name, "path": str(it).replace("\\", "/"), "is_dir": it.is_dir(), "size": sz})
                self._json(200, {"ok": True, "kind": "directory", "name": p.name or full_str, "full_path": full_str, "entries": entries})
                return
            file_size = p.stat().st_size
            ext = p.suffix.lower()
            if download:
                if file_size > 64 * 1024 * 1024:
                    self._json(413, {"ok": False, "error": "file too large (>64MB)"})
                    return
                ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                raw_bytes = p.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(p.name)}")
                self.send_header("Content-Length", str(len(raw_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw_bytes)
                return
            if ext in _MEDIA_EXTS:
                mk = "video" if ext in (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".3gp") else ("audio" if ext in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".flac", ".opus", ".weba") else "image")
                self._json(200, {"ok": True, "kind": "media", "media_kind": mk, "name": p.name, "full_path": full_str, "size": file_size, "ext": ext})
                return
            with open(p, "rb") as fp:
                sample = fp.read(256 * 1024)
            if b"\x00" in sample[:8192]:
                self._json(200, {"ok": True, "kind": "binary", "name": p.name, "full_path": full_str, "size": file_size, "ext": ext})
                return
            self._json(200, {"ok": True, "kind": "text", "name": p.name, "full_path": full_str, "size": file_size, "ext": ext, "line": line_num, "truncated": file_size > 256 * 1024, "content": sample.decode("utf-8", "replace")})
            return
        if path == "/api/messages":
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            f_path = (qs.get('file') or [''])[0].strip()
            thread_id = (qs.get('thread') or [''])[0]
            target = self.headers.get('X-Pix-Target')

            def allowed_live_history():
                snap = self.bridge._snapshot()
                return (f_path in self.bridge.sessions
                        and (target is None or (snap and target == snap.state.get('target'))))

            stale = {'ok': False, 'error': 'The desktop session changed. Refresh and retry.'}
            missing = {'ok': False, 'error': 'This conversation is no longer available.'}
            try:
                req_limit = max(5, min(_HISTORY_LIMIT, int((qs.get('limit') or ['15'])[0])))
            except (TypeError, ValueError):
                req_limit = 15
            try:
                if thread_id:
                    row = self.bridge.catalog_thread(thread_id)
                    if row is None or f_path:
                        self._json(404, missing)
                        return
                    page = _load_session_turns_for_mobile(row, limit=req_limit, include_media=False)
                    if self.bridge.catalog_thread(thread_id) != row:
                        self._json(404, missing)
                        return
                    page = {k: v for k, v in page.items() if k not in ('file', 'cwd')}
                    page['thread'] = thread_id
                else:
                    if not allowed_live_history():
                        self._json(409, stale)
                        return
                    page = _load_session_turns_for_mobile(f_path, limit=req_limit)
                    if not allowed_live_history():
                        self._json(409, stale)
                        return
                self._json(200, {'ok': True, **page})
            except FileNotFoundError:
                self._json(404, {"ok": False, "error": "Session history is not yet available on disk."})
            except Exception:  # Always finish the request without exposing local paths or JSON internals.
                self._json(503, {"ok": False, "error": "Could not read session history. Please retry."})
            return
        if path == "/api/events":
            self._sse()
            return
        self._json(404, {"ok": False, "error": "not found"})

    def _post_object(self, max_bytes: int) -> dict | None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > max_bytes:
                self._json(413, {"ok": False, "error": "Request exceeds the size limit."})
                return None
            if n <= 0:
                raise ValueError
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise ValueError
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, OSError, RecursionError):
            self._json(400, {"ok": False, "error": "Invalid JSON request."})
            return None

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/upload":
            if not self._authed():
                self._json(401, {"ok": False, "error": "token 不匹配"})
                return
            data = self._post_object(_MAX_COMMAND_BYTES)
            if data is not None:
                code, result = self.bridge.stage_upload(data)
                self._json(code, result)
            return
        if path in ("/api/push/subscribe", "/api/push/unsubscribe"):
            if not self._authed():
                self._json(401, {"ok": False, "error": "token 不匹配"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except (ValueError, OSError):
                self._json(400, {"ok": False, "error": "bad json"})
                return
            if path == "/api/push/subscribe":
                try:
                    devices = self.bridge.push_subscribe(data)
                except ValueError:
                    self._json(400, {"ok": False, "error": "bad subscription"})
                    return
                self._json(200, {"ok": True, "devices": devices, "test": True})
            else:
                self.bridge.push_unsubscribe(str(data.get("endpoint") or ""))
                self._json(200, {"ok": True})
            return
        if path != "/api/cmd":
            self._json(404, {"ok": False, "error": "not found"})
            return
        if not self._authed():
            self._json(401, {"ok": False, "error": "token 不匹配"})
            return
        data = self._post_object(_MAX_COMMAND_BYTES)
        if data is not None:
            code, result = self.bridge.run_command(data)
            self._json(code, result)

    # ---- SSE

    def _sse(self):
        # Registration and the initial snapshot share one short critical section:
        # updates cannot fall between them. Encoding/writes never hold bridge._lock.
        subscriber, snapshot = self.bridge._subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            # send_header("Connection", "keep-alive") resets this flag; SSE
            # owns the entire request and must close once its loop terminates.
            self.close_connection = True
            self.end_headers()
            self.wfile.write(b"retry: 3000\n\n")
            if snapshot and snapshot.state:
                self.wfile.write(snapshot.frame())
            self.wfile.flush()
            while self.bridge.running:
                try:
                    item = subscriber.get(timeout=_SSE_HEARTBEAT)
                    if item is None:
                        break
                    self.wfile.write(item.frame() if isinstance(item, _StateSnapshot) else item)
                except queue.Empty:
                    self.wfile.write(b'event: heartbeat\ndata: {}\n\n')  # Browser can observe healthy idle SSE.
                self.wfile.flush()
        except (OSError, ValueError):
            pass  # 客户端断开 (including the bounded socket write timeout)
        finally:
            self.close_connection = True
            self.bridge._unsubscribe(subscriber)


# ---------------------------------------------------------------- 外网访问: Tailscale / cloudflared

def find_tailscale_ip() -> str | None:
    """已安装并登录 Tailscale 时返回虚拟网 IP(100.x.x.x), 否则 None。

    手机装 Tailscale 登录同一账号后, 走流量也能直连电脑(WireGuard 加密)。
    """
    import subprocess
    exe = shutil.which("tailscale") or os.path.expandvars(
        r"%ProgramFiles%\Tailscale\tailscale.exe")
    if not Path(exe).exists():
        return None
    try:
        out = subprocess.run([str(exe), "ip", "-4"], capture_output=True,
                             text=True, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in out.stdout.splitlines():
            line = line.strip()
            if line.startswith("100."):
                return line
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def find_cpolar() -> str | None:
    exe = shutil.which("cpolar")
    if exe:
        return exe
    cands = (
        os.path.expandvars(r"%ProgramFiles%\cpolar\cpolar.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\cpolar\cpolar.exe"),
        str(Path.home() / "cpolar" / "cpolar.exe"),
    )
    for c in cands:
        if Path(c).exists():
            return c
    return None


def cpolar_bound() -> bool:
    """cpolar 是否已绑定 authtoken(配置文件 ~/.cpolar/cpolar.yml 含 authtoken 字段)。"""
    yml = Path.home() / ".cpolar" / "cpolar.yml"
    if not yml.exists():
        return False
    try:
        return "authtoken" in yml.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def bind_cpolar(exe: str, token: str) -> tuple[bool, str]:
    """执行 `cpolar authtoken <token>` 写入其配置; 返回 (成功, 说明)。"""
    import subprocess
    try:
        r = subprocess.run([exe, "authtoken", token], capture_output=True,
                           text=True, timeout=25,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ok = r.returncode == 0
        msg = ((r.stdout or "") + (r.stderr or "")).strip()[:180]
        return ok, msg or ("绑定成功" if ok else f"退出码 {r.returncode}")
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def _addr_targets_port(addr: str, port: int) -> bool:
    """addr 值(可能带引号/协议前缀)是否最终指向该端口, 如 "8517" / http://localhost:8517。"""
    v = addr.strip().strip("\"'")
    return v == str(port) or v.endswith(f":{port}")


def cpolar_yml_stale_tunnels(port: int) -> list[str]:
    """cpolar.yml 的 tunnels 中 addr 仍指向 port 的隧道名列表
    (如 cpolar 服务里保存的 website 隧道与 pix 手机端端口脱节时, 用于提示同步)。"""
    import re
    yml = Path.home() / ".cpolar" / "cpolar.yml"
    if not yml.exists():
        return []
    names: list[str] = []
    cur = ""
    try:
        for line in yml.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s{2}([\w-]+):\s*$", line)  # 隧道名: 2 空格缩进、无值的键
            if m:
                cur = m.group(1)
                continue
            m2 = re.match(r"^\s*addr:\s*(.+?)\s*$", line)
            if m2 and _addr_targets_port(m2.group(1), port):
                names.append(cur)
    except OSError:
        return []
    return [n for n in names if n]


def cpolar_yml_retarget(old_port: int, new_port: int) -> tuple[bool, str]:
    """把 cpolar.yml 中指向 old_port 的隧道 addr 改为 new_port; 返回 (是否修改, 说明)。

    只动 addr 值, 不碰 authtoken/其它隧道(如远程桌面); 改后需重启 cpolar 服务生效。
    """
    import re
    yml = Path.home() / ".cpolar" / "cpolar.yml"
    if not yml.exists():
        return False, "未找到 cpolar.yml"
    try:
        lines = yml.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except OSError as e:
        return False, str(e)
    changed = 0
    out: list[str] = []
    for line in lines:
        m = re.match(r"^(\s*addr:\s*)(.+?)(\s*)$", line.rstrip("\r\n"))
        if m and _addr_targets_port(m.group(2), old_port):
            raw = m.group(2)
            q = raw[:1] if raw[:1] in "\"'" else ""
            val = raw.strip("\"'")
            new_val = (str(new_port) if val == str(old_port)
                       else val[: -len(str(old_port))] + str(new_port))
            out.append(f"{m.group(1)}{q}{new_val}{q}{m.group(3)}\n")
            changed += 1
        else:
            out.append(line)
    if not changed:
        return False, "没有指向旧端口的隧道"
    try:
        yml.write_text("".join(out), encoding="utf-8")
    except OSError as e:
        return False, str(e)
    return True, f"已把 {changed} 条隧道改到端口 {new_port}, 重启 cpolar 服务后生效"


def find_cloudflared() -> str | None:
    """定位 cloudflared.exe: PATH → pix 数据目录 → 常见安装位置。"""
    exe = shutil.which("cloudflared")
    if exe:
        return exe
    cand = config_store.PIX_DIR / "cloudflared.exe"
    if cand.exists():
        return str(cand)
    cand2 = os.path.expandvars(r"%ProgramFiles%(x86)%\cloudflared\cloudflared.exe")
    if Path(cand2).exists():
        return cand2
    cand3 = os.path.expandvars(r"%ProgramFiles%\cloudflared\cloudflared.exe")
    if Path(cand3).exists():
        return cand3
    return None


CLOUDFLARED_SOURCES = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe",
    "https://gh-proxy.com/https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe",
)


def download_cloudflared(dest: Path, progress=None) -> tuple[bool, str]:
    """下载 cloudflared(先直连 GitHub, 失败换镜像); progress(done: int) 回调。

    先写 dest.tmp, 完整后原子改名 —— 避免中断留下半截损坏的 exe。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    last_err = ""
    for url in CLOUDFLARED_SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pix-pricing/1.0"})
            with urllib.request.urlopen(req, timeout=30, context=_ssl_ctx()) as resp, \
                    open(tmp, "wb") as f:
                total = 0
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    f.write(chunk)
                    total += len(chunk)
                    if progress:
                        progress(total)
            if total < 1_000_000:
                last_err = f"下载不完整 ({total} 字节)"
                continue
            tmp.replace(dest)
            return True, str(dest)
        except OSError as e:
            last_err = str(e)
            continue
    tmp.unlink(missing_ok=True)
    return False, last_err


def free_inspect_port(prefer: int = 4041, tries: int = 10) -> int:
    """cpolar -inspect-addr 需避开常驻服务占用的 4040, 找一个空闲本地端口。"""
    import socket
    for p in range(prefer, prefer + tries):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            return p
        except OSError:
            continue
        finally:
            try:
                s.close()
            except OSError:
                pass
    return prefer


def query_ngrok_style_tunnels(api_port: int = 9200, timeout: float = 1.5) -> list[str]:
    """查询 ngrok/cpolar 本地 Web 面板, 返回 https 公网地址列表。

    1) 先查标准 REST `/api/tunnels`: {"tunnels": [{"public_url": "https://...", ...}]}
    2) 若为空(cpolar 3.3+ 的 `/api/tunnels` 返回空 body), 回退抓取 `/http/in`
       内嵌的 `window.data` JSON (`PublicUrl":"https://...`)。
    """
    import re
    urls: list[str] = []
    # The inspector is loopback-only, regardless of any proxy configured for the model.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{api_port}/api/tunnels", timeout=timeout) as resp:
            raw = resp.read(512 * 1024).decode("utf-8", "replace").strip()
            data = json.loads(raw) if raw else {}
    except (OSError, ValueError):
        data = {}
    tunnels = data.get("tunnels") if isinstance(data, dict) else None
    for t in tunnels if isinstance(tunnels, list) else []:
        if isinstance(t, dict) and (url := _https_tunnel_origin(t.get("public_url"))):
            urls.append(url)
    if urls:
        return urls
    try:
        with opener.open(f"http://127.0.0.1:{api_port}/http/in", timeout=timeout) as resp:
            html = resp.read(512 * 1024).decode("utf-8", "replace")
        for m in re.finditer(r'PublicUrl\\?":\\?"(https://[^"\\]+)', html):
            url = _https_tunnel_origin(m.group(1))
            if url and url not in urls:
                urls.append(url)
    except OSError:
        pass
    return urls


def _https_tunnel_origin(value: object) -> str | None:
    from urllib.parse import urlsplit

    if not isinstance(value, str) or not value.startswith("https://"):
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (not host or host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or any(c.isspace() or c == "\\" for c in value)):
            return None
    except ValueError:
        return None
    return f"https://{parsed.netloc}"


def parse_cpolar_public_url(text: str) -> str | None:
    """Only trust an explicitly advertised public URL, not URLs in error/login messages."""
    import re

    urls = re.findall(r'(?i)\bpublic_?url\\?["\']?\s*[:=]\s*\\?["\']?(https://[^\s"\'\\,}]+)', text)
    return next((origin for raw in reversed(urls) if (origin := _https_tunnel_origin(raw))), None)


def parse_public_url(text: str) -> str | None:
    """从隧道工具输出提取公网地址。

    规则: 优先 trycloudflare; 否则取第一个非本地/非文档的 https 地址
    (兼容 cpolar / ngrok / frpc / 花生壳等自定义隧道命令的输出)。
    """
    import re
    m = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", text)
    if m:
        return m.group(0)
    skip = ("127.0.0.1", "localhost", "github.com", "cloudflare.com", "trycloudflare.com",
            "/docs", ".png", ".ico")
    for m in re.finditer(r"https://[a-zA-Z0-9.\-]+(?::\d+)?(?:/[\w\-./%]*)?", text):
        url = m.group(0).rstrip(".")
        host = url.split("//", 1)[-1].split("/")[0].split(":")[0]
        if not any(s in url for s in skip) and not host.endswith(".local"):
            return url
    return None


def parse_tunnel_url(text: str) -> str | None:
    """从 cloudflared 输出中提取 trycloudflare 公网地址。"""
    import re
    m = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", text)
    return m.group(0) if m else None


class PhoneBridge:
    """局域网 HTTP 服务: 指令 → 主线程; 状态/回执 → SSE 广播。

    reply/reply_card 与 FeishuBridge 同签名, 可作为 _phone_* 指令层的回复通道。
    """

    def __init__(self, parent=None):
        self.commandReceived = Event(queued=True)
        self.remote_command = None
        self._upload_lock = threading.Lock()
        self._uploads = {}  # opaque ID -> (remote target, absolute Path, display name, monotonic timestamp)
        self.sessions = set()
        self.media_roots = ()
        self.token = ""
        self.port = 0
        self.html_path = str(config_store.asset_path("phone/app.html"))
        self._static_cache: dict[str, bytes] = {}
        for _rel in ("phone/app.html", "phone/sw.js", "phone/manifest.webmanifest", "phone/icon-192.png", "phone/icon-512.png"):
            try:
                _p = Path(config_store.asset_path(_rel))
                if _p.is_file():
                    self._static_cache[_rel] = _p.read_bytes()
            except OSError:
                pass
        self.running = False
        self._state_snapshot: _StateSnapshot | None = None
        self._catalog_lock = threading.Lock()
        self._catalog_key = os.urandom(32)
        self._catalog_cache = (0.0, [], {})
        self._version = 0
        self._lock = threading.Lock()
        self._cfg_lock = threading.Lock()   # 订阅/VAPID 配置的读写锁
        self._last_stop_cmd_ts = 0.0        # 最近一次手机端 /stop 时刻(推送抑制)
        self._clients: list[_Subscriber] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def thread_key(self, path: str) -> str:
        norm = os.path.normcase(os.path.normpath(path))
        return hmac.new(self._catalog_key, norm.encode('utf-8', 'surrogatepass'), hashlib.sha256).hexdigest()[:32]

    @staticmethod
    def _catalog_file(path: Path, root: Path, canonical_root: Path) -> Path | None:
        try:
            rel = path.absolute().relative_to(root)
            if len(rel.parts) != 2 or path.suffix.lower() != '.jsonl':
                return None
            resolved = path.resolve(strict=True)
            if resolved == canonical_root / rel and resolved.is_file():
                return resolved
        except (OSError, ValueError, RuntimeError):
            pass
        return None

    def thread_catalog(self):
        import sessions_store

        with self._catalog_lock:
            expires, projects, index = self._catalog_cache
            if time.monotonic() < expires:
                return projects, index
            limit = 200  # Same per-project upper bound as the desktop session store.
            root = sessions_store._sessions_root().absolute()
            canonical_root = root.resolve()
            grouped, general, _ = sessions_store.list_all_grouped(
                limit_per_group=limit + 1, cleanup_deleted=False,
                file_filter=lambda p: self._catalog_file(p, root, canonical_root) is not None,
            )
            projects, index = [], {}
            registered = [(config_store.PROJECTLESS_KEY, '通用对话', general)]
            for project in config_store.list_projects():
                path = project.get('path')
                if path:
                    registered.append((path, project.get('name') or Path(path).name,
                                       grouped.get(sessions_store._norm(path), [])))
            for path, name, rows in registered:
                threads = []
                for row in rows[:limit]:
                    file = row['file']
                    key = self.thread_key(file)
                    index[key] = (file, row.get('id'))
                    title = row.get('name') or row.get('preview') or '未命名对话'
                    threads.append({'id': key, 'title': str(title)[:180], 'messages': row.get('messages') or 0})
                projects.append({'id': self.thread_key(path), 'name': str(name)[:180], 'threads': threads,
                                 'limited': len(rows) > limit})
            self._catalog_cache = (time.monotonic() + 5, projects, index)
            return projects, index

    def catalog_thread(self, key: str) -> str | None:
        import sessions_store

        if not re.fullmatch(r'[a-f0-9]{32}', key) or not self.running:
            return None
        _, index = self.thread_catalog()
        if not (row := index.get(key)):
            return None
        file, session_id = row
        norm = os.path.normcase(os.path.normpath(file))
        deleted_files, deleted_ids = config_store.get_deleted_sessions()
        if norm in config_store.get_archived_norm_set() or norm in deleted_files or session_id in deleted_ids:
            return None
        root = sessions_store._sessions_root().absolute()
        resolved = self._catalog_file(Path(file), root, root.resolve())
        return str(resolved) if resolved else None

    def run_command(self, data: dict) -> tuple[int, dict]:
        """Bridge the authenticated HTTP request to the owning asyncio loop."""
        loop = self.commandReceived.loop
        if not self.remote_command or loop is None or not loop.is_running() or not self.running:
            return 503, {"ok": False, "error": "Desktop command service is unavailable."}
        job = self.remote_command(data)
        try:
            future = asyncio.run_coroutine_threadsafe(job, loop)
        except RuntimeError:
            job.close()
            return 503, {"ok": False, "error": "Desktop command service is unavailable."}
        try:
            return future.result(timeout=26)
        except FutureTimeout:
            future.cancel()
            return 504, {"ok": False, "error": "The desktop did not confirm the result. Check the session before retrying."}
        except Exception:
            return 503, {"ok": False, "error": "Could not confirm the command. Check the session before retrying."}

    def stage_upload(self, data: dict) -> tuple[int, dict]:
        snap = self._snapshot()
        target = data.get("target")
        if not isinstance(target, str) or not target or not snap or target != snap.state.get("target"):
            return 409, {"ok": False, "error": "The desktop session changed. Re-select it to attach files."}
        name, encoded = data.get("name"), data.get("data")
        if (not isinstance(name, str) or not 1 <= len(name) <= 255 or re.search(r"[\x00-\x1f/\\]", name)
                or not isinstance(encoded, str)):
            return 400, {"ok": False, "error": "Invalid attachment."}
        suffix = Path(name).suffix.lower()
        if suffix not in _MEDIA_EXTS:
            return 400, {"ok": False, "error": "Unsupported media file type."}
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            return 400, {"ok": False, "error": "Invalid attachment data."}
        if not 0 < len(raw) <= _MAX_UPLOAD_BYTES:
            return 413, {"ok": False, "error": "Attachments must be between 1 byte and 8 MB."}
        with self._upload_lock:
            now = time.monotonic()
            self._uploads = {k: v for k, v in self._uploads.items() if now - v[3] <= 1800}
            if len(self._uploads) >= _MAX_STAGED_UPLOADS:
                return 429, {"ok": False, "error": "Too many staged attachments. Try again later."}
            upload_id = uuid4().hex
            try:
                root = (config_store.PIX_DIR / "clipboard" / "phone_uploads").resolve()
                root.mkdir(parents=True, exist_ok=True)
                path = root / (upload_id + suffix)
                with path.open("xb") as fh:
                    fh.write(raw)
            except (OSError, ValueError):
                return 503, {"ok": False, "error": "Could not stage the attachment on the desktop."}
            self._uploads[upload_id] = (target, path, name, now)
        return 200, {"ok": True, "upload_id": upload_id}

    def resolve_uploads(self, ids: list[str], target: str) -> list[dict]:
        with self._upload_lock:
            entries = [self._uploads.get(key) for key in ids]
        out = []
        for row in entries:
            if row is None or row[0] != target or time.monotonic() - row[3] > 1800:
                raise ValueError("Attachment missing, expired or from another session.")
            _, path, name, _ = row
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("Attachment is not available.")
            out.append({"path": str(path), "name": name})
        return out

    def finish_uploads(self, ids: list[str]) -> None:
        # Keep the accepted file for Pi/tools and for automatic queue dispatch,
        # but retire the upload capability so a replay cannot reuse it.
        with self._upload_lock:
            for key in ids:
                self._uploads.pop(key, None)

    # ---- 生命周期

    def start(self, port: int, token: str) -> tuple[bool, str]:
        self.stop()
        self.token = token
        self._server = None
        retries = max(1, int(getattr(self, "_start_retries", 3)))
        for attempt in range(retries):  # 重试几次: 上一实例刚退时可能有 TIME_WAIT
            try:
                self._server = _Server(("0.0.0.0", port), _Handler)
                break
            except OSError:
                if attempt + 1 < retries:
                    time.sleep(0.35)
        if self._server is None:
            return False, (f"端口 {port} 被其它进程占用(可能有残留实例), "
                           f"请在 设置 → 手机监控端 里换个端口")
        self._server.daemon_threads = True
        self._server.bridge = self
        self.port = self._server.server_address[1]
        with self._catalog_lock:
            self._catalog_key = os.urandom(32)
            self._catalog_cache = (0.0, [], {})
        self.running = True
        try:
            config_store.save_json(
                config_store.PIX_DIR / "a2a_bridge.json",
                {"port": self.port, "token": self.token, "pid": os.getpid()},
            )
        except Exception:
            pass
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.5}, daemon=True)
        self._thread.start()
        return True, "started"

    def stop(self) -> None:
        self.running = False
        self.sessions = set()
        self.media_roots = ()
        with self._lock:
            self._state_snapshot = None
            clients, self._clients = self._clients, []
        for subscriber in clients:
            subscriber.close()  # Wake idle SSE handlers rather than waiting for heartbeat.
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self._thread = None

    # ---- 订阅/广播

    @property
    def version(self) -> int:
        """Monotonic publication version (read-only, including while stopped)."""
        with self._lock:
            return self._version

    def subscriber_count(self) -> int:
        """Cheap SSE listener count, NOT evidence that HTTP polling needs no state.

        /api/state always serves the latest publication even with zero listeners;
        callers must keep publishing dirty state if HTTP polling is supported.
        """
        with self._lock:
            return len(self._clients)

    def _snapshot(self) -> _StateSnapshot | None:
        with self._lock:
            return self._state_snapshot

    @property
    def state(self) -> dict:
        """Compatibility read: callers cannot mutate the published snapshot."""
        snapshot = self._snapshot()
        return deepcopy(snapshot.state) if snapshot else {}

    def _subscribe(self) -> tuple[_Subscriber, _StateSnapshot | None]:
        subscriber = _Subscriber()
        with self._lock:
            if self.running:
                self._clients.append(subscriber)
            else:
                subscriber.close()
            return subscriber, self._state_snapshot

    def _unsubscribe(self, subscriber: _Subscriber) -> None:
        with self._lock:
            if subscriber in self._clients:
                self._clients.remove(subscriber)
        subscriber.close()

    def _broadcast(self, event: str, data) -> None:
        with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        frame = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        for subscriber in clients:
            subscriber.put_event(frame)

    # ---- 回复通道(与 FeishuBridge 同签名)

    def reply(self, text: str) -> None:
        if text:
            self._broadcast("reply", {"kind": "text", "text": text})

    def reply_card(self, title: str, body: str, color: str = "info") -> None:
        self._broadcast("reply", {"kind": "card", "title": title, "body": body, "color": color})

    def notify_task_done(self, project: str) -> None:
        """Publish a confirmed completion to paired SSE listeners; never use Web Push."""
        if self.running:
            self._broadcast("task_done", {"project": project, "ts": time.time()})

    # ---- 状态发布(主线程调用)

    def publish_state(self, state: dict) -> None:
        # Own the nested data: neither the producer nor a reader can mutate a
        # snapshot while an HTTP/SSE worker encodes it. No JSON work on publish.
        owned_state = deepcopy(state)
        if state.get('target'):
            owned_state['blueprint_available'] = bool(_blueprint_roots(state.get('active_project')))
        with self._lock:
            prev = self._state_snapshot
            self._version += 1
            snapshot = _StateSnapshot(self._version, owned_state)
            self._state_snapshot = snapshot
            if self.running:
                # Mailbox operations are bounded and do no encoding or socket I/O.
                # Keeping this inside the lock preserves publication order.
                for subscriber in self._clients:
                    subscriber.put_state(snapshot)
        if self.running and prev and prev.state:
            self._push_task_done_if_finished(prev.state, owned_state)

    def _push_task_done_if_finished(self, prev: dict, cur: dict) -> None:
        """任意工程 从执行中→空闲 视为任务结束 → SSE 广播 task_done(触发手机端闹钟/震动) + Web Push。"""
        prev_running = {
            (str(p.get("path") or p.get("name") or "")): str(p.get("name") or "工程")
            for p in (prev.get("projects") or [])
            if p.get("streaming")
        }
        if not prev_running:
            return
        cur_running = {
            str(p.get("path") or p.get("name") or "")
            for p in (cur.get("projects") or [])
            if p.get("streaming")
        }
        finished_keys = [k for k in prev_running if k and k not in cur_running]
        if not finished_keys:
            return
        if time.time() - self._last_stop_cmd_ts < 5:
            return  # 手机端手动 /stop → 不算完成
        name = prev_running[finished_keys[0]]
        self._broadcast("task_done", {
            "project": name,
            "path": finished_keys[0],
            "ts": time.time(),
        })
        self.push_all({
            "title": "✅ pix 任务完成",
            "body": f"{name or '工程'} 的任务已执行完毕",
            "url": f"/?token={self.token}",
            "tag": "pix-task-done",
        })

    # ---- Web Push: VAPID 密钥 / 订阅管理 / 发送

    def _vapid_pem(self) -> str:
        """VAPID 私钥(PEM), 首次调用时生成并持久化到 pix 配置。"""
        with self._cfg_lock:
            cfg = config_store.load_pix_config()
            pem = cfg.get("phone_push_vapid_pem")
            if pem:
                return str(pem)
            from py_vapid import Vapid
            v = Vapid()
            v.generate_keys()
            raw = v.private_pem()
            pem = raw.decode() if isinstance(raw, bytes) else str(raw)
            cfg["phone_push_vapid_pem"] = pem
            config_store.save_pix_config(cfg)
            return pem

    def vapid_public_b64(self) -> str:
        """客户端 subscribe 用的 applicationServerKey(raw P-256 公钥, b64url)。"""
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from py_vapid import Vapid
        v = Vapid.from_pem(self._vapid_pem().encode())
        raw = v.private_key.public_key().public_bytes(Encoding.X962,
                                                      PublicFormat.UncompressedPoint)
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    def _subs(self) -> list[dict]:
        return list(config_store.load_pix_config().get("phone_push_subscriptions") or [])

    def _subs_save(self, subs: list[dict]) -> None:
        cfg = config_store.load_pix_config()
        cfg["phone_push_subscriptions"] = subs
        config_store.save_pix_config(cfg)

    def push_subscribe(self, sub: dict) -> int:
        """保存/更新一条推送订阅, 并立即发一条测试通知; 返回当前订阅数。"""
        endpoint = str(sub.get("endpoint") or "")
        if not endpoint.startswith("https://") or not isinstance(sub.get("keys"), dict) \
                or not sub["keys"].get("p256dh") or not sub["keys"].get("auth"):
            raise ValueError("bad subscription")
        with self._cfg_lock:
            subs = [s for s in self._subs() if s.get("endpoint") != endpoint]
            subs.append(sub)
            self._subs_save(subs)
        self.push_all({"title": "🔔 pix 推送已开启",
                       "body": "任务完成时会在这里通知你（这是一条测试通知）",
                       "url": f"/?token={self.token}", "tag": "pix-push-test"})
        return len(subs)

    def push_unsubscribe(self, endpoint: str) -> None:
        if not endpoint:
            return
        with self._cfg_lock:
            self._subs_save([s for s in self._subs() if s.get("endpoint") != endpoint])

    def push_all(self, payload: dict) -> int:
        """向所有已订阅设备发 Web Push(后台线程, 不阻塞状态循环); 返回订阅数。"""
        subs = self._subs()
        if not subs:
            return 0
        threading.Thread(target=self._push_worker, args=(payload, list(subs)),
                         daemon=True).start()
        return len(subs)

    def _push_worker(self, payload: dict, subs: list[dict]) -> None:
        try:
            from py_vapid import Vapid
            from pywebpush import WebPushException, webpush
        except ImportError:
            return
        try:
            vv = Vapid.from_pem(self._vapid_pem().encode())
        except Exception:
            return
        claims = {"sub": "mailto:pix-phone-bridge@localhost"}
        dead: list[dict] = []
        for sub in subs:
            try:
                webpush(subscription_info=sub, data=json.dumps(payload, ensure_ascii=False),
                        vapid_private_key=vv, vapid_claims=claims, ttl=3600)
            except WebPushException as e:
                code = getattr(getattr(e, "response", None), "status_code", 0)
                if code in (404, 410):
                    dead.append(sub)  # 订阅已被推送服务注销 → 清理
            except Exception:
                pass  # 网络抖动等临时错误 → 保留订阅
        if dead:
            with self._cfg_lock:
                self._subs_save([s for s in self._subs() if s not in dead])

    # ---- 展示

    def urls(self) -> list[str]:
        return [f"http://{ip}:{self.port}/?token={self.token}" for ip in lan_ips()]
