"""插件总线核心测试: 事件分发 / 异常兜底 / 幂等注册 (零 Qt 依赖)。"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402

setup_paths(ROOT)

import plugin_bus  # noqa: E402


class PluginBusCoreTest(unittest.TestCase):
    def test_on_emit_order_and_payload(self):
        bus = plugin_bus.PluginBus()
        seen = []
        bus.on("evt", lambda p: seen.append(("a", p)))
        bus.on("evt", lambda p: seen.append(("b", p)))
        bus.emit("evt", {"x": 1})
        self.assertEqual(seen, [("a", {"x": 1}), ("b", {"x": 1})])

    def test_handler_exception_does_not_break_others(self):
        bus = plugin_bus.PluginBus()
        seen = []

        def boom(_p):
            raise RuntimeError("boom")

        bus.on("evt", boom)
        bus.on("evt", lambda p: seen.append(p))
        bus.emit("evt", {"ok": True})
        self.assertEqual(seen, [{"ok": True}])

    def test_off_and_clear(self):
        bus = plugin_bus.PluginBus()
        seen = []
        h = lambda p: seen.append(p)  # noqa: E731
        bus.on("evt", h)
        bus.off("evt", h)
        bus.emit("evt", {})
        self.assertEqual(seen, [])
        bus.on("evt", h)
        bus.clear()
        bus.emit("evt", {})
        self.assertEqual(seen, [])

    def test_register_plugin_idempotent(self):
        calls = []
        plugin_bus.register_plugin("dup-test-bus", "d", lambda ctx, bus: calls.append(1))
        plugin_bus.register_plugin("dup-test-bus", "d", lambda ctx, bus: calls.append(2))
        bus = plugin_bus.install_all(None)
        self.assertEqual(calls, [1])
        self.assertIn("dup-test-bus", plugin_bus.installed_plugins())
        bus.clear()


if __name__ == "__main__":
    unittest.main()
