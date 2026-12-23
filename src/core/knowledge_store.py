"""Pix's user-curated library. No dependencies on the agent memory store."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import json
import re
import sqlite3
import time
import unicodedata
import uuid

import config_store

PLUGIN_ID = "pix-personal-knowledge"
TITLE_MAX = 160
BODY_MAX = 12_000
PAGE_SIZE = 30
CARD_SECTIONS = {
    "serial": ("transport", "frame", "payload", "recovery", "validation", "sources"),
    "pose": ("input", "calibration", "formula", "driver", "validation", "sources"),
}
EVIDENCE = ("unverified", "source", "fixture", "hardware")
_CARD_COLUMNS = {
    "kind": "TEXT NOT NULL DEFAULT 'note'",
    "model": "TEXT NOT NULL DEFAULT ''",
    "applicable": "TEXT NOT NULL DEFAULT ''",
    "evidence": "TEXT NOT NULL DEFAULT 'unverified'",
    "sections": "TEXT NOT NULL DEFAULT '{}'",
}


class NoteConflict(ValueError):
    pass


def folded(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


@contextmanager
def _connection():
    root = Path(config_store.PIX_DIR) / "knowledge"
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "library.db", timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, title TEXT NOT NULL,
                title_key TEXT NOT NULL, category TEXT NOT NULL, tags TEXT NOT NULL,
                body TEXT NOT NULL, search_text TEXT NOT NULL, source_file TEXT NOT NULL,
                source_project TEXT NOT NULL, source_title TEXT NOT NULL, source_turn TEXT NOT NULL,
                source_at INTEGER NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                revision INTEGER NOT NULL, UNIQUE (project, title_key)
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS notes_recent ON notes(project, updated_at DESC, id)")
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(notes)")}
            if not _CARD_COLUMNS.keys() <= existing:
                # Multiple request threads can open an old library at the same time.
                conn.execute("BEGIN IMMEDIATE")
                existing = {row["name"] for row in conn.execute("PRAGMA table_info(notes)")}
                for name, definition in _CARD_COLUMNS.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE notes ADD COLUMN {name} {definition}")
                conn.commit()
            yield conn
    finally:
        conn.close()


def _item(row: sqlite3.Row) -> dict:
    item = {k: row[k] for k in row.keys() if k not in {"search_text", "title_key"}}
    if "sections" in item:
        item["sections"] = json.loads(item["sections"])
    return item


def search(project: str, query: str, page: int = 0, kind: str = "", model: str = "") -> dict:
    # Literal substring matching works with Chinese phrases, punctuation and error codes.
    terms = list(dict.fromkeys(folded(query).split()))[:12]
    clauses = ["project = ?"] + ["instr(search_text, ?) > 0"] * len(terms)
    params = [project, *terms]
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if model:
        clauses.append("model = ? COLLATE NOCASE")
        params.append(model)
    where = " AND ".join(clauses)
    with _connection() as conn:
        rows = conn.execute(f"""SELECT id, project, title, category, tags, updated_at, kind, model, applicable, evidence,
            substr(body, 1, 180) AS preview FROM notes WHERE {where}
            ORDER BY updated_at DESC, id LIMIT ? OFFSET ?""",
            (*params, PAGE_SIZE + 1, page * PAGE_SIZE)).fetchall()
    return {"items": [_item(row) for row in rows[:PAGE_SIZE]], "more": len(rows) > PAGE_SIZE}


def get(project: str, note_id: str) -> dict | None:
    with _connection() as conn:
        row = conn.execute("SELECT * FROM notes WHERE id = ? AND project = ?", (note_id, project)).fetchone()
        return _item(row) if row else None


def _write(conn, project: str, note: dict, source: dict, note_id: str = "", revision: int = 0) -> dict | None:
    title, category, tags, body = (note[k] for k in ("title", "category", "tags", "body"))
    kind, model, applicable, evidence, sections = "note", "", "", "unverified", {}
    if note_id and "kind" not in note:
        current = conn.execute("SELECT * FROM notes WHERE id=? AND project=?", (note_id, project)).fetchone()
        if current:
            card = _item(current)
            kind, model, applicable, evidence, sections = (card[k] for k in _CARD_COLUMNS)
    if "kind" in note:
        kind, model, applicable, evidence, sections = (note[k] for k in _CARD_COLUMNS)
    key = re.sub(r"\s+", " ", folded(title))
    index = "\n".join(map(folded, (title, category, tags, body, model, applicable, *sections.values())))
    values = (title, key, category, tags, body, index, kind, model, applicable, evidence,
              json.dumps(sections, ensure_ascii=False))
    now = time.time_ns() // 1_000_000
    try:
        if note_id:
            cur = conn.execute("""UPDATE notes SET title=?, title_key=?, category=?, tags=?, body=?, search_text=?,
                kind=?, model=?, applicable=?, evidence=?, sections=?, updated_at=?, revision=revision+1
                WHERE id=? AND project=? AND revision=?""", (*values, now, note_id, project, revision))
            if not cur.rowcount:
                if conn.execute("SELECT 1 FROM notes WHERE id=? AND project=?", (note_id, project)).fetchone():
                    raise NoteConflict("条目已被修改，请重新打开后再编辑。")
                return None
        else:
            note_id = uuid.uuid4().hex
            conn.execute("""INSERT INTO notes (id, project, title, title_key, category, tags, body, search_text,
                kind, model, applicable, evidence, sections, source_file, source_project, source_title,
                source_turn, source_at, created_at, updated_at, revision)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (note_id, project, *values, source.get("file", ""), source.get("project", ""),
                 source.get("title", ""), source.get("turn", ""), source.get("at", 0), now, now))
    except sqlite3.IntegrityError as exc:
        raise NoteConflict("此库已有同标题条目，不会覆盖现有内容。") from exc
    return _item(conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone())


def save(project: str, note: dict, source: dict, note_id: str = "", revision: int = 0) -> dict | None:
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _write(conn, project, note, source, note_id, revision)


def save_pair(project: str, notes: list[dict]) -> list[dict | None]:
    """Import both cards in one transaction; a title conflict rolls back both."""
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return [_write(conn, project, note, {}) for note in notes]


def delete(project: str, note_id: str, revision: int) -> bool:
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("DELETE FROM notes WHERE id=? AND project=? AND revision=?", (note_id, project, revision))
        if not cur.rowcount and conn.execute("SELECT 1 FROM notes WHERE id=? AND project=?", (note_id, project)).fetchone():
            raise NoteConflict("条目已被修改，请重新打开后再删除。")
        return bool(cur.rowcount)
