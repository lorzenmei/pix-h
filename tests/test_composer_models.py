"""Offline composer preference, model ordering and extension request-hook fixtures."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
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
from composer_models import (  # noqa: E402
    COMPOSER_MODELS_ROUTE, SessionBoost, choose_default_model, register_composer_model_routes,
)


MAIN = {"provider": "primary", "id": "org/gpt-5"}
BACKUP = {"provider": "backup", "id": "org/gpt-5"}
OTHER = {"provider": "other", "id": "gemini-3-pro"}


def key(row):
    return row["provider"], row["id"]


class ComposerPreferencesTest(AioHTTPTestCase):
    async def get_application(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for attr, name in (("PIX_CONFIG_FILE", "config.json"), ("MODELS_FILE", "models.json"),
                           ("SETTINGS_FILE", "settings.json"), ("AUTH_FILE", "auth.json")):
            p = patch.object(config_store, attr, root / name)
            p.start()
            self.addCleanup(p.stop)
        app = web.Application()
        register_composer_model_routes(app)
        return app

    async def change(self, **payload):
        response = await self.client.post(COMPOSER_MODELS_ROUTE, json=payload)
        self.assertEqual(response.status, 200, await response.text())
        return await response.json()

    async def test_legacy_default_and_exclusive_star_slots(self):
        config_store.save_json(config_store.SETTINGS_FILE, {"transport": "websocket"})
        config_store.set_default_model(*key(MAIN), thinking_level="xhigh")
        self.assertEqual((await (await self.client.get(COMPOSER_MODELS_ROUTE)).json())["primary"], MAIN)
        state = await self.change(slot="secondary", model=BACKUP)
        self.assertEqual((state["primary"], state["secondary"]), (MAIN, BACKUP))
        # Promotion does not implicitly swap or retain two stars on the same row.
        state = await self.change(slot="primary", model=BACKUP)
        self.assertEqual((state["primary"], state["secondary"]), (BACKUP, None))
        self.assertEqual(config_store.get_default_model(), key(BACKUP))
        state = await self.change(slot="secondary", model=BACKUP)
        self.assertEqual((state["primary"], state["secondary"]), (None, BACKUP))
        self.assertIsNone(config_store.get_default_model())
        config_store.set_default_model(*key(BACKUP))
        state = await (await self.client.get(COMPOSER_MODELS_ROUTE)).json()
        self.assertEqual((state["primary"], state["secondary"]), (BACKUP, None))
        self.assertEqual(config_store.read_settings()["transport"], "websocket")
        self.assertEqual(config_store.get_default_thinking_level(), "xhigh")

    async def test_resolution_uses_exact_authenticated_pair_and_preserves_history(self):
        config_store.set_default_model(*key(MAIN))
        await self.change(slot="secondary", model=BACKUP)
        self.assertEqual(choose_default_model([BACKUP, MAIN, OTHER]), key(MAIN))
        self.assertEqual(choose_default_model([OTHER, BACKUP]), key(BACKUP))
        self.assertEqual(choose_default_model([MAIN, BACKUP], explicit=key(BACKUP)), key(BACKUP))
        self.assertIsNone(choose_default_model([MAIN], explicit=key(BACKUP)))
        self.assertIsNone(choose_default_model([MAIN, BACKUP], resuming=True))
        self.assertEqual(choose_default_model([OTHER], resuming=True, explicit=key(OTHER)), key(OTHER))
        config_store.set_models_enabled_batch({key(MAIN): False})
        self.assertEqual(choose_default_model([MAIN, BACKUP, OTHER]), key(BACKUP))
        self.assertIsNone(choose_default_model([OTHER], pi_model=OTHER))
        self.assertEqual(choose_default_model([MAIN, OTHER], pi_model=MAIN), key(OTHER))
        self.assertIsNone(choose_default_model([MAIN], pi_model=MAIN))
        self.assertIsNone(choose_default_model([], pi_model=MAIN))
        self.assertEqual(config_store.get_default_model(), key(MAIN))

    async def test_modalities_reuse_config_and_restrict_catalog_output(self):
        config_store.save_custom_providers({"other": {"apiKey": "SECRET_KEY", "baseUrl": "https://SECRET_HOST.invalid",
            "api": "google-generative-ai", "models": [{"id": OTHER["id"], "input": ["text", "image"],
                "name": "Gemini fixture", "headers": {"token": "SECRET_TOKEN"}}]},
            "unconfigured": {"baseUrl": "https://offline.invalid", "models": [{"id": "gemini-3-pro"}]}})
        config_store.set_modality_default_model("image", *key(OTHER), thinking_level="medium")
        response = await self.client.get(COMPOSER_MODELS_ROUTE)
        state = await response.json()
        self.assertNotIn("SECRET", await response.text())
        self.assertEqual(state["models"], [{**OTHER, "name": "Gemini fixture",
                                           "modalities": ["image", "pdf", "audio", "video"]}])
        self.assertEqual(state["modalities"]["image"], {"model": OTHER, "thinking": "medium"})
        self.assertEqual(state["modalities"]["video"], {"model": None, "thinking": "low"})
        state = await self.change(modality="audio", model=OTHER, thinking="off")
        self.assertEqual(config_store.get_modality_default_model("audio"), key(OTHER))
        self.assertEqual(state["modalities"]["audio"]["thinking"], "off")
        state = await self.change(modality="audio", thinking="high")
        self.assertEqual(state["modalities"]["audio"], {"model": OTHER, "thinking": "high"})
        state = await self.change(modality="audio", model=None)
        self.assertIsNone(config_store.get_modality_default_model("audio"))
        self.assertEqual(state["modalities"]["audio"], {"model": None, "thinking": "high"})
        config_store.set_models_enabled_batch({key(OTHER): False})
        self.assertEqual((await (await self.client.get(COMPOSER_MODELS_ROUTE)).json())["models"], [])

    async def test_invalid_payload_and_failed_star_write_do_not_modify_preferences(self):
        config_store.set_default_model(*key(MAIN))
        await self.change(slot="secondary", model=BACKUP)
        invalid = [{"slot": "third", "model": MAIN}, {"slot": "primary", "model": {**MAIN, "token": "no"}},
                   {"slot": "primary", "model": {**MAIN, "id": "invalid\x00"}}, {"modality": "text", "model": None},
                   {"modality": "audio", "thinking": None}, {"modality": "image", "thinking": []}]
        for body in invalid:
            self.assertEqual((await self.client.post(COMPOSER_MODELS_ROUTE, json=body)).status, 400, body)
        before = config_store.read_settings()
        with patch.object(config_store, "save_json", side_effect=OSError("SECRET/path")):
            response = await self.client.post(COMPOSER_MODELS_ROUTE, json={"slot": "primary", "model": BACKUP})
        self.assertEqual(response.status, 500)
        self.assertNotIn("SECRET", await response.text())
        self.assertEqual(config_store.read_settings(), before)


class BoostTest(unittest.TestCase):
    GPT = {"id": "gpt-5", "api": "openai-responses"}
    NOT_GPT = {"id": "gpt-5-audio", "api": "openai-responses"}

    def test_per_process_state_is_isolated_and_failure_is_not_optimistic(self):
        one, two = SessionBoost(), SessionBoost()
        self.addCleanup(one.close)
        self.addCleanup(two.close)
        args, env = [], {"PIX_GPT_BOOST_FILE": "unrelated-parent-state.json"}
        args2, env2 = [], {}
        self.assertTrue(one.prepare_launch(args, env))
        self.assertTrue(two.prepare_launch(args2, env2))
        self.assertEqual(args, ["--extension", config_store.asset_path("extensions/gpt_boost.mjs")])
        path, path2 = Path(env["PIX_GPT_BOOST_FILE"]), Path(env2["PIX_GPT_BOOST_FILE"])
        self.assertNotEqual(path, path2)
        self.assertFalse(one.set_enabled(True, self.NOT_GPT))
        self.assertFalse(one.set_enabled(1, self.GPT))
        self.assertTrue(one.set_enabled(True, self.GPT))
        self.assertEqual(config_store.load_json(path, {}), {"enabled": True})
        self.assertEqual(config_store.load_json(path2, {}), {"enabled": False})
        with patch.object(config_store, "save_json", side_effect=OSError):
            self.assertFalse(one.set_enabled(False))
        self.assertTrue(one.enabled)
        self.assertTrue(one.set_enabled(False))
        one.close()
        self.assertFalse(path.exists())
        self.assertFalse(one.supported(self.GPT))
        self.assertTrue(path2.exists())

    def test_missing_extension_removes_inherited_state_and_disables_boost(self):
        boost = SessionBoost()
        self.addCleanup(boost.close)
        args, env = ["--mode", "rpc"], {"PIX_GPT_BOOST_FILE": "unrelated-parent-state.json"}
        with patch.object(config_store, "asset_path", return_value="missing-boost-extension.mjs"):
            self.assertFalse(boost.prepare_launch(args, env))
        self.assertEqual(args, ["--mode", "rpc"])
        self.assertNotIn("PIX_GPT_BOOST_FILE", env)
        self.assertFalse(boost.set_enabled(True, self.GPT))

    @unittest.skipUnless(shutil.which("node"), "Node is needed to execute the bundled Pi extension")
    def test_actual_existing_extension_receives_the_state_and_applies_priority(self):
        boost = SessionBoost()
        self.addCleanup(boost.close)
        args, env = [], os.environ.copy()
        self.assertTrue(boost.prepare_launch(args, env))
        self.assertTrue(boost.set_enabled(True, self.GPT))
        # Call the actual Pi hook offline: no request transport, credentials, or CLI.
        script = r'''
            import assert from 'node:assert/strict';
            import { pathToFileURL } from 'node:url';
            const extension = (await import(pathToFileURL(process.argv[1]).href)).default;
            let hook;
            extension({ on(event, handler) {
              assert.equal(event, 'before_provider_request');
              hook = handler;
            }});
            const event = { payload: { messages: ['fixture'] } };
            const model = { id: 'gpt-5', api: 'openai-responses' };
            const result = hook(event, { model });
            if (process.argv[2] === 'on') {
              assert.deepEqual(result, { messages: ['fixture'], service_tier: 'priority' });
              assert.equal(hook(event, { model: { ...model, id: 'gpt-5-audio' } }), undefined);
              assert.equal(hook(event, { model: { ...model, api: 'anthropic-messages' } }), undefined);
            } else {
              assert.equal(result, undefined);
            }
            assert.deepEqual(event, { payload: { messages: ['fixture'] } });
        '''
        for state in ("on", "off"):
            if state == "off":
                self.assertTrue(boost.set_enabled(False))
            proc = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, args[-1], state],
                                  env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
