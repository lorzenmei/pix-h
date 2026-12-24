"""会话存储: 以工程为中心扫描 pi 会话目录, 支持列表/改名/删除(含无工程通用对话与元数据缓存)。

pi 会话文件: ~/.pi/agent/sessions/--<编码cwd>--/<timestamp>_<uuid>.jsonl
- 首行 header: {"type":"session","id":...,"cwd":...}
- 名字: {"type":"session_info","name":"..."} entry(pi 持久化)
- pix 自身也存一份名字映射(非当前会话改名时直接写映射)
"""

from __future__ import annotations

import json
import hashlib
import math
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
import os
import re
import time
from pathlib import Path
from typing import Any, BinaryIO

import config_store

_META_CACHE_FILE = config_store.PIX_DIR / "sessions_meta_cache.json"
_MEM_CACHE: dict[str, dict] | None = None
_ORIG_PI_AGENT_DIR = config_store.PI_AGENT_DIR
_ORIG_SESSIONS_DIR = getattr(config_store, "SESSIONS_DIR", _ORIG_PI_AGENT_DIR / "sessions")
SESSIONS_DIR = _ORIG_SESSIONS_DIR


def _sessions_root() -> Path:
    cur_s = getattr(config_store, "SESSIONS_DIR", None)
    if cur_s is not None and cur_s != _ORIG_SESSIONS_DIR:
        return cur_s
    if config_store.PI_AGENT_DIR != _ORIG_PI_AGENT_DIR:
        return config_store.PI_AGENT_DIR / "sessions"
    return cur_s or (config_store.PI_AGENT_DIR / "sessions")


def _clean_cwd(path: str) -> str:
    s = str(path or "").strip()
    if s.startswith("\\\\?\\"):
        s = s[4:]
    return os.path.normpath(s) if s else ""


def _norm(path: str) -> str:
    cleaned = _clean_cwd(path)
    return os.path.normcase(cleaned) if cleaned else ""


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(b["text"] for b in content if isinstance(b, dict)
                     and b.get("type") == "text" and isinstance(b.get("text"), str))


def _load_cache() -> dict[str, dict]:
    global _MEM_CACHE
    if _MEM_CACHE is None:
        raw = config_store.load_json(_META_CACHE_FILE, {})
        _MEM_CACHE = raw if isinstance(raw, dict) else {}
    return _MEM_CACHE


def _save_cache() -> None:
    if _MEM_CACHE is not None:
        config_store.save_json(_META_CACHE_FILE, _MEM_CACHE)


def _read_header(f: Path) -> dict | None:
    try:
        with open(f, "r", encoding="utf-8") as fh:
            first = fh.readline().strip()
        if not first:
            return None
        hdr = json.loads(first)
        return hdr if isinstance(hdr, dict) and hdr.get("type") == "session" else None
    except Exception:
        return None


def _parse_created_ts(header: dict, f: Path, st: os.stat_result) -> float:
    from datetime import datetime
    raw_ts = header.get("timestamp")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return float(raw_ts) / 1000.0 if raw_ts > 1e11 else float(raw_ts)
    if isinstance(raw_ts, str) and raw_ts:
        try:
            return datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    stem = f.stem
    if "_" in stem:
        prefix = stem.split("_", 1)[0]
        parts = prefix.split("T")
        if len(parts) == 2 and parts[1].endswith("Z"):
            tparts = parts[1][:-1].split("-")
            if len(tparts) >= 3:
                iso = f"{parts[0]}T{tparts[0]}:{tparts[1]}:{tparts[2]}"
                if len(tparts) >= 4:
                    iso += f".{tparts[3]}"
                iso += "+00:00"
                try:
                    return datetime.fromisoformat(iso).timestamp()
                except ValueError:
                    pass
    return float(getattr(st, "st_birthtime", st.st_ctime))


def _data_payload_is_image(s: str, idx: int, val_end: int) -> bool:
    """Is the large `"data"` field at idx an image block?

    Pi may serialize `{"type":"image","data":"...","mimeType":"image/png"}` (mime AFTER the
    value) or mime-first. Look at the nearest mimeType on either side, never at the whole line, so a
    text that merely mentions `"video/mp4"` cannot decide the fate of the user's screenshots.
    """
    start = max(0, idx - 512)
    before = s.rfind('"mimeType":"', start, idx)
    if before < 0:
        before = s.rfind('"mediaType":"', start, idx)
    if before >= 0:
        pos = s.find('"', before + 12)
        mime = s[before + 12: pos if pos >= 0 else before + 80].strip().lower()
        return mime.startswith("image/")
    after = s.find('"mimeType":"', val_end, min(len(s), val_end + 512))
    if after < 0:
        after = s.find('"mediaType":"', val_end, min(len(s), val_end + 512))
    if after >= 0:
        pos = s.find('"', after + 12)
        mime = s[after + 12: pos if pos >= 0 else after + 80].strip().lower()
        return mime.startswith("image/")
    return False


def _strip_large_data_fast(s: str, only_non_image: bool = False) -> str:
    """C 级字符串分片剥离 >1KB 的内联 base64 `"data":"..."` 字段 (~0.15ms 处理 3MB 单行 JSON, 避免正则回溯与大块 base64 解码开销)。

    only_non_image=True 只剥离音频/视频/PDF 等大块数据，图片 base64 必须保留（聊天历史预览）。
    不能只看整行里有没有 "video/，否则一条同时带截图和 "video/mp4" 文本的消息会把截图一起清掉。
    """
    if len(s) <= 32768 or '"data":"' not in s:
        return s
    out: list[str] = []
    pos = 0
    while True:
        idx = s.find('"data":"', pos)
        if idx < 0:
            out.append(s[pos:])
            break
        val_start = idx + 8
        val_end = s.find('"', val_start)
        if val_end < 0:
            out.append(s[pos:])
            break
        if val_end - val_start > 1024:
            # Keep image payloads (chat history previews); strip audio/video/PDF blobs.
            keep = only_non_image and _data_payload_is_image(s, idx, val_end)
            if not keep:
                out.append(s[pos:val_start])
                pos = val_end
                continue
        out.append(s[pos : val_end + 1])
        pos = val_end + 1
    return "".join(out)


_META_VERSION = 5
_META_INCREMENTAL_MIN = 512 * 1024


def _activity_time(value: object) -> float:
    from datetime import datetime
    if isinstance(value, (int, float)) and 0 < value < 1e15:
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return 0.0


def _parse_file_meta(f: Path, st: os.stat_result, previous: dict | None = None) -> dict | None:
    try:
        with open(f, 'rb') as fh:
            raw_header = fh.readline()
            first = raw_header.strip()
            if not first:
                return None
            header = json.loads(first)
            if not isinstance(header, dict) or header.get('type') != 'session':
                return None
            raw_hcwd = str(header.get("cwd", ""))
            clean_hcwd = _clean_cwd(raw_hcwd)
            hcwd_norm = _norm(raw_hcwd)
            if not hcwd_norm:
                return None
            created_at = _parse_created_ts(header, f, st)
            # Only reuse a complete, byte-for-byte verified prefix. Branch rewrites, forks
            # and interrupted appends are not equivalent to appending new messages.
            digest = hashlib.sha256(raw_header) if st.st_size >= _META_INCREMENTAL_MIN else None
            old = previous if isinstance(previous, dict) and previous.get('v') == _META_VERSION else None
            if (digest and old and old.get('sha256') and type(old.get('size')) is int
                    and type(old.get('messages')) is int and isinstance(old.get('activity'), (float, int))
                    and len(raw_header) <= old['size'] < st.st_size):
                remaining = old['size'] - len(raw_header)
                while remaining:
                    chunk = fh.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        return None
                    digest.update(chunk)
                    remaining -= len(chunk)
                if digest.hexdigest() != old['sha256']:
                    fh.seek(len(raw_header))
                    digest = hashlib.sha256(raw_header)
                    old = None
            else:
                old = None
            name = old.get('file_name') if old else None
            preview = old.get('preview') if old and old.get('has_preview') else None
            count = old['messages'] if old else 0
            turns = old['turns'] if old else 0
            last_msg_ts = old['activity'] if old else 0.0
            complete = raw_header.endswith(b'\n')
            for raw in fh:
                if digest:
                    digest.update(raw)
                complete = raw.endswith(b'\n')
                line = raw.decode('utf-8').strip()
                if not line:
                    continue
                if len(line) > 32768:
                    line = _strip_large_data_fast(line, only_non_image=False)
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    turns = -1  # A damaged journal is not an empty chat.
                    continue
                if not isinstance(entry, dict):
                    turns = -1
                    continue
                etype = entry.get("type")
                if etype == "compaction":
                    last_msg_ts = max(last_msg_ts, _activity_time(entry.get('timestamp')))
                elif etype == "session_info" and entry.get("name"):
                    name = entry["name"]
                elif etype == "message":
                    msg = entry.get('message')
                    if not isinstance(msg, dict):
                        turns = -1
                        continue
                    role = msg.get('role')
                    if role == 'user' and turns >= 0:
                        turns += 1
                    if role in ("user", "assistant"):
                        count += 1
                        last_msg_ts = max(last_msg_ts, _activity_time(msg.get('timestamp'))
                                          or _activity_time(entry.get('timestamp')))
                        if role == "user" and preview is None:
                            preview = _text_of(msg.get("content")).strip().replace("\n", " ")
            if _journal_revision(os.fstat(fh.fileno())) != _journal_revision(st):
                complete = False  # Refresh next scan, never reuse an unstable prefix.
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        return None

    eff_mtime = last_msg_ts if last_msg_ts > 0 else st.st_mtime
    return {
        "file": str(f),
        "id": header['id'] if isinstance(header.get('id'), str) else '',
        "cwd": clean_hcwd,
        "cwd_norm": hcwd_norm,
        "v": _META_VERSION,
        "sha256": digest.hexdigest() if digest and complete else None,
        "activity": last_msg_ts,
        "has_preview": preview is not None,
        "created_at": created_at,
        "mtime": eff_mtime,
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "file_name": name,
        "preview": (preview or "")[:64],
        "messages": count,
        "turns": turns,
    }


