"""飞书远程桥: 手机飞书 ↔ 电脑 pix 的双向通道。

- 下行(推送): urllib 直调飞书开放 API(tenant_access_token + im/v1/messages),
  向机器人与用户的飞书单聊发送文本/卡片消息。chat_id 自动绑定:
  用户首次给机器人发消息或打开机器人单聊时, 从事件中学习并持久化。
- 上行(接收): lark-oapi 官方 SDK 的 WebSocket 长连接(无需公网 IP),
  收到手机消息后经 Qt 信号投递到主线程; 指令解析与任务执行在主窗口完成。
- 出站走独立队列线程(限速 0.35s/条, 失败重试一次), 避免阻塞 UI 线程。

SDK 体积裁剪: lark_oapi 的 __init__ 会级联 import 全部 60+ 业务域(约 1 万个
模块, 源码 104MB)。pix 只用 ws 长连接, 因此在首次 import lark_oapi 前向
sys.modules 预注入 3 个空壳模块(api / client / event.dispatcher_handler),
配合 PyInstaller excludes, 打包体积不膨胀。事件分发由本模块的极简
_WsEventHandler 直接解析 WS 帧原始 JSON 实现(仅监听两类事件), 不依赖
SDK 的模型类与注册器。

配置存于 pix config.json 的 "feishu" 键:
  enabled / app_id / app_secret / chat_id
  (progress_sec 已废弃: 进度播报停用, 仅保留任务开始/任务完成推送)
"""

from __future__ import annotations

import asyncio
import json
import queue
import re
import sys
import threading
import time
import types
import urllib.error
import urllib.request

from host_events import Event

import config_store

FEISHU_API = "https://open.feishu.cn/open-apis"
_TOKEN_MARGIN = 300.0  # tenant_access_token 提前刷新余量(秒)
_MENTION_RE = re.compile(r"@_user_\d+")
EV_MESSAGE = "im.message.receive_v1"
EV_P2P_ENTERED = "im.chat.access_event.bot_p2p_chat_entered_v1"

_LOG_LOCK = threading.Lock()


def _log(msg: str) -> None:
    """飞书桥运行日志(落盘 ~/.pi/pix/feishu_bridge.log, 超 512KB 轮换)。诊断远程播报问题用。"""
    try:
        path = config_store.PIX_DIR / "feishu_bridge.log"
        with _LOG_LOCK:
            try:
                if path.exists() and path.stat().st_size > 512 * 1024:
                    old = path.with_suffix(".old.log")
                    old.unlink(missing_ok=True)
                    path.rename(old)
            except OSError:
                pass
            line = f"[{time.strftime('%m-%d %H:%M:%S')}] [{time.time() % 1000:06.3f}] {msg}\n"
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:  # noqa: BLE001 — 日志永不影响主流程
        pass

# 卡片标题颜色: 完成/开始/进度/停止/错误
CARD_COLORS = {"ok": "green", "start": "blue", "progress": "blue",
               "stop": "orange", "error": "red", "info": "blue"}


def _tail(s: str | None, n: int) -> str:
    """压缩空白后取末尾摘要(简略预览用)。"""
    s = " ".join((s or "").split())
    return (s[-n:] + "…") if len(s) > n else s


def _install_lark_stubs() -> None:
    """屏蔽 lark_oapi 的重型业务域(见模块 docstring), 只保留 ws/core 链路。

    必须在首次 import lark_oapi 之前调用; 幂等。空壳模块满足
    lark_oapi/__init__ 与 ws/client.py 的 eager import, pix 不使用其符号。
    """
    already = sys.modules.get("lark_oapi") is not None
    if already:
        return

    def _stub(full: str, **attrs) -> None:
        m = types.ModuleType(full)
        m.__path__ = []
        m.__package__ = full
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[full] = m

    if "lark_oapi.api" not in sys.modules:
        _stub("lark_oapi.api")
    if "lark_oapi.client" not in sys.modules:
        _stub("lark_oapi.client", Client=type("Client", (), {}))
    if "lark_oapi.event.dispatcher_handler" not in sys.modules:
        _stub("lark_oapi.event.dispatcher_handler",
              EventDispatcherHandler=type("EventDispatcherHandler", (), {}),
              WebhookCredentials=type("WebhookCredentials", (), {}),
              WebhookCredentialsProvider=type("WebhookCredentialsProvider", (), {}))


