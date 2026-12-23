"""简约模式 (minimal_ui): a display preference stored in pix config, exposed through /api/settings.

The renderer side is covered by the Electron probe in web-ui/tests/minimal-ui-electron.cjs; this
checks the host contract: defaults to off, round-trips as a strict boolean, and never leaks into
other settings.
"""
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

import config_store as config  # noqa: E402


class MinimalUiSettingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.enterContext(patch.multiple(config, PIX_DIR=root, HOME=root, IS_TEST_MODE=False))
        self.enterContext(patch.dict(os.environ, HOME=str(root), USERPROFILE=str(root)))

    def test_defaults_to_off_and_round_trips(self):
        self.assertFalse(config.get_minimal_ui(), 'experimental modes must be opt-in')
        config.set_minimal_ui(True)
        self.assertTrue(config.get_minimal_ui())
        config.set_minimal_ui(False)
        self.assertFalse(config.get_minimal_ui())
        # Only a boolean is ever written; the setter coerces rather than storing junk.
        config.set_minimal_ui("yes")  # type: ignore[arg-type]
        self.assertIs(config.load_pix_config()["minimal_ui"], True)

    def test_setting_survives_a_config_rewrite_by_another_setter(self):
        config.set_minimal_ui(True)
        config.set_plugin_offer_enabled(True)
        cfg = config.load_pix_config()
        self.assertIs(cfg["minimal_ui"], True)
        self.assertIs(cfg["plugin_offer_enabled"], True)
        self.assertIsInstance(json.dumps(cfg), str)


if __name__ == "__main__":
    unittest.main()
