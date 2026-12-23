"""TPM 限流自愈: pix 确保.pi/agent/settings.json 有足够的 agent 级重试预算。"""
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

import config_store as config


class RetrySettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Path(self.tmp.name) / "settings.json"
        self._orig = config.SETTINGS_FILE
        config.SETTINGS_FILE = self.settings

    def tearDown(self):
        config.SETTINGS_FILE = self._orig

    def test_writes_retry_budget_when_missing(self):
        self.settings.write_text("{}", encoding="utf-8")
        config.ensure_retry_settings()
        s = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertTrue(s["retry"]["enabled"])
        self.assertGreaterEqual(s["retry"]["maxRetries"], 5)
        self.assertGreaterEqual(s["retry"]["baseDelayMs"], 5000)
        self.assertGreater(s["retry"]["maxAgentDelayMs"], 60_000)

    def test_respects_existing_user_retry_config(self):
        self.settings.write_text(json.dumps({"retry": {"maxRetries": 2}}), encoding="utf-8")
        config.ensure_retry_settings()
        s = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(s["retry"]["maxRetries"], 2)  # 用户自定义不被覆盖

    def test_total_backoff_crosses_tpm_window(self):
        # 6 次重试的总等待时间必须能覆盖 TPM 的 1 分钟窗口
        self.settings.write_text("{}", encoding="utf-8")
        config.ensure_retry_settings()
        r = json.loads(self.settings.read_text(encoding="utf-8"))["retry"]
        total = sum(min(r["baseDelayMs"] * 2**i, r["maxAgentDelayMs"]) for i in range(r["maxRetries"]))
        self.assertGreaterEqual(total, 120_000)


class FamilyWindowFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_enrich_uses_family_window_for_unknown_endpoint(self):
        m = config.enrich_model_dict("custom", "glm-5.3-flashx")
        self.assertEqual(m["contextWindow"], 1_000_000)
        self.assertEqual(m["maxTokens"], 131_072)
        m2 = config.enrich_model_dict("custom", "deepseek-v4-flash")
        self.assertEqual(m2["contextWindow"], 1_000_000)
        self.assertEqual(m2["maxTokens"], 384_000)
        m3 = config.enrich_model_dict("custom", "glm-5.1")
        self.assertEqual(m3["contextWindow"], 202_752)

    def test_enrich_respects_reported_window(self):
        m = config.enrich_model_dict("custom", {"id": "glm-5.3", "context_length": 500_000})
        self.assertEqual(m["contextWindow"], 500_000)

    def test_unknown_model_still_falls_back_to_128k(self):
        m = config.enrich_model_dict("custom", "totally-unknown-model")
        self.assertEqual(m["contextWindow"], 128_000)

    def test_ensure_model_compat_upgrades_stale_128k_fallback(self):
        models = Path(self.tmp.name) / "models.json"
        models.write_text(json.dumps({"providers": {"custom": {"baseUrl": "https://x/v1", "models": [
            {"id": "glm-5.3-flashx", "reasoning": True, "contextWindow": 128_000, "maxTokens": 64_000},
            {"id": "Tiny-Local-Model", "contextWindow": 128_000, "maxTokens": 64_000},
        ]}}}, ensure_ascii=False), encoding="utf-8")
        orig = config.MODELS_FILE
        config.MODELS_FILE = models
        try:
            config.ensure_model_compat()
            cfg = json.loads(models.read_text(encoding="utf-8"))
            glm, tiny = cfg["providers"]["custom"]["models"]
            self.assertEqual(glm["contextWindow"], 1_000_000)
            self.assertEqual(glm["maxTokens"], 131_072)
            self.assertEqual(tiny["contextWindow"], 128_000)  # 非已知家族不动
        finally:
            config.MODELS_FILE = orig


class EnsureModelCompatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.models = Path(self.tmp.name) / "models.json"
        self.models.write_text(json.dumps({"providers": {
            "siliconflow": {"baseUrl": "https://api.siliconflow.cn/v1", "models": [
                {"id": "zai-org/GLM-5.3-Flash", "reasoning": True},
                {"id": "Qwen/Qwen3.8-27B"}]},
            "tencent-tokenplan": {"models": [{"id": "glm-5.3-flash"}]},
            "zai-official": {"baseUrl": "https://api.z.ai/v1", "models": [{"id": "glm-5.3"}]},
            "openai": {"models": [{"id": "gpt-5"}]},
        }}, ensure_ascii=False), encoding="utf-8")
        self._orig = config.MODELS_FILE
        config.MODELS_FILE = self.models

    def tearDown(self):
        config.MODELS_FILE = self._orig

    def _prov(self, name):
        return json.loads(self.models.read_text(encoding="utf-8"))["providers"][name]["models"]

    def test_glm_and_siliconflow_get_compat(self):
        config.ensure_model_compat()
        sf_glm = self._prov("siliconflow")[0]["compat"]
        self.assertEqual(sf_glm["thinkingFormat"], "qwen")
        self.assertFalse(sf_glm["supportsReasoningEffort"])
        self.assertFalse(sf_glm["supportsDeveloperRole"])
        # SiliconFlow 非 GLM 也强制 system 角色
        self.assertFalse(self._prov("siliconflow")[1]["compat"]["supportsDeveloperRole"])
        # 腾讯 GLM 同样修复
        self.assertFalse(self._prov("tencent-tokenplan")[0]["compat"]["supportsDeveloperRole"])
        # 官方 z.ai 与 openai 不动
        self.assertNotIn("compat", self._prov("zai-official")[0])
        self.assertNotIn("compat", self._prov("openai")[0])

    def test_idempotent_and_respects_existing_values(self):
        config.ensure_model_compat()
        before = self.models.read_text(encoding="utf-8")
        config.ensure_model_compat()  # 二次运行不再变化 (幂等)
        self.assertEqual(before, self.models.read_text(encoding="utf-8"))
        # 非强制字段尊重用户显式设置 (如用户确认某端点接受 reasoning_effort)
        cfg = json.loads(self.models.read_text(encoding="utf-8"))
        cfg["providers"]["tencent-tokenplan"]["models"][0]["compat"]["supportsReasoningEffort"] = True
        self.models.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        config.ensure_model_compat()
        cfg = json.loads(self.models.read_text(encoding="utf-8"))
        self.assertTrue(cfg["providers"]["tencent-tokenplan"]["models"][0]["compat"]["supportsReasoningEffort"])
        # SiliconFlow 的 developer 角色是端点事实: 即使用户误设 True 也强制纠正为 False
        cfg["providers"]["siliconflow"]["models"][0]["compat"]["supportsDeveloperRole"] = True
        self.models.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        config.ensure_model_compat()
        cfg = json.loads(self.models.read_text(encoding="utf-8"))
        self.assertFalse(cfg["providers"]["siliconflow"]["models"][0]["compat"]["supportsDeveloperRole"])


if __name__ == "__main__":
    unittest.main()
