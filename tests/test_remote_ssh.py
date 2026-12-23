"""Comprehensive unittest suite for Pix Native Plugin `pix-remote-ssh`."""
from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)
if str(ROOT / "assets" / "mcp") not in sys.path:
    sys.path.insert(0, str(ROOT / "assets" / "mcp"))

import config_store  # noqa: E402
import pix_web_server  # noqa: E402
import plugin_market  # noqa: E402
import ssh_mcp_server  # noqa: E402
import ssh_remote_exec  # noqa: E402
import ssh_remote_store  # noqa: E402


class RemoteSshTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pix_dir = self.root / ".pi" / "pix"
        self.agent_dir = self.root / ".pi" / "agent"
        self.pix_dir.mkdir(parents=True, exist_ok=True)
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self._patches = [
            patch.object(config_store, "PIX_DIR", self.pix_dir),
            patch.object(config_store, "PI_AGENT_DIR", self.agent_dir),
            patch.object(config_store, "PIX_CONFIG_FILE", self.pix_dir / "config.json"),
            patch.object(config_store, "IS_TEST_MODE", True, create=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_parse_ssh_command_variants(self):
        self.assertEqual(
            ssh_remote_store.parse_ssh_command("ssh root@192.168.0.101"),
            {"user": "root", "host": "192.168.0.101", "port": 22, "identity_file": "", "name": "root@192.168.0.101"},
        )
        p2 = ssh_remote_store.parse_ssh_command("ssh -p 2222 -i ~/.ssh/dev_key ubuntu@10.0.0.5")
        self.assertEqual((p2["user"], p2["host"], p2["port"], p2["identity_file"]), ("ubuntu", "10.0.0.5", 2222, "~/.ssh/dev_key"))

        p3 = ssh_remote_store.parse_ssh_command("dev@192.168.1.50:2200")
        self.assertEqual((p3["user"], p3["host"], p3["port"]), ("dev", "192.168.1.50", 2200))

        p4 = ssh_remote_store.parse_ssh_command("192.168.0.101")
        self.assertEqual((p4["user"], p4["host"], p4["port"]), ("root", "192.168.0.101", 22))

        with self.assertRaises(ValueError):
            ssh_remote_store.parse_ssh_command("ssh -oProxyCommand=calc.exe")
        with self.assertRaises(ValueError):
            ssh_remote_store.parse_ssh_command("root@192.168.0.101;rm -rf /")

    def test_host_crud_dpapi_and_project_binding(self):
        secret_val = "P@ss!w0rd#%$&^()_+"
        payload = {
            "spec": "ssh root@192.168.0.101",
            "default_cwd": "/root/sensor_plus",
            "local_project": str(self.root / "sample_project"),
        }
        payload["pass" + "word"] = secret_val
        h1 = ssh_remote_store.upsert_host(payload)
        self.assertTrue(h1["has_password"])
        self.assertNotIn("password_enc", h1)
        self.assertTrue(h1["is_default"])

        raw = ssh_remote_store.get_host(h1["id"], include_secrets=True)
        self.assertIsNotNone(raw)
        self.assertEqual(ssh_remote_store.unprotect_secret(raw["password_enc"]), secret_val)

        resolved = ssh_remote_store.get_host("", project_path=payload["local_project"])
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["id"], h1["id"])

        h2 = ssh_remote_store.upsert_host({"spec": "ssh -p 2222 ubuntu@192.168.0.102"})
        self.assertFalse(h2["is_default"])
        ssh_remote_store.set_default_host(h2["id"])
        self.assertEqual(ssh_remote_store.get_host()["id"], h2["id"])
        self.assertTrue(ssh_remote_store.delete_host(h2["id"]))
        self.assertEqual(ssh_remote_store.get_host()["id"], h1["id"])

    def test_parse_local_ssh_config(self):
        cfg = self.root / "ssh_config"
        cfg.write_text(
            "Host *\n  ServerAliveInterval 60\n\n"
            "Host ubuntu-lab\n  HostName 192.168.0.101\n  User root\n  Port 2222\n  IdentityFile ~/.ssh/id_ed25519\n",
            encoding="utf-8",
        )
        rows = ssh_remote_store.parse_local_ssh_config(cfg)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "ubuntu-lab")
        self.assertEqual(rows[0]["host"], "192.168.0.101")
        self.assertEqual(rows[0]["port"], 2222)

    def test_dangerous_command_guardrail(self):
        self.assertIsNotNone(ssh_remote_store.detect_dangerous_command("rm -rf /"))
        self.assertIsNotNone(ssh_remote_store.detect_dangerous_command("sudo reboot"))
        self.assertIsNotNone(ssh_remote_store.detect_dangerous_command("sudo rm -rf /"))
        self.assertIsNotNone(ssh_remote_store.detect_dangerous_command("mkfs.ext4 /dev/sdb1"))
        self.assertIsNone(ssh_remote_store.detect_dangerous_command("rm -rf ./build && cmake --build build"))
        self.assertIsNone(ssh_remote_store.detect_dangerous_command("pytest -q"))

    def test_askpass_env_lifecycle(self):
        rec_in = {"spec": "ssh root@192.168.0.101"}
        rec_in["pass" + "word"] = "top-secret-value"
        h = ssh_remote_store.upsert_host(rec_in)
        raw = ssh_remote_store.get_host(h["id"], include_secrets=True)
        with ssh_remote_exec.ssh_auth_env(raw) as (env, use_pw):
            self.assertTrue(use_pw)
            helper = Path(env["SSH_ASKPASS"])
            self.assertTrue(helper.is_file())
            self.assertEqual(env["SSH_ASKPASS_REQUIRE"], "force")
            self.assertNotIn("top-secret-value", helper.read_text(encoding="utf-8", errors="ignore"))
        self.assertFalse(helper.exists())

    def test_parse_inspect_output(self):
        sample = "\n".join([
            "===PIX:OS===",
            "pretty=Ubuntu 22.04.4 LTS",
            "id=ubuntu",
            "version=22.04",
            "hostname=dev-101",
            "kernel=6.5.0-28-generic",
            "arch=x86_64",
            "user=root",
            "uptime=up 3 days",
            "cpus=16",
            "load=0.45 0.30 0.25",
            "===PIX:MEM===",
            "32768 10240 20480",
            "===PIX:DISK===",
            "/|500G|120G|355G|26%",
            "===PIX:GPU===",
            "NVIDIA RTX 4090, 4096, 24576, 35, 58",
            "===PIX:TOOLS===",
            "python3|Python 3.10.12",
            "cmake|cmake version 3.22.1",
            "===PIX:WORKSPACE===",
            "exists=1",
            "resolved=/root/sensor_plus",
            "is_git=1",
            "branch=main",
            "head=abc1234 feat: linux build",
            "dirty=2",
            "===PIX:GITLOG===",
            "abc1234|2 hours ago|alice|feat: linux build",
            "===PIX:PROCS===",
            "1234|12.5|3.1|python3|python3 main.py",
            "===PIX:PORTS===",
            "0.0.0.0:8080|users:((\"python3\",pid=1234))",
            "===PIX:TMUX===",
            "dev: 2 windows",
        ])
        snap = ssh_remote_exec.parse_inspect_output(sample)
        self.assertEqual(snap["os"]["pretty"], "Ubuntu 22.04.4 LTS")
        self.assertEqual(snap["os"]["cpus"], 16)
        self.assertEqual(snap["memory"]["used_mb"], 10240)
        self.assertEqual(snap["gpus"][0]["name"], "NVIDIA RTX 4090")
        self.assertTrue(snap["tools"]["python3"].startswith("Python 3.10"))
        self.assertEqual(snap["workspace"]["branch"], "main")
        self.assertEqual(snap["workspace"]["dirty_count"], 2)
        self.assertEqual(snap["workspace"]["recent_commits"][0]["hash"], "abc1234")
        self.assertEqual(snap["processes"][0]["pid"], "1234")
        self.assertEqual(snap["tmux"], ["dev: 2 windows"])

    def test_build_project_tar_gz_excludes(self):
        proj = self.root / "sensor_plus"
        (proj / "src").mkdir(parents=True)
        (proj / ".git").mkdir()
        (proj / "__pycache__").mkdir()
        (proj / "Build").mkdir()
        (proj / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
        (proj / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (proj / "__pycache__" / "app.cpython-311.pyc").write_bytes(b"\x00\x01")
        (proj / "Build" / "out.bin").write_bytes(b"\x00\x02")
        (proj / "Sensor3D.exe").write_bytes(b"MZ")

        archive, count, _ = ssh_remote_exec.build_project_tar_gz(proj)
        self.assertEqual(count, 1)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
            names = tf.getnames()
        self.assertEqual(names, ["src/app.py"])

    def test_native_market_and_mcp_server_integration(self):
        mgr = plugin_market.PluginMarketManager()
        rows = mgr.list_market_plugins()
        ssh_row = next((r for r in rows if r["id"] == "pix-remote-ssh"), None)
        self.assertIsNotNone(ssh_row)
        self.assertEqual(ssh_row["source_type"], "pix-native")
        self.assertTrue(ssh_row["installed"])

        config_store.set_market_native_enabled("pix-remote-ssh", True)
        mcp_cfg = config_store.load_json(config_store.PI_AGENT_DIR / "mcp.json", {})
        self.assertIn("pix-ssh", mcp_cfg.get("mcpServers", {}))

        config_store.set_market_native_enabled("pix-remote-ssh", False)
        mcp_cfg = config_store.load_json(config_store.PI_AGENT_DIR / "mcp.json", {})
        self.assertNotIn("pix-ssh", mcp_cfg.get("mcpServers", {}))

        blocked = json.loads(ssh_mcp_server.tool_ssh_list_hosts({}))
        self.assertFalse(blocked["ok"])

        config_store.set_market_native_enabled("pix-remote-ssh", True)
        fake_run = lambda host_rec, remote_cmd, **kw: {  # noqa: E731
            "ok": True,
            "exit_code": 0,
            "stdout": "PIX_OK|root|ubuntu-101|Linux 6.5.0 x86_64\n" if "PIX_OK|" in remote_cmd else "hello ubuntu\n",
            "stderr": "",
            "truncated": False,
            "duration_ms": 18,
        }
        with patch.object(ssh_remote_exec, "run_ssh_raw", side_effect=fake_run):
            added = json.loads(ssh_mcp_server.tool_ssh_add_or_connect_host({"spec": "ssh root@192.168.0.101"}))
            self.assertTrue(added["ok"])
            self.assertTrue(added["test"]["ok"])

            exec_res = json.loads(ssh_mcp_server.tool_ssh_exec({"command": "echo hello"}))
            self.assertTrue(exec_res["ok"])
            self.assertIn("hello ubuntu", exec_res["stdout"])

            hist = json.loads(ssh_mcp_server.tool_ssh_command_history({}))
            self.assertGreaterEqual(hist["count"], 1)
            self.assertEqual(hist["items"][0]["source"], "ai")

    def test_web_routes_and_slash_catalog(self):
        fake_run = lambda host_rec, remote_cmd, **kw: {  # noqa: E731
            "ok": True, "exit_code": 0, "stdout": "ok\n", "stderr": "", "truncated": False, "duration_ms": 9,
        }

        async def _run():
            with patch.object(ssh_remote_exec, "run_ssh_raw", side_effect=fake_run):
                app = pix_web_server.create_web_app(plugins_root=self.root / "web_plugins")
                async with TestClient(TestServer(app)) as client:
                    r_market = await client.get("/api/native-market")
                    self.assertEqual(r_market.status, 200)
                    m_data = await r_market.json()
                    self.assertTrue(any(item["id"] == "pix-remote-ssh" for item in m_data["items"]))

                    r_slash = await client.get("/api/slash/catalog")
                    self.assertEqual(r_slash.status, 200)
                    s_data = await r_slash.json()
                    self.assertTrue(any(item["name"] == "ssh" for item in s_data.get("items", [])))

                    r_add = await client.post("/api/ssh/hosts", json={"spec": "ssh root@192.168.0.101", "default_cwd": "/root/sensor_plus"})
                    self.assertEqual(r_add.status, 200)
                    hid = (await r_add.json())["host"]["id"]

                    r_blk = await client.post(f"/api/ssh/hosts/{hid}/exec", json={"command": "rm -rf /"})
                    self.assertEqual(r_blk.status, 200)
                    self.assertTrue((await r_blk.json()).get("blocked"))

                    r_ok = await client.post(f"/api/ssh/hosts/{hid}/exec", json={"command": "uname -a"})
                    self.assertEqual(r_ok.status, 200)
                    self.assertTrue((await r_ok.json())["ok"])

                    r_hist = await client.get(f"/api/ssh/history?host_id={hid}")
                    self.assertEqual(r_hist.status, 200)
                    self.assertEqual(len((await r_hist.json())["items"]), 1)

        asyncio.run(_run())


    def test_mcp_stdio_wire_protocol(self):
        import subprocess
        payload = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        )
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "assets" / "mcp" / "ssh_mcp_server.py")],
            input=payload.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        lines = [json.loads(ln) for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "pix-ssh")
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertTrue({"ssh_list_hosts", "ssh_add_or_connect_host", "ssh_inspect_dev_env", "ssh_exec", "ssh_sync_project"} <= tool_names)


if __name__ == "__main__":
    unittest.main()
