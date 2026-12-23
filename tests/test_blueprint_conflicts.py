"""Offline checks for blueprint write conflicts; no runtime or model imports."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "agents"))
from superagent_plan import plan_write_conflicts, validate_dispatch_plan, write_targets_overlap


def task(key, *paths, **metadata):
    if paths:
        metadata["writePaths"] = list(paths)
    return {"taskKey": key, "name": "worker", "task": "edit", **metadata}


def conflict(a, b, left, right):
    return {"leftKey": a, "rightKey": b, "leftPath": left, "rightPath": right}


class WriteConflicts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = temp.name

    def check_plan(self, *tasks, limit=None):
        return plan_write_conflicts(validate_dispatch_plan(list(tasks)), self.cwd, limit)

    def test_normalized_paths_and_first_match_in_declaration_order(self):
        self.assertEqual(self.check_plan(
            task("z", "unrelated", r".\src\unit", "same.py"),
            task("a", "same.py", "src//unit/./new.py", "src/unit"),
            task("b", "src/unit"), limit=2,
        ), [conflict("z", "a", "src/unit", "src/unit/new.py"),
            conflict("z", "b", "src/unit", "src/unit"),
            conflict("a", "b", "src/unit/new.py", "src/unit")])

    def test_component_boundaries_and_no_declared_writes(self):
        self.assertEqual(self.check_plan(
            task("a", "src", "other/a.py"), task("b", "src2/a.py", "other/b.py"),
            task("c", writePaths=[]), task("d"),
        ), [])

    def test_serial_and_stage_barriers(self):
        a, b = task("a", "out"), task("b", "out", stage=1)
        self.assertEqual(self.check_plan(a, b, limit=1), [])
        self.assertEqual(self.check_plan(a, task("c", "out", stage=2), b),
                         [conflict("a", "b", "out", "out")])

    def test_dependencies_both_directions_through_non_writer(self):
        tasks = [task("a", "x"), task("b", dependsOn=["a"]),
                 task("c", "x", dependsOn=["b"]), task("d", "x", dependsOn=["c"])]
        self.assertEqual(self.check_plan(*tasks), [])
        self.assertEqual(self.check_plan(*reversed(tasks)), [])

    def test_shared_dependency_does_not_serialize_siblings(self):
        self.assertEqual(self.check_plan(
            task("b", "x", dependsOn=["a"]), task("a", "x"), task("c", "x", dependsOn=["a"]),
        ), [conflict("b", "c", "x", "x")])

    def test_platform_case(self):
        found = self.check_plan(task("a", "Src/F"), task("b", "src/f"))
        self.assertEqual(bool(found), os.path.normcase("Src/F") == os.path.normcase("src/f"))

    def test_symlink_to_existing_directory_with_missing_child(self):
        root = Path(self.cwd)
        (root / "real").mkdir()
        try:
            (root / "alias").symlink_to(root / "real", target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        self.assertEqual(self.check_plan(task("a", "alias/new"), task("b", "real/new")),
                         [conflict("a", "b", "alias/new", "real/new")])

    def test_resolution_cached_per_invocation(self):
        tasks = [task(str(i), "file") for i in range(8)]
        with patch.object(os.path, "realpath", wraps=os.path.realpath) as resolve:
            self.assertEqual(len(self.check_plan(*tasks)), 28)
            self.assertEqual(resolve.call_count, 1)
            self.check_plan(*tasks)
            self.assertEqual(resolve.call_count, 2)

    def test_runtime_sets(self):
        root = os.path.normcase(os.path.realpath(self.cwd))
        parent = os.path.join(root, "src")
        child = os.path.join(parent, "a", "b.py")
        for left, right, expected in [
            (set(), {child}, False), ({child}, {child}, True),
            ({parent}, {parent + "2"}, False), ({parent + "2", parent}, {child}, True),
            ({os.path.dirname(child)}, {child + ".bak"}, True),
            ({child}, {child + ".bak"}, False), ({Path(root).anchor}, {child}, True),
        ]:
            with self.subTest(left=left, right=right):
                self.assertEqual(write_targets_overlap(left, right), expected)
                self.assertEqual(write_targets_overlap(right, left), expected)


if __name__ == "__main__":
    unittest.main()
