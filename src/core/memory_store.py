"""pix 长期记忆库(方案 B, claude-mem 式): 本地 SQLite + 检索 + 注入块 + 自动沉淀。

- 库文件: ~/.pi/pix/memory.db(纯本地, 不上传)
- 表 observations: project / category / content / tags / source_session / count
- 去重: 同 project + 同 category + 归一化内容一致 → count+1 并刷新时间
- 检索评分: 关键词命中(内容/标签) + 新近度衰减 + count 加权
- 注入: memory_context_block() 生成系统提示"长期记忆"区块(封顶 max_chars)
- 沉淀: extract_observations_from_session() 用 Analyzer Subagent 把会话
  尾部压缩为 3~8 条结构化观察(JSON)
"""
from __future__ import annotations

from collections import OrderedDict
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

CATEGORIES = ("preference", "fact", "decision", "lesson", "correction", "rule")
# 学习信号类别: correction (用户纠正) / rule (可执行行为规则) — 高置信度, 永不衰减
HIGH_CONFIDENCE_CATEGORIES = ("correction", "rule")
GLOBAL_PROJECT = "__global__"

# 注入分类 (第3层 prompt 分区): rule/correction 进「行为规则区」, 其余进「背景知识区」
RULE_CATEGORIES = ("correction", "rule")


MEMORY_DB_PATH: Path | None = None  # 测试覆写用(默认 None → 真实路径)


def memory_db() -> Path:
    if MEMORY_DB_PATH is not None:
        return Path(MEMORY_DB_PATH)
    return Path.home() / ".pi" / "pix" / "memory.db"


# Cache schema readiness, not connections. ctime detects delete/recreate and
# truncation; refresh it after our own writes so they do not rerun migrations.
_SCHEMA_READY: OrderedDict[tuple[str, str], tuple] = OrderedDict()
_SCHEMA_LOCK = threading.RLock()


def _file_stamp(db: Path) -> tuple:
    st = db.stat()
    return (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size, st.st_mtime_ns)


class _SchemaConnection(sqlite3.Connection):
    def close(self):
        try:
            # Closing rolls back uncommitted writes before recording the stamp.
            super().close()
        finally:
            key = getattr(self, "_schema_key", None)
            if key is not None:
                with _SCHEMA_LOCK:
                    try:
                        stamp = _file_stamp(Path(key[0]))
                        if stamp[:2] == self._schema_stamp[:2] and key in _SCHEMA_READY:
                            _SCHEMA_READY[key] = stamp
                    except OSError:
                        _SCHEMA_READY.pop(key, None)


def _open_initialized_db(db: Path, schema: str, initialize, timeout=10) -> sqlite3.Connection:
    """One migration per physical DB; bounded cache also supports test path overrides."""
    db = db.resolve()
    db.parent.mkdir(parents=True, exist_ok=True)
    key = (os.path.normcase(str(db)), schema)
    with _SCHEMA_LOCK:
        conn = sqlite3.connect(str(db), timeout=timeout, factory=_SchemaConnection)
        conn.row_factory = sqlite3.Row
        try:
            stamp = _file_stamp(db)
            if _SCHEMA_READY.get(key) != stamp:
                initialize(conn)
                conn.commit()  # Cache only a successfully committed migration.
                stamp = _file_stamp(db)
            _SCHEMA_READY[key] = stamp
            _SCHEMA_READY.move_to_end(key)
            while len(_SCHEMA_READY) > 32:
                _SCHEMA_READY.popitem(last=False)
            conn._schema_key, conn._schema_stamp = key, stamp
            return conn
        except BaseException:
            conn.close()
            _SCHEMA_READY.pop(key, None)
            raise


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT 'fact',
            content TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '',
            source_session TEXT NOT NULL DEFAULT '',
            count INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            confidence TEXT NOT NULL DEFAULT 'normal',
            superseded_by INTEGER NOT NULL DEFAULT 0
        )""")
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_obs_project
           ON observations(project, updated_at DESC)""")
    # 第4层 记忆治理: 旧库平滑迁移 confidence / superseded_by 两列
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(observations)").fetchall()}
    if "confidence" not in cols:
        conn.execute("ALTER TABLE observations ADD COLUMN confidence TEXT NOT NULL DEFAULT 'normal'")
    if "superseded_by" not in cols:
        conn.execute("ALTER TABLE observations ADD COLUMN superseded_by INTEGER NOT NULL DEFAULT 0")


