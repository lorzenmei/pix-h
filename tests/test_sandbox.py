"""artifact_run_python 沙盒化 (阶段3) 测试: 进程隔离/环境净化/超时/崩溃兜底/参数透传。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "assets" / "mcp"))

import artifacts_mcp_server as art  # noqa: E402
import sandbox_runner  # noqa: E402


class SandboxEnvTest(unittest.TestCase):
    def test_secret_vars_stripped(self):
        with patch.dict(os.environ, {"MY_API_KEY": "sk-x", "AUTH_TOKEN": "t1",
                                     "DB_PASSWORD": "p", "PATH": os.environ.get("PATH", "")}):
            env = sandbox_runner.build_sanitized_env()
            self.assertNotIn("MY_API_KEY", env)
            self.assertNotIn("AUTH_TOKEN", env)
            self.assertNotIn("DB_PASSWORD", env)
            self.assertIn("PATH", env)

    def test_allowlist_passes_runtime_essentials(self):
        with patch.dict(os.environ, {"SYSTEMROOT": r"C:\Windows", "TEMP": r"C:\Temp",
                                     "PYTHONIOENCODING": "utf-8"}):
            env = sandbox_runner.build_sanitized_env()
            self.assertEqual(env.get("SYSTEMROOT"), r"C:\Windows")
            self.assertEqual(env.get("TEMP"), r"C:\Temp")
            self.assertEqual(env.get("PYTHONIOENCODING"), "utf-8")

    def test_non_allowlisted_vars_dropped(self):
        with patch.dict(os.environ, {"SOME_RANDOM_VAR": "v", "PATH": "x"}):
            env = sandbox_runner.build_sanitized_env()
            self.assertNotIn("SOME_RANDOM_VAR", env)

    def test_key_in_name_is_stripped_even_if_allowlisted_prefix(self):
        with patch.dict(os.environ, {"PATH_KEY": "secret"}):
            env = sandbox_runner.build_sanitized_env()
            self.assertNotIn("PATH_KEY", env)

    def test_extra_overrides(self):
        env = sandbox_runner.build_sanitized_env({"MY_FLAG": "1"})
        self.assertEqual(env.get("MY_FLAG"), "1")


class SandboxExecutionTest(unittest.TestCase):
    def test_simple_run(self):
        res = json.loads(art.tool_artifact_run_python({"code": "print(2+3)"}))
        self.assertTrue(res["ok"], res.get("stderr"))
        self.assertEqual(res["stdout"].strip(), "5")
        self.assertTrue(res["sandbox"]["isolated"])
        self.assertTrue(res["sandbox"]["env_sanitized"])

    def test_exception_traceback_returned(self):
        res = json.loads(art.tool_artifact_run_python({"code": 'raise ValueError("boom-marker")'}))
        self.assertFalse(res["ok"])
        self.assertIn("boom-marker", res["stderr"])

    def test_crash_isolation_os_exit(self):
        """os._exit 只杀沙盒子进程, MCP server 不受影响且返回失败。"""
        res = json.loads(art.tool_artifact_run_python({"code": "import os; os._exit(9)"}))
        self.assertFalse(res["ok"])

    def test_sys_args_passthrough(self):
        res = json.loads(art.tool_artifact_run_python(
            {"code": 'import sys; print("ARGS", sys.argv[1:])', "args": ["a", "b c"]}))
        self.assertTrue(res["ok"], res.get("stderr"))
        self.assertIn("['a', 'b c']", res["stdout"])

    def test_cwd_applied(self):
        tmp = Path(__file__).parent
        res = json.loads(art.tool_artifact_run_python(
            {"code": "import os; print(os.getcwd())", "cwd": str(tmp)}))
        self.assertTrue(res["ok"], res.get("stderr"))
        self.assertIn(tmp.resolve().as_posix().lower(), res["stdout"].strip().lower().replace("\\", "/"))

    def test_parent_argv_and_stdout_untouched(self):
        before_argv = list(sys.argv)
        art.tool_artifact_run_python({"code": 'import sys; sys.argv=["hacked"]; print("x"*10)'})
        self.assertEqual(sys.argv, before_argv)

    def test_script_path_executes_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "s.py"
            script.write_text("print('from-file')", encoding="utf-8")
            res = json.loads(art.tool_artifact_run_python({"script_path": str(script)}))
            self.assertTrue(res["ok"], res.get("stderr"))
            self.assertIn("from-file", res["stdout"])

    def test_output_clipping(self):
        big = "print('A' * 500000)"
        res = json.loads(art.tool_artifact_run_python({"code": big}))
        self.assertTrue(res["ok"])
        self.assertLess(len(res["stdout"]), 200000)
        self.assertIn("truncated", res["stdout"])

    def test_timeout_kills_process(self):
        """超时脚本被强杀并返回 timeout 标记 (用短超时避免长测试)。"""
        with patch.dict(os.environ, {"PIX_SANDBOX_TIMEOUT": "5"}):
            res = json.loads(art.tool_artifact_run_python({"code": "while True: pass"}))
        self.assertFalse(res["ok"])
        self.assertTrue(res["sandbox"]["timeout"])
        self.assertIn("timeout", res["stderr"].lower())

    def test_runner_missing_falls_back_inprocess(self):
        with patch.object(art, "_sandbox_runner_path", return_value=Path("Z:/no/sandbox_runner.py")):
            res = json.loads(art.tool_artifact_run_python({"code": "print('fb')"}))
        self.assertTrue(res["ok"])
        self.assertFalse(res["sandbox"]["isolated"])
        self.assertTrue(res["sandbox"]["fallback"])

    def test_temp_files_cleaned(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            res = json.loads(art.tool_artifact_run_python({"code": "print(1)", "cwd": td}))
            self.assertTrue(res["ok"])
            leftovers = [p for p in Path(td).iterdir() if p.name.startswith("_sandbox_")]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
