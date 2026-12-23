"""The wallpaper migration only changes the known local AI adaptation."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths
setup_paths(ROOT)

import dsh_wallpaper_fix as fix
import dsh_web_plugins


class WallpaperFixTest(unittest.TestCase):
    def test_replaces_known_draft_with_real_esm_and_preserves_settings(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("esbuild not available")
        with TemporaryDirectory() as folder:
            root = Path(folder) / "web_plugins"
            pdir = root / fix.PLUGIN_ID
            pdir.mkdir(parents=True)
            manifest = dict(id=fix.PLUGIN_ID, name="Wallpaper", description="Background",
                            version="1.0.0", enabled=False, builtin=False, level=2,
                            adapted_from=fix._UPSTREAM, slots=["sidebar.right.tab"], rev=fix._LEGACY_REV)
            (pdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            old_source, old_bundle = b"fixture old source\n", b"fixture old compiled\n"
            source, bundle = pdir / "client.tsx", pdir / "compiled.mjs"
            source.write_bytes(old_source)
            bundle.write_bytes(old_bundle)
            storage = root.parent / "web_plugin_storage" / (fix.PLUGIN_ID + ".json")
            storage.parent.mkdir()
            stored = b'{"dsh_shell_wallpaper_v1":{"imageUrl":"fixture","panelAlpha":0.4}}'
            storage.write_bytes(stored)

            with patch.multiple(fix, _LEGACY_SOURCE_SHA256=hashlib.sha256(old_source).hexdigest(),
                                _LEGACY_BUNDLE_SHA256=hashlib.sha256(old_bundle).hexdigest()):
                source.write_bytes(b"local edits")
                self.assertFalse(fix.repair_shell_wallpaper(root))
                self.assertEqual(source.read_bytes(), b"local edits")
                source.write_bytes(old_source.replace(b"\n", b"\r\n"))
                self.assertTrue(fix.repair_shell_wallpaper(root))
                self.assertFalse(fix.repair_shell_wallpaper(root))

            updated = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["id"], manifest["id"])
            self.assertEqual(updated["adapted_from"], manifest["adapted_from"])
            self.assertFalse(updated["enabled"])
            self.assertEqual(updated["version"], "1.0.1")
            self.assertEqual(updated["rev"], hashlib.sha256(bundle.read_bytes()).hexdigest()[:12])
            self.assertIn(b"globalThis.__PIX_SDK__.React.createElement", bundle.read_bytes())
            self.assertEqual(storage.read_bytes(), stored)
            backup = json.loads((pdir / ".pix-wallpaper-legacy.json").read_text(encoding="utf-8"))
            self.assertEqual(backup["manifest"], manifest)
            self.assertEqual(backup["compiled_js"], old_bundle.decode())

    def test_repair_dsh_pet_upgrades_sidebar_only_draft_and_is_idempotent(self):
        if dsh_web_plugins._find_esbuild() is None:
            self.skipTest("esbuild not available")
        with TemporaryDirectory() as folder:
            root = Path(folder) / "web_plugins"
            pdir = root / "dsh-blue-fish-pet"
            pdir.mkdir(parents=True)
            manifest = {
                "id": "dsh-blue-fish-pet",
                "name": "蓝色大肥鱼桌宠 (DSH)",
                "description": "旧静态版本",
                "version": "1.0.0",
                "enabled": True,
                "builtin": False,
                "level": 2,
                "adapted_from": {"npm": "dsh-pet", "version": "0.4.9"},
                "slots": ["sidebar.right.tab"],
                "rev": "oldrev",
            }
            (pdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (pdir / "client.tsx").write_text("export function apply(ctx: any) {}", encoding="utf-8")
            (pdir / "compiled.mjs").write_text("export function apply() {}", encoding="utf-8")

            self.assertTrue(fix.repair_dsh_pet(root))
            self.assertFalse(fix.repair_dsh_pet(root))  # idempotent once shell.overlay is present

            updated = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["id"], "dsh-blue-fish-pet")
            self.assertTrue(updated["enabled"])
            self.assertEqual(updated["slots"], ["shell.overlay", "sidebar.right.tab"])
            compiled = (pdir / "compiled.mjs").read_text(encoding="utf-8")
            self.assertIn("shell.overlay", compiled)
            self.assertIn("pix-pet-actor", compiled)
            self.assertTrue((pdir / ".pix-pet-legacy.json").is_file())
