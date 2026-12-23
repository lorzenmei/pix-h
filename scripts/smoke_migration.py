"""Exercise migration through a packaged Pix-H window and an isolated data profile."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import zipfile

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "core"))
from version import ELECTRON_EXE_NAME


async def smoke(root: Path) -> None:
    agent = root / "agent"
    pix = root / ".pi" / "pix"
    session = agent / "sessions" / "migration-test.jsonl"
    session.parent.mkdir(parents=True)
    history = b'{"type":"session","version":3,"id":"migration-smoke"}\n'
    session.write_bytes(history)
    checkpoint = pix / "turn_changes" / "blobs" / "smoke-snapshot"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"migration smoke checkpoint")
    (pix / "config.json").write_text(json.dumps({"phone_tunnel_autostart": False, "lang": "zh"}), encoding="utf-8")
    env = dict(os.environ, HOME=str(root), USERPROFILE=str(root), PI_CODING_AGENT_DIR=str(agent))
    for key in ("ELECTRON_RUN_AS_NODE", "PIX_TEST_MODE", "PIX_PI_COMMAND"):
        env.pop(key, None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([
        str(ROOT / ELECTRON_EXE_NAME), f"--remote-debugging-port={port}",
        f"--user-data-dir={root / 'profile'}", "--disable-background-networking",
    ], env=env)
    downloads: list[Path] = []
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
            for _ in range(180):
                try:
                    async with client.get(f"http://127.0.0.1:{port}/json/list") as response:
                        pages = await response.json()
                    page = next(page for page in pages if page["url"].startswith("http://127.0.0.1:"))
                    break
                except (aiohttp.ClientError, StopIteration):
                    await asyncio.sleep(.25)
            else:
                raise RuntimeError("No packaged Pix-H renderer found for the isolated profile")
            async with client.ws_connect(page["webSocketDebuggerUrl"]) as ws:
                async def js(expression):
                    await ws.send_json({"id": 1, "method": "Runtime.evaluate", "params": {
                        "expression": expression, "returnByValue": True,
                    }})
                    while True:
                        message = await ws.receive_json(timeout=5)
                        if message.get("id") == 1:
                            result = message["result"]
                            assert "exceptionDetails" not in result, result
                            return result["result"].get("value")

                async def until(expression):
                    for _ in range(150):
                        if result := await js(expression):
                            return result
                        await asyncio.sleep(.1)
                    status = await js("document.querySelector('.migration-download')?.textContent")
                    raise AssertionError(f"Timed out: {expression}; status={status}")

                async def click(selector, label):
                    node = f"Array.from(document.querySelectorAll({json.dumps(selector)})).find(e => !e.disabled && e.textContent.trim() === {json.dumps(label)})"
                    await until(f"!!({node})")
                    await js(f"({node}).click()")

                await until("document.querySelector('.desktop-title-brand')?.textContent === 'Pix-H'")
                await click(".desktop-menubar button", "帮助")
                await click(".desktop-menu-popup button", "打包 / 迁移本地数据")
                await until("document.querySelector('.migration-excluded')?.textContent.includes('回合检查点')")
                assert not await js("!!document.querySelector('dialog[open] input[type=checkbox]')")
                await click("dialog[open] button", "生成并下载迁移包")
                card = "document.querySelector('.migration-download')"
                await until(f"{card}?.dataset.stage === 'done' && !document.querySelector('dialog[open]')")
                line = await js(f"{card}.querySelector('p').textContent")
                saved = Path(line.split(": ", 1)[1])
                assert saved.name.startswith("pix-migration-") and saved.is_file(), saved
                downloads.append(saved)
                with zipfile.ZipFile(saved) as archive:
                    assert archive.read("data/agent/sessions/migration-test.jsonl") == history
                    assert not any(name.startswith("data/pix/turn_changes/") for name in archive.namelist())
                    assert archive.testzip() is None
                assert checkpoint.read_bytes() == b"migration smoke checkpoint"
                print(f"{ELECTRON_EXE_NAME}: migration ZIP downloaded with history, without snapshots; local checkpoint intact")
    finally:
        subprocess.run(["taskkill", "/pid", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15)
        for path in downloads:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        asyncio.run(smoke(Path(folder)))
