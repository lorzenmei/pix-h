"""pix 内部插件总线 (Plugin Bus) — "一切皆插件" 的第一阶段基础设施。

设计原则 (对齐 pi ExtensionAPI 思路, 但运行在 pix UI 进程):
- 微型同步事件总线: 内置功能通过 on("agent_settled", ...) 订阅运行时事件,
  事件分发异常逐个兜底, 单个插件故障不拖垮主流程。
- 插件上下文 (PluginContext): 封装对主窗口能力的受限只读访问 (聊天提示/状态栏/
  派发提示词), 插件代码不直接触碰 MainWindow 内部, 降低 God Object 耦合。
- 内置插件注册表: 每个内置插件暴露 {name, description, register(ctx)} 结构,
  后续外部插件 (mjs/py) 可复用同一注册入口。

第一批内置插件 (原 main_window 横切逻辑迁移):
- task-log       会话完成 → 项目 TASK_LOG.md 机械追加 (零模型成本)
- memory-extract 会话完成 → Analyzer Subagent 后台沉淀长期记忆
- skill-saver    会话完成 → 检测 SKILL.md 产出, 提示一键保存为插件 (创造模式)
"""
from __future__ import annotations

import logging
import traceback
from collections import defaultdict
from contextvars import ContextVar
from threading import RLock
from typing import Any, Callable

log = logging.getLogger(__name__)

Handler = Callable[[dict], Any]


class PluginBus:
    """微型同步事件总线: on/emit, 分发异常逐 handler 兜底。"""

    def __init__(self):
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._lock = RLock()

    def on(self, event: str, handler: Handler) -> None:
        """订阅事件; handler 接收单个 dict 载荷。"""
        with self._lock:
            self._handlers[event].append(handler)

    def off(self, event: str, handler: Handler) -> None:
        with self._lock:
            try:
                self._handlers[event].remove(handler)
            except (KeyError, ValueError):
                pass

    def emit(self, event: str, payload: dict | None = None) -> None:
        """分发事件: 逐 handler 调用, 单个异常不中断其余 handler。"""
        with self._lock:
            handlers = tuple(self._handlers.get(event, ()))
        if payload is None:
            payload = {}
        for h in handlers:
            try:
                h(payload)
            except Exception:  # noqa: BLE001 — 插件故障不拖垮主流程
                log.warning("plugin handler failed on %s\n%s", event, traceback.format_exc())

    def has_listeners(self, event: str) -> bool:
        with self._lock:
            return bool(self._handlers.get(event))

    def clear(self) -> None:
        with self._lock:
            self._handlers.clear()


class PluginContext:
    """插件可用的主窗口能力封装 (受限只读门面)。

    插件通过它发送聊天提示/更新状态栏/派发提示词, 不直接持有 MainWindow。
    """

    def __init__(self, win):
        self._win = win  # MainWindow; 弱依赖: 测试可传 None

    @property
    def win(self):
        return self._win

    def notify(self, message: str, color: str = "#c9a227") -> None:
        """向当前聊天区追加一条提示。"""
        if self._win is None:
            return
        try:
            self._win.chat.add_notice(message, color)
        except RuntimeError:
            pass  # 窗口销毁中

    def status(self, message: str, timeout_ms: int = 6000) -> None:
        """状态栏临时消息。"""
        if self._win is None:
            return
        try:
            self._win.statusBar().showMessage(message, timeout_ms)
        except RuntimeError:
            pass

    def dispatch_prompt(self, rt, text: str, notice: tuple | None = None) -> bool:
        """向指定工程运行时程序化派发一条提示词。"""
        if self._win is None or rt is None:
            return False
        try:
            return bool(self._win._dispatch_prompt(rt, text, notice=notice))
        except Exception:  # noqa: BLE001
            return False


class BuiltinPlugin:
    """内置插件描述: name + register(ctx, bus)。"""

    def __init__(self, name: str, description: str, register: Callable[[PluginContext, PluginBus], None]):
        self.name = name
        self.description = description
        self.register = register


