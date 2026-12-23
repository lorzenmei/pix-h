"""Offline fixtures for metadata-only `pix plugin add --plan`."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "plugins"))
import dsh_market_discovery as discovery
import dsh_plugin_command as cli


class NpmPlanTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "name": "@fixture/plugin", "version": "1.2.3",
            "dsh": {"bundle": {"patch": "./bundle.yml"}},
            "exports": {".": {"import": "./lib/index.js"}, "./client": "./lib/client.js"},
            "dependencies": {"a": "1.0.0"}, "peerDependencies": {"b": "*"},
            "optionalDependencies": {"c": "*"}, "scripts": {"install": "not-for-display"},
        }
        self.fetch = self.enterContext(patch.object(discovery, "_fetch_json", return_value=self.manifest))
        self.enterContext(patch.dict(sys.modules, {"plugin_market": None, "dsh_sidecar": None}))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected subprocess")))

    def plan(self, *options, package="@fixture/plugin@1.2.3", expected=3):
        with redirect_stdout(io.StringIO()) as output:
            rc = cli.run_plugin_command(["plugin", "add", package, "--json", "--plan", *options])
        result = json.loads(output.getvalue())
        self.assertEqual(rc, expected, result)
        self.assertFalse(result["installed"])
        self.assertEqual(result["mode"], "plan")
        return result

    def test_scoped_exact_version_and_static_diagnostics(self):
        result = self.plan(expected=0)
        self.fetch.assert_called_once()
        self.assertEqual(self.fetch.call_args.args[0], "https://registry.npmjs.org/%40fixture%2Fplugin/1.2.3")
        self.assertEqual(result["status"], "ready")
        self.assertFalse(result["runtime_verified"])
        self.assertEqual(result["host_entry"], "lib/index.js")
        self.assertEqual(result["client_entry"], "lib/client.js")
        self.assertEqual(result["dependencies"], ["a", "b", "c"])
        self.assertEqual(result["missing_capabilities"], [])
        self.assertIn("install", " ".join(result["limitations"]))
        self.assertNotIn("not-for-display", str(result))

    def test_official_bundle_only_reports_host_gaps(self):
        self.manifest.update(name=discovery.OFFICIAL_MARKET, exports={})
        result = self.plan(package=discovery.OFFICIAL_MARKET)
        self.assertEqual(result["status"], "unsupported")
        self.assertTrue({"动态 Cordis 配置", "plugin manager", "remote"} <= set(result["missing_capabilities"]))
        self.assertEqual(discovery.market_requirements("@other/plugin"), [])
        self.assertEqual(discovery.market_requirements(discovery.LEGACY_MARKET), [])

    def test_bundle_only_static_plan_cannot_claim_runtime_verification(self):
        self.manifest.update(exports={})
        plan = self.plan(expected=0)
        self.assertFalse(plan['runtime_verified'])
        self.assertIn('insert', ' '.join(plan['limitations']))
        self.assertEqual(self.fetch.call_count, 1)

    def test_reject_mismatched_invalid_or_incomplete_metadata(self):
        for changes in ({"name": "other"}, {"version": "1.2.4"}, {"version": "invalid"}, {"dsh": {}},
                        {"dsh": {"bundle": {"patch": "../patch.yml"}}}, {"exports": {".": "../run.js"}},
                        {"dependencies": ["invalid"]}):
            with self.subTest(changes=changes):
                self.fetch.return_value = {**self.manifest, **changes}
                self.assertEqual(self.plan()["status"], "unsupported")

    def test_legacy_404_has_guidance_without_retry_or_alias_install(self):
        self.fetch.side_effect = HTTPError("", 404, "Not Found", {}, None)
        result = self.plan(package=discovery.LEGACY_MARKET)
        self.fetch.assert_called_once()
        self.assertEqual(result["status"], "not_found")
        self.assertIn("404", result["message"])
        self.assertIn(discovery.COMMUNITY_MARKET, result["message"])
        self.assertIn(discovery.OFFICIAL_MARKET, result["message"])

    def test_offline_does_not_connect_or_create_market_transaction(self):
        self.assertEqual(self.plan("--offline")["status"], "unresolved")
        self.fetch.assert_not_called()

    def test_market_adaptation_does_not_authorize_sidecar_install(self):
        self.manifest["name"] = "@deepseek-ai/dsh-context"
        result = self.plan("--profile", "desktop", package=self.manifest["name"])
        self.fetch.assert_called_once()
        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["version"], "1.2.3")

    def test_timeout_is_not_ready(self):
        self.fetch.side_effect = TimeoutError("fixture")
        self.assertEqual(self.plan()["status"], "unresolved")
        self.assertEqual(self.fetch.call_count, 2)

    def test_market_only_accepts_the_verified_client(self):
        self.assertEqual(self.plan(package=discovery.COMMUNITY_MARKET + '@1.2.3')['status'], 'unsupported')
        self.fetch.assert_not_called()
        self.manifest.update(name=discovery.COMMUNITY_MARKET, version=discovery.MARKET_VERSION)
        plan = self.plan(package=discovery.COMMUNITY_MARKET, expected=0)
        self.assertEqual(plan['adapter'], discovery.MARKET_ADAPTER)
        self.assertEqual(plan['host_entry'], '')
        self.assertIn('AI 代装', plan['missing_capabilities'])

    def test_text_output_distinguishes_static_from_runtime(self):
        self.manifest.update(name=discovery.COMMUNITY_MARKET, version=discovery.MARKET_VERSION)
        with redirect_stdout(io.StringIO()) as output:
            rc = cli.run_plugin_command(["plugin", "--plan", "add", discovery.COMMUNITY_MARKET])
        self.assertEqual(rc, 0)
        text = output.getvalue()
        for expected in ("不保证可运行", "host=-, client=lib/client.js", "Dependencies: -", "AI 代装"):
            self.assertIn(expected, text)
