"""Pure helpers for SuperAgent spawn plans and observed test command results.

Runtime integration: validate_dispatch_plan(tasks) validates and normalizes an
entire grouped submission before registration. parse_spawn_metadata(req) validates
optional per-task metadata. Both raise ValueError on invalid input.
dependency_decision(plan, plans, statuses, dispatch_closed=...) returns a decision
and reason; dispatch_priorities(plans) only ranks eligible tasks. Graph maps use
batch-local task keys. Call test_command_evidence(start, end) with paired raw Pi tool events;
store the returned dict, not raw event logs. select_static_evidence(events) is
available for callers with a complete stream for one run.
"""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping
from pathlib import PureWindowsPath

_TASK_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MAX_STAGE = 16
MAX_PLAN_TASKS = 16
_PLAN_TASK_FIELDS = frozenset({
    "name", "task", "taskKey", "stage", "dependsOn", "writePaths", "acceptance", "retryGuidance",
})

ROUTER_STAGE_GUIDANCE = (
    "先找真正的前置交付物，再按阶段内可独立交付的文件或模块分工；不要固定一人包整个后端、一人排队做 UI。"
    "同一阶段可派多个同类 Worker，优先把并发用在当前能做的工作上，不为凑数量硬拆。\n"
    "例如 UI 必须等后端：stage=1 的 backend-api 和 backend-data 都用 `backend-worker`，分别负责接口与数据层；"
    "stage=2 的 ui-view 和 ui-state 都用 `ui-worker`，分别负责页面与状态/交互。后端整阶段交付并合并后，两个 UI 子任务会并行启动。"
    "可以独立开发或基于既定接口开始的 UI 不要放到后续阶段。\n"
    "单阶段可省略 stage；多阶段从 1 开始连续编号，先登记当前阶段的全部可并行任务，再登记后续各阶段，"
    "不要等结果也不要把每个任务都连成一条依赖链。stage 已提供跨阶段屏障；dependsOn 只填额外的真实前置 taskKey。\n"
)


ROUTER_PLAN_GUIDANCE = (
    f"一次返回本轮完整计划（1–{MAX_PLAN_TASKS} 项）；"
    "每项提供 name、task 和批次内唯一的 taskKey，工作目录由批次绑定。"
    "如果某任务只需要部分任务的交付，与这些任务放在同一阶段，用显式 dependsOn 列出所需 taskKey；"
    "不要人为加一道 stage 屏障，等待无关任务。只有确实需要整个前序阶段交付时才使用 stage。\n"
)


def _text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ValueError(f"{field} must be a non-empty string (max {limit} characters)")
    return value.strip()


def _key(value: object, field: str) -> str:
    key = _text(value, field, 64)
    if not _TASK_KEY.fullmatch(key):
        raise ValueError(f"{field} must contain only ASCII letters, digits, '.', '_' or '-'")
    return key


def _write_path(value: object) -> str:
    path = _text(value, "writePaths", 512).replace("\\", "/")
    parsed = PureWindowsPath(path)
    if (parsed.anchor or not parsed.parts or any(part.endswith((" ", ".")) for part in parsed.parts)
            or re.search(r'[<>:"|?*\x00-\x1f]', path)):
        raise ValueError("writePaths must contain relative paths within the worker cwd")
    return parsed.as_posix()


def _validate_stage(stage: object) -> int:
    if type(stage) is not int or not 1 <= stage <= MAX_STAGE:
        raise ValueError(f"stage must be an integer in 1..{MAX_STAGE}")
    return stage