def _get_cached_meta(f: Path) -> tuple[dict | None, bool]:
    try:
        st = f.stat()
    except OSError:
        return None, False
    cache = _load_cache()
    key = str(f)
    hit = cache.get(key)
    if (
        isinstance(hit, dict)
        and hit.get("mtime_ns") == st.st_mtime_ns
        and hit.get("size") == st.st_size
        and hit.get("v") == _META_VERSION
    ):
        return hit, False
    parsed = _parse_file_meta(f, st, hit)
    if parsed is None:
        return None, False
    cache[key] = parsed
    return parsed, True


def get_session_file_name(file_path: str) -> str:
    """获取会话 JSONL 文件内部持久化的 `session_info` 标题 (优先命中内存元数据缓存, 无标题时返回空串)。"""
    if not file_path or str(file_path).startswith("__live__:"):
        return ""
    p = Path(file_path)
    meta, changed = _get_cached_meta(p)
    if changed:
        _save_cache()
    if isinstance(meta, dict) and meta.get("file_name"):
        return str(meta["file_name"]).strip()
    return ""


def list_sessions(cwd: str, limit: int = 200, include_archived: bool = False, *,
                  pin_order: dict[str, int] | None = None) -> list[dict]:
    """列出某工程(或无工程通用区)下的会话, 按修改时间倒序。"""
    root = _sessions_root()
    if not root.exists():
        return []
    is_pl = config_store.is_projectless(cwd)
    cwd_norm = "" if is_pl else _norm(cwd)
    cfg = config_store.load_pix_config()
    raw_names = cfg.get("session_names") or {}
    norm_names = {os.path.normcase(os.path.normpath(k)): v for k, v in raw_names.items()}
    arch_norms = {os.path.normcase(os.path.normpath(x)) for x in (cfg.get('archived_sessions') or []) if x}
    deleted_file_norms, deleted_tids = config_store.get_deleted_sessions()
    folder_map = config_store.project_session_folder_map(cfg)
    project_cwds = set(folder_map)
    if not is_pl:
        cwd_norm = _norm(folder_map.get(cwd_norm, cwd))
    result = []
    dirty = False
    for f in root.glob("*/*.jsonl"):
        meta, changed = _get_cached_meta(f)
        if changed:
            dirty = True
        if not meta:
            continue
        f_str = meta["file"]
        f_norm = os.path.normcase(os.path.normpath(f_str))
        if meta.get("id") in deleted_tids or f_norm in deleted_file_norms:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        hcwd_norm = meta["cwd_norm"]
        if is_pl:
            if project_cwds and hcwd_norm in project_cwds:
                continue
        else:
            if _norm(folder_map.get(hcwd_norm, meta["cwd"])) != cwd_norm:
                continue
        if not include_archived and f_norm in arch_norms:
            continue
        s_name = raw_names.get(f_str) or norm_names.get(os.path.normcase(os.path.normpath(f_str))) or meta.get("file_name")
        result.append(
            {
                "file": f_str,
                "id": meta["id"],
                "cwd": meta["cwd"],
                "created_at": meta.get("created_at", meta["mtime"]),
                "mtime": meta["mtime"],
                "name": s_name,
                "preview": meta["preview"],
                "messages": meta["messages"],
            }
        )
    if dirty:
        _save_cache()
    # 按会话创建时间倒序固定排列 (避免每次有新消息时侧栏对话跳动重排)
    result.sort(key=lambda x: (x.get("created_at", 0.0), x.get("file", "")), reverse=True)
    if pin_order:
        # Apply before the sidebar cap so pinning an older chat always brings it into view.
        result.sort(key=lambda x: pin_order.get(_norm(x['file']), len(pin_order)))
    return result[:limit]


def delete_session(file_path: str) -> bool:
    p = Path(file_path)
    sid = ""
    if p.is_file():
        hdr = _read_header(p)
        if isinstance(hdr, dict):
            sid = str(hdr.get("id") or "")
    config_store.record_deleted_session(file_path, sid)
    try:
        if p.exists():
            p.unlink()
    except OSError:
        return False
    cache = _load_cache()
    if str(file_path) in cache:
        cache.pop(str(file_path), None)
        _save_cache()
    config_store.forget_session_name(file_path)
    return True


def list_all_grouped(
    limit_per_group: int = 200,
    include_archived: bool = False,
    *, cleanup_deleted: bool = True, file_filter: Callable[[Path], bool] | None = None,
) -> tuple[dict[str, list[dict]], list[dict], list[dict]]:
    """单次扫描返回 (按工程分组的活跃会话, 无工程活跃会话, 已归档会话列表)。"""
    root = _sessions_root()
    if not root.exists():
        return {}, [], []
    cfg = config_store.load_pix_config()
    raw_names = cfg.get("session_names") or {}
    norm_names = {os.path.normcase(os.path.normpath(k)): v for k, v in raw_names.items()}
    folder_map = config_store.project_session_folder_map(cfg)
    project_cwds = {_norm(path) for path in folder_map.values()}
    archived_norms = {os.path.normcase(os.path.normpath(x)) for x in (cfg.get('archived_sessions') or []) if x}
    deleted_file_norms, deleted_tids = config_store.get_deleted_sessions()
    by_proj: dict[str, list[dict]] = {pc: [] for pc in project_cwds}
    projectless: list[dict] = []
    archived_list: list[dict] = []
    dirty = False

    for f in root.glob("*/*.jsonl"):
        if file_filter is not None and not file_filter(f):
            continue
        meta, changed = _get_cached_meta(f)
        if changed:
            dirty = True
        if not meta:
            continue
        hcwd_norm = meta["cwd_norm"]
        f_str = meta["file"]
        f_norm = os.path.normcase(os.path.normpath(f_str))
        if meta.get("id") in deleted_tids or f_norm in deleted_file_norms:
            if cleanup_deleted:
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass
            continue
        s_name = (
            raw_names.get(f_str)
            or norm_names.get(os.path.normcase(os.path.normpath(f_str)))
            or meta.get("file_name")
        )
        item = {
            "file": f_str,
            "id": meta["id"],
            "cwd": meta["cwd"],
            "created_at": meta.get("created_at", meta["mtime"]),
            "mtime": meta["mtime"],
            "name": s_name,
            "preview": meta["preview"],
            "messages": meta["messages"],
        }
        f_norm = os.path.normcase(os.path.normpath(f_str))
        is_arch = f_norm in archived_norms
        item["archived"] = is_arch
        if is_arch and not include_archived:
            archived_list.append(item)
            continue
        if is_arch:
            archived_list.append(item)
        project_key = _norm(folder_map.get(hcwd_norm, ""))
        if project_key in by_proj:
            by_proj[project_key].append(item)
        else:
            projectless.append(item)

    if dirty:
        _save_cache()

    for pc, lst in by_proj.items():
        lst.sort(key=lambda x: (x.get("created_at", 0.0), x.get("file", "")), reverse=True)
        if len(lst) > limit_per_group:
            by_proj[pc] = lst[:limit_per_group]
    projectless.sort(key=lambda x: (x.get("created_at", 0.0), x.get("file", "")), reverse=True)
    archived_list.sort(key=lambda x: (x.get("created_at", 0.0), x.get("file", "")), reverse=True)
    return by_proj, projectless[:limit_per_group], archived_list[:limit_per_group]


def norm_path(path: str) -> str:
    """公开的路径规范化(工程树分组用, 与会话 header.cwd 同口径)。"""
    return _norm(path)


def _probe_name(f: Path) -> str:
    """轻量探测会话名: 最多读前 64KB, 取 session_info 名或首个 user 消息预览。"""
    try:
        with open(f, "r", encoding="utf-8") as fh:
            buf = fh.read(65536)
    except OSError:
        return ""
    for line in buf.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = entry.get("type")
        if etype == "session_info" and entry.get("name"):
            return entry["name"]
        if etype == "message":
            msg = entry.get("message") or {}
            if msg.get("role") == "user":
                t = _text_of(msg.get("content")).strip().replace("\n", " ")
                if t:
                    return t[:32]
    return ""


def scan_sessions(projects: list[str], limit: int = 30) -> dict[str, list[dict]]:
    """一次扫描会话目录按工程分组(轻量, 供侧栏工程树)。

    只读每个会话文件的首行 header 判定归属, 不读消息体;
    返回 {normcase(cwd): [{file, id, mtime, name}]}, 每工程按 mtime 倒序至多 limit 条。
    """
    root = _sessions_root()
    if not root.exists():
        return {}
    wanted = {_norm(p) for p in projects}
    groups: dict[str, list[dict]] = {}
    for f in root.glob("*/*.jsonl"):
        try:
            with open(f, "r", encoding="utf-8") as fh:
                first = fh.readline().strip()
            if not first:
                continue
            header = json.loads(first)
            if header.get("type") != "session":
                continue
            cwd = _norm(header.get("cwd", ""))
            if cwd not in wanted:
                continue
            file_str = str(f)
            groups.setdefault(cwd, []).append({
                "file": file_str,
                "id": header.get("id", ""),
                "mtime": f.stat().st_mtime,
                "name": config_store.get_session_name(file_str) or _probe_name(f),
            })
        except (OSError, json.JSONDecodeError):
            continue
    for lst in groups.values():
        lst.sort(key=lambda x: x["mtime"], reverse=True)
        del lst[limit:]
    return groups


def auto_derive_title(text: str, max_len: int = 44) -> str:
    """Derive a concise title from a prompt or assistant response without a model call."""
    import re
    s = (text or "").strip()
    if not s:
        return ""
    if "## My request:" in s:
        s = s.split("## My request:", 1)[1].strip()
    s = re.sub(r"^\[(?:Active Goal|Plan Mode Enabled):[^\]]*\]\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"```.*?```", " ", s, flags=re.DOTALL)
    lines = []
    for ln in s.splitlines():
        ln_s = ln.strip()
        if not ln_s or ln_s.startswith(("🖼 ", "📎 ", "📁 ", "- C:", "- /", "# Files mentioned", "## ")):
            continue
        lines.append(ln_s)
    cand = lines[0] if lines else s.splitlines()[0].strip()
    cand = re.sub(r"^[#*>-]+\s*", "", cand)
    cand = re.sub(r"^/[A-Za-z0-9_?:.-]+\s*", "", cand)
    cand = re.sub(r"(?:pix|codex)://threads?/[0-9a-fA-F-]+\s*", "", cand)
    cand = re.sub(r"`([^`]+)`", r"\1", cand)
    cand = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cand)
    # 剥离冗长的口语化前置引导词 (如 "with reading ..., i want you to ", "i want to ", "check that if ")
    cand = re.sub(
        r"^(?:with\s+reading\s+[^,]+,\s*)?(?:i\s+want\s+(?:you\s+)?to|i\s+would\s+like\s+to|can\s+you\s+(?:please\s+)?|could\s+you\s+|please\s+help\s+me\s+|help\s+me\s+(?:to\s+)?|please\s+|check\s+(?:that\s+)?if\s+(?:you\s+can\s+)?)\s*",
        "",
        cand,
        flags=re.IGNORECASE,
    )
    cand = re.sub(r"\s+", " ", cand).strip(" ,.;:!?")
    if cand and cand[0].islower():
        cand = cand[0].upper() + cand[1:]
    if len(cand) > max_len:
        cand = cand[:max_len].rstrip() + "…"
    return cand