class _WsEventHandler:
    """极简事件分发: 直接解析 WS 帧 payload JSON, 只处理 pix 需要的两类事件。

    ws.Client 对 event_handler 仅调用 `_do_without_validation(payload_bytes)`,
    payload 为 v2 事件信封: {"schema":"2.0","header":{event_type,...},"event":{...}}
    """

    def __init__(self, bridge: "FeishuBridge"):
        self._bridge = bridge
        self._gen = 0  # 由 _ws_loop 在 client.start() 前写入

    def _do_without_validation(self, payload: bytes):
        if self._gen != self._bridge._ws_gen or self._bridge._stopped:
            return None  # 旧代际连接 / 已停止: 事件作废
        self._bridge._last_ws_activity = time.monotonic()  # 看门狗活动信号
        try:
            data = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        etype = (data.get("header") or {}).get("event_type", "")
        ev = data.get("event") or {}
        if etype == EV_MESSAGE:
            self._bridge._on_message_event(ev)
        elif etype == EV_P2P_ENTERED:
            self._bridge._on_p2p_entered_event(ev)
        elif etype in ("card.action.trigger", "card_action_trigger"):
            self._bridge._on_card_action(ev)  # L2 卡片按钮回传
        elif etype:
            _log(f"EVENT other type={etype}")  # 未订阅/未处理事件: 落盘便于诊断
        return None