def parse_spawn_metadata(args: Mapping[str, object]) -> dict:
    """Validate optional top-level fields, retaining absent vs explicit empty lists.

    taskKey is batch-local; stage is an optional sequential group; dependsOn lists task keys. writePaths lists literal
    cwd-relative paths, acceptance lists exact test commands, and retryGuidance is text.
    Legacy requests without any of these fields yield {}.
    """
    if not isinstance(args, Mapping):
        raise ValueError("spawn metadata must be an object")
    plan: dict = {}
    if "taskKey" in args:
        plan["taskKey"] = _key(args["taskKey"], "taskKey")
    if "stage" in args:
        plan["stage"] = _validate_stage(args["stage"])
    for field in ("dependsOn", "writePaths", "acceptance"):
        if field not in args:
            continue
        raw = args[field]
        if not isinstance(raw, list) or len(raw) > 64:
            raise ValueError(f"{field} must be an array of at most 64 strings")
        if field == "dependsOn":
            items = [_key(item, field) for item in raw]
        elif field == "writePaths":
            items = [_write_path(item) for item in raw]
        else:
            items = [_text(item, field, 2000) for item in raw]
            if not all(is_test_command(item) for item in items):
                raise ValueError("acceptance must contain direct test-runner commands")
        plan[field] = list(dict.fromkeys(items))
    if "retryGuidance" in args:
        plan["retryGuidance"] = _text(args["retryGuidance"], "retryGuidance", 2000)
    return plan


def validate_dispatch_plan(tasks: object) -> list[dict]:
    """Return fresh normalized task requests in input order, or raise ValueError.

    Each request requires name, task and taskKey and may include spawn metadata.
    Batch-wide fields (including cwd) cannot be overridden by a task. Dependencies
    must resolve within this submission; nothing is registered or mutated here.
    """
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= MAX_PLAN_TASKS:
        raise ValueError(f"tasks must be an array of 1..{MAX_PLAN_TASKS} task objects")
    keyed: dict[str, dict] = {}
    for index, task in enumerate(tasks):
        try:
            if not isinstance(task, Mapping) or task.keys() - _PLAN_TASK_FIELDS:
                raise ValueError("expected a task object with only supported fields")
            name = _text(task.get("name"), "name", 128)
            instruction = _text(task.get("task"), "task", 16000)
            plan = parse_spawn_metadata(task)
            if "taskKey" not in plan:
                raise ValueError("taskKey is required")
            key = plan["taskKey"]
            if key in keyed:
                raise ValueError(f"Duplicate taskKey: {key}")
            if "dependsOn" in plan and len(plan["dependsOn"]) != len(task["dependsOn"]):
                raise ValueError(f"Duplicate dependsOn entries for {key}")
            keyed[key] = {"name": name, "task": instruction, **plan}
        except ValueError as exc:
            raise ValueError(f"tasks[{index}]: {exc}") from exc
    _critical_path_lengths(keyed)
    return list(keyed.values())


def _critical_path_lengths(plans: Mapping[str, Mapping[str, object]]) -> dict[str, int]:
    stages: dict[str, int] = {}
    by_stage: dict[int, list[str]] = {}
    for key, plan in plans.items():
        if not isinstance(key, str) or not key or not isinstance(plan, Mapping):
            raise ValueError("Invalid plan graph entry")
        if "taskKey" in plan and plan["taskKey"] != key:
            raise ValueError(f"Mismatched taskKey: {key}")
        stage = _validate_stage(plan.get("stage", 1))
        stages[key] = stage
        by_stage.setdefault(stage, []).append(key)

    for stage in range(1, max(by_stage, default=0)):
        if stage not in by_stage:
            raise ValueError(f"Missing stage: {stage}")

    predecessors: dict[str, set[str]] = {key: set() for key in plans}
    remaining_successors = dict.fromkeys(plans, 0)
    for key, plan in plans.items():
        deps = plan.get("dependsOn", [])
        if not isinstance(deps, list) or len(deps) > 64:
            raise ValueError(f"Invalid dependsOn for {key}")
        for dep in deps:
            if not isinstance(dep, str) or not _TASK_KEY.fullmatch(dep):
                raise ValueError(f"Invalid dependsOn for {key}")
            if dep not in plans:
                raise ValueError(f"Missing dependency for {key}: {dep}")
            if stages[dep] > stages[key]:
                # The implicit earlier-stage barrier already supplies the reverse edge.
                raise ValueError(f"Stage cycle: {key} depends on later-stage task {dep}")
            if stages[dep] == stages[key] and dep not in predecessors[key]:
                predecessors[key].add(dep)
                remaining_successors[dep] += 1

    # Reverse topological traversal. Every task in a stage has an implicit edge
    # to every task in every later stage; a suffix maximum summarizes those edges.
    lengths: dict[str, int] = {}
    later_max = 0
    for stage in sorted(by_stage, reverse=True):
        keys = by_stage[stage]
        tails = deque(key for key in keys if not remaining_successors[key])
        for key in keys:
            lengths[key] = 1 + later_max
        processed = 0
        while tails:
            key = tails.popleft()
            processed += 1
            for dep in predecessors[key]:
                lengths[dep] = max(lengths[dep], 1 + lengths[key])
                remaining_successors[dep] -= 1
                if not remaining_successors[dep]:
                    tails.append(dep)
        if processed != len(keys):
            raise ValueError(f"Dependency cycle in stage {stage}")
        later_max = max(lengths[key] for key in keys)
    return lengths


