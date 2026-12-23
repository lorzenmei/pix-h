"""Timing observations from SuperAgent snapshots; no inferred model speedup."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import TYPE_CHECKING, Sequence

from superagent_plan import execution_stage

if TYPE_CHECKING:
    from superagent_core import SuperAgentBatch, WorkerSpec

_TERMINAL = {"done", "failed", "aborted"}


@dataclass(frozen=True)
class WorkerTiming:
    execution_seconds: float | None  # slot reservation through execution/settlement, not model time
    queue_seconds: float | None  # registration to first reservation; includes dependency/stage waits
    stage_wait_min_seconds: float | None  # portion of queue wait before previous stages settled
    merge_wait_seconds: float | None  # settled event to merge start, including handoff
    merge_tail_seconds: float | None  # settled event to finalization, including merge wait and work


@dataclass(frozen=True)
class BatchTiming:
    wall_seconds: float | None
    router_only_wall_seconds: float | None  # direct response, no Worker ran
    plan_commit_seconds: float | None  # latest explicit plan milestone, not Router completion
    router_to_registration_seconds: float | None  # latest observable registration, not Router completion
    peak_parallelism: int | None
    peak_is_partial: bool
    workers: dict[str, WorkerTiming]


def _elapsed(start: float | None, end: float | None) -> float | None:
    if start is not None and end is not None and 0 < start <= end and isfinite(end):
        return end - start
    return None


def calculate_batch_metrics(batch: SuperAgentBatch, workers: Sequence[WorkerSpec]) -> BatchTiming:
    """Calculate elapsed times in seconds from recorded endpoints. None means not measured.

    Reused Worker creation timestamps and retry starts don't describe the current
    assignment's full queue time. Only the last attempt's execution is observable
    after repair. Final snapshots do not retain Router-close or merge-start times.
    """
    wall = _elapsed(batch.created_at, batch.finished_at)
    missing = set(batch.worker_ids) - {w.worker_id for w in workers}
    router_only = wall if batch.dispatch_closed and batch.router_outcome == "direct" and not (
        workers or missing
    ) else None
    plan_commit = _elapsed(batch.created_at, getattr(batch, "plan_committed_at", 0.0))
    if wall is not None and plan_commit is not None and plan_commit > wall:
        plan_commit = None
    router_to_registration = None
    timings: dict[str, WorkerTiming] = {}
    events: list[tuple[float, int]] = []
    interval_count = 0
    partial = bool(missing)
    for w in workers:
        start, finish = w.started_at, w.finished_at
        outside_batch = wall is not None and (
            _elapsed(batch.created_at, start) is None or start > batch.finished_at
            or bool(finish and not start <= finish <= batch.finished_at)
        )
        registered_in_batch = not w.history_runs and _elapsed(batch.created_at, w.created_at) is not None and (
            wall is None or _elapsed(w.created_at, batch.finished_at) is not None
        )
        if registered_in_batch and (batch.origin_token or batch.parent_session_file) and "retryContext" not in w.plan:
            since_batch_start = w.created_at - batch.created_at
            if router_to_registration is None or since_batch_start > router_to_registration:
                router_to_registration = since_batch_start
        queue = _elapsed(w.created_at, start) if registered_in_batch and not w.repair_attempts else None
        if outside_batch or (w.status in _TERMINAL and finish and _elapsed(start, finish) is None):
            queue = None

        stage_wait = None
        stage = execution_stage(w.plan)
        if queue is not None and stage > 1 and not missing:
            earlier = [(execution_stage(p.plan), p) for p in workers if execution_stage(p.plan) < stage]
            if {s for s, _ in earlier} == set(range(1, stage)) and all(
                p.status == "done" and not p.interrupted and _elapsed(batch.created_at, p.finished_at) is not None
                for _, p in earlier
            ):
                last_finish = max(p.finished_at for _, p in earlier)
                if w.created_at < last_finish <= start:
                    stage_wait = last_finish - w.created_at

        execution = merge_wait = merge_tail = None
        if not w.interrupted and not outside_batch:
            settled = getattr(w, "execution_finished_at", 0.0)
            if not settled and w.workspace_merge and w.last_event_type == "agent_settled":
                settled = w.last_event_at  # Legacy isolated runs may have a final settle event.
            in_merge = w.workspace_merge and w.phase in {"merge_pending", "merging"}
            if _elapsed(start, settled) is not None and (
                in_merge or (w.status in _TERMINAL and _elapsed(settled, finish) is not None)
            ) and (wall is None or settled <= batch.finished_at):
                execution = settled - start
                # Terminal snapshots overwrite the merge-start phase timestamp.
                if in_merge and w.phase == "merging":
                    merge_wait = _elapsed(settled, w.phase_started_at)
                if w.workspace_merge in {"applied", "conflict"}:
                    merge_tail = _elapsed(settled, finish)
                finish = settled
            elif not settled and not w.workspace_merge and w.status in _TERMINAL:
                execution = _elapsed(start, finish)
        timings[w.worker_id] = WorkerTiming(execution, queue, stage_wait, merge_wait, merge_tail)
        if execution is None:
            partial = True
            continue
        partial |= bool(w.repair_attempts)
        interval_count += 1
        if start < finish:
            events.extend(((start, 1), (finish, -1)))

    active = peak = 0
    # Half-open intervals: process a finish before a start at the same instant.
    for _, delta in sorted(events):
        active += delta
        peak = max(peak, active)
    return BatchTiming(
        wall, router_only, plan_commit, router_to_registration,
        peak if interval_count or (not workers and not missing and batch.dispatch_closed) else None,
        partial, timings,
    )