class FeishuBridge:
    """飞书长连接桥: 上行事件 → Qt 信号; 下行消息 → 出站队列线程。"""

    def __init__(self, parent=None):
        self.phoneMessage = Event(queued=True)
        self.chatBound = Event(queued=True)
        self.bridgeNotice = Event(queued=True)
        self._cfg: dict = {}
        self._stopped = True
        self._ws_gen = 0  # 长连接代际: 换凭据重启后旧线程事件作废
        self._ws_connected = False  # 长连接是否已建立(状态可视化)
        self._last_ws_activity = 0.0  # 最近一次事件/连接活动(看门狗用)
        self._client = None  # ws.Client 引用(初次连接探测用)
        self._ws_thread: threading.Thread | None = None
        self._out_thread: threading.Thread | None = None
        self._out_q: queue.Queue = queue.Queue()
        self._token: str | None = None
        self._token_expire: float = 0.0
        self._chat_id: str = ""

    # ------------------------------------------------------------ 生命周期

    def configure(self, cfg: dict) -> None:
        self._cfg = dict(cfg or {})
        self._chat_id = str(self._cfg.get("chat_id") or "")
        self._token = None
        self._token_expire = 0.0

    def start(self) -> None:
        """启动 WS 长连接与出站线程(重复调用安全)。"""
        if self.is_running():
            return
        if not (self._cfg.get("app_id") and self._cfg.get("app_secret")):
            return
        self._stopped = False
        self._reset_ws()
        _log(f"START gen={self._ws_gen} app_id={str(self._cfg.get('app_id'))[:10]}…")
        self.bridgeNotice.emit("📱 飞书远程桥已启动")
        wd = getattr(self, "_wd_thread", None)
        if wd is None or not wd.is_alive():
            self._wd_thread = threading.Thread(
                target=self._watchdog_loop, name="feishu-watchdog", daemon=True)
            self._wd_thread.start()

    def _reset_ws(self) -> None:
        """按新代际重启 WS 线程与出站线程(start/看门狗复用)。"""
        self._kill_ws()
        if self._stopped:
            return
        self._ws_gen += 1
        gen = self._ws_gen
        self._ws_connected = False
        self._client = None
        self._last_ws_activity = time.monotonic()
        self._out_thread = threading.Thread(
            target=self._out_loop, args=(gen,), name="feishu-out", daemon=True)
        self._out_thread.start()
        self._ws_thread = threading.Thread(
            target=self._ws_loop, args=(gen,), name="feishu-ws", daemon=True)
        self._ws_thread.start()

    def stop(self) -> None:
        """停止接收并真正断开旧长连接(SDK 无优雅停止, 手动拆卸)。"""
        self._stopped = True
        self._ws_gen += 1  # 事件作废
        _log(f"STOP gen={self._ws_gen}")
        self._kill_ws()
        self.bridgeNotice.emit("📱 飞书远程桥已停止")

    def _kill_ws(self) -> None:
        """拆掉旧长连接: 断开 socket + 停旧线程的专属 loop + join。"""
        c, self._client = self._client, None
        if c is not None:
            loop = getattr(c, "_pix_loop", None)
            if loop is not None and not loop.is_closed():
                try:
                    if loop.is_running():
                        asyncio.run_coroutine_threadsafe(
                            c._disconnect(), loop).result(timeout=2)
                except Exception:
                    pass
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except RuntimeError:
                    pass
        t, self._ws_thread = self._ws_thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3)

    def is_running(self) -> bool:
        return not self._stopped and self._ws_thread is not None

    @property
    def chat_bound(self) -> bool:
        """是否已绑定飞书单聊(推送目的地就绪)。"""
        return bool(self._chat_id)

    def status_text(self) -> str:
        """桥状态一句话描述(设置对话框可视化)。"""
        if not self._cfg.get("app_id"):
            return "未配置凭据"
        if self._stopped:
            return "未启动"
        if self._chat_id:
            return f"运行中 · 已绑定单聊 {self._chat_id[:12]}…"
        if self._ws_connected:
            return "运行中 · 长连接已建立，等待手机消息绑定"
        return "正在连接飞书服务器…"

    # ------------------------------------------------------------ 上行(接收)

    def _on_message_event(self, ev: dict) -> None:
        """接收消息事件: 绑定 chat_id + 投递文本到主窗口。"""
        if self._stopped:
            return
        msg = ev.get("message") or {}
        chat_id = msg.get("chat_id") or ""
        _log(f"EVENT message chat={chat_id[:16]} type={msg.get('message_type')} bound={bool(self._chat_id)}")
        if not self._chat_id:
            self._chat_id = chat_id
            self.chatBound.emit(chat_id)
        elif chat_id != self._chat_id:
            _log("DROP message: chat_id 不匹配")
            return  # 只响应已绑定的单聊
        if msg.get("message_type") != "text":
            self.reply("暂只支持文本任务/指令")
            return
        try:
            text = json.loads(msg.get("content") or "{}").get("text", "")
        except (ValueError, TypeError):
            return
        text = _MENTION_RE.sub("", text).strip()
        if text:
            _log(f"EMIT phoneMessage: {text[:60]!r}")
            self.phoneMessage.emit(text)

    def _on_p2p_entered_event(self, ev: dict) -> None:
        """机器人进入单聊事件: 自动绑定。"""
        if self._stopped:
            return
        chat_id = ev.get("chat_id") or ""
        _log(f"EVENT p2p_entered chat={chat_id[:16]} bound={bool(self._chat_id)}")
        if chat_id and not self._chat_id:
            self._chat_id = chat_id
            self.chatBound.emit(chat_id)

    def _on_card_action(self, ev: dict) -> None:
        """L2 卡片按钮回传: 把 value.cmd 当作一条手机指令交回主窗口路由。"""
        if self._stopped:
            return
        val = (ev.get("action") or {}).get("value") or {}
        cmd = str(val.get("cmd") or "").strip()
        ctx_chat = (ev.get("context") or {}).get("open_chat_id") or ""
        _log(f"EVENT card_action cmd={cmd!r} ctx={ctx_chat[:16]}")
        if not cmd:
            return
        if not self._chat_id or ctx_chat != self._chat_id:
            _log("DROP card_action: chat_id 不匹配")
            return
        self.phoneMessage.emit(cmd)

    def _ws_loop(self, gen: int) -> None:
        """SDK WS 长连接(阻塞, 自动重连); 事件回调在本线程触发。

        SDK 无优雅停止: 由 stop()/_kill_ws 断开 socket 并停掉本线程专属 loop。"""
        ws_loop: asyncio.AbstractEventLoop | None = None
        try:
            _install_lark_stubs()
            import lark_oapi as lark
            import lark_oapi.ws.client as _ws_mod
            handler = _WsEventHandler(self)
            client = lark.ws.Client(
                str(self._cfg.get("app_id")), str(self._cfg.get("app_secret")),
                event_handler=handler,
                log_level=lark.LogLevel.WARNING, auto_reconnect=True)
            # SDK 的 asyncio loop 是模块级全局, 多线程/多连接共用会冲突
            # (第二次 start 直接 "This event loop is already running"):
            # 每条长连接换成专属 loop, stop() 时可安全停拌
            ws_loop = asyncio.new_event_loop()
            _ws_mod.loop = ws_loop
            client._pix_loop = ws_loop
            handler._gen = gen
            self._client = client
            client.on_reconnecting = lambda: self._on_ws_retry(gen)
            client.on_reconnected = lambda: self._on_ws_reconnected(gen)
            self._patch_card_dispatch(client)
            threading.Thread(target=self._watch_first_connect, args=(client, gen),
                             name="feishu-watch", daemon=True).start()
            client.start()  # 阻塞运行
        except Exception as e:  # noqa: BLE001 — 线程内兜底, 避免静默死亡
            _log(f"WS loop 异常 gen={gen}: {e}")
            if not self._stopped and gen == self._ws_gen:
                self.bridgeNotice.emit(f"⚠ 飞书长连接异常: {e}")
        finally:
            _log(f"WS loop 退出 gen={gen} stopped={self._stopped}")
            # 关闭专属 loop(连带 shutdown 默认 executor), 避免线程/连接泄漏
            if ws_loop is not None and not ws_loop.is_closed():
                try:
                    if ws_loop.is_running():
                        ws_loop.call_soon_threadsafe(ws_loop.stop)
                    ws_loop.close()
                except Exception:
                    pass

    def _watchdog_loop(self) -> None:
        """静默看门狗: 已连接状态下长时间无任何事件/回调 → 强制重置长连接。

        半开死连接(TCP 静默断开)SDK 感知很慢(真实事故: /help 无响应);
        空闲期误杀的代价仅一次重连, 无事件丢失(WS 事件本就不重放)。"""
        while not self._stopped:
            time.sleep(60)
            if self._stopped:
                break
            if self._ws_connected:
                self._watchdog_check()

    def _watchdog_check(self) -> bool:
        if not self._ws_connected:
            return False  # 未建立/重连中: 不判定静默
        idle = time.monotonic() - self._last_ws_activity
        if idle < 1800:
            return False
        _log(f"WATCHDOG 静默 {int(idle)}s → 强制重置长连接 gen={self._ws_gen}")
        self.bridgeNotice.emit("📱 飞书连接静默过久，正在重置长连接…")
        self._reset_ws()
        return True

    def _watch_first_connect(self, client, gen: int) -> None:
        """初次连接探测: SDK 的 on_reconnected 只在重连后触发, 首连需自查。"""
        for _ in range(60):
            if self._stopped or gen != self._ws_gen:
                return
            if getattr(client, "_conn", None) is not None:
                self._ws_connected = True
                self._last_ws_activity = time.monotonic()
                _log(f"WS 首连成功 gen={gen}")
                self.bridgeNotice.emit("📱 飞书长连接已建立，等待手机消息绑定…")
                return
            time.sleep(1.0)
        if not self._stopped and gen == self._ws_gen:
            self.bridgeNotice.emit("⚠ 飞书长连接 60s 未建立（检查 App ID/Secret 与事件订阅方式）")

    def _patch_card_dispatch(self, client) -> None:
        """SDK 1.7.5 的 ws 客户端直接丢弃卡片帧(MessageType.CARD 无 card_handler 支持),
        飞书收不到回调响应 → 手机端弹“该应用不存在”。

        实例级重写 _handle_data_frame: 不改 SDK 源码, 补上卡片回传分发与 toast 响应帧。"""
        import base64 as _b64
        import http as _http
        from lark_oapi.ws.client import _get_by_key
        from lark_oapi.ws.model import Response
        from lark_oapi.ws.const import (HEADER_TYPE, HEADER_MESSAGE_ID, HEADER_TRACE_ID,
                                        HEADER_SUM, HEADER_SEQ, HEADER_BIZ_RT)
        from lark_oapi.ws.enum import MessageType
        from lark_oapi.core.json import JSON
        from lark_oapi.core.const import UTF_8

        async def _handle_data_frame(frame):
            hs = frame.headers
            try:
                msg_id = _get_by_key(hs, HEADER_MESSAGE_ID)
                trace_id = _get_by_key(hs, HEADER_TRACE_ID)
                sum_ = _get_by_key(hs, HEADER_SUM)
                seq = _get_by_key(hs, HEADER_SEQ)
                type_ = _get_by_key(hs, HEADER_TYPE)
            except Exception:
                return
            pl = frame.payload
            resp = Response(code=_http.HTTPStatus.OK)
            try:
                if int(sum_) > 1:
                    pl = client._combine(msg_id, int(sum_), int(seq), pl)
                    if pl is None:
                        return
                message_type = MessageType(type_)
                start = int(round(time.time() * 1000))
                result = None
                if message_type == MessageType.EVENT:
                    result = client._event_handler._do_without_validation(pl)
                elif message_type == MessageType.CARD:
                    try:
                        result = self._on_card_frame(pl)
                    except Exception as e:
                        _log(f"CARD 处理异常: {e}")
                        result = {"toast": {"type": "error", "content": "处理失败"}}
                else:
                    return
                end = int(round(time.time() * 1000))
                header = hs.add()
                header.key = HEADER_BIZ_RT
                header.value = str(end - start)
                if result is not None:
                    resp.data = _b64.b64encode(JSON.marshal(result).encode(UTF_8))
            except Exception as e:
                _log(f"帧处理异常: {e}")
                resp = Response(code=_http.HTTPStatus.INTERNAL_SERVER_ERROR)
            frame.payload = JSON.marshal(resp).encode(UTF_8)
            await client._write_message(frame.SerializeToString())

        client._handle_data_frame = _handle_data_frame

    def _on_card_frame(self, pl: bytes) -> dict:
        """卡片帧 → 指令路由; 返回 CardActionResponse(响应帧, 手机端 toast)。"""
        self._last_ws_activity = time.monotonic()
        try:
            data = json.loads(pl.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"toast": {"type": "error", "content": "无效的卡片回调"}}
        ev = data.get("event") or {}
        self._on_card_action(ev)
        cmd = str(((ev.get("action") or {}).get("value") or {}).get("cmd") or "").strip()
        if cmd:
            return {"toast": {"type": "success", "content": f"已执行 {cmd}"}}
        return {"toast": {"type": "success", "content": "已收到"}}

    def _on_ws_retry(self, gen: int) -> None:
        if gen != self._ws_gen:
            return
        self._ws_connected = False
        self._last_ws_activity = time.monotonic()
        _log(f"WS 断开重试 gen={gen}")
        self.bridgeNotice.emit("⚠ 飞书长连接断开，自动重试中…")

    def _on_ws_reconnected(self, gen: int) -> None:
        if gen != self._ws_gen:
            return
        self._ws_connected = True
        self._last_ws_activity = time.monotonic()
        self.bridgeNotice.emit("📱 飞书长连接已重新建立")

    # ------------------------------------------------------------ 下行(推送)

    def reply(self, text: str) -> None:
        """向绑定的飞书单聊发一条纯文本消息。"""
        if text:
            self._out_q.put(("text", json.dumps({"text": text}, ensure_ascii=False)))

    def _queue_tunnel_card(self, url, send_if, on_result, request_id) -> None:
        """Use the existing green card renderer, but retain the sensitive send guard."""
        content = self._card_content(
            '🌐 公网隧道已就绪(手机流量可用)',
            f'手机浏览器打开以下地址即可远程监控 Pix-H（地址含配对码，请勿外传）：\n{url}',
            'ok', None)
        self._out_q.put(('interactive', content, send_if, on_result, request_id))

    def reply_card(self, title: str, body: str, color: str = "info",
                   buttons: list[tuple[str, str]] | None = None) -> None:
        """发送交互卡片(lark_md 渲染, 手机端展示更清晰)。

        buttons: [(标签, 指令)] — 点击后经卡片回传事件转回指令路由(L2 交互)。"""
        self._out_q.put(('interactive', self._card_content(title, body, color, buttons)))

    @staticmethod
    def _card_content(title, body, color, buttons) -> str:
        elements: list[dict] = [{"tag": "div",
                                 "text": {"tag": "lark_md", "content": body}}]
        for label, cmd in (buttons or []):
            elements.append({"tag": "action", "actions": [{
                "tag": "button",
                "text": {"tag": "plain_text", "content": label},
                "type": "default",
                "value": {"cmd": cmd},
            }]})
        card = {
            "config": {"wide_screen_mode": True},
            "header": {"template": CARD_COLORS.get(color, "blue"),
                       "title": {"tag": "plain_text", "content": title}},
            "elements": elements,
        }
        return json.dumps(card, ensure_ascii=False)

    def reply_long(self, text: str, limit: int = 3800) -> None:
        """长文本分片发送(完整结果用): 优先在换行处断开, 超一片时加 (i/n) 标记。"""
        text = (text or "").strip()
        parts: list[str] = []
        while text:
            if len(text) <= limit:
                parts.append(text)
                break
            cut = text.rfind("\n", limit - 500, limit)
            if cut <= 0:
                cut = limit
            parts.append(text[:cut])
            text = text[cut:].lstrip("\n")
        total = len(parts)
        for i, part in enumerate(parts, 1):
            self.reply(part + (f"\n({i}/{total})" if total > 1 else ""))

    @property
    def chat_id(self) -> str:
        return self._chat_id

    def _out_loop(self, gen: int) -> None:
        """出站队列线程: 限速发送, 失败重试一次; 代际不符或已停止即退出。"""
        while not self._stopped and gen == self._ws_gen:
            try:
                msg_type, content, *guarded = self._out_q.get(timeout=0.5)
            except queue.Empty:
                continue
            send_if, on_result, request_id = guarded or (None, None, None)
            if msg_type == "__quit__" or self._stopped or gen != self._ws_gen:
                if on_result is not None:
                    on_result(False)
                return
            if not self._chat_id:
                self.bridgeNotice.emit("⚠ 飞书远程桥: 尚未绑定单聊(手机上给机器人发条消息)")
                if on_result is not None:
                    on_result(False)
                continue
            err: Exception | None = None
            sent = False
            for _attempt in (1, 2):
                if self._stopped or gen != self._ws_gen:
                    if on_result is not None:
                        on_result(False)
                    return
                try:
                    if send_if is not None:
                        sent = self._post_message(msg_type, content, send_if=send_if, request_id=request_id) is True
                    else:
                        sent = self._post_message(msg_type, content) is not False
                    err = None
                    break
                except Exception as e:  # noqa: BLE001 — 网络异常统一重试一次
                    err = e
                    # An API error can echo the payload. Do not log sensitive notices.
                    _log(f"SEND fail #{_attempt} type={msg_type}: {type(e).__name__ if guarded else e}")
                    time.sleep(2.0)
            if on_result is not None:
                on_result(sent)
            if err is not None:
                _log(f"SEND dead type={msg_type}: {type(err).__name__ if guarded else err}")
                detail = "" if guarded else f": {err}"
                self.bridgeNotice.emit(f"⚠ 飞书消息发送失败{detail}")
            elif sent:
                _log(f"SEND ok type={msg_type} len={len(content)}")
            time.sleep(0.35)  # 简单限速, 避免触发平台频控

    def _fetch_token(self) -> str:
        if self._token and time.time() < self._token_expire:
            return self._token
        payload = json.dumps({
            "app_id": self._cfg.get("app_id"),
            "app_secret": self._cfg.get("app_secret"),
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{FEISHU_API}/auth/v3/tenant_access_token/internal",
            data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("code") != 0:
            raise RuntimeError(f"获取 token 失败: {data.get('msg')}")
        self._token = data["tenant_access_token"]
        self._token_expire = time.time() + float(data.get("expire", 7200)) - _TOKEN_MARGIN
        return self._token

    def _post_message(self, msg_type: str, content: str, *, send_if=None, request_id=None) -> bool:
        if send_if is not None and not send_if():
            return False
        token = self._fetch_token()
        if send_if is not None and not send_if():
            return False
        url = f"{FEISHU_API}/im/v1/messages?receive_id_type=chat_id"
        body = {"receive_id": self._chat_id, "msg_type": msg_type, "content": content}
        if request_id is not None:
            body["uuid"] = request_id  # Feishu's message idempotency key survives transport retries.
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        code = data.get("code")
        accepted = (type(code) is int and code == 0) if send_if is not None else code in (0, None)
        if not accepted:
            raise RuntimeError(data.get("msg", "发送失败"))
        return True

    def test_connection(self) -> tuple[bool, str]:
        """设置对话框的「测试连接」: 仅验证凭据可换取 token。"""
        try:
            self._fetch_token()
            return True, "✓ 凭据有效"
        except Exception as e:  # noqa: BLE001
            return False, str(e)

    def verify_p2p_outbound(self) -> bool:
        """Best effort only: a chat query may be unavailable for direct chats."""
        self.verification_error = ''
        chat_id = self._chat_id
        if not chat_id:
            return False
        stage = 'auth'
        try:
            token = self._fetch_token()
            stage = 'chat'
            req = urllib.request.Request(
                f"{FEISHU_API}/im/v1/chats/{chat_id}",
                headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            code = data.get("code")
            if type(code) is not int or code != 0:
                self.verification_error = f'API {code}' if type(code) is int else 'invalid-response'
            else:
                info = data.get('data') or {}
                if info.get('chat_mode') == 'p2p' and info.get('chat_id', chat_id) == chat_id:
                    _log('VERIFY_P2P ok')
                    return True
                self.verification_error = 'not-p2p'
        except urllib.error.HTTPError as exc:
            # Never write raw response content (can reflect credentials/identifiers).
            self.verification_error = f'HTTP {exc.code}'
            try:
                code = json.loads(exc.read(8192)).get('code')
                if type(code) is int:
                    self.verification_error += f' / API {code}'
            except (OSError, ValueError, AttributeError):
                pass
            finally:
                exc.close()
        except Exception as exc:  # noqa: BLE001
            self.verification_error = type(exc).__name__
        _log(f'VERIFY_P2P blocked stage={stage} reason={self.verification_error}; waiting for configured DM')
        return False