def dispatch_priorities(plans: Mapping[str, Mapping[str, object]]) -> dict[str, int]:
    """Rank eligible tasks by longest downstream path in one batch (higher first).

    Each task counts as one, so a leaf scores 1. Map keys identify tasks and
    resolve dependsOn references; an unkeyed legacy task can use a synthetic ID.
    If the graph is incomplete or malformed, all keys receive a neutral 0.
    These scores never decide readiness or override the scheduler's checks.
    """
    try:
        return _critical_path_lengths(plans)
    except ValueError:
        return dict.fromkeys(plans, 0)


def execution_stage(plan: Mapping[str, object]) -> int:
    stage = plan.get("stage")
    return stage if type(stage) is int and 1 <= stage <= MAX_STAGE else 1


def stage_decision(stage: int, stage_states: Mapping[int, list[str]], *, dispatch_closed: bool) -> tuple[str, str]:
    """All registered earlier-stage output, including merges, must settle first."""
    if stage == 1:
        return "ready", ""
    if not dispatch_closed:
        return "waiting", "等待 Router 登记完阶段计划"
    for previous in range(1, stage):
        states = stage_states.get(previous, [])
        if not states:
            return "blocked", f"阶段计划缺少第 {previous} 阶段"
        if any(state in ("failed", "aborted", "blocked") for state in states):
            return "blocked", f"第 {previous} 阶段未完成交付"
        if any(state != "done" for state in states):
            return "waiting", f"等待第 {previous} 阶段交付（含源码合并）"
    return "ready", ""


def dependency_decision(
    plan: Mapping[str, object], plans: Mapping[str, Mapping[str, object]],
    statuses: Mapping[str, str], *, dispatch_closed: bool = False,
) -> tuple[str, str]:
    """Return a dispatch decision without mutating batch state.

    Missing keys wait while Router may still submit tasks, then block. A failed
    prerequisite or any reachable cycle blocks immediately; only direct deps
    marked done release a task. Callers must enforce taskKey uniqueness.
    """
    own = plan.get("taskKey")
    direct = plan.get("dependsOn") or ()
    visiting = {own} if own else set()
    visited: set[str] = set()
    missing: set[str] = set()
    # Explicit stack avoids recursion limits on large or restored graphs.
    stack = [(own, plan, iter(direct))]
    while stack:
        key, current_plan, deps = stack[-1]
        dep = next(deps, None)
        if dep is None:
            stack.pop()
            visiting.discard(key)
            if key:
                visited.add(key)
        elif dep in visiting:
            return "blocked", f"Dependency cycle: {dep}"
        elif dep in plans and execution_stage(plans[dep]) > execution_stage(current_plan):
            return "blocked", f"不能依赖后续阶段的任务: {dep}"
        elif dep not in visited:
            if statuses.get(dep) in ("failed", "aborted", "blocked"):
                return "blocked", f"Dependency {dep} is {statuses[dep]}"
            if dep not in plans:
                missing.add(dep)
            else:
                visiting.add(dep)
                stack.append((dep, plans[dep], iter(plans[dep].get("dependsOn") or ())))
    if missing:
        return ("blocked" if dispatch_closed else "waiting",
                f"Missing dependencies: {', '.join(sorted(missing))}")
    for dep in direct:
        if statuses.get(dep) != "done":
            return "waiting", f"Waiting for dependency: {dep}"
    return "ready", ""


