"""记忆优化方案测试 (四层): 反馈捕捉/反思提炼/分区注入/记忆治理。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import config_store  # noqa: E402
import memory_store  # noqa: E402
import artifacts_mcp_server as art  # noqa: E402


class MemoryLayersTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "memory.db"
        self._orig = memory_store.MEMORY_DB_PATH
        memory_store.MEMORY_DB_PATH = self.db
        self.addCleanup(setattr, memory_store, "MEMORY_DB_PATH", self._orig)
        self.addCleanup(lambda: setattr(memory_store, "MEMORY_DB_PATH", None))  # 先释放 sqlite 句柄 (Windows)

    # ------------------------------------------------------------ 第1层: 反馈捕捉

    def test_correction_category_high_confidence(self):
        r = memory_store.add_observation("不要用 unittest, 用 pytest", project="p1",
                                         category="correction")
        self.assertTrue(r["id"])
        row = memory_store.search_observations("pytest", "p1")[0]
        self.assertEqual(row["category"], "correction")
        self.assertEqual(row["confidence"], "high")

    def test_rule_category_high_confidence(self):
        memory_store.add_observation("当遇到报错A时先检查B", project="p1", category="rule")
        row = memory_store.search_observations("报错A", "p1")[0]
        self.assertEqual(row["confidence"], "high")

    def test_explicit_confidence_override(self):
        r = memory_store.add_observation("低置信度事实", project="p1",
                                         category="fact", confidence="low")
        row = memory_store.search_observations("低置信度", "p1")[0]
        self.assertEqual(row["confidence"], "low")

    # ------------------------------------------------------------ 第2层: 反思提炼

    def test_extraction_prompt_has_correction_priority(self):
        from memory_store import EXTRACTION_PROMPT
        self.assertIn("correction", EXTRACTION_PROMPT)
        self.assertIn("复盘器", EXTRACTION_PROMPT)
        self.assertIn("最高优先级", EXTRACTION_PROMPT)
        self.assertIn("当<触发场景>时", EXTRACTION_PROMPT)
        self.assertIn("禁止输出泛泛", EXTRACTION_PROMPT)

    def test_extraction_accepts_new_categories(self):
        fake_mc = type("MC", (), {
            "resolve_modality_analyzer_candidates": staticmethod(
                lambda m, **k: [{"id": "m", "baseUrl": "http://x", "apiKey": "k", "api": "openai-responses"}]),
            "_call_analyzer_endpoint": staticmethod(lambda a, prompt, media, **kw:
                '[{"category":"correction","content":"用户纠正: 不要X 应该Y","tags":"t"},'
                '{"category":"rule","content":"当X时做Y","tags":"r"}]'),
        })
        with patch.dict(sys.modules, {"model_capabilities": fake_mc}):
            msgs = [{"role": "user", "content": "x" * 300},
                    {"role": "assistant", "content": "y" * 300}]
            # Keep the fake explicit: test mode intentionally disables automatic model selection.
            added, detail = memory_store.extract_observations_from_messages(
                msgs, project="p2", analyzer={"id": "m", "baseUrl": "http://x", "apiKey": "k"})
        self.assertEqual(added, 2, detail)
        rows = memory_store.search_observations("纠正", "p2")
        self.assertTrue(any(r["category"] == "correction" for r in rows))

    # ------------------------------------------------------------ 第3层: 分区注入

    def test_context_block_partitions_rules_first(self):
        memory_store.add_observation("用户纠正: 不要用A方案", project="p3", category="correction")
        memory_store.add_observation("项目使用 SQLite 存储记忆", project="p3", category="fact")
        block = memory_store.memory_context_block("p3")
        idx_rules = block.find("行为规则")
        idx_knowledge = block.find("背景知识")
        self.assertGreater(idx_rules, 0)
        self.assertGreater(idx_knowledge, idx_rules)
        self.assertIn("不要用A方案", block[idx_rules:idx_knowledge])
        self.assertIn("SQLite", block[idx_knowledge:])

    def test_disabling_automatic_extraction_keeps_manual_memories_and_injection(self):
        isolated_config = Path(self._tmp.name) / "config.json"
        with patch.object(config_store, "PIX_CONFIG_FILE", isolated_config):
            config_store.set_memory_auto_extract(False)
            saved = memory_store.add_observation("Run the release checks", project="p3", category="rule")
            self.assertTrue(saved["id"])
            self.assertIn("Run the release checks", memory_store.memory_context_block("p3"))
            config_store.set_project_memory_enabled(False)
            self.assertEqual(memory_store.memory_context_block("p3"), "")
            config_store.set_project_memory_enabled(True)
            self.assertFalse(config_store.get_memory_auto_extract())
            self.assertIn("Run the release checks", memory_store.memory_context_block("p3"))

    def test_context_block_rules_get_priority_budget(self):
        # 10 条规则 + 1 条事实: 规则区占 60% 预算, 不应把事实挤光 (预算充足时)
        for i in range(10):
            memory_store.add_observation(f"规则{i}: 当场景{i}时用动作{i}", project="p4", category="rule")
        memory_store.add_observation("背景事实X", project="p4", category="fact")
        block = memory_store.memory_context_block("p4", max_chars=4096)
        self.assertIn("背景事实X", block)

    def test_context_block_query_hint_relevant_first(self):
        # 相关条目 (关键词命中) 评分更高, 在检索结果中排前
        memory_store.add_observation("前端用 Vue3", project="p5", category="fact")
        memory_store.add_observation("数据库用 PostgreSQL", project="p5", category="fact")
        rows = memory_store.search_observations("PostgreSQL 数据库", "p5")
        self.assertIn("PostgreSQL", rows[0]["content"])  # 相关条目评分第一
        # 注入块包含两条 (同项目全量注入) 且相关条目在检索结果中排第一
        block = memory_store.memory_context_block("p5", query_hint="PostgreSQL 数据库")
        self.assertIn("PostgreSQL", block)
        self.assertIn("Vue3", block)

    def test_empty_block_when_no_memory(self):
        self.assertEqual(memory_store.memory_context_block("nothing"), "")

    # ------------------------------------------------------------ 第4层: 记忆治理

    def test_supersede_conflicting(self):
        r1 = memory_store.add_observation("部署方式用 docker compose 部署服务", project="p6",
                                          category="decision")
        r2 = memory_store.add_observation("部署方式用 docker compose 部署服务改用 k8s", project="p6",
                                          category="decision", supersede_conflicting=True)
        self.assertTrue(r2.get("superseded"), "新条目应替代旧条目")
        rows = memory_store.search_observations("部署", "p6")
        # 旧条目 (未含 k8s) 已被标记 superseded, 不再出现
        self.assertEqual(len([r for r in rows if "k8s" not in r["content"]]), 0)
        self.assertEqual(len(rows), 1)

    def test_superseded_not_in_search(self):
        r1 = memory_store.add_observation("测试A方案旧描述说明文字", project="p7", category="fact")
        memory_store.add_observation("测试A方案新描述说明文字", project="p7", category="fact",
                                     supersede_conflicting=True)
        rows = memory_store.search_observations("测试A", "p7")
        self.assertEqual(len([r for r in rows if "旧描述" in r["content"]]), 0)

    def test_high_confidence_no_recency_decay(self):
        import time
        memory_store.add_observation("规则条目高置信度不衰减测试", project="p8", category="rule")
        conn = memory_store._conn()
        old = time.time() - 90 * 86400  # 90 天前
        conn.execute("UPDATE observations SET updated_at=? WHERE project='p8'", (old,))
        conn.commit()
        conn.close()
        row = memory_store.search_observations("不衰减", "p8")[0]
        # 90 天后 high 置信度条目仍以固定加分参与评分 (不被衰减清零)
        self.assertGreater(row["score"], 1.0)

    def test_schema_migration_from_old_db(self):
        """旧库 (无 confidence 列) 打开时自动迁移。"""
        import sqlite3
        # 建一个旧 schema 库
        conn = sqlite3.connect(str(self.db))
        conn.execute("""CREATE TABLE observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT 'fact',
            content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',
            source_session TEXT NOT NULL DEFAULT '', count INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
        conn.execute("INSERT INTO observations(project, category, content, tags, source_session,"
                     " count, created_at, updated_at) VALUES('old', 'fact', '旧库条目', '', '', 1, 0, 0)")
        conn.commit()
        conn.close()
        # 新代码打开: 迁移列 + 旧行可见 + 正常写入
        r = memory_store.add_observation("新条目", project="old", category="fact")
        self.assertTrue(r["id"])
        rows = memory_store.search_observations("条目", "old")
        self.assertEqual(len(rows), 2)
        check_conn = memory_store._conn()
        cols = {row[1] for row in check_conn.execute("PRAGMA table_info(observations)").fetchall()}
        check_conn.close()
        self.assertIn("confidence", cols)
        self.assertIn("superseded_by", cols)
        memory_store.MEMORY_DB_PATH = None  # 释放句柄供临时目录清理


class MemoryMcpToolsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patcher = patch("artifacts_mcp_server.Path.home")
        fake_home = self._patcher.start()
        self.addCleanup(self._patcher.stop)
        fake_home.return_value = Path(self._tmp.name)

    def test_mcp_save_correction_high_confidence(self):
        r = json.loads(art.tool_memory_save({"content": "用户纠正: 用 bun 不用 npm",
                                             "category": "correction", "project": "mcp1"}))
        self.assertTrue(r["ok"])
        s = json.loads(art.tool_memory_search({"query": "bun", "project": "mcp1"}))
        self.assertEqual(s["results"][0]["category"], "correction")

    def test_mcp_save_rule_category(self):
        r = json.loads(art.tool_memory_save({"content": "当构建超时时先检查代理设置",
                                             "category": "rule", "project": "mcp2"}))
        self.assertTrue(r["ok"])


if __name__ == "__main__":
    unittest.main()
