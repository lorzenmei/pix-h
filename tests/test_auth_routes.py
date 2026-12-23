"""Offline unit tests for /api/auth/models and /api/auth/key (custom endpoint model fetching & key reuse)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import web_routes_extra

SAVED_TOKEN = "demo-saved-token-12345"
OVERRIDE_TOKEN = "demo-override-token-67890"


class AuthRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.pix_dir = self.base / "pix"
        self.agent_dir = self.base / "agent"
        self.pix_dir.mkdir(parents=True, exist_ok=True)
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self.enterContext(
            patch.multiple(
                config_store,
                PIX_DIR=self.pix_dir,
                PIX_CONFIG_FILE=self.pix_dir / "config.json",
                PI_AGENT_DIR=self.agent_dir,
                AUTH_FILE=self.agent_dir / "auth.json",
                MODELS_FILE=self.agent_dir / "models.json",
                SETTINGS_FILE=self.agent_dir / "settings.json",
            )
        )
        (self.agent_dir / "auth.json").write_text(
            json.dumps({"custom": {"type": "api_key", "key": SAVED_TOKEN}}),
            encoding="utf-8",
        )
        (self.agent_dir / "models.json").write_text(
            json.dumps({
                "providers": {
                    "custom": {
                        "baseUrl": "https://relay.example.com/v1",
                        "api": "openai-responses",
                        "apiKey": SAVED_TOKEN,
                        "models": [{"id": "old-model", "name": "old-model"}],
                    }
                }
            }),
            encoding="utf-8",
        )
        self.app = web.Application()
        web_routes_extra.register_extra_routes(self.app)
        self.client = await self.enterAsyncContext(TestClient(TestServer(self.app)))

    async def test_endpoint_snapshot_masks_secrets_and_limits_model_metadata(self):
        providers = config_store.load_custom_providers()
        providers['custom']['models'][0].update(input=['image'], reasoning=True, contextWindow=64000,
                                                headers={'Authorization': OVERRIDE_TOKEN})
        config_store.save_custom_providers(providers)
        result = await self.client.get('/api/auth')
        self.assertEqual(result.headers['Cache-Control'], 'no-store')
        body = await result.json()
        for secret in (SAVED_TOKEN, OVERRIDE_TOKEN):
            self.assertNotIn(secret, json.dumps(body))
        rows = {p['id']: p for p in body['providers']}
        self.assertTrue(rows['custom']['saved'])
        self.assertEqual(rows['custom']['details'], [{'id': 'old-model', 'contextWindow': 64000,
                                                      'vision': True, 'reasoning': True}])
        self.assertEqual(rows['deepseek']['preset_url'], 'https://api.deepseek.com/v1')
        self.assertFalse(rows['deepseek']['saved'])

    async def test_saved_key_cannot_move_to_another_url_or_duplicate_provider(self):
        body = {'provider': 'custom', 'base_url': 'https://another.example.test/v1'}
        with patch.object(config_store, 'fetch_openai_models') as fetch:
            for route in ('models', 'key'):
                resp = await self.client.post('/api/auth/' + route, json=body)
                self.assertEqual(resp.status, 400)
            fetch.assert_not_called()
        resp = await self.client.post('/api/auth/key', json={**body, 'api_key': OVERRIDE_TOKEN, 'create': True})
        self.assertEqual(resp.status, 409)
        self.assertEqual(config_store.read_auth()['custom']['key'], SAVED_TOKEN)
        self.assertEqual(config_store.load_custom_providers()['custom']['baseUrl'], 'https://relay.example.com/v1')

    async def test_oauth_tokens_are_not_api_keys(self):
        config_store.save_json(config_store.AUTH_FILE, {'custom': {'type': 'oauth', 'access': SAVED_TOKEN}})
        with patch.object(config_store, 'fetch_openai_models') as fetch:
            resp = await self.client.post('/api/auth/models', json={'provider': 'custom'})
            self.assertEqual(resp.status, 400)
            fetch.assert_not_called()
        resp = await self.client.post('/api/auth/key', json={'provider': 'custom', 'api_key': OVERRIDE_TOKEN})
        self.assertEqual(resp.status, 409)
        self.assertEqual(config_store.read_auth()['custom']['access'], SAVED_TOKEN)

    async def test_blank_key_preserves_environment_reference_and_does_not_copy_secret(self):
        providers = config_store.load_custom_providers()
        providers['custom']['apiKey'] = 'PIX_CREDENTIAL_TEST_REF'
        config_store.save_custom_providers(providers)
        config_store.save_json(config_store.AUTH_FILE, {})
        with patch.dict('os.environ', {'PIX_CREDENTIAL_TEST_REF': SAVED_TOKEN}):
            resp = await self.client.post('/api/auth/key', json={'provider': 'custom', 'models': 'old-model,new-model'})
        self.assertEqual(resp.status, 200)
        self.assertNotIn('custom', config_store.read_auth())
        self.assertEqual(config_store.load_custom_providers()['custom']['apiKey'], 'PIX_CREDENTIAL_TEST_REF')

    async def test_new_endpoint_and_rotation_preserve_models_and_protocol(self):
        body = {'provider': 'custom-2', 'api_key': OVERRIDE_TOKEN, 'api': 'openai-responses',
                'base_url': 'https://example.test/v1/responses', 'models': 'a,b,a', 'create': True}
        resp = await self.client.post('/api/auth/key', json=body)
        self.assertEqual(resp.status, 200)
        providers = config_store.load_custom_providers()
        new = providers['custom-2']
        self.assertEqual(new['baseUrl'], 'https://example.test/v1')
        self.assertEqual(new['api'], 'openai-responses')
        self.assertEqual([m['id'] for m in new['models']], ['a', 'b'])
        self.assertEqual(config_store.read_auth()['custom']['key'], SAVED_TOKEN)
        new['api'] = 'extension-protocol'
        config_store.save_custom_providers(providers)
        rotated = await self.client.post('/api/auth/key', json={'provider': 'custom-2', 'api_key': SAVED_TOKEN})
        self.assertEqual(rotated.status, 200)
        updated = config_store.load_custom_providers()['custom-2']
        self.assertEqual(updated['api'], 'extension-protocol')
        self.assertEqual(updated['models'], new['models'])
        self.assertEqual(updated['apiKey'], SAVED_TOKEN)

    async def test_probe_rejects_error_payload_without_forwarding_secret_on_redirect(self):
        from io import BytesIO
        with patch.object(config_store, '_open_url_with_system_proxy', return_value=BytesIO(b'{"error":"bad key"}')) as request:
            resp = await self.client.post('/api/auth/models', json={'provider': 'custom'})
        self.assertEqual(resp.status, 400)
        req = request.call_args.args[0]
        self.assertNotIn('Authorization', req.headers)
        self.assertNotIn('X-api-key', req.headers)
        self.assertEqual(req.get_header('Authorization'), 'Bearer ' + SAVED_TOKEN)

    async def test_delete_clears_only_the_matching_default(self):
        config_store.set_default_model('custom', 'old-model')
        for provider in ('unrelated', 'custom'):
            resp = await self.client.delete('/api/auth/key', json={'provider': provider})
            self.assertEqual(resp.status, 200)
            expected = ('custom', 'old-model') if provider == 'unrelated' else None
            self.assertEqual(config_store.get_default_model(), expected)

    async def test_fetch_models_uses_saved_key_for_custom_provider(self):
        seen: list[tuple[str, str]] = []

        def fake_fetch(base_url: str, api_key: str, timeout: float = 15.0):
            seen.append((base_url, api_key))
            return True, ["gpt-5.4", "gemini-3.8-flash"], ""

        with patch.object(config_store, "fetch_openai_models", side_effect=fake_fetch):
            resp = await self.client.post(
                "/api/auth/models",
                json={"provider": "custom", "base_url": "https://relay.example.com/v1", "api_key": ""},
            )
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["models"], ["gpt-5.4", "gemini-3.8-flash"])
            self.assertEqual(seen[-1], ("https://relay.example.com/v1", SAVED_TOKEN))

            resp2 = await self.client.post(
                "/api/auth/models",
                json={"base_url": "https://relay.example.com/v1/", "api_key": ""},
            )
            self.assertEqual(resp2.status, 200)
            self.assertEqual(seen[-1], ("https://relay.example.com/v1/", SAVED_TOKEN))

            resp3 = await self.client.post(
                "/api/auth/models",
                json={"provider": "custom", "base_url": "https://relay.example.com/v1", "api_key": OVERRIDE_TOKEN},
            )
            self.assertEqual(resp3.status, 200)
            self.assertEqual(seen[-1], ("https://relay.example.com/v1", OVERRIDE_TOKEN))

    async def test_fetch_models_missing_key_or_url_returns_clear_400(self):
        resp_no_url = await self.client.post("/api/auth/models", json={"provider": "brandnew", "base_url": "", "api_key": ""})
        self.assertEqual(resp_no_url.status, 400)
        self.assertIn("Base URL", (await resp_no_url.json())["error"])

        resp_no_key = await self.client.post(
            "/api/auth/models",
            json={"provider": "brandnew", "base_url": "https://unknown.example.com/v1", "api_key": ""},
        )
        self.assertEqual(resp_no_key.status, 400)
        self.assertIn("API Key", (await resp_no_key.json())["error"])

    async def test_save_key_reuses_saved_secret_when_updating_custom_models(self):
        resp = await self.client.post(
            "/api/auth/key",
            json={
                "provider": "custom",
                "api_key": "",
                "base_url": "https://relay.example.com/v1",
                "api": "openai-responses",
                "models": "gpt-5.4, gemini-3.8-flash",
            },
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["provider"], "custom")
        saved_models = [m["id"] for m in config_store.load_custom_providers()["custom"]["models"]]
        self.assertIn("gpt-5.4", saved_models)
        self.assertIn("gemini-3.8-flash", saved_models)


    async def test_models_only_custom_provider_listed_and_env_key_resolved(self):
        (self.agent_dir / "models.json").write_text(
            json.dumps({
                "providers": {
                    "models-only": {
                        "baseUrl": "https://only.example.com/v1",
                        "api": "openai-completions",
                        "apiKey": "TEST_PIX_CUSTOM_ENV_KEY",
                        "models": [{"id": "m1", "name": "m1"}],
                    }
                }
            }),
            encoding="utf-8",
        )
        resp_list = await self.client.get("/api/auth")
        self.assertEqual(resp_list.status, 200)
        ids = {p["id"]: p for p in (await resp_list.json())["providers"]}
        self.assertIn("models-only", ids)
        self.assertTrue(ids["models-only"]["configured"])

        seen: list[tuple[str, str]] = []
        with patch.dict("os.environ", {"TEST_PIX_CUSTOM_ENV_KEY": "resolved-env-secret"}), patch.object(
            config_store,
            "fetch_openai_models",
            side_effect=lambda u, k, timeout=15.0: (seen.append((u, k)) or True, ["m1", "m2"], ""),
        ):
            resp = await self.client.post(
                "/api/auth/models",
                json={"provider": "models-only", "base_url": "https://only.example.com/v1", "api_key": ""},
            )
            self.assertEqual(resp.status, 200)
            self.assertEqual(seen[-1], ("https://only.example.com/v1", "resolved-env-secret"))


if __name__ == "__main__":
    unittest.main()