def _conn() -> sqlite3.Connection:
    return _open_initialized_db(memory_db(), "observations-v2", _init_schema)


def _norm(content: str) -> str:
    """归一化: 去空白/标点差异, 用于去重比对。"""
    t = re.sub(r"\s+", "", content or "")
    return t.lower()[:120]


def _cat(category: str | None) -> str:
    c = (category or "fact").strip().lower()
    return c if c in CATEGORIES else "fact"


def _confidence_for(category: str, explicit: str = "") -> str:
    """类别默认置信度: correction/rule 来自用户纠正或行为规则 → high (永不衰减)。"""
    if explicit in ("high", "normal", "low"):
        return explicit
    return "high" if category in HIGH_CONFIDENCE_CATEGORIES else "normal"


def supersede(old_id: int, new_id: int) -> None:
    """第4层 冲突消解: 新记忆替代旧记忆 (旧条目标记 superseded_by, 注入时过滤)。"""
    conn = _conn()
    try:
        conn.execute("UPDATE observations SET superseded_by=? WHERE id=?", (int(new_id), int(old_id)))
        conn.commit()
    finally:
        conn.close()


def add_observation(content: str, project: str = "", category: str = "fact",
                    tags: str = "", source_session: str = "",
                    confidence: str = "", supersede_conflicting: bool = False) -> dict:
    """新增观察; 命中去重则 count+1。

    supersede_conflicting=True (第4层): 同 project+category 下内容相近但不同时,
    视为用户改变主意 → 新条目入库, 旧条目标记 superseded (不再注入)。
    判定: 归一化前 5 字相同且总长差 < 50% 视为同一话题的演化表述。
    """
    if not (content or "").strip():
        return {"id": 0, "merged": False}
    return _add_observations([dict(content=content, project=project, category=category,
                                   tags=tags, source_session=source_session,
                                   confidence=confidence,
                                   supersede_conflicting=supersede_conflicting)])[0]


class MemoryCommitRejected(RuntimeError):
    """The source snapshot or cancellation token no longer permits learning."""


