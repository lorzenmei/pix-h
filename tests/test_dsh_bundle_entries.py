"""Bundle component exclusions: switch one component (e.g. Agentero's Notes/Library panels) off on
the install record, reversibly, without touching the package or disabling the rest of the bundle."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)

import dsh_bundle  # noqa: E402
import dsh_sidecar as sidecar  # noqa: E402


def _pkg(name: str, deps: tuple[str, ...] = ()) -> dict:
    return {"name": name, "version": "1.0.0", "type": "module", "main": "index.js", "dependencies": dict.fromkeys(deps, "1.0.0")}


class BundleEntryToggleTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mods = self.root / "runtime" / "node_modules"
        self.mods.mkdir(parents=True)
        self.enterContext(patch.object(sidecar, "runtime_dir", return_value=self.root / "runtime"))
        self.enterContext(patch.object(sidecar, "dsh_home_dir", return_value=self.root / "home"))
        self.enterContext(patch.multiple(sidecar.config_store, PIX_DIR=self.root, PI_AGENT_DIR=self.root / "agent"))
        # A two-component bundle: parent + child A + child B, where B's client injects A.
        parent = self.mods / "demo-bundle"
        (parent / "lib").mkdir(parents=True)
        (parent / "lib" / "client.js").write_text("// client", encoding="utf8")
        (parent / "cordis.patch.yml").write_text(
            "- insert:\n    - {id: part-a, name: demo-bundle-a}\n    - {id: part-b, name: demo-bundle-b}\n", encoding="utf8")
        (parent / "package.json").write_text(json.dumps({
            **_pkg("demo-bundle", ("demo-bundle-a", "demo-bundle-b")), "dsh": {"bundle": {"patch": "./cordis.patch.yml"}}}), encoding="utf8")
        for name, inject in (("demo-bundle-a", []), ("demo-bundle-b", ["demo-bundle-a"])):
            d = self.mods / name
            (d / "lib").mkdir(parents=True)
            (d / "lib" / "client.js").write_text("// client", encoding="utf8")
            (d / "package.json").write_text(json.dumps({
                **_pkg(name), "dsh": {"client": {"entry": "./lib/client.js", "inject": inject, "platform": "web"}}}), encoding="utf8")
        row = dict(sidecar.inspect_installed_pkg("demo-bundle", rt_dir=self.root / "runtime"), installed_at=1, enabled=True)
        sidecar._save_installed_packages([row])

    def _entries(self) -> dict[str, bool]:
        rec = sidecar.list_installed_packages()[0]
        return {e["entry_id"]: e["enabled"] for e in dsh_bundle.expand_record(rec, self.root / "runtime")["bundle_entries"]}

    def test_disable_and_re_enable_one_component(self):
        self.assertEqual(self._entries(), {"part-a": True, "part-b": True})
        sidecar.set_entry_enabled("demo-bundle", "part-b", False)
        self.assertEqual(self._entries(), {"part-a": True, "part-b": False})
        self.assertEqual(sidecar.list_installed_packages()[0]["disabled_entries"], ["part-b"])
        # The package's own manifest is never rewritten.
        self.assertNotIn("disabled", (self.mods / "demo-bundle" / "cordis.patch.yml").read_text(encoding="utf8"))
        sidecar.set_entry_enabled("demo-bundle", "part-b", True)
        self.assertEqual(self._entries(), {"part-a": True, "part-b": True})
        self.assertEqual(sidecar.list_installed_packages()[0]["disabled_entries"], [])

    def test_rejects_unknown_component_and_disabling_everything(self):
        with self.assertRaises(ValueError):
            sidecar.set_entry_enabled("demo-bundle", "nope", False)
        with self.assertRaises(ValueError):
            sidecar.set_entry_enabled("not-installed", "part-a", False)
        sidecar.set_entry_enabled("demo-bundle", "part-b", False)
        with self.assertRaises(ValueError):
            sidecar.set_entry_enabled("demo-bundle", "part-a", False)
        self.assertEqual(self._entries(), {"part-a": True, "part-b": False}, "the last live component stays on")

    def test_non_bundle_packages_have_no_components(self):
        single = self.mods / "single"
        (single / "lib").mkdir(parents=True)
        (single / "lib" / "client.js").write_text("// c", encoding="utf8")
        (single / "package.json").write_text(json.dumps({
            **_pkg("single"), "dsh": {"client": {"entry": "./lib/client.js", "inject": [], "platform": "web"}}}), encoding="utf8")
        row = dict(sidecar.inspect_installed_pkg("single", rt_dir=self.root / "runtime"), installed_at=1, enabled=True)
        sidecar._save_installed_packages([*sidecar.list_installed_packages(), row])
        with self.assertRaises(ValueError):
            sidecar.set_entry_enabled("single", "main", False)

    def test_normalize_disabled_entries(self):
        self.assertEqual(dsh_bundle.normalize_disabled_entries(None), [])
        self.assertEqual(dsh_bundle.normalize_disabled_entries(["a", "b", "a"]), ["a", "b"])
        for bad in ("a", [1], [""], ["x" * 200], ["bad key with spaces"]):
            with self.assertRaises(ValueError):
                dsh_bundle.normalize_disabled_entries(bad)


if __name__ == "__main__":
    unittest.main()
