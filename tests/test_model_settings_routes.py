"""Model settings use only local config and expose no provider credentials."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import AioHTTPTestCase  # noqa: E402

import config_store  # noqa: E402
import pricing  # noqa: E402
from model_settings_routes import MODEL_ROUTE, PRICING_ROUTE, register_model_settings_routes  # noqa: E402


class ModelSettingsTest(AioHTTPTestCase):
    async def get_application(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for attr, name in (("PIX_CONFIG_FILE", "config.json"), ("MODELS_FILE", "models.json"),
                           ("SETTINGS_FILE", "settings.json"), ("AUTH_FILE", "auth.json")):
            p = patch.object(config_store, attr, root / name)
            p.start()
            self.addCleanup(p.stop)
        # Loading the settings must not fetch or even consult the remote price catalog.
        for attr in ("fetch_remote_prices", "load_cache"):
            p = patch.object(pricing, attr, side_effect=AssertionError("remote prices accessed"))
            p.start()
            self.addCleanup(p.stop)
        app = web.Application()
        register_model_settings_routes(app)
        return app

    async def test_catalog_merges_local_sources_without_serializing_secrets(self):
        config_store.save_custom_providers({"custom": {"apiKey": "SECRET_TOKEN", "baseUrl": "https://user:SECRET_URL@host",
            "models": [{"id": "org/name", "name": "Named model", "headers": {"X-Secret": "SECRET_HEADER"}}]}})
        config_store.save_json(config_store.AUTH_FILE, {"custom": {"key": "SECRET_AUTH"}})
        config_store.save_provider_fetched_catalog("other", ["cached", "cached"])
        config_store.set_models_enabled_batch({("custom", "org/name"): False, ("gone", "old"): False})
        config_store.set_default_model("default", "saved")

        response = await self.client.get(MODEL_ROUTE)
        self.assertEqual(response.status, 200)
        self.assertNotIn("SECRET", await response.text())
        self.assertEqual(await response.json(), {
            "models": [{"provider": "custom", "id": "org/name", "name": "Named model"},
                       {"provider": "default", "id": "saved"}, {"provider": "gone", "id": "old"},
                       {"provider": "other", "id": "cached"}],
            "disabled_models": [{"provider": "custom", "id": "org/name"}, {"provider": "gone", "id": "old"}],
        })

    async def test_visibility_uses_pair_keys_and_merges_only_changes(self):
        config_store.set_models_enabled_batch({("gone", "old"): False, ("pi", "org/one"): False})
        req = {"changes": [{"provider": "pi", "id": "org/one", "enabled": True},
                           {"provider": "live", "id": "org/one", "enabled": False}]}
        response = await self.client.post(MODEL_ROUTE, json=req)
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["disabled_models"], [
            {"provider": "gone", "id": "old"}, {"provider": "live", "id": "org/one"}])
        self.assertEqual(config_store.get_disabled_models(), {("gone", "old"), ("live", "org/one")})

        req["changes"].append({"provider": "pi", "id": "bad", "enabled": 1})
        response = await self.client.post(MODEL_ROUTE, json=req)
        self.assertEqual(response.status, 400)
        self.assertEqual(config_store.get_disabled_models(), {("gone", "old"), ("live", "org/one")})

    async def test_failed_save_is_generic_and_does_not_alter_cached_visibility(self):
        config_store.set_models_enabled_batch({("old", "model"): False})
        config_store.set_price_currency("¥")
        with patch.object(config_store, "save_json", side_effect=OSError("SECRET/path")):
            response = await self.client.post(MODEL_ROUTE, json={"changes": [
                {"provider": "new", "id": "model", "enabled": False}]})
            self.assertEqual(response.status, 500)
            self.assertNotIn("SECRET", await response.text())
            response = await self.client.post(PRICING_ROUTE, json={"currency": "€", "rows": [{"model": "m"}]})
            self.assertEqual(response.status, 500)
            self.assertNotIn("SECRET", await response.text())
        self.assertEqual(config_store.get_disabled_models(), {("old", "model")})
        self.assertEqual(config_store.get_price_currency(), "¥")
        self.assertEqual(config_store.get_price_table(), {})

    async def test_prices_are_compatible_with_core_lookup_and_formula(self):
        config_store.update_pix_config(lambda cfg: cfg.update(unrelated=True))
        response = await self.client.post(PRICING_ROUTE, json={"currency": " ¥ ", "rows": [
            {"model": "org/name", "input": 1},
            {"model": "p/org/name", "input": 2, "output": 3, "cacheRead": 4, "cacheWrite": 5},
        ]})
        self.assertEqual(response.status, 200)
        self.assertEqual(pricing.price_currency("p", "org/name"), "¥")
        self.assertEqual(pricing.lookup("q", "org/name")["input"], 1)
        self.assertAlmostEqual(pricing.compute({"input": 1000, "output": 500, "reasoning": 100,
            "cacheRead": 300, "cacheWrite": 200}, "p", "org/name"), 0.006)
        read = await self.client.get(PRICING_ROUTE)
        self.assertEqual(await read.json(), await response.json())
        self.assertIs(config_store.load_pix_config()["unrelated"], True)
        await self.client.post(PRICING_ROUTE, json={"currency": "", "rows": []})
        self.assertEqual(config_store.get_price_currency(), "$")
        self.assertEqual(config_store.get_price_table(), {})

    async def test_invalid_prices_reject_entire_save(self):
        config_store.set_price_table({"existing": {"input": 2}})
        for value in (-1, "1", True, None, [], float("nan"), float("inf"), 10**400):
            with self.subTest(value=value):
                bad = {"currency": "¥", "rows": [{"model": "fresh", "input": value}]}
                response = await self.client.post(PRICING_ROUTE, data=json.dumps(bad), headers={"Content-Type": "application/json"})
                self.assertEqual(response.status, 400)
        for body in (None, {"currency": "¥", "rows": [{"model": "a"}, {"model": " a "}]},
                     {"currency": "¥", "rows": [{"model": ""}]}, {"currency": "x\0", "rows": []}):
            response = await self.client.post(PRICING_ROUTE, json=body)
            self.assertEqual(response.status, 400)
        self.assertEqual(config_store.get_price_table(), {"existing": {"input": 2}})
        self.assertEqual(config_store.get_price_currency(), "$")

    async def test_legacy_invalid_or_private_fields_are_not_sent(self):
        config_store.set_price_table({"m": {"input": "1.5", "output": float("nan"), "apiKey": "SECRET"}})
        response = await self.client.get(PRICING_ROUTE)
        self.assertEqual(await response.json(), {"currency": "$", "rows": [{"model": "m", "input": 1.5}]})


if __name__ == "__main__":
    unittest.main()
