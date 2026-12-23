"""The browser's history and checkpoint forks use the same active Pi journal branch."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths

setup_paths(ROOT)

import sessions_store as store


HEADER = {"type": "session", "version": 3, "id": "original", "cwd": "C:/work",
          "timestamp": "2025-02-01T01:02:03.000Z", "parentSession": "older.jsonl"}
STAMP = "2025-02-01T02:03:04.050Z"


def node(kind, eid, parent, **fields):
    return {"type": kind, "id": eid, "parentId": parent, "timestamp": STAMP, **fields}


def msg(role, eid, parent, content=None, **fields):
    return node("message", eid, parent, message={"role": role, "content": content or eid, **fields})


def ids(page):
    return [row["entry_id"] for row in page["messages"]]


class SessionJournalTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.work / "original.jsonl"
        self.enterContext(patch.object(store.config_store, "get_session_name", return_value="Example"))
        self.set_title = self.enterContext(patch.object(store.config_store, "set_session_name"))

    def write(self, entries, *, suffix=""):
        data = "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in [HEADER, *entries])
        self.source.write_bytes((data + suffix).encode())
        return self.source.read_bytes()

    def test_manual_compaction_timing_and_activity_are_not_model_changes(self):
        entries = [msg('user', 'u', None), msg('assistant', 'a', 'u', stopReason='stop'),
                   node('compaction', 'c', 'a', timestamp='2025-02-01T02:13:04.050Z', summary='summary'),
                   node('custom', 't', 'c', customType='pix-compaction-time',
                        data={'id': 'c', 'elapsedMs': 3400, 'manual': True}),
                   node('model_change', 'm', 't', timestamp='2025-02-01T02:23:04.050Z')]
        self.write(entries)
        page = store.load_session_messages_page(str(self.source))
        self.assertEqual(ids(page), ['u', 'a', 'synthetic:c#0'])
        self.assertTrue(page['messages'][-1]['standalone_compaction'])
        self.assertEqual(page['messages'][-1]['compaction_elapsed_ms'], 3400)
        meta = store._parse_file_meta(self.source, self.source.stat())
        self.assertEqual(meta['messages'], 2)
        self.assertAlmostEqual(meta['mtime'], store._activity_time(STAMP) + 600)
        self.write(entries[:3])  # old journal, no explicit timing
        self.assertTrue(store.load_session_messages_page(str(self.source))['messages'][-1]['standalone_compaction'])
        entries[3]['data']['manual'] = False
        self.write(entries)
        self.assertFalse(store.load_session_messages_page(str(self.source))['messages'][-1]['standalone_compaction'])
        self.write([entries[0], node('compaction', 'c', 'u'), msg('assistant', 'a', 'c')])
        self.assertFalse(store.load_session_messages_page(str(self.source))['messages'][1]['standalone_compaction'])

    def test_incremental_metadata_uses_verified_prefix_and_rejects_rewritten_journal(self):
        with patch.object(store, '_META_INCREMENTAL_MIN', 1):
            entries = [msg('user', 'u', None, 'first'), msg('assistant', 'a', 'u')]
            self.write(entries)
            old = store._parse_file_meta(self.source, self.source.stat())
            entries.append(msg('user', 'u2', 'a', 'second'))
            self.write(entries)
            with patch.object(store.json, 'loads', wraps=json.loads) as loads:
                updated = store._parse_file_meta(self.source, self.source.stat(), old)
                self.assertEqual(loads.call_count, 2)  # header + only the new record
            self.assertEqual(updated['messages'], 3)
            entries[0]['message']['content'] = 'other'
            entries.append(msg('assistant', 'a2', 'u2'))
            self.write(entries)
            rebuilt = store._parse_file_meta(self.source, self.source.stat(), updated)
            self.assertEqual(rebuilt['preview'], 'other')
            self.assertEqual(rebuilt['messages'], 4)

    def test_tail_latest_and_earlier_without_full_read_or_partial_lines(self):
        entries = [msg("user", "big", None, "中" * 2000)]
        parent = "big"
        for i in range(6):
            entries.extend([msg("user", f"u{i}", parent), msg("assistant", f"a{i}", f"u{i}")])
            parent = f"a{i}"
        # A valid JSON fragment still isn't a committed journal row without its newline.
        self.write(entries, suffix=json.dumps(msg("user", "part", parent)))
        with patch.object(store, "_HISTORY_TAIL_BYTES", 1800), patch.object(
            store, "_read_journal", side_effect=AssertionError("unnecessary full journal read")
        ):
            latest = store.load_session_messages_page(str(self.source), 3)
            earlier = store.load_session_messages_page(str(self.source), 2, latest["next_before"])
            bounded = store.load_session_messages_page(str(self.source), 120)
        self.assertEqual(ids(latest), ["u5", "a5"])
        self.assertTrue(bounded["has_more"])
        self.assertEqual(bounded["next_before"], ids(bounded)[0])
        self.assertLess(len(ids(bounded)), 120)
        self.assertNotIn("big", ids(bounded))
        self.assertEqual(ids(bounded)[-1], "a5")
        self.assertEqual(ids(earlier), ["u4", "a4"])
        self.assertEqual(earlier["next_before"], "u4")
        self.assertTrue(earlier["has_more"])
        self.assertEqual(latest["messages"][0]["checkpoint_id"], "u5")
        self.assertEqual(latest["messages"][1]["entry_timestamp"], STAMP)

    def test_whole_tool_turn_and_stable_cursor_when_limit_is_small(self):
        self.write([msg("user", "u1", None), msg("assistant", "a1", "u1"),
                    msg("user", "u2", "a1"), msg("assistant", "tool", "u2", stopReason="toolUse"),
                    msg("toolResult", "result", "tool"),
                    msg("user", "continue", "result", next(iter(store.AUTO_CONTINUE_PROMPTS))),
                    msg("assistant", "a2", "continue")])
        newest = store.load_session_messages_page(str(self.source), 1)
        self.assertEqual(ids(newest), ["u2", "tool", "result", "continue", "a2"])
        self.assertNotIn("checkpoint_id", newest["messages"][1])
        self.assertNotIn("checkpoint_id", newest["messages"][2])
        self.assertTrue(newest["messages"][3]["steering"])
        self.assertEqual((newest["offset"], newest["total"]), (2, 7))
        previous = store.load_session_messages_page(str(self.source), 1, newest["next_before"])
        self.assertEqual(ids(previous), ["u1", "a1"])
        self.assertFalse(previous["has_more"])
        self.assertEqual(previous["next_before"], "")
        self.assertEqual(previous, store.load_session_messages_page(str(self.source), 1, "a2"))

    def test_tail_parent_outside_window_compaction_edits_and_rewritten_cursor(self):
        old = [msg("user", "u", None), msg("assistant", "a", "u")]
        self.write(old + [msg("user", "old-u", "a"), msg("assistant", "old-a", "old-u", "x" * 3500)])
        previous = store.load_session_messages_page(str(self.source), 2)
        self.assertEqual(previous["next_before"], "old-u")
        branch = [node("custom", "gap", "a", data="x" * 3300), msg("user", "inactive", "gap"),
                  msg("user", "new-u", "a"), node("compaction", "compact", "new-u", firstKeptEntryId="a"),
                  msg("assistant", "new-a", "compact"),
                  node("context_edit", "edit", "new-a", targetId="new-a", replacement={"content": "edited"})]
        self.write(old + branch)
        with patch.object(store, "_HISTORY_TAIL_BYTES", 1050), patch.object(
            store, "_read_journal", wraps=store._read_journal
        ) as full:
            page = store.load_session_messages_page(str(self.source), 2)
            self.assertEqual(full.call_count, 1)
            self.assertEqual(ids(page), ["new-u", "synthetic:compact#0", "new-a"])
            self.assertEqual(page["messages"][-1]["content"], [{"type": "text", "text": "edited"}])
            self.assertNotIn("checkpoint_id", page["messages"][1])
            stale = store.load_session_messages_page(str(self.source), 2, "old-u")
            self.assertEqual(ids(stale), [])
            self.assertTrue(stale["invalid_cursor"])
            self.assertEqual(ids(store.load_session_messages_page(str(self.source), 2, "new-u")), ["u", "a"])
        self.assertNotEqual(previous["revision"], page["revision"])

    def test_branch_jump_resolves_earlier_parent_without_pulling_siblings(self):
        self.write([msg("user", "root", None, "x" * 2000), msg("assistant", "sibling", "root", "x" * 3000),
                    msg("user", "inactive", "sibling"), msg("assistant", "leaf", "root")])
        with patch.object(store, "_HISTORY_TAIL_BYTES", 600), patch.object(
            store, "_read_journal", wraps=store._read_journal
        ) as full:
            page = store.load_session_messages_page(str(self.source), 2)
            self.assertEqual(full.call_count, 1)
        self.assertEqual(ids(page), ["root", "leaf"])
        self.assertFalse(page["has_more"])

    def test_concurrent_rewrite_discards_stale_tail(self):
        self.write([msg("user", "root", None, "x" * 2000), msg("assistant", "leaf", "root")])
        read_tail = store._read_journal_tail

        def rewrite_during_read(stream, size):
            tail = read_tail(stream, size)
            self.write([msg("user", "new-root", None), msg("assistant", "new-leaf", "new-root")])
            return tail

        with patch.object(store, "_HISTORY_TAIL_BYTES", 640), patch.object(
            store, "_read_journal_tail", side_effect=rewrite_during_read
        ):
            page = store.load_session_messages_page(str(self.source))
        self.assertEqual(ids(page), ["new-root", "new-leaf"])

    def test_unreadable_or_inconsistent_journals_raise_after_retry(self):
        with self.assertRaises(OSError):
            store.load_session_messages_page(str(self.source))
        self.write([msg("user", "root", None)])
        with patch.object(store, "_read_journal", side_effect=OSError("unreadable")) as read:
            with self.assertRaisesRegex(OSError, "unreadable"):
                store.load_session_messages_page(str(self.source))
            self.assertEqual(read.call_count, 2)
        with patch.object(store, "_journal_revision", side_effect=["start-1", "end-1", "start-2", "end-2"]):
            with self.assertRaisesRegex(OSError, "changed"):
                store.load_session_messages_page(str(self.source))

    def test_empty_journal_succeeds_but_invalid_full_chain_raises(self):
        self.write([])
        page = store.load_session_messages_page(str(self.source))
        self.assertEqual((page["messages"], page["has_more"], page["total"], page["offset"]), ([], False, 0, 0))
        self.write([msg("user", "root", None), msg("assistant", "leaf", "missing-parent")])
        with self.assertRaisesRegex(ValueError, "invalid active chain"):
            store.load_session_messages_page(str(self.source))

    def test_models_and_timestamps_are_projected_from_active_entries(self):
        changes = [node("model_change", "m", None, provider="p", modelId="large"),
                   node("thinking_level_change", "t", "m", thinkingLevel="high"),
                   msg("user", "u", "t"),
                   node("model_change", "inactive", "u", provider="q", modelId="small"),
                   msg("assistant", "a", "u", durationMs=412),
                   msg("assistant", "b", "a", provider="explicit", model="override", thinkingLevel="off")]
        self.write(changes)
        for rows in (store.load_session_messages_page(str(self.source))["messages"],
                     store.load_full_session_messages(str(self.source))):
            self.assertEqual([r["entry_id"] for r in rows], ["u", "a", "b"])
            a, b = rows[1:]
            fields = ("provider", "model", "thinkingLevel")
            self.assertEqual(tuple(a[k] for k in fields), ("p", "large", "high"))
            self.assertEqual(tuple(b[k] for k in fields), ("explicit", "override", "off"))
            self.assertEqual((a["durationMs"], a["entry_timestamp"]), (412, STAMP))

    def test_checkpoint_forks_the_active_prefix_and_recovers_the_user_draft(self):
        content = [{"type": "text", "text": "Try again\n\n附件文件:\n- `C:/work/input.pdf`\n- `/work/report.txt`"},
                   {"type": "image", "mimeType": "image/png", "data": "aW1n"},
                   {"type": "image", "mimeType": "image/svg+xml", "data": "aW1n"},
                   {"type": "image", "mimeType": "image/png", "data": "invalid!"}]
        before = self.write([node("session_info", "info", None, name="Old"), msg("user", "u1", "info"),
                             msg("assistant", "a1", "u1"), msg("assistant", "sibling", "u1"),
                             msg("user", "u2", "a1", content), msg("assistant", "a2", "u2"),
                             node("context_edit", "edited", "a2", targetId="a2", replacement=None)])
        assistant = store.fork_session_file_at(str(self.source), "a1")
        user = store.fork_session_file_at(str(self.source), "u2")
        for fork in (assistant, user):
            new = Path(fork["file"])
            self.assertEqual(new.parent, self.source.parent)
            lines = [json.loads(line) for line in new.read_bytes().splitlines()]
            header, entries = lines[0], lines[1:]
            self.assertEqual([entry["id"] for entry in entries], ["info", "u1", "a1"])
            self.assertEqual(header["parentSession"], str(self.source.resolve()))
            self.assertEqual((header["cwd"], header["version"]), (HEADER["cwd"], HEADER["version"]))
            self.assertNotEqual(header["id"], HEADER["id"])
            self.assertEqual(header["id"], fork["id"])
            self.assertEqual(fork["title"], "Example (Fork)")
        self.assertEqual(self.set_title.call_count, 2)
        self.assertEqual(assistant["text"], "")
        self.assertEqual(user["text"], "Try again")
        self.assertEqual(user["attachments"], ["C:/work/input.pdf", "/work/report.txt"])
        self.assertEqual(user["images"], [{"mimeType": "image/png", "data": "aW1n"}])
        for rejected in ("sibling", "info", "a2", "no-such-node"):
            with self.assertRaises(ValueError):
                store.fork_session_file_at(str(self.source), rejected)
        self.assertEqual(self.source.read_bytes(), before)

    def test_pending_tools_are_rejected_even_when_a_later_edit_hides_the_call(self):
        tool = [{"type": "toolCall", "id": "call-1", "name": "read", "arguments": {}}]
        self.write([msg("user", "u", None), msg("assistant", "raw-call", "u", tool, stopReason="stop"),
                    msg("toolResult", "result", "raw-call"),
                    msg("assistant", "tool-stop", "result", stopReason="toolUse"),
                    msg("assistant", "a", "tool-stop"), msg("assistant", "safe", "a"),
                    node("context_edit", "hide", "safe", targetId="raw-call", replacement={"content": "edited"}),
                    node("context_edit", "introduce", "hide", targetId="a", replacement={"content": tool})])
        page = store.load_session_messages_page(str(self.source))
        checkpoints = {row["checkpoint_id"] for row in page["messages"] if "checkpoint_id" in row}
        self.assertEqual(checkpoints, {"u", "safe"})
        for pending in ("raw-call", "tool-stop", "a"):
            with self.subTest(pending=pending), self.assertRaisesRegex(ValueError, "pending tool"):
                store.fork_session_file_at(str(self.source), pending)
        self.assertEqual(list(self.work.glob("*.jsonl")), [self.source])

    def test_fork_replays_edits_as_of_the_cut_but_user_draft_gets_current_content(self):
        self.write([msg("user", "u1", None, "original"),
                    node("context_edit", "first-edit", "u1", targetId="u1", replacement={"content": "at cutoff"}),
                    msg("assistant", "a", "first-edit"), msg("user", "u2", "a", "draft before edit"),
                    node("context_edit", "later-edit", "u2", targetId="u1", replacement={"content": "currently visible"}),
                    node("context_edit", "draft-edit", "later-edit", targetId="u2",
                         replacement={"content": "current draft"})])
        assistant = store.fork_session_file_at(str(self.source), "a")
        user = store.fork_session_file_at(str(self.source), "u2")
        for result in (assistant, user):
            body = [json.loads(line) for line in Path(result["file"]).read_bytes().splitlines()][1:]
            self.assertEqual([entry["id"] for entry in body], ["u1", "first-edit", "a"])
            self.assertEqual(store.load_full_session_messages(result["file"])[0]["content"], "at cutoff")
        self.assertEqual(store.load_full_session_messages(str(self.source))[0]["content"], "currently visible")
        self.assertEqual(user["text"], "current draft")

    def test_first_user_fork_and_failed_atomic_publish(self):
        original = self.write([msg("user", "root", None)], suffix=json.dumps(msg("assistant", "partial", "root")))
        fork = store.fork_session_file_at(str(self.source), "root")
        self.assertEqual(len(Path(fork["file"]).read_bytes().splitlines()), 1)
        with self.assertRaises(ValueError):
            store.fork_session_file_at(str(self.source), "partial")
        files_before = set(self.work.iterdir())
        with patch.object(store.os, "replace", side_effect=OSError("share denied")), self.assertRaises(ValueError):
            store.fork_session_file_at(str(self.source), "root")
        self.assertEqual(set(self.work.iterdir()), files_before)
        self.assertEqual(self.source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
