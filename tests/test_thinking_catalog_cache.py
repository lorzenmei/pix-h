"""Offline tests of model batch lookup caches."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from bootstrap_paths import setup_paths
setup_paths(ROOT)
import thinking_catalog as catalog


class CatalogCacheTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(catalog.config_store, 'PIX_DIR', self.root))
        self.enterContext(patch.multiple(catalog, _PI_ROOT_MEM=None, _LOCAL_CATALOG_MEM=None,
                                        _REMOTE_CACHE_MEM=None))

    def test_negative_discovery_expires_and_path_changes_invalidate(self):
        with patch.object(catalog, '_locate_local_pi_root', return_value=None) as locate, \
                patch.object(catalog.time, 'monotonic', return_value=0) as clock:
            for _ in range(5):
                self.assertEqual(catalog.load_local_pi_catalog(), ({}, {}))
            locate.assert_called_once()
            with patch.dict(os.environ, PATH=str(self.root)):
                catalog.load_local_pi_catalog()
                self.assertEqual(locate.call_count, 2)
                clock.return_value = catalog._DISCOVERY_TTL + 1
                catalog.load_local_pi_catalog()
                self.assertEqual(locate.call_count, 3)

    def test_local_sources_refresh_without_package_change(self):
        folder = self.root / 'dist/providers/data'
        folder.mkdir(parents=True)
        provider = folder / 'example.json'
        provider.write_text('{"api":{"chat:test":{"id":"test"}}}')
        with patch.object(catalog, '_locate_local_pi_root', return_value=self.root) as locate, \
                patch.object(catalog, '_build_alias_index', wraps=catalog._build_alias_index) as index, \
                patch.object(catalog.time, 'monotonic', return_value=0) as clock:
            for _ in range(3):
                self.assertIn('test', catalog.load_local_pi_catalog()[0])
            locate.assert_called_once()
            index.assert_called_once()
            provider.write_text('{"api":{"chat:new":{"id":"updated"}}}')
            clock.return_value = catalog._DISCOVERY_TTL + 1
            self.assertIn('updated', catalog.load_local_pi_catalog()[0])
            provider.unlink()
            self.assertEqual(catalog.load_local_pi_catalog(self.root), ({}, {}))

    def test_remote_age_checked_on_warm_cache_and_replacement(self):
        catalog.save_remote_catalog_cache({'old': {}}, 'test')
        with patch.object(catalog.config_store, 'load_json', wraps=catalog.config_store.load_json) as read:
            self.assertIn('old', catalog.load_cached_remote_catalog(0)[0])
            self.assertTrue(catalog.cache_fresh())
            with patch.object(catalog.time, 'time', return_value=catalog.time.time() + catalog.CACHE_TTL + 1):
                self.assertFalse(catalog.cache_fresh())
                self.assertIn('old', catalog.load_cached_remote_catalog(0)[0])
            read.assert_called_once()
            catalog.cache_path().write_text('{"models":{"new":{}}}')
            self.assertIn('new', catalog.load_cached_remote_catalog(0)[0])
            catalog.cache_path().unlink()
            self.assertEqual(catalog.load_cached_remote_catalog(0), ({}, {}))

    def test_codex_cache_not_shared_with_callers(self):
        path = self.root / 'models_cache.json'
        path.write_text(json.dumps({'models': [{'slug': 'gpt-5.4',
                                                'supported_reasoning_levels': ['high', 'ultra']}]}))
        catalog.load_codex_ultra_efforts(path).clear()
        with patch.object(Path, 'read_text', side_effect=AssertionError('reread')):
            self.assertEqual(catalog.load_codex_ultra_efforts(path), {'gpt-5.4': 'high'})
        path.write_text('{}')
        self.assertEqual(catalog.load_codex_ultra_efforts(path), {})