_PYTHON = re.compile(r"(?:\./)?(?:(?:\.venv|venv)/(?:bin|Scripts)/)?python(?:3(?:\.\d+)?)?(?:\.exe)?")
_TEST_TARGET = re.compile(r"[A-Za-z0-9_./][A-Za-z0-9_./:-]*")


def is_test_command(command: object) -> bool:
    """Recognize a deliberately narrow subset of direct test-runner commands."""
    if (not isinstance(command, str) or len(command) > 2000
            or not re.fullmatch(r"[A-Za-z0-9_./:\- \t]+", command)):
        return False  # No chaining, expansion, comments, redirects, or shell wrappers.
    argv = command.split()
    if not argv:
        return False
    python = bool(_PYTHON.fullmatch(argv[0]))
    if python:
        argv = argv[2:] if argv[1:2] == ["-m"] else []
        if not argv or argv[0] not in ("pytest", "unittest"):
            return False
    if argv in (["npm", "test"], ["npm", "run", "test"], ["pnpm", "test"], ["yarn", "test"]):
        return True
    if argv[0] == "pytest" or (python and argv[0] == "unittest"):
        runner, rest = argv[0], argv[1:]
    elif argv[:2] in (["node", "--test"], ["cargo", "test"], ["go", "test"]):
        runner, rest = argv[0], argv[2:]
    else:
        return False
    discovery = runner == "unittest" and rest[:1] == ["discover"]
    args = iter(rest[1:] if discovery else rest)
    for arg in args:
        if runner in ("pytest", "unittest") and arg in ("-q", "-v", "-vv"):
            continue
        if discovery and arg in ("-s", "-t", "-p"):
            arg = next(args, "")
        if not _TEST_TARGET.fullmatch(arg):
            return False  # Excludes --help, --collect-only, --no-run, etc.
    return True


_NO_TESTS = re.compile(
    r"^[ \t]*(?:Ran 0 tests(?: in\b.*)?|(?:=+[ \t]+)?no tests ran\b.*|# tests 0|"
    r"running 0 tests|\?[ \t]+[^\r\n]+\[no test files\])[ \t]*\r?$", re.I | re.M,
)
_SOME_TESTS = re.compile(
    r"^[ \t]*(?:Ran [1-9]\d* tests? in\b.*|# tests [1-9]\d*|running [1-9]\d* tests?|"
    r"ok[ \t]+\S+[ \t]+(?:\(cached\)|\d[^\r\n]*))[ \t]*\r?$", re.M,
)


def test_command_evidence(start: Mapping, end: Mapping) -> dict | None:
    """Credit only a paired successful built-in bash call, never tool/assistant prose.

    Pi sends args.command on start and result/isError on end. Newer versions
    additionally send result.structuredContent.exit_code; older bash tools
    signal nonzero exits through isError. This is evidence of command success,
    not a claim about the number of tests run or acceptance being satisfied.
    """
    tool_id = start.get("toolCallId")
    if (start.get("type") != "tool_execution_start" or end.get("type") != "tool_execution_end"
            or not isinstance(tool_id, str) or not tool_id or tool_id != end.get("toolCallId")
            or start.get("toolName") != "bash" or end.get("toolName") != "bash"
            or start.get("parentToolCallId") or end.get("parentToolCallId")
            or end.get("isError") is not False):
        return None
    args = start.get("args")
    command = args.get("command") if isinstance(args, Mapping) else None
    if not isinstance(command, str) or not is_test_command(command):
        return None
    result = end.get("result")
    if not isinstance(result, Mapping) or ("isError" in result and result["isError"] is not False):
        return None
    content = result.get("content")
    texts = [block["text"] for block in content if isinstance(block, Mapping)
             and block.get("type") == "text" and isinstance(block.get("text"), str)
             ] if isinstance(content, list) else []
    if "structuredContent" in result:
        structured = result["structuredContent"]
        code = structured.get("exit_code") if isinstance(structured, Mapping) else None
        if type(code) is not int or code != 0:
            return None
        if isinstance(structured.get("output"), str):
            texts.append(structured["output"])
    elif not texts or re.search(
        r"^Command (?:aborted|timed out|terminated without|exited with code [1-9])",
        texts[-1].rstrip().rsplit("\n", 1)[-1],
    ):
        return None
    # Output can veto a known empty run but never establish success on its own.
    if any(_NO_TESTS.search(text) for text in texts) and not any(_SOME_TESTS.search(text) for text in texts):
        return None
    return {"kind": "test_command", "command": command.strip(), "toolCallId": tool_id, "exitCode": 0}


