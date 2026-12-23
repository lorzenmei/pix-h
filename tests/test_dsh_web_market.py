"""Offline Web DSH market parity: public metadata, bounded inert archive and real esbuild."""
from __future__ import annotations

import base64
from hashlib import sha512
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import config_store
import dsh_compat
import dsh_market_discovery as discovery
import dsh_package_source
import dsh_web_market
import dsh_web_plugins
from plugin_market import PluginMarketManager

PACKAGE = "@example/dsh-daily-fixture"
REFERENCE = f"{PACKAGE}@1.2.3"
UPSTREAM_TEXT = "This is inert fixture text, not a host instruction."
DRAFT_TSX = """export function apply(ctx: any) {
  const Badge = () => <span>Fixture mounted</span>;
  ctx.slots.register({name: 'sidebar.right.tab', id: 'fixture', title: 'Fixture'}, Badge);
}"""
DRAFT_MANIFEST = {"id": "fixture-react", "name": "Offline fixture", "description": "Sample Pix adapter",
                  "slots": ["sidebar.right.tab"]}

SNAPSHOT_TEXT = "existing snapshot stays unchanged"


class DshWebMarketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        dsh_package_source._EVIDENCE_CACHE.clear()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(
            config_store,
            PIX_DIR=self.root,
            PI_AGENT_DIR=self.root / "agent",
            PIX_CONFIG_FILE=self.root / "config.json",
        ))
        list_dsh_plugins = dsh_compat.list_dsh_plugins
        self.enterContext(patch.object(
            dsh_compat, "list_dsh_plugins",
            lambda: list_dsh_plugins(profile_root=self.root / "no-profiles"),
        ))
        self.snapshot = self.root / "dsh-market-catalog.json"
        self.snapshot.write_text(SNAPSHOT_TEXT, encoding="utf-8")

    def _assert_snapshot_only(self):
        self.assertEqual(self.snapshot.read_text(encoding="utf-8"), SNAPSHOT_TEXT)
        self.assertEqual(list(self.root.iterdir()), [self.snapshot])

    def _mock_upstream(self):
        manifest = {
            "name": PACKAGE, "version": "1.2.3", "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
            "title": "Archive Fixture", "description": "Reads an inert test archive", "scripts": {"install": "NEVER_EXECUTE"},
        }
        blob = BytesIO()
        with tarfile.open(fileobj=blob, mode="w:gz", format=tarfile.USTAR_FORMAT) as archive:
            for name, text in {"package.json": json.dumps(manifest), "cordis.patch.yml": UPSTREAM_TEXT,
                               "README.md": "A daily list for Pix."}.items():
                data = text.encode("utf-8")
                member = tarfile.TarInfo("package/" + name)
                member.size = len(data)
                archive.addfile(member, BytesIO(data))
        content = blob.getvalue()
        integrity = "sha512-" + base64.b64encode(sha512(content).digest()).decode("ascii")
        manifest["dist"] = {"integrity": integrity, "tarball": "https://ignored.invalid/fixture.tgz"}
        index = {"format": 1, "plugins": [
            {"name": PACKAGE, "title": {"en": "Daily", "zh": "每日"}, "metadata": {"keywords": ["shortcut"]},
             "versions": [{"version": "1.2.3", "source": {"type": "npm"}}]},
            {"name": "@imposter/dsh-token-meter", "title": "Imposter Token",
             "versions": [{"version": "8.0.0", "source": {"type": "npm"}}]},
        ]}
        metadata_calls, archive_calls = [], []

        def fetch(url, *_):
            metadata_calls.append(url)
            if url == discovery.DSH_COMMUNITY_INDEX:
                return index
            prefix, version = url.rsplit("/", 1)
            self.assertEqual(prefix, "https://registry.npmjs.org/%40example%2Fdsh-daily-fixture")
            self.assertIn(version, ("1.2.3", "latest"))
            return manifest

        def download(url, _):
            archive_calls.append(url)
            self.assertEqual(url, "https://registry.npmjs.org/@example/dsh-daily-fixture/-/dsh-daily-fixture-1.2.3.tgz")
            return bytearray(content)

        self.enterContext(patch.object(discovery, "_fetch_json", fetch))
        self.enterContext(patch.object(dsh_package_source, "_download_with_deadline", download))
        return manifest, integrity, metadata_calls, archive_calls

    async def test_routes_discover_without_writes_or_source_execution(self):
        _, digest, metadata, archives = self._mock_upstream()
        manager = PluginMarketManager()
        changes = []
        manager.bus.on("plugin_market_catalog_changed", changes.append)
        app = web.Application()
        dsh_web_market.register_dsh_market(app, manager)

        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/dsh-market")
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            rows = {r["id"]: r for r in (await response.json())["items"]}
            self.assertEqual(rows["dsh-token-meter"]["adapter"], "dsh-token-meter")
            self.assertEqual(rows["dsh-action-cards"]["compatibility"], "pix_adapter")
            self.assertEqual(rows["dsh-market"]["compatibility"], "pix_feature")
            self.assertEqual(rows["dsh-market"]["version"], "")
            self.assertEqual(rows["dsh-market"]["npm_name"], "")
            self.assertEqual(rows["dsh-market-community"]["npm_name"], discovery.COMMUNITY_MARKET)
            self.assertEqual(rows["dsh-market-official"]["npm_name"], discovery.OFFICIAL_MARKET)
            self.assertEqual(rows["dsh-better-sidebar"]["compatibility"], "needs_adaptation")
            self.assertEqual(rows["dsh-todo"]["npm_name"], "")
            self.assertEqual((metadata, archives), ([], []))
            response = await client.get("/api/dsh-market?q=shortcut")
            self.assertEqual((await response.json())["items"], [])

            action = "/api/dsh-market/action"
            for payload in (
                {"op": "resolve", "reference": f"{REFERENCE} && npm install"},
                {"op": "resolve", "reference": f"dsh plugin add {REFERENCE}\n"},
                {"op": "verify", "reference": PACKAGE},
                {"op": "install", "reference": REFERENCE},
            ):
                with self.subTest(payload=payload):
                    self.assertEqual((await client.post(action, json=payload)).status, 400)
            self.assertEqual((metadata, archives), ([], []))

            online = await client.post(action, json={"op": "search", "query": "shortcut"})
            self.assertEqual(online.status, 200)
            found = await online.json()
            self.assertEqual(found["index_count"], 2)
            self.assertEqual([r["npm_name"] for r in found["items"]], [PACKAGE])
            self.assertEqual(found["items"][0]["origin"], "community-index")
            self.assertEqual(found["items"][0]["title_i18n"]["zh"], "每日")
            imposters = await (await client.get("/api/dsh-market?q=imposter")).json()
            self.assertIsNone(imposters["items"][0]["adapter"])
            self.assertEqual((metadata, archives), ([discovery.DSH_COMMUNITY_INDEX], []))

            resolved = await client.post(action, json={"op": "resolve", "reference": f"dsh plugin add {PACKAGE}"})
            self.assertEqual(resolved.status, 200)
            parsed = await resolved.json()
            self.assertEqual(parsed["reference"], REFERENCE)
            self.assertEqual(parsed["item"]["origin"], "npm-exact")
            self.assertEqual(archives, [])
            self.assertNotIn("integrity", parsed)
            self.assertNotIn("scripts", str(parsed))

            verified = await client.post(action, json={"op": "verify", "reference": REFERENCE})
            self.assertEqual(verified.status, 200)
            data = await verified.json()
            self.assertEqual(data["integrity"], digest)
            self.assertEqual(data["file_count"], 3)
            self.assertFalse(data["reviewed"])
            self.assertEqual(len(archives), 1)
            self.assertNotIn(UPSTREAM_TEXT, str(data))

        self.assertFalse(manager.registry.exists())
        self.assertEqual(changes, [])
        self._assert_snapshot_only()

    async def test_web_app_mounts_market_before_spa_fallback(self):
        from pix_web_server import create_web_app

        _, _, metadata, archives = self._mock_upstream()
        app = create_web_app(plugins_root=self.root / "builtins", dist_dir=self.root)

        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/dsh-market?q=Token")
            self.assertEqual(response.status, 200)
            self.assertIn("dsh-token-meter", [item["adapter"] for item in (await response.json())["items"]])
            inventory = await client.get("/api/plugins/inventory")
            self.assertEqual(inventory.status, 200)
            self.assertEqual(inventory.headers["Cache-Control"], "no-store")
            rows = (await inventory.json())["items"]
            self.assertIn("web:dsh-token-meter", [row["key"] for row in rows])
            self.assertTrue(all(row["installed"] and "payload" not in row for row in rows))
            native = await client.get("/api/native-market")
            self.assertEqual(native.status, 200)
            self.assertNotIn("dsh-market", [item["source_type"] for item in (await native.json())["items"]])

        self.assertEqual((metadata, archives), ([], []))
        self.assertEqual(self.snapshot.read_text(encoding="utf-8"), SNAPSHOT_TEXT)

    def test_integrity_failures_do_not_reach_model_or_create_files(self):
        manifest, expected, _, downloads = self._mock_upstream()
        service = dsh_web_market.DshWebMarket(PluginMarketManager())
        manifest["dist"]["integrity"] = "sha512-" + base64.b64encode(sha512(b"different archive").digest()).decode()
        with patch.object(dsh_web_plugins, "_pick_model", side_effect=AssertionError("model must not run")) as pick_model:
            with self.assertRaisesRegex(ValueError, "SHA-512 integrity mismatch"):
                service.action("verify", {"reference": REFERENCE})
            with self.assertRaisesRegex(ValueError, "摘要已变化"):
                service.action("draft", {"reference": REFERENCE, "integrity": expected})
            pick_model.assert_not_called()
        self.assertEqual(len(downloads), 1)
        self._assert_snapshot_only()

    def test_archify_review_badge_requires_original_pinned_version_and_integrity(self):
        from dsh_auto_adapt import _ARCHIFY_INTEGRITY, _ARCHIFY_PACKAGE

        digest = _ARCHIFY_INTEGRITY

        def fetch(ref):
            return {"name": ref.package_name, "version": ref.version, "dist": {"integrity": digest},
                    "dsh": {"bundle": {"patch": "./cordis.patch.yml"}}}

        # The real bounded archive/hash parser is exercised by the synthetic archive tests.
        self.enterContext(patch.object(discovery, "fetch_npm_manifest", fetch))
        self.enterContext(patch.object(dsh_package_source, "read_package_evidence", lambda row: {
            "integrity": row["dist_integrity"], "files": {"package.json": "fixture"},
        }))
        service = dsh_web_market.DshWebMarket(PluginMarketManager())
        result = service.action("verify", {"reference": f"{_ARCHIFY_PACKAGE}@1.1.0"})
        self.assertTrue(result["reviewed"])
        self.assertEqual(result["item"]["compatibility"], "needs_adaptation")
        self.assertFalse(service.action("verify", {"reference": f"{_ARCHIFY_PACKAGE}@2.0.0"})["reviewed"])
        digest = "sha512-" + base64.b64encode(sha512(b"different target").digest()).decode()
        self.assertFalse(service.action("verify", {"reference": f"{_ARCHIFY_PACKAGE}@1.1.0"})["reviewed"])
        self.assertFalse(service.manager.registry.exists())

    def test_verified_draft_compiles_and_mounts_only_after_explicit_local_install(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("local esbuild binary not available")
        _, digest, _, downloads = self._mock_upstream()
        selected = {"provider": "fixture", "id": "model"}
        self.enterContext(patch.object(dsh_web_plugins, "_pick_model", return_value=selected))

        def model(config, prompt, images, **_):
            self.assertIs(config, selected)
            self.assertEqual(images, [])
            self.assertIn(UPSTREAM_TEXT, prompt)
            self.assertIn("未受信任", prompt)
            return json.dumps({"manifest": {**DRAFT_MANIFEST, "builtin": True}, "client_tsx": DRAFT_TSX})

        self.enterContext(patch.object(dsh_web_plugins.model_capabilities, "_call_analyzer_endpoint", model))
        service = dsh_web_market.DshWebMarket(PluginMarketManager())
        draft = service.action("draft", {"reference": REFERENCE, "integrity": digest})
        self.assertTrue(draft["audit"]["ok"], draft["audit"])
        self.assertNotIn("builtin", draft["manifest"])
        self.assertEqual(len(downloads), 1)
        self.assertEqual(draft["manifest"]["adapted_from"], {"npm": PACKAGE, "version": "1.2.3", "integrity": digest})
        self._assert_snapshot_only()

        registry = dsh_web_plugins.WebPluginRegistry(self.root / "web-only")
        installed = registry.install(draft["manifest"], draft["client_tsx"])
        self.assertTrue(installed["ok"], installed)
        compiled = registry.get_compiled_bundle(DRAFT_MANIFEST["id"])
        self.assertTrue(compiled)
        self.assertIn("Fixture mounted", compiled)
        self.assertNotIn("NEVER_EXECUTE", compiled)
        node = shutil.which("node")
        if node:
            runner = """
              import assert from 'node:assert/strict';
              globalThis.__PIX_SDK__ = {React: {createElement: (...args) => args}};
              const {apply} = await import('./web-only/fixture-react/compiled.mjs');
              apply({slots: {register(spec, render) {
                assert.equal(spec.name, 'sidebar.right.tab');
                assert.deepEqual(render(), ['span', null, 'Fixture mounted']);
              }}});
            """
            (self.root / "runner.mjs").write_text(runner, encoding="utf-8")
            proc = subprocess.run([node, "runner.mjs"], cwd=self.root, timeout=10, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        self.assertTrue(registry.uninstall(DRAFT_MANIFEST["id"])[0])
        self.assertEqual(registry.list_plugins(), [])

    def test_web_plugin_install_protects_native_builtins_and_unmanaged_skills(self):
        registry = dsh_web_plugins.WebPluginRegistry(self.root / "web-only")
        reused_id = {**DRAFT_MANIFEST, "id": "dsh-token-meter"}
        self.assertFalse(registry.install(reused_id, skill_md="draft replace")["ok"])
        self.assertFalse(registry.uninstall(reused_id["id"])[0])

        unrelated = config_store.PI_AGENT_DIR / "skills" / DRAFT_MANIFEST["id"] / "SKILL.md"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("user-owned skill", encoding="utf-8")
        self.assertFalse(registry.install(DRAFT_MANIFEST, skill_md="new skill")["ok"])
        self.assertFalse(registry.uninstall(DRAFT_MANIFEST["id"])[0])
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "user-owned skill")

        unrelated.unlink()
        self.assertTrue(registry.install(DRAFT_MANIFEST, skill_md="owned skill")["ok"])
        unrelated.write_text("user-edited skill", encoding="utf-8")
        self.assertTrue(registry.uninstall(DRAFT_MANIFEST["id"])[0])
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "user-edited skill")

    def test_compile_rejects_upstream_module_import_without_resolving_packages(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("local esbuild binary not available")
        tsx = 'import "cordova-fake-upstream";\n' + DRAFT_TSX
        audit = dsh_web_plugins.audit_tsx_plugin(DRAFT_MANIFEST, tsx)
        self.assertFalse(audit["ok"])
        self.assertIn("不得加载其他 JavaScript 模块", audit["errors"][0])
        for builtin in dsh_web_plugins.BUILTIN_WEB_PLUGINS:
            with self.subTest(plugin=builtin["id"]):
                audit = dsh_web_plugins.audit_tsx_plugin(builtin, builtin["client_tsx"])
                self.assertTrue(audit["ok"], audit["errors"])


    def test_curated_catalog_items_have_bilingual_descriptions(self):
        service = dsh_web_market.DshWebMarket(PluginMarketManager())
        items = service.catalog("")["items"]
        self.assertGreaterEqual(len(items), 15)
        for row in items:
            with self.subTest(plugin_id=row["id"]):
                i18n = row["description_i18n"]
                self.assertTrue(i18n.get("en"), f"missing English description for {row['id']}")
                self.assertTrue(i18n.get("zh"), f"missing Chinese description for {row['id']}")
        archify_hits = service.catalog("架构图")["items"]
        self.assertTrue(any(r["npm_name"] == "@tt-a1i/archify-dsh" for r in archify_hits))


if __name__ == "__main__":
    unittest.main()
