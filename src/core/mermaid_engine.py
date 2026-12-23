"""Offline Official Mermaid.js v11 Renderer via Local Headless Edge/Chrome CDP.

Bundles official `mermaid.min.js.gz` under `assets/uml/` and renders Mermaid diagrams
100% locally (zero external network calls, zero Chromium bundle bloat) using the
system's preinstalled Microsoft Edge or Google Chrome in headless CDP mode.

- Lazy startup on first uncached Mermaid render (zero Pix launch overhead).
- Persistent warm worker (~80-250 ms per uncached diagram; 0 ms once cached).
- Auto-shuts down after 5 minutes of idle or on Pix exit (`atexit` + `shutdown()`).
- Automatic graceful fallback to `uml_parser` + `uml_render` if no browser is
  available or if Mermaid fails to parse non-Mermaid / malformed input.
"""

from __future__ import annotations

import atexit
import base64
import gzip
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

import config_store

_IDLE_SHUTDOWN_SEC = 300.0
_MERMAID_RUNTIME_TAG = "mermaid-11"


def _find_headless_browser() -> str | None:
    """Locate a local Chromium-based browser (Edge / Chrome / Chromium)."""
    override = os.environ.get("PIX_MERMAID_BROWSER_EXE", "").strip()
    if override and Path(override).is_file():
        return override
    if os.name == "nt":
        cands = (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        )
        for c in cands:
            if c and Path(c).is_file():
                return c
    for cmd in ("msedge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def _ensure_mermaid_js_path() -> Path | None:
    """Decompress bundled `assets/uml/mermaid.min.js.gz` once into `~/.pi/pix/uml_runtime/`."""
    gz_path = Path(config_store.asset_path("uml/mermaid.min.js.gz"))
    if not gz_path.is_file():
        plain = Path(config_store.asset_path("uml/mermaid.min.js"))
        return plain if plain.is_file() else None
    rt_dir = config_store.PIX_DIR / "uml_runtime"
    out_js = rt_dir / f"{_MERMAID_RUNTIME_TAG}.min.js"
    try:
        gz_stat = gz_path.stat()
        marker = rt_dir / f"{_MERMAID_RUNTIME_TAG}.sig"
        sig = f"{gz_stat.st_size}:{gz_stat.st_mtime_ns}"
        if out_js.is_file() and out_js.stat().st_size > 100_000 and marker.is_file():
            if marker.read_text(encoding="utf-8").strip() == sig:
                return out_js
        rt_dir.mkdir(parents=True, exist_ok=True)
        raw = gzip.decompress(gz_path.read_bytes())
        tmp = out_js.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(out_js)
        marker.write_text(sig, encoding="utf-8")
        return out_js
    except OSError:
        return None


def _build_host_html(mermaid_js_uri: str) -> str:
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {{ margin: 0; padding: 0; background: #f8fafc; overflow: hidden; }}
  #wrap {{ display: inline-block; padding: 18px; background: #f8fafc; }}
  #out svg {{ max-width: none !important; }}
</style>
<script src="{mermaid_js_uri}"></script>
</head>
<body>
<div id="wrap"><div id="out"></div></div>
<script>
mermaid.initialize({{
  startOnLoad: false,
  securityLevel: "loose",
  theme: "base",
  themeVariables: {{
    background: "#f8fafc",
    primaryColor: "#ffffff",
    primaryTextColor: "#0f172a",
    primaryBorderColor: "#475569",
    lineColor: "#334155",
    secondaryColor: "#e8f0fe",
    tertiaryColor: "#f1f5f9",
    edgeLabelBackground: "#ffffff",
    actorBkg: "#ffffff",
    actorBorder: "#475569",
    actorTextColor: "#0f172a",
    signalColor: "#334155",
    signalTextColor: "#0f172a",
    labelBoxBkgColor: "#f1f5f9",
    labelBoxBorderColor: "#64748b",
    labelTextColor: "#0f172a",
    noteBkgColor: "#fef9c3",
    noteBorderColor: "#ca8a04",
    noteTextColor: "#0f172a",
    fontFamily: "Segoe UI, Microsoft YaHei UI, PingFang SC, sans-serif",
    fontSize: "14px",
  }},
  flowchart: {{ htmlLabels: true, curve: "basis", padding: 14, wrappingWidth: 340, useMaxWidth: false }},
  sequence: {{ mirrorActors: true, useMaxWidth: false }},
  class: {{ useMaxWidth: false }},
  state: {{ useMaxWidth: false }},
  er: {{ useMaxWidth: false }},
  gantt: {{ useMaxWidth: false }},
}});
let _seq = 0;
window.__pixRenderMermaid = async (code) => {{
  const out = document.getElementById("out");
  out.innerHTML = "";
  const id = "pix_mmd_" + (++_seq);
  try {{
    const res = await mermaid.render(id, code);
    out.innerHTML = res.svg;
    const svg = out.querySelector("svg");
    if (svg) {{
      svg.style.maxWidth = "none";
      const vb = svg.viewBox && svg.viewBox.baseVal;
      if (vb && vb.width > 0 && vb.height > 0) {{
        svg.setAttribute("width", String(Math.ceil(vb.width)));
        svg.setAttribute("height", String(Math.ceil(vb.height)));
      }}
    }}
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const r = document.getElementById("wrap").getBoundingClientRect();
    if (!r || r.width < 16 || r.height < 16) {{
      return {{ ok: false, err: "empty svg bounds" }};
    }}
    return {{ ok: true, x: Math.floor(r.left), y: Math.floor(r.top), w: Math.ceil(r.width), h: Math.ceil(r.height) }};
  }} catch (e) {{
    out.innerHTML = "";
    return {{ ok: false, err: String(e) }};
  }}
}};
</script>
</body>
</html>"""


class _MermaidBrowserWorker:
    """Thread-safe lazy persistent headless browser worker for Mermaid v11 PNG rendering."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._ws = None
        self._msg_id = 0
        self._profile_dir: str = ""
        self._last_used = 0.0
        self._idle_timer: threading.Timer | None = None
        self._unavailable = False

    def _free_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def _cdp(self, method: str, params: dict | None = None, timeout: float = 8.0) -> dict:
        if self._ws is None:
            raise RuntimeError("CDP socket not connected")
        self._msg_id += 1
        cid = self._msg_id
        self._ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            rem = max(0.2, deadline - time.monotonic())
            raw = self._ws.recv(timeout=rem)
            msg = json.loads(raw)
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"]))
                return msg.get("result") or {}

    def _reset_idle_timer_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
        t = threading.Timer(_IDLE_SHUTDOWN_SEC, self._on_idle_timeout)
        t.daemon = True
        t.start()
        self._idle_timer = t

    def _on_idle_timeout(self) -> None:
        with self._lock:
            if self._proc is not None and (time.monotonic() - self._last_used) >= (_IDLE_SHUTDOWN_SEC - 1.0):
                self._stop_locked()

    def _stop_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._profile_dir:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = ""

    def _ensure_started_locked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None and self._ws is not None:
            return True
        self._stop_locked()
        if self._unavailable:
            return False
        browser = _find_headless_browser()
        mermaid_js = _ensure_mermaid_js_path()
        if not browser or mermaid_js is None:
            self._unavailable = True
            return False
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception:
            self._unavailable = True
            return False

        port = self._free_port()
        profile_dir = tempfile.mkdtemp(prefix="pix_mmd_")
        self._profile_dir = profile_dir
        host_html = Path(profile_dir) / "host.html"
        host_html.write_text(_build_host_html(mermaid_js.resolve().as_uri()), encoding="utf-8")

        kwargs: dict = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        argv = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-extensions",
            "--disable-background-networking",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile_dir}",
            f"--remote-debugging-port={port}",
            "--window-size=2000,2000",
            host_html.as_uri(),
        ]
        try:
            self._proc = subprocess.Popen(argv, **kwargs)
        except OSError:
            self._stop_locked()
            self._unavailable = True
            return False

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ws_url = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                break
            try:
                with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=0.4) as resp:
                    pages = json.loads(resp.read().decode("utf-8"))
                    page = next((p for p in pages if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
                    if page:
                        ws_url = str(page["webSocketDebuggerUrl"])
                        break
            except Exception:
                time.sleep(0.05)
        if not ws_url:
            self._stop_locked()
            return False
        try:
            self._ws = ws_connect(ws_url, proxy=None, max_size=32 * 1024 * 1024, open_timeout=4.0, close_timeout=2.0)
            init_deadline = time.monotonic() + 5.0
            ready = False
            while time.monotonic() < init_deadline:
                r = self._cdp(
                    "Runtime.evaluate",
                    {"expression": "typeof window.__pixRenderMermaid === 'function' && typeof mermaid !== 'undefined'", "returnByValue": True},
                    timeout=3.0,
                )
                if r.get("result", {}).get("value") is True:
                    ready = True
                    break
                time.sleep(0.04)
            if not ready:
                self._stop_locked()
                return False
            self._last_used = time.monotonic()
            self._reset_idle_timer_locked()
            return True
        except Exception:
            self._stop_locked()
            return False

    def render_png(self, code: str, out_file: Path) -> bool:
        if os.environ.get("PIX_MERMAID_BROWSER", "1").strip().lower() in ("0", "false", "off", "no"):
            return False
        with self._lock:
            for attempt in range(2):
                if not self._ensure_started_locked():
                    return False
                try:
                    ev = self._cdp(
                        "Runtime.evaluate",
                        {
                            "expression": f"window.__pixRenderMermaid({json.dumps(code)})",
                            "awaitPromise": True,
                            "returnByValue": True,
                        },
                        timeout=8.0,
                    )
                    val = ev.get("result", {}).get("value")
                    if not isinstance(val, dict) or not val.get("ok"):
                        self._last_used = time.monotonic()
                        self._reset_idle_timer_locked()
                        return False
                    x = max(0, int(val.get("x", 0)))
                    y = max(0, int(val.get("y", 0)))
                    w = max(80, min(4000, int(val.get("w", 0))))
                    h = max(60, min(6000, int(val.get("h", 0))))
                    self._cdp(
                        "Emulation.setDeviceMetricsOverride",
                        {
                            "width": max(w + x + 20, 800),
                            "height": max(h + y + 20, 600),
                            "deviceScaleFactor": 1,
                            "mobile": False,
                        },
                        timeout=4.0,
                    )
                    shot = self._cdp(
                        "Page.captureScreenshot",
                        {
                            "format": "png",
                            "clip": {"x": x, "y": y, "width": w, "height": h, "scale": 2},
                        },
                        timeout=8.0,
                    )
                    b64_png = shot.get("data") or ""
                    if not b64_png:
                        return False
                    raw_png = base64.b64decode(b64_png)
                    if len(raw_png) < 128:
                        return False
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    tmp = out_file.with_suffix(".tmp")
                    tmp.write_bytes(raw_png)
                    tmp.replace(out_file)
                    self._last_used = time.monotonic()
                    self._reset_idle_timer_locked()
                    return True
                except Exception:
                    self._stop_locked()
                    if attempt == 1:
                        return False
            return False

    def shutdown(self) -> None:
        with self._lock:
            self._stop_locked()


_WORKER = _MermaidBrowserWorker()
atexit.register(_WORKER.shutdown)


def render_mermaid_to_png(code: str, out_file: Path) -> bool:
    """Render official Mermaid.js v11 code to a crisp 2x-HiDPI PNG file offline."""
    return _WORKER.render_png(code, out_file)


def shutdown() -> None:
    """Terminate the lazy headless Mermaid browser worker if running."""
    _WORKER.shutdown()

