"""Session cost compatibility: pi reports cost=0 for models missing from its catalog.

Pix must fall back to its own price table (local overrides + official catalog cache) exactly like
native Pix's `_on_session_stats`, and keep the currency/estimated flags the token-meter UI uses.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import pix_web_server  # noqa: E402
import pricing  # noqa: E402


def _stats(cost=0, tokens=None):
    return {
        "success": True, "command": "get_session_stats",
        "data": {
            "cost": cost,
            "tokens": tokens or {"input": 1000, "output": 500, "cacheRead": 200000,
                                 "cacheWrite": 0, "total": 201500},
            "contextUsage": {"tokens": 383900, "contextWindow": 1_050_000},
        },
    }


def _session(provider="custom", model_id="deepseek-v4-flash"):
    s = object.__new__(pix_web_server.AsyncPiSession)
    s._model = {"provider": provider, "id": model_id}
    return s


class SessionCostDecorationTests(unittest.TestCase):
    def test_pi_catalog_cost_is_kept_and_not_marked_estimated(self):
        out = _session()._decorate_session_stats(_stats(cost=0.1234))
        self.assertAlmostEqual(out["data"]["cost"], 0.1234)
        self.assertFalse(out["data"]["costEstimated"])
        self.assertTrue(out["data"]["costCurrency"])

    def test_zero_cost_is_filled_from_pix_pricing(self):
        with patch.object(pix_web_server.pricing, "compute", return_value=0.0021), \
                patch.object(pix_web_server.pricing, "price_currency", return_value="$"):
            out = _session()._decorate_session_stats(_stats(cost=0))
        self.assertAlmostEqual(out["data"]["cost"], 0.0021)
        self.assertTrue(out["data"]["costEstimated"])
        self.assertEqual(out["data"]["costCurrency"], "$")

    def test_unknown_model_stays_zero_without_faking_a_price(self):
        with patch.object(pix_web_server.pricing, "compute", return_value=None):
            out = _session("custom", "totally-unknown-model")._decorate_session_stats(_stats(cost=0))
        self.assertEqual(out["data"]["cost"], 0.0)
        self.assertFalse(out["data"]["costEstimated"])

    def test_object_cost_shape_is_understood(self):
        rec = _stats(cost={"total": 0.5})
        out = _session()._decorate_session_stats(rec)
        self.assertAlmostEqual(out["data"]["cost"], 0.5)
        self.assertFalse(out["data"]["costEstimated"])


class PricingCacheFallbackTests(unittest.TestCase):
    def test_stale_catalog_cache_still_estimates_known_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "pricing_cache.json"
            cache.write_text(json.dumps({
                "fetched_at": time.time() - 30 * 86400,  # older than the 7-day TTL
                "source": "test",
                "prices": {
                    "deepseek/deepseek-v4-flash": {
                        "input": 0.3, "output": 1.2, "cacheRead": 0.006, "cacheWrite": 0.0,
                    },
                },
            }), encoding="utf-8")
            with patch.object(pricing, "CACHE_PATH", cache), \
                    patch.object(pricing, "cache_info", wraps=pricing.cache_info), \
                    patch.object(pricing, "_CI_MEM", None), \
                    patch.object(pricing, "_MEM_PRICES", None), \
                    patch.object(pricing, "_canon_memo", None):
                value = pricing.compute(
                    {"input": 1000, "output": 500, "cacheRead": 200000},
                    "custom", "deepseek-v4-flash")
        # (1000*0.3 + 500*1.2 + 200000*0.006) / 1e6
        self.assertAlmostEqual(value, 0.0021, places=8)


if __name__ == "__main__":
    unittest.main()