_TITLE_CACHE: dict[tuple, str] = OrderedDict()
_TITLE_FLIGHTS: dict[tuple, Future] = {}


def generate_llm_title(user_text: str, timeout_sec: float = 9.0, *,
                       session_id: str = "", cancel_event=None,
                       deadline: float | None = None) -> str:
    """Codex Desktop 风格后台异步标题生成:
    调用当前配置的轻量模型将最近的对话内容概括为 3~6 个词的精炼标题。
    """
    import re
    import urllib.request
    from model_capabilities import _request_bytes, _singleflight, _check_execution, _EXECUTION
    from request_coordinator import account_key, RequestCancelled, RequestTimeout

    # The timeout now bounds queueing + retry + HTTP, not just each attempt.
    explicit_deadline = deadline is not None
    deadline = min(deadline, time.monotonic() + timeout_sec) if explicit_deadline else time.monotonic() + timeout_sec
    if explicit_deadline or cancel_event is not None:
        _check_execution(cancel_event, deadline)
    clean_q = (user_text or "").strip()
    if not clean_q:
        return ""
    if "## My request:" in clean_q:
        clean_q = clean_q.split("## My request:", 1)[1].strip()
    clean_q = re.sub(r"```.*?```", " ", clean_q, flags=re.DOTALL)
    clean_q = re.sub(r"(?:🖼|📎|📁)\s*\S+", "", clean_q).strip()
    if not clean_q:
        return ""

    try:
        import config_store
        models_cfg = config_store.read_models()
        auth_cfg = config_store.read_auth()
        settings_cfg = config_store.read_settings()
        provs = (models_cfg or {}).get("providers") or {}
        prov_name = str(settings_cfg.get("defaultProvider") or "custom")
        if prov_name not in provs and provs:
            prov_name = next(iter(provs.keys()))
        p_info = provs.get(prov_name) or {}
        base_url = str(p_info.get("baseUrl") or "").rstrip("/")
        api_key = str((auth_cfg.get(prov_name) or {}).get("key") or p_info.get("apiKey") or "").strip()
        if not base_url or not api_key:
            return ""

        avail_ids = [str(m.get("id") or "") for m in (p_info.get("models") or []) if m.get("id")]
        chosen_model = ""
        for pref in ("Gemini 3.5 Flash Lite", "Gemini 3 Flash Preview", "gpt-5.4-mini", "deepseek-v4-flash"):
            if pref in avail_ids:
                chosen_model = pref
                break
        if not chosen_model:
            chosen_model = str(settings_cfg.get("defaultModel") or (avail_ids[0] if avail_ids else ""))
        if not chosen_model:
            return ""

        prompt_txt = (
            "Generate a concise 3 to 6 word title (in imperative Title Case, e.g., 'Assess Codex Pi sync', "
            "'Diagnose RTX PC connection', 'Measure glove latency and sync', 'Fix four-panel vision alignment') "
            "summarizing the topic and outcome of the chat content below. If the content is primarily in Chinese, "
            "you may output a concise 4 to 10 character Chinese title; otherwise output English. "
            "Output ONLY the plain title text, no quotes, no markdown, no trailing period.\n\nChat content:\n"
            + clean_q[:900]
        )
        body = {
            "model": chosen_model,
            "stream": True,
            "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt_txt}]}],
        }
        req = urllib.request.Request(
            base_url + "/responses",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "pi",
            },
            method="POST",
        )
        def request_title():
            shared_cancel, shared_deadline = _EXECUTION.get()
            raw = _request_bytes(
                req, base_url=base_url, api_key=api_key, provider=prov_name,
                model=chosen_model, purpose="background", estimated_tokens=len(prompt_txt) // 4 + 32,
                timeout=timeout_sec, cancel_event=shared_cancel, deadline=shared_deadline,
            )
            from model_capabilities import _parse_responses_body_or_sse
            text = _parse_responses_body_or_sse(raw.decode("utf-8", errors="replace"))
            title = text.splitlines()[0].strip() if text else ""
            title = re.sub(r"^['\"`#*\s\-]+|['\"`#*\.\s\-]+$", "", title).strip()
            if 2 <= len(title) <= 64 and not title.lower().startswith(("thinking", "here is", "title:")):
                return title
            return ""

        key = (hashlib.sha256(session_id.encode()).digest(), account_key(base_url, api_key),
               chosen_model, hashlib.sha256(req.data).digest())
        return _singleflight(
            key, _TITLE_CACHE, _TITLE_FLIGHTS, request_title,
            cancel_event=cancel_event, deadline=deadline, limit=128,
            cacheable=lambda title: True,
        )
    except RequestCancelled:
        raise
    except RequestTimeout:
        if explicit_deadline or cancel_event is not None:
            raise
        # Historical fire-and-forget callers expect an empty title on timeout.
        return ""
    except Exception:
        pass
    return ""