def _check_memory_commit(commit_guard=None, cancel_event=None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise MemoryCommitRejected("记忆提炼失败: 已取消")
    if commit_guard is not None and not commit_guard():
        raise MemoryCommitRejected("记忆提炼失败: 来源已变化")
    if cancel_event is not None and cancel_event.is_set():
        raise MemoryCommitRejected("记忆提炼失败: 已取消")


def _add_observations(items: list[dict], commit_guard: Callable[[], bool] | None = None,
                      cancel_event=None) -> list[dict]:
    """One atomic batch; validate outside the DB and again before its commit.

    No connection/transaction is held while the analyzer performs HTTP work.
    Guarded empty results also commit a transaction before checkpointing.
    """
    _check_memory_commit(commit_guard, cancel_event)
    if not items and commit_guard is None and cancel_event is None:
        return []
    conn = _conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _check_memory_commit(commit_guard, cancel_event)
            results = [_store_observation(conn, **item) for item in items]
            _check_memory_commit(commit_guard, cancel_event)
        return results
    finally:
        conn.close()


def _store_observation(conn, content: str, project: str = "", category: str = "fact",
                       tags: str = "", source_session: str = "",
                       confidence: str = "", supersede_conflicting: bool = False) -> dict:
    content = (content or "").strip()
    if not content:
        return {"id": 0, "merged": False}
    now = time.time()
    cat = _cat(category)
    conf = _confidence_for(cat, confidence)
    norm = _norm(content)
    rows = conn.execute(
        "SELECT id, content, superseded_by FROM observations WHERE project=? AND category=?",
        (project, cat)).fetchall()
    for r in rows:
        if r["superseded_by"]:
            continue  # 已被替代的旧条目不再参与去重
        exist = _norm(r["content"])
        if exist == norm:
            conn.execute(
                "UPDATE observations SET count=count+1, updated_at=?, source_session=?, confidence=? WHERE id=?",
                (now, source_session, conf, r["id"]))
            return {"id": r["id"], "merged": True}
    # 冲突消解: 同话题演化表述 → 替代旧条目
    # 判定: 归一化前 5 字相同 (约 2.5 个中文词) 且总长差 < 50%, 视为同一话题的演化表述
    if supersede_conflicting:
        for r in rows:
            if r["superseded_by"]:
                continue
            exist = _norm(r["content"])
            if exist[:5] == norm[:5] and min(len(exist), len(norm)) >= 5 \
                    and abs(len(exist) - len(norm)) < max(len(exist), len(norm)) * 0.5:
                cur = conn.execute(
                    "INSERT INTO observations(project, category, content, tags, source_session, count, created_at, updated_at, confidence, superseded_by)"
                    " VALUES(?,?,?,?,?,1,?,?,?,0)",
                    (project, cat, content, tags, source_session, now, now, conf))
                conn.execute("UPDATE observations SET superseded_by=? WHERE id=?",
                             (cur.lastrowid, r["id"]))
                return {"id": cur.lastrowid, "merged": False, "superseded": r["id"]}
    cur = conn.execute(
        "INSERT INTO observations(project, category, content, tags, source_session, count, created_at, updated_at, confidence, superseded_by)"
        " VALUES(?,?,?,?,?,1,?,?,?,0)",
        (project, cat, content, tags, source_session, now, now, conf))
    return {"id": cur.lastrowid, "merged": False}


def delete_observation(obs_id: int) -> bool:
    conn = _conn()
    try:
        cur = conn.execute("DELETE FROM observations WHERE id=?", (int(obs_id),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def clear_all(project: str | None = None) -> int:
    conn = _conn()
    try:
        if project is None:
            cur = conn.execute("DELETE FROM observations")
        else:
            cur = conn.execute("DELETE FROM observations WHERE project=?", (project,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


_CONF_WEIGHT = {"high": 4.0, "normal": 1.0, "low": 0.5}


def _score(row: sqlite3.Row, keywords: list[str], now: float) -> float:
    text = (row["content"] or "").lower()
    tags = (row["tags"] or "").lower()
    score = float(row["count"] or 1)
    for kw in keywords:
        kw = kw.lower()
        if kw and (kw in text or kw in tags):
            score += 3.0
    age_days = max(0.0, (now - (row["updated_at"] or now)) / 86400.0)
    # 新近度衰减: high 置信度 (correction/rule) 永不衰减, normal 一周线性衰减
    conf = row["confidence"] if "confidence" in row.keys() else "normal"
    if conf != "high":
        score += max(0.0, 6.0 - age_days / 7.0)
    else:
        score += 3.0
    # 置信度加权 (第4层)
    score *= _CONF_WEIGHT.get(conf, 1.0)
    return score


def search_observations(query: str = "", project: str = "", limit: int = 20) -> list[dict]:
    """按 (关键词命中 + 新近度 + count) 评分检索; project="" 表示全部。"""
    now = time.time()
    keywords = [w for w in re.split(r"[\s,，;；]+", (query or "").strip()) if w]
    conn = _conn()
    try:
        if project:
            rows = conn.execute(
                "SELECT * FROM observations WHERE (project=? OR project=?) AND superseded_by=0"
                " ORDER BY updated_at DESC LIMIT 400",
                (project, GLOBAL_PROJECT)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM observations WHERE superseded_by=0 ORDER BY updated_at DESC LIMIT 400").fetchall()
        scored = []
        for r in rows:
            if keywords:
                s = _score(r, keywords, now)
                if s <= float(r["count"] or 1):
                    continue  # 无关键词命中 → 过滤
                scored.append((s, r))
            else:
                scored.append((_score(r, [], now), r))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [dict(r) | {"score": round(s, 2)} for s, r in scored[:limit]]
    finally:
        conn.close()


def stats() -> dict:
    conn = _conn()
    try:
        total = conn.execute("SELECT COUNT(*) c FROM observations").fetchone()["c"]
        by_cat = {r["category"]: r["c"] for r in conn.execute(
            "SELECT category, COUNT(*) c FROM observations GROUP BY category")}
        projects = conn.execute("SELECT COUNT(DISTINCT project) c FROM observations").fetchone()["c"]
        return {"total": total, "by_category": by_cat, "projects": projects}
    finally:
        conn.close()


def _condense_summary_text(raw: str, max_len: int = 68) -> str:
    """清洗 Markdown 标记与套话前缀, 凝练成单行高密度摘要。"""
    s = re.sub(r"```.*?```", " ", raw or "", flags=re.S)
    s = re.sub(r"[#*>_`~]+", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    lines = []
    for ln in s.splitlines():
        ln = re.sub(r"^[-•*0-9.)）\s]+", "", ln.strip())
        if ln and not ln.startswith(("*(Turn completed", "Continue immediately", "[目标工程目录:")):
            lines.append(ln)
    merged = " · ".join(lines[:2]) if lines else ""
    merged = re.sub(r"\s+", " ", merged).strip(" ：:;；,，。")
    return (merged[: max_len - 1] + "…") if len(merged) > max_len else merged


# Independent of query: only the last 30 messages contribute to a peer summary.
# Revalidate the physical file on every use; never cache extraction/corrections.
_PEER_TAIL_CACHE: OrderedDict[str, tuple[tuple, tuple]] = OrderedDict()
_PEER_TAIL_LOCK = threading.RLock()


def peer_sessions_summary_list(project_path: str, current_session_file: str = "",
                               limit: int = 3) -> list[dict]:
    """扫描同一工程下除 current_session_file 外最近活跃的其它对话 (B/C/D), 零 LLM 提取摘要与修改文件。"""
    import config_store
    import os
    if not project_path or config_store.is_projectless(project_path) or config_store.is_virtual_project(project_path):
        return []
    try:
        import sessions_store
        sess_list = sessions_store.list_sessions(project_path, limit=limit + 6)
    except Exception:  # noqa: BLE001
        return []
    cur_norm = os.path.normcase(os.path.normpath(current_session_file)) if current_session_file else ""
    out: list[dict] = []
    for s in sess_list:
        sf = str(s.get("file") or "")
        if not sf:
            continue
        if cur_norm and os.path.normcase(os.path.normpath(sf)) == cur_norm:
            continue
        cache_key = os.path.normcase(os.path.abspath(sf))
        try:
            stamp = _file_stamp(Path(sf))
        except OSError:
            with _PEER_TAIL_LOCK:
                _PEER_TAIL_CACHE.pop(cache_key, None)
            continue
        with _PEER_TAIL_LOCK:
            cached = _PEER_TAIL_CACHE.get(cache_key)
        last_user = ""
        last_asst = ""
        touched: list[str] = []
        seen_files: set[str] = set()
        msgs = []
        if cached is not None and cached[0] == stamp:
            last_user, last_asst, files = cached[1]
            touched = list(files)
        else:
            try:
                # Reuse the session store's branch-aware full-history cache on
                # misses. A naive byte tail can lose compactions/corrections.
                msgs = sessions_store.load_full_session_messages(sf) or []
            except Exception:  # noqa: BLE001
                continue  # Transient failure must not poison the summary cache.
        for m in msgs[-30:]:
            role = str(m.get("role") or "")
            content = m.get("content")
            if role == "user":
                txt = content if isinstance(content, str) else " ".join(
                    str(b.get("text") or "") for b in (content or [])
                    if isinstance(b, dict) and b.get("type") == "text"
                )
                txt = _condense_summary_text(txt, max_len=46)
                if txt:
                    last_user = txt
            elif role == "assistant":
                if isinstance(content, list):
                    for b in content:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text" and str(b.get("text") or "").strip():
                            t_clean = _condense_summary_text(str(b.get("text") or ""), max_len=68)
                            if t_clean:
                                last_asst = t_clean
                        elif b.get("type") == "toolCall":
                            tname = str(b.get("name") or "")
                            targs = b.get("arguments") or {}
                            if tname in ("edit", "write") and isinstance(targs, dict):
                                fp = str(targs.get("path") or targs.get("file_path") or "").strip()
                                if fp:
                                    fname = Path(fp).name
                                    if fname and fname not in seen_files:
                                        seen_files.add(fname)
                                        touched.append(fname)
                elif isinstance(content, str) and content.strip():
                    t_clean = _condense_summary_text(content, max_len=68)
                    if t_clean:
                        last_asst = t_clean
        if cached is None or cached[0] != stamp:
            try:
                unchanged = _file_stamp(Path(sf)) == stamp
            except OSError:
                unchanged = False
            if unchanged:
                with _PEER_TAIL_LOCK:
                    _PEER_TAIL_CACHE[cache_key] = (stamp, (last_user, last_asst, tuple(touched)))
                    _PEER_TAIL_CACHE.move_to_end(cache_key)
                    while len(_PEER_TAIL_CACHE) > 32:
                        _PEER_TAIL_CACHE.popitem(last=False)
        if not last_user and not last_asst and not touched:
            continue
        title = str(s.get("name") or s.get("preview") or Path(sf).stem).strip()[:42]
        out.append({
            "file": sf,
            "id": s.get("id") or "",
            "title": title,
            "mtime": float(s.get("mtime") or 0.0),
            "last_user": last_user,
            "last_assistant": last_asst,
            "files_touched": touched[:6],
        })
        if len(out) >= limit:
            break
    return out


def build_peer_sessions_context(project_path: str, current_session_file: str = "",
                                limit: int = 3, max_chars: int = 1100) -> str:
    """构建同工程近期其它对话 (B/C) 的脉络摘要块, 供当前对话 A 共享感知。"""
    import config_store
    if not config_store.get_project_memory_enabled():
        return ""
    peers = peer_sessions_summary_list(project_path, current_session_file=current_session_file, limit=limit)
    if not peers:
        return ""
    header = "\n\n# 同工程近期其它对话动态 (跨对话共享上下文, 供感知近期改动与背景)\n"
    lines: list[str] = [header]
    used = len(header)
    for idx, p in enumerate(peers, 1):
        t_str = time.strftime("%m-%d %H:%M", time.localtime(p["mtime"])) if p["mtime"] > 0 else ""
        parts = [f"- **对话{idx}《{p['title']}》** ({t_str})"]
        if p["files_touched"]:
            parts.append(f"改动文件: `{', '.join(p['files_touched'])}`")
        if p["last_user"]:
            parts.append(f"需求: {p['last_user']}")
        if p["last_assistant"]:
            parts.append(f"进展: {p['last_assistant']}")
        line = " · ".join(parts) + "\n"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return "".join(lines) if len(lines) > 1 else ""


def memory_context_block(project: str = "", query_hint: str = "",
                         max_chars: int = 2048, limit: int = 25,
                         current_session_file: str = "") -> str:
    """生成长期记忆、工程内人工算法反馈参考及近期对话区块; 关闭开关或无内容返回空串。

    第3层 prompt 分区: correction/rule 进「行为规则区」(必须遵守, 置顶),
    其余进「背景知识区」(供参考) + 「同工程近期其它对话动态」(跨对话感知)。
    """
    import config_store
    if not config_store.get_project_memory_enabled():
        return ""
    total_budget = max(0, int(max_chars))
    if not total_budget:
        return ""
    rows = search_observations(query_hint, project, limit=limit)
    # Manual algorithm judgements stay project-local reference data, never rules.
    # Retrieve even when the generic observations table is empty.
    feedback_block = ""
    try:
        from algorithm_feedback import algorithm_feedback_context
        feedback_block = algorithm_feedback_context(
            project, query_hint, max_chars=min(1200, total_budget if not rows else total_budget // 2))
    except (ImportError, OSError, ValueError, sqlite3.Error):
        pass  # An unavailable optional feedback database must not break Agent tasks.
    cat_zh = {"preference": "偏好", "fact": "事实", "decision": "决策", "lesson": "教训",
              "correction": "用户纠正", "rule": "行为规则"}
    rules: list[str] = []
    knowledge: list[str] = []
    for r in rows:
        line = f"- [{cat_zh.get(r['category'], r['category'])}] {r['content']}"
        if r["count"] and r["count"] > 1:
            line += f"(×{r['count']})"
        (rules if r["category"] in RULE_CATEGORIES else knowledge).append(line)
    head_rules = "\n\n# 行为规则 (历史用户纠正沉淀, 默认遵守; 若用户在当前对话中有明确指定则始终以用户当前最新指令为准)\n"
    head_knowledge = "\n\n# 背景知识 (pix 记忆库 · 本地沉淀, 供参考勿编造)\n"
    budget = total_budget - len(feedback_block)
    out = []
    used = 0
    if rules:
        out.append(head_rules)
        used += len(head_rules)
        for line in rules:
            if used + len(line) + 1 > budget * 0.6:  # 规则区最多占 60% 预算
                break
            out.append(line + "\n")
            used += len(line) + 1
    if knowledge:
        out.append(head_knowledge)
        used += len(head_knowledge)
        for line in knowledge:
            if used + len(line) + 1 > budget:
                break
            out.append(line + "\n")
            used += len(line) + 1
    body = "".join(out)[:budget] + feedback_block
    remaining = total_budget - len(body)
    if remaining > 0:
        peer_block = build_peer_sessions_context(
            project, current_session_file=current_session_file, limit=3, max_chars=remaining)
        body += peer_block[:remaining]
    return body if body.strip() else ""


# ------------------------------------------------------------ 自动沉淀(Analyzer Subagent)

EXTRACTION_PROMPT = """你是 pix 的复盘器 (不是摘要器)。阅读下面的对话转录, 提炼 3~8 条能改变未来行为的"观察"。

按优先级提炼以下六类:
- correction: 用户明确否定/纠正了 agent 的行为或方案 (最高优先级!)
  格式: "用户纠正: 不要X, 应该Y" — 这是跨会话行为修正的核心信号, 绝不可遗漏
- rule: 从本次任务沉淀的可执行行为规则
  格式: "当<触发场景>时, <应该/避免><具体动作>" — 必须含触发条件, 禁止泛泛而谈
- preference: 用户的工作偏好/习惯/规范要求
- fact: 项目/环境/技术栈的客观事实(路径、架构、账号、版本约束)
- decision: 已做出的重要决策(选型/方案/取舍)
- lesson: 踩坑与教训(报错原因、修复方式、避坑要点), 尽量写成 rule 的触发式形态

规则:
- 禁止输出泛泛的"完成了任务"类摘要 — 只输出能改变未来行为的条目
- 只提炼对话中明确出现的信息, 禁止推测与编造
- 每条一句话(15~60 字), 自包含(脱离上下文也能看懂)
- 内容含敏感凭据(密码/密钥原文)时跳过该条
- 输出严格 JSON 数组, 元素: {"category": "correction|rule|preference|fact|decision|lesson", "content": "...", "tags": "逗号分隔关键词"}
- 无值得记的内容时输出 []

对话转录:
"""


_RULE_SIGNAL_RE = re.compile(
    r"(不要|严禁|禁止|不准|切勿|必须|务必|记住|以后都|一律|只专注|不需要往)"
)


def extract_fast_observations_from_messages(messages: list[dict], project: str = "",
                                            source_session: str = "") -> int:
    """零 LLM 成本的快速规则/纠正沉淀: 捕捉用户明确的行为约束与关键修改事实。"""
    import config_store
    if not config_store.get_project_memory_enabled() or not str(project or "").strip():
        return 0  # Automatic user feedback is project-scoped, never global.
    items = _fast_observation_items(messages, project, source_session)
    return sum(bool(r.get("id")) and not r.get("merged") for r in _add_observations(items))


def _fast_observation_items(messages: list[dict], project: str,
                            source_session: str = "") -> list[dict]:
    """Collect redacted rules without persisting an unvalidated background source."""
    import config_store
    known_secs = config_store.load_known_local_secrets()
    items: list[dict] = []
    for m in (messages or [])[-16:]:
        role = str(m.get("role") or "")
        if role != "user":
            continue
        content = m.get("content")
        text = content if isinstance(content, str) else " ".join(
            str(b.get("text") or "") for b in (content or [])
            if isinstance(b, dict) and b.get("type") == "text"
        )
        text = config_store.redact_sensitive_text(text.strip(), known_secs)
        if not text or text.startswith(("Continue immediately", "[目标工程目录:")):
            continue
        for sent in re.split(r"[。！？\n;；]+", text):
            s = sent.strip()
            if 6 <= len(s) <= 90 and _RULE_SIGNAL_RE.search(s):
                cat = "correction" if any(k in s for k in ("不要", "严禁", "禁止", "不准", "不需要")) else "rule"
                items.append(dict(content=s, project=project, category=cat,
                                  source_session=source_session, supersede_conflicting=True))
    return items


def _resolve_text_analyzer_candidates() -> list[dict]:
    """获取可用于后台提炼记忆的文本大模型候选列表 (优先当前默认模型, 不限制为多模态模型)。"""
    import config_store
    import model_capabilities
    cands: list[dict] = []
    try:
        models_cfg = config_store.read_models() or {}
        auth_cfg = config_store.read_auth() or {}
        settings_cfg = config_store.read_settings() or {}
        def_prov = str(settings_cfg.get("defaultProvider") or "")
        def_mid = str(settings_cfg.get("defaultModel") or "")
        provs = (models_cfg.get("providers") or {}) if isinstance(models_cfg, dict) else {}
        ordered_provs = ([def_prov] if def_prov in provs else []) + [p for p in provs if p != def_prov]
        for pname in ordered_provs:
            pinfo = provs.get(pname) or {}
            base_url = str(pinfo.get("baseUrl") or "").strip()
            api_key = str((auth_cfg.get(pname) or {}).get("key") or pinfo.get("apiKey") or "").strip()
            if not base_url or not api_key or not all(ord(ch) < 128 for ch in api_key):
                continue
            api_type = str(pinfo.get("api") or "openai-completions")
            m_list = pinfo.get("models") or []
            # 优先选默认模型或轻量 flash/mini 模型
            sorted_models = sorted(
                [m for m in m_list if isinstance(m, dict) and m.get("id")],
                key=lambda m: (
                    0 if m.get("id") == def_mid else (1 if any(k in str(m.get("id")).lower() for k in ("flash", "mini", "lite", "fast")) else 2)
                ),
            )
            for m in sorted_models[:2]:
                cands.append({
                    "provider": pname,
                    "id": str(m["id"]),
                    "baseUrl": base_url,
                    "apiKey": api_key,
                    "api": str(m.get("api") or api_type),
                })
    except Exception:  # noqa: BLE001
        pass
    if not cands:
        try:
            cands = [
                a for a in (model_capabilities.resolve_modality_analyzer_candidates("image") or [])
                if all(ord(ch) < 128 for ch in str(a.get("apiKey") or ""))
                and str(a.get("apiKey") or "").strip()
            ]
        except Exception:  # noqa: BLE001
            cands = []
    return cands


def extract_observations_from_messages(messages: list[dict], project: str = "",
                                       timeout: float = 60.0,
                                       analyzer: dict | None = None,
                                       tail_messages: int = 40,
                                       commit_guard: Callable[[], bool] | None = None,
                                       cancel_event=None) -> tuple[int, str]:
    """Extract locally; guarded jobs persist fast rules and analysis atomically.

    Foreground callers without a guard/token retain immediate fast corrections.
    A rejected background batch returns failure detail, never a success label.
    """
    try:
        return _extract_observations_from_messages(
            messages, project, timeout, analyzer, tail_messages, commit_guard, cancel_event)
    except MemoryCommitRejected as exc:
        return 0, str(exc)


def _extract_observations_from_messages(messages, project, timeout, analyzer,
                                        tail_messages, commit_guard, cancel_event):
    import config_store
    import model_capabilities
    if not config_store.get_project_memory_enabled():
        return 0, "工程共享记忆已关闭"
    if not str(project or "").strip():
        return 0, "自动记忆缺少工程范围"
    _check_memory_commit(commit_guard, cancel_event)
    guarded = commit_guard is not None or cancel_event is not None
    fast_items = _fast_observation_items(messages, project) if guarded else []
    fast_added = 0 if guarded else extract_fast_observations_from_messages(messages, project=project)
    def fast_only(suffix=""):
        # No analyzer result to combine (short input/unavailable analyzer). Keep
        # fast learning, but only after validating the source at its own commit.
        added = fast_added
        if guarded:
            results = _add_observations(fast_items, commit_guard=commit_guard,
                                        cancel_event=cancel_event)
            added = sum(bool(r.get("id")) and not r.get("merged") for r in results)
        return added, f"快速规则沉淀 {added} 条{suffix}"

    if analyzer is None:
        if getattr(config_store, "IS_TEST_MODE", False):
            return fast_only()
        cands = _resolve_text_analyzer_candidates()
        if not cands:
            return fast_only("（未找到可用 LLM 候选）")
    else:
        cands = [analyzer]
    known_secs = config_store.load_known_local_secrets()
    lines = []
    for m in (messages or [])[-tail_messages:]:
        role = str(m.get("role") or "?")
        content = m.get("content")
        if isinstance(content, list):
            text = " ".join(str(b.get("text") or b.get("thinking") or "")
                            for b in content if isinstance(b, dict))
        else:
            text = str(content or "")
        text = config_store.redact_sensitive_text(text.strip(), known_secs)
        if text:
            lines.append(f"{role}: {text[:500]}")
    if len(chr(10).join(lines)) < 80:
        return fast_only()

    prompt = EXTRACTION_PROMPT + chr(10).join(lines[-12000:])
    raw = ""
    last_err = ""
    for a in cands[:2]:
        _check_memory_commit(commit_guard, cancel_event)
        try:
            execution = {"cancel_event": cancel_event} if cancel_event is not None else {}
            raw = model_capabilities._call_analyzer_endpoint(
                a, prompt, [], max_tokens=2000, timeout=timeout, purpose="background", **execution)
            break
        except Exception as e:  # noqa: BLE001 — 换下一个候选
            _check_memory_commit(commit_guard, cancel_event)
            last_err = f"{a.get('id')}: {str(e)[:60]}"
            raw = ""
    _check_memory_commit(commit_guard, cancel_event)
    if not raw:
        return fast_only(f" (Analyzer: {last_err})")

    # Do not mistake arrays nested inside a helper's JSON error body for a
    # successful empty analysis (which would incorrectly advance a watermark).
    try:
        body_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
        body = json.loads(body_text)
    except (ValueError, TypeError):
        body = None
    if isinstance(body, dict):
        return fast_added, "提炼 Analyzer 响应错误: 非 JSON 数组"
    # 解析 JSON 数组(容忍 ```json 包裹/前后噪声)
    m = re.search(r"\[.*\]", raw or "", re.S)
    if not m:
        return 0, "提炼结果无 JSON 数组"
    try:
        arr = json.loads(m.group(0))
    except ValueError:
        return 0, "提炼 JSON 解析失败"
    items: list[dict] = []
    for it in arr if isinstance(arr, list) else []:
        if not isinstance(it, dict):
            continue
        content = str(it.get("content") or "").strip()
        if not content or len(content) < 4:
            continue  # 中文一句通常 ≥ 4 字 (旧阇值 6 会误杀短规则)
        if re.search(r"(密码|密钥|api[_ -]?key|token)\s*[:=]", content, re.I) and len(content) > 60:
            continue  # 疑似含敏感原文
        items.append(dict(content=config_store.redact_sensitive_text(content, known_secs),
                          project=project, category=str(it.get("category") or "fact"),
                          tags=config_store.redact_sensitive_text(str(it.get("tags") or "").strip(), known_secs)))
    if guarded:
        results = _add_observations(fast_items + items, commit_guard=commit_guard,
                                    cancel_event=cancel_event)
    else:
        results = _add_observations(items)
    added = sum(bool(r.get("id")) and not r.get("merged") for r in results)
    total_added = fast_added + added
    return total_added, f"提炼 {len(arr) if isinstance(arr, list) else 0} 条, 新增 {total_added}"


def extract_observations_from_session(session_file: str, project: str = "",
                                      timeout: float = 60.0,
                                      tail_messages: int = 40,
                                      commit_guard: Callable[[], bool] | None = None,
                                      cancel_event=None) -> tuple[int, str]:
    """会话文件 → 读取尾部消息 → 提炼入库。"""
    try:
        from sessions_store import load_full_session_messages
        msgs = load_full_session_messages(session_file) or []
    except Exception as e:  # noqa: BLE001
        return 0, f"读取会话失败: {e}"
    if not msgs:
        return 0, "当前对话尚无消息"
    return extract_observations_from_messages(
        msgs, project, timeout, tail_messages=tail_messages,
        commit_guard=commit_guard, cancel_event=cancel_event)