_REGISTRY: list[BuiltinPlugin] = []
_INSTALLED: set[str] = set()
BUS: PluginBus | None = None
_CAPTURE: ContextVar[list[BuiltinPlugin] | None] = ContextVar("plugin_capture", default=None)


def register_plugin(name: str, description: str,
                    register: Callable[[PluginContext, PluginBus], None]) -> None:
    """注册插件 (幂等: 同名只注册一次)。"""
    captured = _CAPTURE.get()
    registry = _REGISTRY if captured is None else captured
    if not any(p.name == name for p in registry):
        registry.append(BuiltinPlugin(name, description, register))


def plugin_api(name: str, description: str):
    """装饰器形式注册插件: @plugin_api("name", "desc") def setup(ctx, bus): ..."""
    def deco(fn: Callable[[PluginContext, PluginBus], None]):
        register_plugin(name, description, fn)
        return fn
    return deco


def install_trusted_code(code: str, plugin_id: str, ctx: PluginContext,
                         bus: PluginBus) -> Callable[[], None]:
    """Run user-approved Python in-process (NOT a sandbox); undo bus subscriptions."""
    subscriptions: list[tuple[str, Handler, Handler]] = []
    cleanups: list[Callable[[], None]] = []
    lock = RLock()
    ready = disposed = False

    class Scope:
        def on(self, event: str, handler: Handler) -> None:
            def guarded(payload: dict) -> Any:
                if not disposed:
                    return handler(payload)
                return None

            with lock:
                if not disposed:
                    subscriptions.append((event, handler, guarded))
                    if ready:
                        bus.on(event, guarded)

        def off(self, event: str, handler: Handler) -> None:
            with lock:
                for item in subscriptions:
                    if item[:2] == (event, handler):
                        subscriptions.remove(item)
                        bus.off(event, item[2])
                        break

        def emit(self, event: str, payload: dict | None = None) -> None:
            if not disposed:
                bus.emit(event, payload)

    def dispose() -> None:
        nonlocal disposed
        with lock:
            if disposed:
                return
            disposed = True
            for event, _, guarded in subscriptions:
                bus.off(event, guarded)
            subscriptions.clear()
        while cleanups:
            try:
                cleanups.pop()()
            except Exception:
                log.exception("plugin cleanup failed: %s", plugin_id)

    captured: list[BuiltinPlugin] = []
    namespace = {"__name__": f"pix_market_{plugin_id}", "plugin_api": plugin_api}
    token = _CAPTURE.set(captured)
    try:
        exec(compile(code, f"<pix-market:{plugin_id}>", "exec"), namespace)
        factories = [item.register for item in captured] or [namespace.get("setup")]
        scope = Scope()
        for factory in factories:
            if not callable(factory):
                raise ValueError("Python 插件必须定义 setup(ctx, bus) 或使用 @plugin_api")
            cleanup = factory(ctx, scope)
            if callable(cleanup):
                cleanups.append(cleanup)
        with lock:
            ready = True
            for event, _, guarded in subscriptions:
                bus.on(event, guarded)
    except Exception:
        dispose()
        raise
    finally:
        _CAPTURE.reset(token)
    return dispose


def install_all(win=None) -> PluginBus:
    """安装全部已注册插件: 建立 ctx + bus, 逐个调用 register (单个失败不阻塞其余)。"""
    global BUS
    BUS = PluginBus()
    ctx = PluginContext(win)
    _INSTALLED.clear()
    for p in list(_REGISTRY):
        try:
            p.register(ctx, BUS)
            _INSTALLED.add(p.name)
        except Exception:  # noqa: BLE001 — 单个插件安装失败不阻塞其余
            log.warning("plugin %s install failed\n%s", p.name, traceback.format_exc())
    try:
        from plugin_market import get_market_manager
        get_market_manager().bind_bus(BUS, ctx, start_lan=win is not None)
    except Exception:
        log.exception("plugin market initialization failed")
    return BUS


def installed_plugins() -> list[str]:
    return sorted(_INSTALLED)


def registered_plugins() -> list[dict[str, str]]:
    return [{"name": p.name, "description": p.description} for p in _REGISTRY]