def _save_session_backup(p: Path, raw_lines: list[str]) -> None:
    """在截断会话文件前自动保存滚动备份到 ~/.pi/pix/session_backups, 防止任何误操作导致历史永久丢失。"""
    try:
        import tempfile
        tmp_root = os.path.normcase(os.path.normpath(tempfile.gettempdir()))
        p_norm = os.path.normcase(os.path.normpath(str(p)))
        if p_norm.startswith(tmp_root) or "pytest" in p_norm:
            return
        bak_dir = config_store.PIX_DIR / "session_backups"
        bak_dir.mkdir(parents=True, exist_ok=True)
        bak_file = bak_dir / f"{p.stem}.{int(time.time() * 1000)}.bak.jsonl"
        bak_file.write_text("\n".join(raw_lines) + ("\n" if raw_lines else ""), encoding="utf-8")
        baks = sorted(bak_dir.glob("*.bak.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
        for old_b in baks[15:]:
            try:
                old_b.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _extract_entry_user_text_and_ts(entry: dict) -> tuple[str, float]:
    """从 message entry 提取清洗后的用户文本与秒级时间戳。"""
    msg = entry.get("message") or {}
    raw_c = msg.get("content")
    txt = raw_c if isinstance(raw_c, str) else "".join(
        b.get("text", "") for b in raw_c if isinstance(b, dict) and b.get("type") == "text"
    )
    txt = txt.strip()
    try:
        from ui.chat_view import clean_user_display_text, _split_user_images_and_text
        txt = clean_user_display_text(txt)
        txt, _ = _split_user_images_and_text(txt, None)
    except Exception:
        pass
    m_ts_val = msg.get("timestamp") or entry.get("timestamp")
    if isinstance(m_ts_val, str):
        m_sec = _parse_iso_ts(m_ts_val) or 0.0
    elif isinstance(m_ts_val, (int, float)):
        m_sec = float(m_ts_val) / 1000.0 if float(m_ts_val) > 1e11 else float(m_ts_val)
    else:
        m_sec = 0.0
    return txt.strip(), m_sec


def _build_active_chain(entries: list[dict], by_id: dict[str, dict]) -> list[dict]:
    """按末尾叶子节点的 parentId 链回溯构建当前活跃分支。"""
    if not entries:
        return []
    non_header = [e for e in entries if e.get("type") != "session"]
    if not non_header:
        return []
    last_id = non_header[-1].get("id")
    if last_id and len(by_id) >= len(non_header) // 2:
        chain: list[dict] = []
        seen: set[str] = set()
        cur = by_id.get(str(last_id))
        while cur is not None:
            cid = str(cur.get("id") or "")
            if cid:
                if cid in seen:
                    break
                seen.add(cid)
            chain.append(cur)
            pid = cur.get("parentId")
            cur = by_id.get(str(pid)) if pid else None
        chain.reverse()
        if len(chain) < len(non_header) and chain[0].get("parentId"):
            return non_header
        return chain
    return non_header


AUTO_CONTINUE_PROMPTS: frozenset[str] = frozenset({
    "Continue immediately from your last thought and execute the next tool call or provide your response.",
    "Continue immediately from your last completed step and finish the task.",
    "Continue immediately from the exact point where your previous response was cut off, without repeating earlier sections.",
    (
        "Your previous response was cut off by an upstream content filter (`Response incomplete: content_filter`). "
        "Continue immediately from where you left off using concise, plain technical wording, and avoid quoting raw process/kill/token strings."
    ),
})


def is_auto_continue_prompt(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and (s in AUTO_CONTINUE_PROMPTS or s.startswith("[System Auto-Recovery]"))


def _assistant_has_pending_tools(message: dict) -> bool:
    content = message.get("content")
    return message.get("stopReason") == "toolUse" or (isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "toolCall" for block in content
    ))


def _is_forkable_message(message: object) -> bool:
    return isinstance(message, dict) and (message.get("role") == "user" or (
        message.get("role") == "assistant" and not _assistant_has_pending_tools(message)
    ))


def is_terminal_assistant_message(message: dict) -> bool:
    """没有文字的回复也能结束回合；仍有工具调用的消息除外。"""
    return (message.get("role") == "assistant" and not message.get("pixGuidedInterim")
            and message.get("stopReason") in ("stop", "error", "aborted")
            and not _assistant_has_pending_tools(message))


def apply_context_edits(entries: list[dict]) -> list[dict]:
    """按 pi-coding-agent SessionManager.projectContextEntry 语义应用 context_edit 墓碑与内容替换:
    - replacement 为 None 时整条移除 targetId 对应条目 (如 auto_retry 丢弃的半截错误流消息)
    - replacement 含 content 时替换目标 message 的 content
    """
    edits: dict[str, dict] = {}
    for ent in entries:
        if isinstance(ent, dict) and ent.get("type") == "context_edit":
            tid = ent.get("targetId")
            if tid:
                edits[str(tid)] = ent
    if not edits:
        return [e for e in entries if isinstance(e, dict) and e.get("type") != "context_edit"]
    out: list[dict] = []
    for ent in entries:
        if not isinstance(ent, dict) or ent.get("type") == "context_edit":
            continue
        eid = str(ent.get("id") or "")
        edit_ent = edits.get(eid) if eid else None
        if edit_ent is not None:
            repl = edit_ent.get("replacement", ...)
            if repl is None:
                continue
            if isinstance(repl, dict) and "content" in repl and ent.get("type") == "message":
                msg = dict(ent.get("message") or {})
                role = msg.get("role")
                rc = repl.get("content")
                if role in ("assistant", "toolResult") and isinstance(rc, str):
                    msg["content"] = [{"type": "text", "text": rc}]
                else:
                    msg["content"] = rc
                ent = {**ent, "message": msg}
        out.append(ent)
    return out


def _group_chain_ui_turn_roots(chain: list[dict]) -> list[dict]:
    """与 MainWindow._render_history 完全一致的回合聚合规则, 返回每个 UI Turn 的根 user entry 列表。"""
    _placeholder_done = "*(Turn completed after tool execution — expand work steps above to inspect details)*"
    turn_roots: list[dict] = []
    run: dict | None = None

    for ent in apply_context_edits(chain):
        etype = ent.get("type")
        if etype == "custom" and ent.get("customType") == "pix-turn-changes":
            data = ent.get("data") or {}
            if run is not None and (data.get("changeId") or data.get("changeIds")):
                run["checkpoint_complete"] = True
            continue
        if etype == "compaction":
            if run is None:
                run = {"root_entry": None, "final_texts": [], "checkpoint_complete": False}
            continue
        if etype != "message":
            continue
        msg = ent.get("message") or {}
        role = msg.get("role")
        if role == "system":
            continue
        if role == "user":
            utext, _ = _extract_entry_user_text_and_ts(ent)
            if run is not None:
                real_finals = [t for t in run["final_texts"] if t.strip() and t.strip() != _placeholder_done]
                auto_continue = is_auto_continue_prompt(utext)
                if auto_continue:
                    run["checkpoint_complete"] = False
                    run["assistant_finished"] = False
                    continue
                if not (real_finals or run.get("checkpoint_complete") or run.get("assistant_finished")):
                    run["checkpoint_complete"] = False
                    run["final_texts"] = []
                    continue
                if run.get("root_entry") is not None:
                    turn_roots.append(run["root_entry"])
            run = {"root_entry": ent, "final_texts": [], "checkpoint_complete": False}
        elif role == "assistant":
            if run is None:
                run = {"root_entry": None, "final_texts": [], "checkpoint_complete": False}
            run["assistant_finished"] = is_terminal_assistant_message(msg)
            raw_c = msg.get("content")
            txt = raw_c if isinstance(raw_c, str) else "".join(
                b.get("text", "") for b in raw_c if isinstance(b, dict) and b.get("type") == "text"
            )
            if txt.strip():
                run["final_texts"].append(txt.strip())

    if run is not None and run.get("root_entry") is not None:
        turn_roots.append(run["root_entry"])
    return turn_roots


def truncate_session_from_user_turn(
    file_path: str,
    user_turn_index: int = -1,
    target_entry_id: str | None = None,
    target_ts: float | None = None,
    target_text: str | None = None,
) -> bool:
    """将会话 .jsonl 文件回滚到指定用户消息节点之前, 丢弃该节点及之后的全部历史记录。
    
    匹配优先级:
    1. target_entry_id (session tree 节点 ID, 100% 精确)
    2. 活跃分支上同时满足 target_text 与 target_ts (误差 < 5s) 的用户节点
    3. 活跃分支上时间戳最接近 target_ts (误差 < 2s) 的用户节点
    4. 与 _render_history 同构聚合后的第 user_turn_index 个 UI Turn 根节点 (彻底消除 steer 追问导致的错位)
    5. 线性第 user_turn_index 条用户消息回退
    """
    p = Path(file_path)
    if not p.is_file():
        return False
    try:
        raw_lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False

    parsed_entries: list[tuple[int, dict]] = []
    all_entries: list[dict] = []
    by_id: dict[str, dict] = {}
    for idx, ln in enumerate(raw_lines):
        s = ln.strip()
        if not s:
            continue
        try:
            entry = json.loads(s)
            parsed_entries.append((idx, entry))
            all_entries.append(entry)
            eid = entry.get("id")
            if eid:
                by_id[str(eid)] = entry
        except Exception:
            pass

    active_chain = _build_active_chain(all_entries, by_id)
    active_user_entries = [
        e for e in active_chain
        if e.get("type") == "message" and (e.get("message") or {}).get("role") == "user"
    ]

    clean_target_text = ""
    if target_text and target_text.strip():
        clean_target_text = target_text.strip()
        try:
            from ui.chat_view import clean_user_display_text, _split_user_images_and_text
            clean_target_text = clean_user_display_text(clean_target_text)
            clean_target_text, _ = _split_user_images_and_text(clean_target_text, None)
            clean_target_text = clean_target_text.strip()
        except Exception:
            pass

    # 1. 优先通过 target_entry_id 精确命中
    target_entry: dict | None = None
    if target_entry_id:
        target_entry = by_id.get(str(target_entry_id))

    # 2. 在活跃分支上结合 target_ts + target_text 精确定位
    if target_entry is None and active_user_entries:
        if clean_target_text and target_ts is not None and target_ts > 0:
            best_diff = 999999.0
            for e in reversed(active_user_entries):
                txt, m_sec = _extract_entry_user_text_and_ts(e)
                if txt == clean_target_text and m_sec > 0:
                    diff = abs(m_sec - target_ts)
                    if diff < 5.0 and diff < best_diff:
                        best_diff = diff
                        target_entry = e
        if target_entry is None and target_ts is not None and target_ts > 0:
            best_diff = 999999.0
            for e in reversed(active_user_entries):
                _, m_sec = _extract_entry_user_text_and_ts(e)
                if m_sec > 0:
                    diff = abs(m_sec - target_ts)
                    if diff < 2.0 and diff < best_diff:
                        best_diff = diff
                        target_entry = e

    # 3. 通过同构 UI Turn 聚合索引 + 文本校验定位
    if target_entry is None and user_turn_index >= 0 and active_chain:
        ui_roots = _group_chain_ui_turn_roots(active_chain)
        if 0 <= user_turn_index < len(ui_roots):
            cand = ui_roots[user_turn_index]
            if not clean_target_text:
                target_entry = cand
            else:
                cand_txt, _ = _extract_entry_user_text_and_ts(cand)
                if cand_txt == clean_target_text:
                    target_entry = cand

    # 4. 若提供了 clean_target_text 但仍未命中, 在活跃分支中反向查找文本匹配项
    if target_entry is None and clean_target_text and active_user_entries:
        for e in reversed(active_user_entries):
            txt, _ = _extract_entry_user_text_and_ts(e)
            if txt == clean_target_text:
                target_entry = e
                break

    # 5. 若找到目标树节点且文件具备 id/parentId 树结构, 按 parentId 链路严格保留祖先节点
    if target_entry is not None and target_entry.get("id") and len(by_id) >= len(active_chain) // 2:
        _save_session_backup(p, raw_lines)
        target_parent_id = target_entry.get("parentId")
        if target_parent_id and str(target_parent_id) in by_id:
            branch_ids: set[str] = set()
            cur_id: str | None = str(target_parent_id)
            while cur_id and cur_id in by_id:
                branch_ids.add(cur_id)
                pid = by_id[cur_id].get("parentId")
                cur_id = str(pid) if pid else None

            kept_lines: list[str] = []
            for ln in raw_lines:
                s = ln.strip()
                if not s:
                    continue
                try:
                    entry = json.loads(s)
                    if entry.get("type") == "session" or str(entry.get("id")) in branch_ids:
                        kept_lines.append(ln)
                except Exception:
                    kept_lines.append(ln)
        else:
            # 目标是首个根节点提问: 保留文件头部 session 与前置 session_info 元数据行
            target_id_str = str(target_entry.get("id"))
            kept_lines = []
            for ln in raw_lines:
                s = ln.strip()
                if not s:
                    continue
                try:
                    entry = json.loads(s)
                    if str(entry.get("id")) == target_id_str:
                        break
                    if entry.get("type") in ("session", "session_info"):
                        kept_lines.append(ln)
                except Exception:
                    pass

        try:
            p.write_text("\n".join(kept_lines) + ("\n" if kept_lines else ""), encoding="utf-8")
            if _MEM_CACHE is not None:
                _MEM_CACHE.pop(str(p), None)
            cache_key = os.path.normcase(os.path.normpath(str(p)))
            _FULL_MSGS_CACHE.pop(cache_key, None)
            return True
        except OSError:
            return False

    # 6. 无 id/parentId 的纯线性文件回退逻辑:
    #    若调用方传入了明确的 target_entry_id 或 clean_target_text 但文件中未找到匹配项
    #    (例如进程断开时发送失败的临时气泡尚未写入 .jsonl), 严禁按 user_turn_index 盲目截断已有磁盘历史!
    if target_entry is None and (target_entry_id or clean_target_text or len(by_id) >= max(1, len(active_chain) // 2)):
        return False
    if user_turn_index < 0 and target_entry is None:
        return False

    _save_session_backup(p, raw_lines)
    kept_lines = []
    seen_user_turns = 0
    for ln in raw_lines:
        s = ln.strip()
        if not s:
            continue
        try:
            entry = json.loads(s)
        except json.JSONDecodeError:
            kept_lines.append(ln)
            continue
        if target_entry is not None and entry == target_entry:
            break
        if target_entry is None and entry.get("type") == "message":
            msg = entry.get("message") or {}
            if msg.get("role") == "user":
                if seen_user_turns >= user_turn_index:
                    break
                seen_user_turns += 1
        kept_lines.append(ln)

    try:
        p.write_text("\n".join(kept_lines) + ("\n" if kept_lines else ""), encoding="utf-8")
        if _MEM_CACHE is not None:
            _MEM_CACHE.pop(str(p), None)
        cache_key = os.path.normcase(os.path.normpath(str(p)))
        _FULL_MSGS_CACHE.pop(cache_key, None)
        return True
    except OSError:
        return False


_FULL_MSGS_CACHE: dict[str, tuple[int, int, list[dict]]] = {}


def load_full_session_messages(file_path: str) -> list[dict]:
    """从会话 .jsonl 文件直接重建完整的 root->leaf 消息历史 (穿越 compaction 节点, 绝不因上下文压缩而丢失早期历史或截断回合耗时)。"""
    p = Path(file_path)
    if not p.is_file():
        return []
    try:
        st = p.stat()
        cache_key = os.path.normcase(os.path.normpath(str(p)))
        cached = _FULL_MSGS_CACHE.get(cache_key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
    except OSError:
        return []
    entries: list[dict] = []
    by_id: dict[str, dict] = {}
    try:
        with open(p, "r", encoding="utf-8") as fh:
            for raw_ln in fh:
                s = raw_ln.strip()
                if not s:
                    continue
                if len(s) > 32768:
                    s = _strip_large_data_fast(s, only_non_image=True)
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict) or obj.get("type") == "session":
                    continue
                entries.append(obj)
                eid = obj.get("id")
                if eid:
                    by_id[str(eid)] = obj
    except OSError:
        return []

    if not entries:
        return []

    messages = _project_journal_messages(_build_active_chain(entries, by_id))
    _ensure_stable_entry_ids(messages)
    if len(_FULL_MSGS_CACHE) >= 16:
        _FULL_MSGS_CACHE.pop(next(iter(_FULL_MSGS_CACHE)), None)
    _FULL_MSGS_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, messages)
    return messages


def _project_journal_messages(
    chain: list[dict], *, page_ids: bool = False, forkable: bool = False,
) -> list[dict]:
    messages: list[dict] = []
    provider = model = thinking_level = ""
    # A later edit may hide a tool call from the display, but the fork ends
    # before that edit and must not leave the original call without a result.
    forkable_ids = {str(ent["id"]) for ent in chain if ent.get("id") and ent.get("type") == "message"
                    and _is_forkable_message(ent.get("message"))} if forkable else set()
    chain = apply_context_edits(chain)
    timing = {row['data'].get('id'): row['data'] for row in chain
              if row.get('type') == 'custom' and row.get('customType') == 'pix-compaction-time'
              and isinstance(row.get('data'), dict) and isinstance(row['data'].get('id'), str)}
    # Older journals have no reason. Only split outside an active user/tool sequence.
    in_turn = False
    for ent in chain:
        etype = ent.get("type")
        if etype == "model_change":
            provider = str(ent.get("provider") or "")
            model = str(ent.get("modelId") or ent.get("model") or "")
            continue
        if etype == "thinking_level_change":
            thinking_level = str(ent.get("thinkingLevel") or "")
            continue
        first = len(messages)
        if etype == "message":
            msg = ent.get("message")
            if isinstance(msg, dict):
                # 将 session tree 中的 entry_id 附带在 message 内部, 供 UI 精准关联回滚检查点
                msg_dict = dict(msg)
                if msg.get('role') == 'user':
                    in_turn = True
                elif msg.get('role') == 'assistant':
                    in_turn = not (is_terminal_assistant_message(msg) or (
                        not msg.get('stopReason') and not _assistant_has_pending_tools(msg)
                        and _text_of(msg.get('content')).strip()))
                eid = ent.get("id")
                if eid and (page_ids or "entry_id" not in msg_dict):
                    msg_dict["entry_id"] = str(eid)
                if (msg_dict.get("role") == "assistant"
                        and (not msg_dict.get("provider") or not provider or msg_dict["provider"] == provider)
                        and (not msg_dict.get("model") or not model or msg_dict["model"] == model)):
                    for key, value in (("provider", provider), ("model", model), ("thinkingLevel", thinking_level)):
                        if value and not msg_dict.get(key):
                            msg_dict[key] = value
                messages.append(msg_dict)
        elif etype == "custom" and ent.get("customType") == "pix-turn-changes":
            data = ent.get("data") or {}
            change_id = data.get("changeId")
            if change_id:
                messages.append({"role": "pix_turn_changes", "change_id": str(change_id)})
            elif isinstance(data.get("changeIds"), list):
                for cid in data["changeIds"]:
                    if cid:
                        messages.append({"role": "pix_turn_changes", "change_id": str(cid)})
        elif etype == "custom" and ent.get("customType") == "pix-advisor-usage":
            data = ent.get("data") if isinstance(ent.get("data"), dict) else {}
            try:
                tokens = int(data.get("tokens") or 0)
            except (TypeError, ValueError, OverflowError):
                tokens = 0
            if tokens > 0:
                details = {}
                for field in ("input", "output", "cacheRead", "cacheWrite", "cost"):
                    value = data.get(field)
                    if type(value) in (int, float) and 0 <= value <= 2**53 - 1 and math.isfinite(value):
                        details[field] = value
                messages.append({
                    "role": "advisor_usage",
                    "tokens": tokens,
                    "model": str(data.get("model") or ""),
                    "timestamp": ent.get("timestamp"),
                    **details,
                })
        elif etype == "custom" and ent.get("customType") == "pix-advisor-adopted":
            data = ent.get("data") or {}
            text = str(data.get("text") or "").strip()
            if text:
                step_payload = {"pix_step": "advisor", "title": "已采纳 · 顾问介入",
                                "body": text, "ok": True}
                messages.append({
                    "role": "assistant",
                    "stopReason": "toolUse",
                    "timestamp": ent.get("timestamp"),
                    "content": [{
                        "type": "thinking",
                        "thinking": json.dumps(step_payload, ensure_ascii=False),
                        "pre_parsed_step": step_payload,
                    }],
                })
        elif etype == "custom" and ent.get("customType") == "pix-advisor":
            data = ent.get("data") if isinstance(ent.get("data"), dict) else {}
            text = str(data.get("text") or "").strip()
            guided = data.get("guided")
            quiet = data.get("quiet") is True
            # Quiet reviews omit the advice card, but may still advance the shared plan.
            if (text and not quiet) or isinstance(guided, dict):
                messages.append({
                    "role": "advisor_intervention",
                    "text": "" if quiet else text,
                    "kind": str(data.get("kind") or ""),
                    "model": str(data.get("model") or "").strip(),
                    "timestamp": ent.get("timestamp"),
                    **({"guided": guided} if isinstance(guided, dict) else {}),
                })
        elif etype == "compaction":
            summary = str(ent.get("summary") or "Context compacted.").strip()
            tb = ent.get("tokensBefore")
            ta = ent.get("tokensAfter") or ent.get("estimatedTokensAfter")
            if not ta:
                fk_id = str(ent.get("firstKeptEntryId") or "")
                kept_chars = len(summary) + 48000  # summary + base system prompt (~12k tok)
                if fk_id:
                    in_kept = False
                    for prev_ent in chain:
                        if prev_ent is ent:
                            break
                        if str(prev_ent.get("id") or "") == fk_id:
                            in_kept = True
                        if in_kept and prev_ent.get("type") == "message":
                            kept_chars += len(json.dumps(prev_ent.get("message") or {}, ensure_ascii=False))
                ta = max(1, kept_chars // 4)
            if tb and ta:
                title = f"Context compacted ({int(tb):,} → {int(ta):,} tok)"
            elif tb:
                title = f"Context compacted ({int(tb):,} tok)"
            else:
                title = "Context compacted"
            step_payload = {
                "pix_step": "compaction",
                "title": title,
                "body": summary,
                "ok": True,
            }
            stamp = timing.get(ent.get('id'), {})
            manual = stamp.get('manual', not in_turn) is True
            duration = stamp.get('elapsedMs')
            messages.append({
                "role": "assistant",
                "stopReason": "toolUse",
                "standalone_compaction": manual,
                "compaction_elapsed_ms": duration if type(duration) is int and duration >= 0 else None,
                "compacted_tokens_after": int(ta) if isinstance(ta, (int, float)) and ta > 0 else 0,
                "content": [
                    {
                        "type": "thinking",
                        "thinking": json.dumps(step_payload, ensure_ascii=False),
                        "pre_parsed_step": step_payload,
                    }
                ],
            })
        for idx in range(first, len(messages)):
            row = messages[idx]
            if "timestamp" in ent:
                row["entry_timestamp"] = ent["timestamp"]
            if page_ids:
                # Use the journal ID, never any nested/serialized message ID. One
                # custom entry may project multiple rows; its row index is local.
                eid = ent.get("id")
                row.pop("checkpoint", None)
                row.pop("checkpoint_id", None)
                if etype == "message" and eid:
                    if str(eid) in forkable_ids and _is_forkable_message(row):
                        row["checkpoint_id"] = str(eid)
                else:
                    key = str(eid) if eid else f"byte:{ent['_journal_offset']}"
                    row["entry_id"] = f"synthetic:{key}#{idx - first}"
    return messages


def _ensure_stable_entry_ids(messages: list[dict]) -> None:
    last_real = ""
    for idx, msg in enumerate(messages):
        eid = msg.get("entry_id")
        if isinstance(eid, str) and eid:
            last_real = eid
            continue
        base = last_real or "start"
        msg["entry_id"] = f"synthetic:{base}#{idx}"
        last_real = msg["entry_id"]


_HISTORY_TAIL_BYTES = 2 * 1024 * 1024


def _parse_journal_line(raw: bytes, *, for_display: bool = True) -> dict | None:
    if not raw.endswith(b"\n"):
        return None
    try:
        line = raw.decode("utf-8").strip()
        if for_display and len(line) > 32768:
            line = _strip_large_data_fast(line, only_non_image=True)
        entry = json.loads(line)
    except (UnicodeError, ValueError, RecursionError):
        return None
    return entry if isinstance(entry, dict) else None


def _read_journal(stream: BinaryIO, *, for_display: bool = True) -> tuple[dict | None, list[dict]]:
    stream.seek(0)
    header = _parse_journal_line(stream.readline(), for_display=False)
    if header is not None and header.get("type") != "session":
        stream.seek(0)  # Older imported transcripts may not have a Pi header.
        header = None
    offset = stream.tell()
    entries = []
    for raw in stream:
        entry = _parse_journal_line(raw, for_display=for_display)
        if entry is not None and entry.get("type") != "session":
            if for_display:
                entry["_journal_offset"] = offset
            entries.append(entry)
        offset += len(raw)
    return header, entries


def _read_journal_tail(stream: BinaryIO, size: int) -> list[dict]:
    """Read a bounded suffix with neither a chopped leading line nor an uncommitted final one."""
    offset = max(0, size - _HISTORY_TAIL_BYTES)
    stream.seek(max(0, offset - 1))
    previous = stream.read(1) if offset else b"\n"
    raw = stream.read(size - offset)
    if previous != b"\n":
        drop = raw.find(b"\n") + 1
        if not drop:
            return []
        offset += drop
        raw = raw[drop:]
    entries = []
    for line in raw.split(b"\n")[:-1]:
        entry = _parse_journal_line(line + b"\n")
        if entry is not None and entry.get("type") != "session":
            entry["_journal_offset"] = offset
            entries.append(entry)
        offset += len(line) + 1
    return entries


def _walk_journal_chain(entries: list[dict]) -> tuple[list[dict], str]:
    """Follow the last Pi entry, never promote nearby sibling rows onto that branch."""
    if not any("parentId" in entry for entry in entries):
        return entries, "linear"
    by_id = {}
    for index, entry in enumerate(entries):
        if eid := entry.get("id"):
            key = str(eid)
            if key in by_id:
                return [], "invalid"
            by_id[key] = index
    leaf = entries[-1].get("id")
    if not leaf:
        return [], "invalid"
    chain = []
    index = len(entries) - 1
    while True:
        entry = entries[index]
        chain.append(entry)
        parent = entry.get("parentId")
        if not parent:
            return chain[::-1], "root"
        previous = by_id.get(str(parent))
        if previous is None:
            return chain[::-1], "missing"
        if previous >= index:
            return [], "invalid"
        index = previous


def _slice_journal_page(
    messages: list[dict], limit: int, before: str, *, prefix_missing: bool = False,
) -> dict[str, Any] | None:
    """Round to complete turns. One indivisible turn may exceed the requested row limit."""
    starts = [0]
    # The suffix itself might begin with the tail of a turn. Require positive
    # evidence that that turn ended before treating another user row as a cut.
    saw_user, completed = prefix_missing, False
    for idx, row in enumerate(messages):
        role = row.get("role")
        if role == "user":
            steering = (row.get("steering") is True or is_auto_continue_prompt(_text_of(row.get("content")))
                        or (saw_user and not completed))
            if steering:
                row["steering"] = True
            elif idx:
                starts.append(idx)
            saw_user, completed = True, False
        elif role == "assistant":
            # Old journals don't always store stopReason. Plain final text is
            # sufficient evidence, but assistant tool calls are still in flight.
            completed = completed or is_terminal_assistant_message(row) or (
                not _assistant_has_pending_tools(row) and bool(_text_of(row.get("content")).strip())
            )
    end = len(messages)
    invalid_cursor = False
    if before:
        anchor = next((i for i, row in enumerate(messages) if row.get("entry_id") == before), None)
        if anchor is None:
            if prefix_missing:
                return None
            end, invalid_cursor = 0, True
        else:
            end = max(s for s in starts if s <= anchor)
    start = end
    for boundary in reversed(starts):
        if boundary >= end:
            continue
        if prefix_missing and boundary == 0:
            break  # The first suffix segment may be only the end of an older turn.
        if start != end and end - boundary > limit:
            break
        start = boundary
    if prefix_missing and start == end:
        return None  # No proven turn boundary before the requested anchor.
    page = messages[start:end]
    has_more = bool(page and start > 0)
    result = {"messages": page, "has_more": has_more, "next_before": page[0]["entry_id"] if has_more else "",
              "total": None if prefix_missing else len(messages), "offset": None if prefix_missing else start}
    if invalid_cursor:
        result["invalid_cursor"] = True
    return result


def _journal_revision(st: os.stat_result) -> str:
    return f"{st.st_dev:x}:{st.st_ino:x}:{st.st_size:x}:{st.st_mtime_ns:x}:{st.st_ctime_ns:x}"


def load_session_messages_page(file_path: str, limit: int = 120, before: str = "") -> dict[str, Any]:
    """Latest/earlier journal rows, in order, with a cursor for the preceding whole turns.

    `total` and absolute `offset` are None when only a verified suffix is needed.
    A cursor from a discarded branch or rewritten history returns an empty page.
    A journal that cannot be read consistently raises instead of looking empty.
    """
    page_limit = max(1, min(400, int(limit)))
    path = Path(file_path)
    failure: OSError | ValueError = OSError("Session journal changed while reading history")
    for attempt in range(2):
        try:
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                revision = _journal_revision(stat)
                page = None
                if not attempt and stat.st_size > _HISTORY_TAIL_BYTES:
                    entries = _read_journal_tail(stream, stat.st_size)
                    chain, state = _walk_journal_chain(entries)
                    # A parent missing at the very first physical row can be outside the
                    # suffix. A jump over other rows or a compaction needs the full journal.
                    prefix_missing = state == "missing" and chain[0] is entries[0]
                    if state == "root" or (prefix_missing and not any(
                        ent.get("type") == "compaction" for ent in chain
                    )):
                        stream.seek(0)
                        header = _parse_journal_line(stream.readline(16384), for_display=False)
                        if header and header.get("type") == "session" and header.get("id"):
                            rows = _project_journal_messages(chain, page_ids=True, forkable=True)
                            page = _slice_journal_page(rows, page_limit, before, prefix_missing=prefix_missing)
                if page is None:
                    header, entries = _read_journal(stream)
                    chain, state = _walk_journal_chain(entries)
                    if state in ("missing", "invalid"):
                        raise ValueError("Session journal has an invalid active chain")
                    rows = _project_journal_messages(chain, page_ids=True, forkable=bool(
                        state == "root" and header and header.get("id")
                    ))
                    page = _slice_journal_page(rows, page_limit, before)
                # Don't mix a suffix and anchors from across an atomic rewrite or a
                # concurrent append; retry through the full reader if the file changed.
                if page is not None and _journal_revision(path.stat()) == revision:
                    return {**page, "revision": revision}
                failure = OSError("Session journal changed while reading history")
        except (OSError, ValueError) as exc:
            failure = exc
    raise failure


def find_session_by_id(session_id: str) -> dict | None:
    """根据 session UUID 或文件路径查找会话元数据 (供 pix://thread/<id> 跨对话跳转与引用)。"""
    sid = (session_id or "").strip()
    if not sid:
        return None
    by_proj, pl, arch = list_all_grouped(limit_per_group=500, include_archived=True)
    all_items = list(pl) + list(arch)
    for lst in by_proj.values():
        all_items.extend(lst)
    for it in all_items:
        if it.get("id") == sid or Path(it.get("file", "")).stem.endswith(f"_{sid}") or _norm(it.get("file", "")) == _norm(sid):
            return it
    return None


def export_session_markdown(file_path: str) -> str:
    """将会话 .jsonl 导出为干净的 Markdown 文本 (供 Copy as Markdown 使用)。"""
    p = Path(file_path)
    if not p.is_file():
        return ""
    title = config_store.get_session_name(file_path) or _probe_name(p) or p.stem
    hdr = _read_header(p) or {}
    sid = hdr.get("id") or ""
    cwd = hdr.get("cwd") or ""
    lines = [f"# {title}", ""]
    if sid:
        lines.append(f"- **Deeplink**: `pix://thread/{sid}`")
    if cwd:
        lines.append(f"- **Working Directory**: `{cwd}`")
    lines.append(f"- **Session File**: `{file_path}`")
    lines.append("")
    for msg in load_full_session_messages(str(p)):
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        txt = _text_of(msg.get("content")).strip()
        if not txt or (role == "user" and is_auto_continue_prompt(txt)):
            continue
        role_hdr = "## User" if role == "user" else "## Assistant"
        lines.append(role_hdr)
        lines.append("")
        lines.append(txt)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def fork_session_file(file_path: str) -> tuple[str, str] | None:
    """克隆指定会话 .jsonl 为同工程下的新分支会话 (Fork), 返回 (new_file_path, new_title) 或 None。"""
    import uuid
    from datetime import datetime, timezone
    src = Path(file_path)
    if not src.is_file():
        return None
    try:
        raw_lines = src.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if not raw_lines:
        return None
    try:
        hdr = json.loads(raw_lines[0])
    except json.JSONDecodeError:
        return None
    if hdr.get("type") != "session":
        return None
    new_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    file_ts = now_iso.replace(":", "-").replace(".", "-")
    hdr["id"] = new_id
    hdr["timestamp"] = now_iso
    dst = src.parent / f"{file_ts}_{new_id}.jsonl"
    out_lines = [json.dumps(hdr, ensure_ascii=False)] + raw_lines[1:]
    old_title = config_store.get_session_name(file_path) or _probe_name(src) or "Chat"
    new_title = f"{old_title} (Fork)"
    try:
        dst.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        config_store.set_session_name(str(dst), new_title)
        return str(dst), new_title
    except OSError:
        return None


_DRAFT_ATTACHMENT_HEADER = re.compile(
    r"\n\n(?:附件文件:|Attached files:)\r?\n(?=\[Attached |\[Video Attachment:|[ \t]*-[ \t]+`)",
)
_DRAFT_ATTACHMENT_PATH = re.compile(r"`((?:[A-Za-z]:[/\\]|/|\\\\)[^`\r\n]+)`")
_DRAFT_ATTACHMENT_LINE = re.compile(r"^(?:\[Attached |\[Video Attachment:|[ \t]*-[ \t]+`)", re.MULTILINE)
_DRAFT_SKILL = re.compile(r'<skill\s+name="([\w.-]+)"[^>]*>.*?</skill>\s*', re.DOTALL)
_DRAFT_IMAGE_NOTE = re.compile(r"(?:\r?\n)*\[Image: original \d+x\d+, displayed at \d+x\d+\.[^\]\n]*\]")
_DRAFT_IMAGE_MIMES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif", "image/bmp"}


def _checkpoint_user_draft(entry: dict) -> tuple[str, list[str], list[dict[str, str]]]:
    import base64
    import ntpath

    message = entry["message"]
    content = message.get("content")
    text = _text_of(content)
    text = re.split(r"\n(?:\n)?---\n### Referenced Thread \(", text, maxsplit=1)[0]
    parts = _DRAFT_ATTACHMENT_HEADER.split(text, maxsplit=1)
    text = parts[0]
    paths = []
    if len(parts) > 1:
        for line in parts[1].splitlines():
            if _DRAFT_ATTACHMENT_LINE.match(line):
                paths.extend(_DRAFT_ATTACHMENT_PATH.findall(line))
    for metadata in (entry.get("attachments"), message.get("attachments")):
        if isinstance(metadata, list):
            paths.extend(item.get("path") if isinstance(item, dict) else item for item in metadata)
    attachments = []
    seen = set()
    for path in paths:
        if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path:
            continue
        norm = ntpath.normcase(ntpath.normpath(path)) if ntpath.splitdrive(path)[0] else os.path.normpath(path)
        if norm not in seen:
            seen.add(norm)
            attachments.append(path)
            if len(attachments) == 12:
                break

    skills = _DRAFT_SKILL.findall(text)
    text = _DRAFT_IMAGE_NOTE.sub("", _DRAFT_SKILL.sub("", text)).strip()
    prefix = [f"/skill:{name}" for name in dict.fromkeys(skills) if f"/skill:{name}" not in text]
    if prefix:
        text = " ".join([*prefix, text]).strip()

    images: list[dict[str, str]] = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict) or block.get("type") != "image":
            continue
        mime, data = block.get("mimeType"), block.get("data")
        if not isinstance(mime, str) or mime not in _DRAFT_IMAGE_MIMES or not isinstance(data, str):
            continue
        if not 0 < len(data) <= 20 * 1024 * 1024:
            continue
        try:
            base64.b64decode(data, validate=True)
        except ValueError:
            continue
        images.append({"data": data, "mimeType": mime})
        if len(images) == 6:
            break
    if (attachments or images) and text in ("（见附件）", "(see attachments)"):
        text = ""
    return text, attachments, images


def fork_session_file_at(file_path: str, entry_id: str) -> dict[str, Any]:
    """Fork the active Pi branch through an assistant, or before a user (draft returned)."""
    import tempfile
    import uuid
    from datetime import datetime, timezone

    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError("A checkpoint entry ID is required")
    src = Path(file_path)
    try:
        with src.open("rb") as stream:
            revision = _journal_revision(os.fstat(stream.fileno()))
            header, entries = _read_journal(stream, for_display=False)
        if _journal_revision(src.stat()) != revision:
            raise ValueError("Session changed while reading the checkpoint")
    except OSError as exc:
        raise ValueError("Could not read the source session") from exc

    chain, state = _walk_journal_chain(entries)
    if not header or not header.get("id") or state != "root":
        raise ValueError("The source is not a complete Pi journal")
    target = next((entry for entry in apply_context_edits(chain) if str(entry.get("id") or "") == entry_id), None)
    if target is None or target.get("type") != "message":
        raise ValueError("Checkpoint is not an active message")
    message = target.get("message")
    cut = next(i for i, entry in enumerate(chain) if str(entry.get("id") or "") == entry_id)
    if not _is_forkable_message(message) or not _is_forkable_message(chain[cut].get("message")):
        raise ValueError("Checkpoint must be a user message or an assistant with no pending tool calls")
    role = message["role"]
    # Keep the actual branch at the checkpoint (including edits already made
    # by then), not retroactive edits appended after the cut. The draft, unlike
    # replay history, reflects the currently visible user message.
    body = chain[:cut + (1 if role == "assistant" else 0)]
    text, attachments, images = _checkpoint_user_draft(target) if role == "user" else ("", [], [])

    session_id = str(uuid.uuid4())
    timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    dst = src.with_name(f"{timestamp.replace(':', '-').replace('.', '-')}_{session_id}.jsonl")
    fork_header = {**header, "id": session_id, "timestamp": timestamp, "parentSession": str(src.resolve())}
    old_title = (config_store.get_session_name(file_path) or next(
        (str(entry["name"]) for entry in reversed(chain) if entry.get("type") == "session_info" and entry.get("name")),
        "Chat",
    ))
    title = f"{old_title.removesuffix(' (Fork)')} (Fork)"
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                         dir=src.parent, prefix=".checkpoint-", suffix=".tmp") as stream:
            temp_path = Path(stream.name)
            for entry in (fork_header, *body):
                stream.write(json.dumps(entry, ensure_ascii=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if _journal_revision(src.stat()) != revision:
            raise ValueError("Session changed while creating the fork")
        os.replace(temp_path, dst)
    except OSError as exc:
        raise ValueError("Could not write the checkpoint fork") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    # The fork remains usable if the optional Pix title mapping can't be saved.
    try:
        config_store.set_session_name(str(dst), title)
    except OSError:
        pass
    return {"file": str(dst), "title": title, "text": text, "attachments": attachments, "images": images,
            "entry_id": entry_id, "role": role, "id": session_id}


def build_thread_reference_context(session_id: str, max_turns: int = 8) -> str:
    """根据会话 ID 构建跨对话引用摘要上下文 (当用户在输入框粘贴 pix://thread/<id> 时自动注入)。"""
    info = find_session_by_id(session_id)
    if not info:
        return ""
    fp = Path(info["file"])
    if not fp.is_file():
        return ""
    turns: list[str] = []
    try:
        for msg in load_full_session_messages(str(fp)):
            role = msg.get("role")
            if role not in ("user", "assistant"):
                continue
            txt = _text_of(msg.get("content")).strip()
            if not txt or (role == "user" and is_auto_continue_prompt(txt)):
                continue
            if role == "user":
                for _ref_mk in ("\n\n---\n### Referenced Thread (", "\n---\n### Referenced Thread ("):
                    if _ref_mk in txt:
                        txt = txt.split(_ref_mk, 1)[0].strip()
                txt = re.sub(r"\n\n(?:附件文件:|Attached files:)\n(?:\[Attached |-\s+`)[\s\S]*$", "", txt).strip()
                if not txt:
                    continue
            short_txt = txt if len(txt) <= 600 else (txt[:600] + " …")
            turns.append(f"  - **{'User' if role == 'user' else 'Assistant'}**: {short_txt}")
    except Exception:
        pass
    recent = "\n".join(turns[-max_turns * 2 :]) if turns else "  (empty)"
    title = info.get("name") or info.get("preview") or info["id"]
    return (
        f"### Referenced Thread (`pix://thread/{info['id']}`)\n"
        f"- **Title**: {title}\n"
        f"- **Working Directory**: `{info.get('cwd') or ''}`\n"
        f"- **Session JSONL File** (use `read` tool on this file if you need full details): `{info['file']}`\n"
        f"- **Recent Excerpt**:\n{recent}"
    )


def move_session_to_project(file_path: str, target_project_path: str) -> str | None:
    """将指定 `.jsonl` 会话文件移动到目标工程 (或无工程通用区 `PROJECTLESS_KEY` / `""`):
    1. 更新首行 session header 中的 `"cwd"` 字段为目标工程主目录 (或 `get_projectless_dir()`)
    2. 将 `.jsonl` 文件迁移到对应的 `--<encoded_cwd>--` 会话子目录下
    3. 同步迁移 `config.json` 中的会话自定义名称、置顶、归档、未读与草稿映射, 返回新文件绝对路径。
    """
    global _MEM_CACHE
    src_p = Path(file_path)
    if not src_p.is_file():
        return None

    if config_store.is_projectless(target_project_path):
        new_cwd = str(config_store.get_projectless_dir())
    else:
        new_cwd = config_store.get_project_main_folder(target_project_path) or str(Path(target_project_path).resolve())

    try:
        raw_lines = src_p.read_text(encoding="utf-8").splitlines()
        if not raw_lines:
            return None
        hdr = json.loads(raw_lines[0])
        if not isinstance(hdr, dict) or hdr.get("type") != "session":
            return None
        hdr["cwd"] = new_cwd
        raw_lines[0] = json.dumps(hdr, ensure_ascii=False)

        import codex_migrator
        dir_name = codex_migrator.encode_pi_session_dir_name(new_cwd)
        dst_dir = _sessions_root() / dir_name
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst_p = dst_dir / src_p.name

        orig_mtime = src_p.stat().st_mtime
        dst_p.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
        try:
            os.utime(dst_p, (orig_mtime, orig_mtime))
        except OSError:
            pass
        if os.path.normcase(os.path.normpath(str(src_p))) != os.path.normcase(os.path.normpath(str(dst_p))):
            src_p.unlink(missing_ok=True)
    except Exception:
        return None

    old_str = str(src_p)
    new_str = str(dst_p)
    old_norm = os.path.normcase(os.path.normpath(old_str))

    # 同步迁移 config.json 中的关联元数据 (session_names, pinned_sessions, archived_sessions, unread_sessions)
    cfg = config_store.load_pix_config()
    changed_cfg = False
    for name_key in ("session_names", "session_auto_titles", "advisorSessions"):
        s_names = cfg.get(name_key)
        if isinstance(s_names, dict):
            matched_val = None
            for k in list(s_names.keys()):
                if os.path.normcase(os.path.normpath(k)) == old_norm:
                    matched_val = s_names.pop(k)
                    changed_cfg = True
            if matched_val:
                key = os.path.normcase(os.path.abspath(new_str)) if name_key == 'advisorSessions' else new_str
                s_names[key] = matched_val

    for list_key in ("pinned_sessions", "favorite_sessions", "archived_sessions", "unread_sessions"):
        lst = cfg.get(list_key)
        if isinstance(lst, list):
            new_lst = []
            replaced = False
            for item in lst:
                if os.path.normcase(os.path.normpath(str(item))) == old_norm:
                    if not replaced:
                        new_lst.append(new_str)
                        replaced = True
                    changed_cfg = True
                else:
                    new_lst.append(item)
            if changed_cfg:
                cfg[list_key] = new_lst

    if changed_cfg:
        config_store.save_pix_config(cfg)

    cache = _load_cache()
    cache.pop(old_str, None)
    cache.pop(new_str, None)
    _FULL_MSGS_CACHE.pop(old_norm, None)
    _save_cache()
    return new_str


def _resolve_synthesized_cwd(cwd: str) -> str:
    if not cwd or config_store.is_projectless(cwd) or config_store.is_virtual_project(cwd):
        clean_cwd = str(config_store.get_projectless_dir())
    else:
        clean_cwd = config_store.get_project_main_folder(cwd) or _clean_cwd(cwd)
    return clean_cwd or str(config_store.get_projectless_dir())


def _manager_session_dir(cwd: str) -> Path:
    # Match Pi's cwd directory encoding without depending on the Qt app's Codex migrator.
    cwd = _clean_cwd(cwd)
    try:
        if Path(cwd).exists():
            cwd = str(Path(cwd).resolve())
    except OSError:
        pass
    safe = re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", cwd))
    return _sessions_root() / f"--{safe}--"


def find_daily_manager_session(
    cwd: str,
    day_key: str = "",
    superagent_owner: str = "",
) -> str | None:
    """查找指定工程下当天 (按自然日 YYYY-MM-DD) 已存在的 Manager 汇总对话 JSONL 文件。"""
    from datetime import datetime

    clean_cwd = _resolve_synthesized_cwd(cwd)
    eff_day = (day_key or datetime.now().strftime("%Y-%m-%d")).strip()
    try:
        dst_dir = _manager_session_dir(clean_cwd)
        if not dst_dir.is_dir():
            return None
        deleted_file_norms, deleted_tids = config_store.get_deleted_sessions()
        owners = config_store.get_superagent_session_owners()
        want_owner_norm = _norm(superagent_owner) if (superagent_owner and not config_store.is_virtual_project(superagent_owner)) else (superagent_owner or "")

        candidates = sorted(dst_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for f in candidates:
            f_str = str(f)
            f_norm = os.path.normcase(os.path.normpath(f_str))
            if f_norm in deleted_file_norms:
                continue
            hdr = _read_header(f)
            if not isinstance(hdr, dict) or not hdr.get("manager_summary"):
                continue
            if hdr.get("id") in deleted_tids:
                continue
            if want_owner_norm:
                hdr_owner = str(hdr.get("superagent_owner") or "")
                cfg_owner = owners.get(f_norm) or ""
                eff_owner = hdr_owner or cfg_owner
                if eff_owner:
                    eff_owner_norm = _norm(eff_owner) if not config_store.is_virtual_project(eff_owner) else eff_owner
                    if eff_owner_norm != want_owner_norm:
                        continue
            hdr_day = str(hdr.get("summary_day") or "").strip()
            if not hdr_day:
                try:
                    created_ts = _parse_created_ts(hdr, f, f.stat())
                    hdr_day = datetime.fromtimestamp(created_ts).strftime("%Y-%m-%d")
                except Exception:
                    hdr_day = ""
            if hdr_day == eff_day:
                return f_str
    except Exception:
        return None
    return None


def _save_manager_summary_atomic(path: Path, lines: list[str]) -> None:
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def append_synthesized_turn(
    file_path: str,
    user_text: str,
    assistant_text: str,
    title: str = "",
    model_id: str = "superagent-manager",
    provider: str = "pix",
    change_ids: list[str] | tuple[str, ...] | None = None,
    mark_superagent: bool = True,
    mark_unread: bool = True,
    superagent_owner: str = "",
    summary_message_id: str = "",
) -> str | None:
    """向已有的 Manager 汇总对话 JSONL 追加新一轮委派批次的问答与 pix-turn-changes 检查点记录。"""
    import uuid
    from datetime import datetime, timezone

    p = Path(file_path)
    if not p.is_file():
        return None
    try:
        raw_lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not raw_lines:
            return None
        last_id: str | None = None
        for ln in reversed(raw_lines):
            try:
                ent = json.loads(ln)
                if isinstance(ent, dict) and ent.get("type") != "session" and ent.get("id"):
                    if summary_message_id and ent["id"] == summary_message_id:
                        return str(p)
                    if last_id is None:
                        last_id = str(ent["id"])
                        if not summary_message_id:
                            break
            except Exception:
                continue

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        now_ms = int(now_dt.timestamp() * 1000)

        new_lines: list[str] = []
        parent_id = last_id
        if title and title.strip():
            info_id = uuid.uuid4().hex[:8]
            new_lines.append(json.dumps({
                "type": "session_info",
                "id": info_id,
                "parentId": parent_id,
                "timestamp": now_iso,
                "name": title.strip(),
            }, ensure_ascii=False))
            parent_id = info_id

        user_id = uuid.uuid4().hex[:8]
        asst_id = summary_message_id or uuid.uuid4().hex[:8]
        new_lines.append(json.dumps({
            "type": "message",
            "id": user_id,
            "parentId": parent_id,
            "timestamp": now_iso,
            "message": {
                "role": "user",
                "timestamp": max(0, now_ms - 1000),
                "content": [{"type": "text", "text": (user_text or "").strip()}],
            },
        }, ensure_ascii=False))
        new_lines.append(json.dumps({
            "type": "message",
            "id": asst_id,
            "parentId": user_id,
            "timestamp": now_iso,
            "message": {
                "role": "assistant",
                "model": model_id,
                "provider": provider,
                "stopReason": "stop",
                "timestamp": now_ms,
                "content": [{"type": "text", "text": (assistant_text or "").strip()}],
            },
        }, ensure_ascii=False))

        clean_cids = list(dict.fromkeys(str(c).strip() for c in (change_ids or []) if str(c).strip()))
        prev_cid_entry = asst_id
        for cid in clean_cids:
            chg_id = uuid.uuid4().hex[:8]
            new_lines.append(json.dumps({
                "type": "custom",
                "customType": "pix-turn-changes",
                "id": chg_id,
                "parentId": prev_cid_entry,
                "timestamp": now_iso,
                "data": {"changeId": cid, "changeIds": clean_cids},
            }, ensure_ascii=False))
            prev_cid_entry = chg_id

        if summary_message_id:
            _save_manager_summary_atomic(p, raw_lines + new_lines)
        else:
            with open(p, "a", encoding="utf-8") as fh:
                fh.write("\n".join(new_lines) + "\n")

        f_str = str(p)
        if title and title.strip():
            config_store.set_session_name(f_str, title.strip(), automatic=True)
        if mark_superagent:
            config_store.mark_superagent_session(f_str, superagent_owner)
        if mark_unread:
            config_store.set_session_unread(f_str, True)

        cache = _load_cache()
        cache.pop(f_str, None)
        _FULL_MSGS_CACHE.pop(os.path.normcase(os.path.normpath(f_str)), None)
        _get_cached_meta(p)
        _save_cache()
        return f_str
    except Exception:
        return None


def create_synthesized_session(
    cwd: str,
    title: str,
    user_text: str,
    assistant_text: str,
    model_id: str = "superagent-manager",
    provider: str = "pix",
    mark_superagent: bool = True,
    mark_unread: bool = True,
    superagent_owner: str = "",
    change_ids: list[str] | tuple[str, ...] | None = None,
    day_key: str = "",
    reuse_daily: bool = False,
    summary_message_id: str = "",
) -> str | None:
    """按 pi v3 session JSONL 规范在指定工程目录 (或通用区) 新建或按日复用追加合成汇总对话文件。"""
    import uuid
    from datetime import datetime, timezone

    clean_cwd = _resolve_synthesized_cwd(cwd)
    eff_day = (day_key or datetime.now().strftime("%Y-%m-%d")).strip()
    if reuse_daily:
        existing_sf = find_daily_manager_session(clean_cwd, day_key=eff_day, superagent_owner=superagent_owner)
        if existing_sf:
            return append_synthesized_turn(
                file_path=existing_sf,
                user_text=user_text,
                assistant_text=assistant_text,
                title=title,
                model_id=model_id,
                provider=provider,
                change_ids=change_ids,
                mark_superagent=mark_superagent,
                mark_unread=mark_unread,
                superagent_owner=superagent_owner,
                summary_message_id=summary_message_id,
            )

    try:
        dst_dir = _manager_session_dir(clean_cwd)
        dst_dir.mkdir(parents=True, exist_ok=True)

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        now_ms = int(now_dt.timestamp() * 1000)
        file_ts = now_iso.replace(":", "-").replace(".", "-")
        session_id = str(uuid.uuid4())
        info_id = uuid.uuid4().hex[:8]
        user_id = uuid.uuid4().hex[:8]
        asst_id = summary_message_id or uuid.uuid4().hex[:8]

        eff_title = (title or auto_derive_title(user_text) or "SuperAgent 汇总报告").strip()
        lines = [
            json.dumps({
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": now_iso,
                "cwd": clean_cwd,
                "manager_summary": True,
                "summary_day": eff_day,
                "superagent_owner": superagent_owner or "",
            }, ensure_ascii=False),
            json.dumps({
                "type": "session_info",
                "id": info_id,
                "parentId": None,
                "timestamp": now_iso,
                "name": eff_title,
            }, ensure_ascii=False),
            json.dumps({
                "type": "message",
                "id": user_id,
                "parentId": info_id,
                "timestamp": now_iso,
                "message": {
                    "role": "user",
                    "timestamp": max(0, now_ms - 1000),
                    "content": [{"type": "text", "text": (user_text or "").strip()}],
                },
            }, ensure_ascii=False),
            json.dumps({
                "type": "message",
                "id": asst_id,
                "parentId": user_id,
                "timestamp": now_iso,
                "message": {
                    "role": "assistant",
                    "model": model_id,
                    "provider": provider,
                    "stopReason": "stop",
                    "timestamp": now_ms,
                    "content": [{"type": "text", "text": (assistant_text or "").strip()}],
                },
            }, ensure_ascii=False),
        ]
        clean_cids = list(dict.fromkeys(str(c).strip() for c in (change_ids or []) if str(c).strip()))
        prev_cid_entry = asst_id
        for cid in clean_cids:
            chg_id = uuid.uuid4().hex[:8]
            lines.append(json.dumps({
                "type": "custom",
                "customType": "pix-turn-changes",
                "id": chg_id,
                "parentId": prev_cid_entry,
                "timestamp": now_iso,
                "data": {"changeId": cid, "changeIds": clean_cids},
            }, ensure_ascii=False))
            prev_cid_entry = chg_id

        dst_p = dst_dir / f"{file_ts}_{session_id}.jsonl"
        if summary_message_id:
            _save_manager_summary_atomic(dst_p, lines)
        else:
            dst_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        f_str = str(dst_p)

        config_store.set_session_name(f_str, eff_title, automatic=True)
        if mark_superagent:
            config_store.mark_superagent_session(f_str, superagent_owner)
        if mark_unread:
            config_store.set_session_unread(f_str, True)

        cache = _load_cache()
        cache.pop(f_str, None)
        _FULL_MSGS_CACHE.pop(os.path.normcase(os.path.normpath(f_str)), None)
        _get_cached_meta(dst_p)
        _save_cache()
        return f_str
    except Exception:
        return None



