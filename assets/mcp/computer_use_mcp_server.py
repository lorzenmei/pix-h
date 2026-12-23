#!/usr/bin/env python3
"""pix Portable Windows Computer Use MCP server (stdio, JSON-RPC 2.0).

100% 独立可移植的 Windows 桌面 UI 自动化与视觉截图工具集 — 无需安装 OpenAI Codex Desktop 即可在任意 Windows 10/11 电脑运行:
- `cua_list_windows`      枚举当前桌面所有可见窗口 (hwnd, 标题, 进程名, PID, 坐标尺寸, 是否前台)
- `cua_get_window_state`  获取指定窗口(或全屏)状态、子控件列表并截取高清 PNG 截图 (返回路径供 `read` 视觉检视)
- `cua_activate_window`   恢复并置顶激活目标窗口 (按 hwnd 或标题关键字)
- `cua_launch_app`        启动指定应用程序或命令并返回窗口信息
- `cua_click`             在屏幕坐标或窗口相对坐标执行左键/右键/中键/双击
- `cua_move`              移动鼠标指针到指定坐标
- `cua_drag`              从起点平滑拖拽鼠标到终点
- `cua_scroll`            在指定坐标执行鼠标滚轮上下/左右滚动
- `cua_type_text`         向当前焦点窗口输入任意中英文 Unicode 文本 (支持可选先点击坐标及回车提交)
- `cua_press_key`         发送按键或组合快捷键 (如 `enter`, `escape`, `tab`, `ctrl+c`, `ctrl+v`, `alt+f4`)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}

# 启用 Per-Monitor DPI V2 感知, 确保物理像素坐标与截图 100% 对齐
if sys.platform == "win32":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

user32 = ctypes.windll.user32 if sys.platform == "win32" else None
kernel32 = ctypes.windll.kernel32 if sys.platform == "win32" else None
gdi32 = ctypes.windll.gdi32 if sys.platform == "win32" else None

if sys.platform == "win32" and user32 is not None and gdi32 is not None:
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int


def _screenshots_dir() -> Path:
    d = Path.home() / ".pi" / "pix" / "clipboard"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get_process_name(pid: int) -> str:
    try:
        import psutil
        return psutil.Process(pid).name()
    except Exception:
        return ""


def _enum_visible_windows() -> list[dict]:
    if user32 is None:
        return []
    results: list[dict] = []
    fg_hwnd = user32.GetForegroundWindow()

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in ("Program Manager", "Settings", "Microsoft Text Input Application"):
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 10 or h <= 10:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = _get_process_name(pid.value)
        results.append({
            "hwnd": int(hwnd),
            "title": title,
            "process": proc_name,
            "pid": int(pid.value),
            "rect": {"x": int(rect.left), "y": int(rect.top), "width": int(w), "height": int(h)},
            "is_foreground": bool(hwnd == fg_hwnd),
            "is_minimized": bool(user32.IsIconic(hwnd)),
        })
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def _find_window(hwnd: int | None = None, title: str | None = None) -> dict | None:
    wins = _enum_visible_windows()
    if hwnd is not None:
        for w in wins:
            if w["hwnd"] == int(hwnd):
                return w
    if title:
        q = title.strip().lower()
        for w in wins:
            if w["title"].lower() == q:
                return w
        for w in wins:
            if q in w["title"].lower() or q in (w.get("process") or "").lower():
                return w
    return None


def _enum_child_controls(parent_hwnd: int, limit: int = 40) -> list[dict]:
    if user32 is None:
        return []
    children: list[dict] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if len(children) >= limit:
            return False
        if not user32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls_buf, 64)
        length = user32.GetWindowTextLengthW(hwnd)
        txt = ""
        if length > 0:
            t_buf = ctypes.create_unicode_buffer(min(256, length + 1))
            user32.GetWindowTextW(hwnd, t_buf, min(256, length + 1))
            txt = t_buf.value.strip()
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w > 2 and h > 2 and (txt or cls_buf.value):
            children.append({
                "hwnd": int(hwnd),
                "class": cls_buf.value,
                "text": txt[:120],
                "rect": {"x": int(rect.left), "y": int(rect.top), "width": int(w), "height": int(h)},
                "center": {"x": int(rect.left + w // 2), "y": int(rect.top + h // 2)},
            })
        return True

    user32.EnumChildWindows(wintypes.HWND(parent_hwnd), WNDENUMPROC(_cb), 0)
    if len(children) < 3:
        # 对 Qt6 / WPF / WinUI / Electron 等无独立子 HWND 的现代窗口, 自动通过 Windows UI Automation 提取交互控件树
        try:
            ps_code = (
                "Add-Type -AssemblyName UIAutomationClient; "
                "Add-Type -AssemblyName UIAutomationTypes; "
                f"$el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{int(parent_hwnd)}); "
                "$all = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, "
                "[System.Windows.Automation.Condition]::TrueCondition); "
                "$out = @(); "
                "foreach ($item in $all) { "
                "  $c = $item.Current; $r = $c.BoundingRectangle; "
                "  if ($r.Width -gt 4 -and $r.Height -gt 4 -and !$c.IsOffscreen) { "
                "    $ct = $c.ControlType.ProgrammaticName -replace '^ControlType\\.', ''; "
                "    if ($c.Name -or $ct -in @('Button','Edit','ComboBox','CheckBox','TabItem','MenuItem')) { "
                "      $out += @{ class = $ct; text = [string]$c.Name; "
                "        rect = @{ x = [int]$r.X; y = [int]$r.Y; width = [int]$r.Width; height = [int]$r.Height }; "
                "        center = @{ x = [int]($r.X + $r.Width / 2); y = [int]($r.Y + $r.Height / 2) } } "
                "    } "
                "  } "
                f"  if ($out.Count -ge {int(limit)}) {{ break }} "
                "} "
                "$out | ConvertTo-Json -Compress -Depth 4"
            )
            raw = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_code],
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=4,
            ).strip()
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    parsed = [parsed]
                if isinstance(parsed, list) and parsed:
                    return parsed
        except Exception:
            pass
    return children


def _activate_hwnd(hwnd: int) -> None:
    if user32 is None:
        return
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)


def tool_list_windows(_args: dict) -> str:
    wins = _enum_visible_windows()
    return json.dumps({"count": len(wins), "windows": wins}, ensure_ascii=False, indent=2)


def _capture_hwnd_image(hwnd: int, rect: dict):
    """使用 Win32 PrintWindow (PW_RENDERFULLCONTENT=2) 截取目标窗口图像 (即使窗口被遮挡也能完整截取), 失败时回退 ImageGrab。"""
    from PIL import Image, ImageGrab

    w = max(1, int(rect["width"]))
    h = max(1, int(rect["height"]))
    if user32 is not None:
        gdi32 = ctypes.windll.gdi32
        hwnd_dc = user32.GetWindowDC(wintypes.HWND(hwnd))
        if hwnd_dc:
            mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
            bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
            if mem_dc and bmp:
                old_bmp = gdi32.SelectObject(mem_dc, bmp)
                ok = user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, 2)  # PW_RENDERFULLCONTENT = 2
                if not ok:
                    ok = gdi32.BitBlt(mem_dc, 0, 0, w, h, hwnd_dc, 0, 0, 0x00CC0020)  # SRCCOPY

                class _BITMAPINFOHEADER(ctypes.Structure):
                    _fields_ = [
                        ("biSize", wintypes.DWORD),
                        ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD),
                    ]

                bmi = _BITMAPINFOHEADER()
                bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.biWidth = w
                bmi.biHeight = -h  # top-down DIB
                bmi.biPlanes = 1
                bmi.biBitCount = 32
                bmi.biCompression = 0
                buf = ctypes.create_string_buffer(w * h * 4)
                lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
                gdi32.SelectObject(mem_dc, old_bmp)
                gdi32.DeleteObject(bmp)
                gdi32.DeleteDC(mem_dc)
                user32.ReleaseDC(wintypes.HWND(hwnd), hwnd_dc)
                if ok and lines == h:
                    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
                    # 检查图像是否全黑 (部分硬件加速窗口若全黑则回退屏幕区域抓取)
                    extrema = img.getextrema()
                    if any(hi > 4 for _lo, hi in extrema):
                        return img
            else:
                if bmp:
                    gdi32.DeleteObject(bmp)
                if mem_dc:
                    gdi32.DeleteDC(mem_dc)
                user32.ReleaseDC(wintypes.HWND(hwnd), hwnd_dc)

    bbox = (max(0, rect["x"]), max(0, rect["y"]), rect["x"] + w, rect["y"] + h)
    return ImageGrab.grab(bbox=bbox, all_screens=True)


def tool_get_window_state(args: dict) -> str:
    from PIL import ImageGrab

    hwnd = args.get("hwnd")
    title = args.get("title")
    include_screenshot = args.get("include_screenshot", True)
    activate_first = args.get("activate", False)

    target = _find_window(hwnd=hwnd, title=title) if (hwnd or title) else None
    if target and activate_first:
        _activate_hwnd(target["hwnd"])
        target = _find_window(hwnd=target["hwnd"]) or target

    shot_path = ""
    if include_screenshot:
        ms = int((time.time() % 1) * 1000)
        out_f = _screenshots_dir() / f"cua-{time.strftime('%Y%m%d-%H%M%S')}-{ms:03d}.png"
        if target and not target.get("is_minimized"):
            img = _capture_hwnd_image(target["hwnd"], target["rect"])
        else:
            img = ImageGrab.grab(all_screens=True)
        img.save(str(out_f), "PNG")
        shot_path = str(out_f)

    controls = _enum_child_controls(target["hwnd"]) if target else []
    return json.dumps({
        "window": target,
        "screenshot_path": shot_path or None,
        "controls": controls,
        "hint": "Call `read` on `screenshot_path` to visually inspect the captured screenshot.",
    }, ensure_ascii=False, indent=2)


def tool_activate_window(args: dict) -> str:
    target = _find_window(hwnd=args.get("hwnd"), title=args.get("title"))
    if not target:
        return json.dumps({"activated": False, "error": "Target window not found"}, ensure_ascii=False)
    _activate_hwnd(target["hwnd"])
    return json.dumps({"activated": True, "window": _find_window(hwnd=target["hwnd"]) or target}, ensure_ascii=False, indent=2)


def tool_launch_app(args: dict) -> str:
    app_cmd = str(args.get("app") or "").strip()
    if not app_cmd:
        return json.dumps({"launched": False, "error": "Missing `app` parameter"}, ensure_ascii=False)
    app_args = args.get("args") or []
    proc = subprocess.Popen([app_cmd, *[str(a) for a in app_args]], shell=isinstance(app_cmd, str) and not Path(app_cmd).is_file())
    time.sleep(0.8)
    wins = [w for w in _enum_visible_windows() if w["pid"] == proc.pid]
    return json.dumps({"launched": True, "pid": proc.pid, "windows": wins}, ensure_ascii=False, indent=2)


def _resolve_xy(args: dict) -> tuple[int, int]:
    x = int(args.get("x", 0))
    y = int(args.get("y", 0))
    if args.get("hwnd") or args.get("window_title"):
        w = _find_window(hwnd=args.get("hwnd"), title=args.get("window_title"))
        if w:
            if args.get("activate", True):
                _activate_hwnd(w["hwnd"])
            if args.get("relative", False):
                x += w["rect"]["x"]
                y += w["rect"]["y"]
    return x, y


def tool_click(args: dict) -> str:
    if user32 is None:
        return json.dumps({"ok": False, "error": "Windows only"})
    x, y = _resolve_xy(args)
    btn = str(args.get("button") or "left").lower()
    double = bool(args.get("double", False))
    user32.SetCursorPos(x, y)
    time.sleep(0.03)

    if btn == "right":
        down_flag, up_flag = 0x0008, 0x0010
    elif btn == "middle":
        down_flag, up_flag = 0x0020, 0x0040
    else:
        down_flag, up_flag = 0x0002, 0x0004

    clicks = 2 if double else 1
    for _ in range(clicks):
        user32.mouse_event(down_flag, 0, 0, 0, 0)
        time.sleep(0.02)
        user32.mouse_event(up_flag, 0, 0, 0, 0)
        if clicks > 1:
            time.sleep(0.04)
    return json.dumps({"ok": True, "x": x, "y": y, "button": btn, "double": double})


def tool_move(args: dict) -> str:
    if user32 is None:
        return json.dumps({"ok": False})
    x, y = _resolve_xy(args)
    user32.SetCursorPos(x, y)
    return json.dumps({"ok": True, "x": x, "y": y})


def tool_drag(args: dict) -> str:
    if user32 is None:
        return json.dumps({"ok": False})
    sx, sy = int(args.get("start_x", 0)), int(args.get("start_y", 0))
    ex, ey = int(args.get("end_x", 0)), int(args.get("end_y", 0))
    steps = max(5, int(args.get("steps", 15)))
    user32.SetCursorPos(sx, sy)
    time.sleep(0.04)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    for i in range(1, steps + 1):
        cx = int(sx + (ex - sx) * (i / steps))
        cy = int(sy + (ey - sy) * (i / steps))
        user32.SetCursorPos(cx, cy)
        time.sleep(0.015)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    return json.dumps({"ok": True, "start": [sx, sy], "end": [ex, ey]})


def tool_scroll(args: dict) -> str:
    if user32 is None:
        return json.dumps({"ok": False})
    if "x" in args and "y" in args:
        x, y = _resolve_xy(args)
        user32.SetCursorPos(x, y)
        time.sleep(0.02)
    dy = int(args.get("dy", -3))  # 正数向上滚, 负数向下滚 (以滚轮格数或像素计)
    wheel_delta = dy * 120 if abs(dy) <= 20 else dy
    user32.mouse_event(0x0800, 0, 0, wheel_delta, 0)
    return json.dumps({"ok": True, "wheel_delta": wheel_delta})


_VK_MAP = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
    "win": 0x5B, "meta": 0x5B,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def _press_key_combo(combo_str: str) -> None:
    if user32 is None:
        return
    parts = [p.strip().lower() for p in combo_str.split("+") if p.strip()]
    vks: list[int] = []
    for p in parts:
        if p in _VK_MAP:
            vks.append(_VK_MAP[p])
        elif len(p) == 1:
            vks.append(ord(p.upper()))
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.015)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, 0x0002, 0)
        time.sleep(0.015)


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_ulonglong),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


def _send_unicode_text(text: str) -> None:
    if user32 is None:
        return
    for ch in text:
        if ch == "\n":
            _press_key_combo("enter")
            continue
        code = ord(ch)
        inp_down = _INPUT(type=1)
        inp_down.u.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004, time=0, dwExtraInfo=0)
        inp_up = _INPUT(type=1)
        inp_up.u.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004 | 0x0002, time=0, dwExtraInfo=0)
        arr = (_INPUT * 2)(inp_down, inp_up)
        user32.SendInput(2, ctypes.byref(arr), ctypes.sizeof(_INPUT))
        time.sleep(0.005)


def tool_type_text(args: dict) -> str:
    if "x" in args and "y" in args:
        tool_click({"x": args["x"], "y": args["y"], "hwnd": args.get("hwnd"), "window_title": args.get("window_title")})
        time.sleep(0.05)
    elif args.get("hwnd") or args.get("window_title"):
        w = _find_window(hwnd=args.get("hwnd"), title=args.get("window_title"))
        if w:
            _activate_hwnd(w["hwnd"])
    txt = str(args.get("text") or "")
    _send_unicode_text(txt)
    if args.get("press_enter", False):
        time.sleep(0.03)
        _press_key_combo("enter")
    return json.dumps({"ok": True, "typed_length": len(txt)})


def tool_press_key(args: dict) -> str:
    if args.get("hwnd") or args.get("window_title"):
        w = _find_window(hwnd=args.get("hwnd"), title=args.get("window_title"))
        if w:
            _activate_hwnd(w["hwnd"])
    key_str = str(args.get("key") or "enter")
    _press_key_combo(key_str)
    return json.dumps({"ok": True, "key": key_str})


TOOLS = [
    {
        "name": "cua_list_windows",
        "description": "List all visible top-level Windows desktop applications and windows with their HWND, title, process name, PID, and screen rectangle.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "cua_get_window_state",
        "description": (
            "Capture a high-DPI PNG screenshot and inspect UI child controls of a target window (by `hwnd` or `title` substring) "
            "or the full desktop screen if omitted. Returns `screenshot_path` so you can view it with `read`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer", "description": "Optional window HWND."},
                "title": {"type": "string", "description": "Optional window title or process substring."},
                "activate": {"type": "boolean", "description": "Bring window to foreground before capturing (default false)."},
                "include_screenshot": {"type": "boolean", "description": "Capture PNG screenshot (default true)."},
            },
        },
    },
    {
        "name": "cua_activate_window",
        "description": "Restore (if minimized) and bring a target Windows application window to the foreground.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer"},
                "title": {"type": "string", "description": "Window title or process name substring."},
            },
        },
    },
    {
        "name": "cua_launch_app",
        "description": "Launch a Windows application or executable and return its PID and window info.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Executable path or command to launch."},
                "args": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["app"],
        },
    },
    {
        "name": "cua_click",
        "description": "Click the mouse at screen coordinates (x, y) or window-relative coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "double": {"type": "boolean", "default": False},
                "hwnd": {"type": "integer"},
                "window_title": {"type": "string"},
                "relative": {"type": "boolean", "description": "If true, x/y are relative to the target window's top-left corner."},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "cua_move",
        "description": "Move the mouse cursor to (x, y).",
        "inputSchema": {
            "type": "object",
            "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
            "required": ["x", "y"],
        },
    },
    {
        "name": "cua_drag",
        "description": "Drag the mouse smoothly from (start_x, start_y) to (end_x, end_y).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_x": {"type": "integer"},
                "start_y": {"type": "integer"},
                "end_x": {"type": "integer"},
                "end_y": {"type": "integer"},
            },
            "required": ["start_x", "start_y", "end_x", "end_y"],
        },
    },
    {
        "name": "cua_scroll",
        "description": "Scroll the mouse wheel vertically (dy > 0 scrolls up, dy < 0 scrolls down) at optional (x, y).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dy": {"type": "integer", "description": "Wheel notches (positive = up, negative = down)."},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
            },
            "required": ["dy"],
        },
    },
    {
        "name": "cua_type_text",
        "description": "Type Unicode text into the active or specified window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "press_enter": {"type": "boolean", "default": False},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "hwnd": {"type": "integer"},
                "window_title": {"type": "string"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "cua_press_key",
        "description": "Press a key or hotkey combination (e.g. 'enter', 'escape', 'tab', 'ctrl+c', 'ctrl+v', 'alt+f4').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key or hotkey combination such as 'enter', 'ctrl+s', 'alt+f4'."},
                "hwnd": {"type": "integer"},
                "window_title": {"type": "string"},
            },
            "required": ["key"],
        },
    },
]

_DISPATCH = {
    "cua_list_windows": tool_list_windows,
    "cua_get_window_state": tool_get_window_state,
    "cua_activate_window": tool_activate_window,
    "cua_launch_app": tool_launch_app,
    "cua_click": tool_click,
    "cua_move": tool_move,
    "cua_drag": tool_drag,
    "cua_scroll": tool_scroll,
    "cua_type_text": tool_type_text,
    "cua_press_key": tool_press_key,
}


def _send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _on_call(rid, params: dict) -> None:
    name = params.get("name", "")
    args = params.get("arguments") or {}
    handler = _DISPATCH.get(name)
    if handler is None:
        _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool: {name}"}})
        return
    try:
        text = handler(args)
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as exc:  # noqa: BLE001
        _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}})


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = msg.get("method", "")
        rid = msg.get("id")
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            _send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "pix-computer-use", "version": "1.0.0"},
                },
            })
        elif method.startswith("notifications/"):
            continue
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            _on_call(rid, msg.get("params") or {})
        elif method == "resources/list":
            _send({"jsonrpc": "2.0", "id": rid, "result": {"resources": []}})
        elif rid is not None:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}})


if __name__ == "__main__":
    main()