def select_static_evidence(events: Iterable[Mapping]) -> list[dict]:
    """Pair raw starts/results in event order for a single Worker run."""
    pending: dict[str, Mapping] = {}
    evidence = []
    for event in events:
        tool_id = event.get("toolCallId")
        if not isinstance(tool_id, str) or not tool_id:
            continue
        if event.get("type") == "tool_execution_start":
            # Ambiguous overlapping starts with the same ID cannot be paired.
            pending[tool_id] = {} if tool_id in pending else event
        elif event.get("type") == "tool_execution_end":
            start = pending.pop(tool_id, None)
            if start and (item := test_command_evidence(start, event)):
                evidence.append(item)
    return evidence


def _write_parents(path: str) -> Iterable[str]:
    """Yield strict ancestors, stopping at the filesystem/drive root."""
    from os.path import dirname

    while (parent := dirname(path)) and parent != path:
        yield parent
        path = parent


def write_targets_overlap(left: set[str], right: set[str]) -> bool:
    """Compare absolute normcase(realpath(...)) sets without filesystem I/O."""
    if not left or not right:
        return False
    if not left.isdisjoint(right):
        return True
    # Probe component boundaries in the opposite set rather than comparing
    # every pair of paths or treating 'src' as a parent of 'src2'.
    return any(parent in other for paths, other in ((left, right), (right, left))
               for path in paths for parent in _write_parents(path))


def plan_write_conflicts(tasks: list[dict], cwd: str, max_parallel: int | None = None) -> list[dict]:
    """Report the first overlapping declarations per unordered parallel pair.

    Input is validate_dispatch_plan output. Preserve submission and writePaths
    order for diagnostics; resolved absolute paths are only used internally.
    """
    import os
    from functools import lru_cache
    from itertools import combinations

    if max_parallel == 1:
        return []
    plans = {task["taskKey"]: task for task in tasks}

    @lru_cache(maxsize=None)
    def dependencies(key: str) -> set[str]:
        result = set(plans[key].get("dependsOn", ()))
        for dep in plans[key].get("dependsOn", ()):
            result.update(dependencies(dep))
        return result

    @lru_cache(maxsize=None)
    def resolve(path: str) -> str:
        return os.path.normcase(os.path.realpath(os.path.join(cwd, path)))

    @lru_cache(maxsize=None)
    def parents(path: str) -> frozenset[str]:
        return frozenset(_write_parents(path))

    def first_overlap(left: dict, right: dict) -> dict | None:
        for lp in left["writePaths"]:
            a = resolve(lp)
            for rp in right["writePaths"]:
                b = resolve(rp)
                if a == b or a in parents(b) or b in parents(a):
                    return {"leftKey": left["taskKey"], "rightKey": right["taskKey"],
                            "leftPath": lp, "rightPath": rp}
        return None

    conflicts = []
    writers = (task for task in tasks if task.get("writePaths"))
    for left, right in combinations(writers, 2):
        if execution_stage(left) != execution_stage(right):
            continue
        a, b = left["taskKey"], right["taskKey"]
        if a in dependencies(b) or b in dependencies(a):
            continue
        if conflict := first_overlap(left, right):
            conflicts.append(conflict)
    return conflicts
