# Phase 1 coordination: subagent discovery

`index.json` is advisory only (concurrent Pi processes can overwrite it). Implemented in `src/subagent_snapshots.py`:

- `load_agent_snapshots(directory=None, *, session_file=None) -> list[dict]`: fresh scan of `subagent/agents/*.json`, no index dependency or count cap; atomic per-agent snapshots are authoritative. Strict parent-session match when session_file is supplied. No cwd fallback. Uses `PIX_SUBAGENT_UI_DIR` or `config_store.PIX_DIR / 'subagent'` by default.
- `reconstruct_subagent_index(directory=None) -> dict`: builds an uncapped, index-shaped summary directly from snapshots without writing/shared locks.
- JS extension exports `reconstructSubagentIndex(directory = SUBAGENT_UI_DIR)` with the same read-only reconstruction behavior.
- `ui.chat_view.load_subagent_index_for_session` now reads authoritative snapshots. Existing main-window running-ID collection gains index-loss recovery automatically; session results are no longer truncated to 12.

Parent owner: use `load_agent_snapshots(session_file=rt.session_file)` directly for lifecycle collection rather than a UI list. Preserve your finished-wake receipts/deduplication; these helpers never mutate snapshots or receipts. A missing/unreadable snapshot is UNKNOWN, not finished: retain any already-tracked ID absent from a scan.

**Remaining parent-owned work:** these helpers do not on their own fix the race where a worker finishes before main collects running IDs. Background wake delivery/receipt logic in `main_window.py` was not modified by this worker. If parent has not implemented that fast-finish discovery/receipt path, the no-parent-wake issue remains explicitly incomplete.

Also fixed while auditing P1: JS `done` events with error/aborted stop reasons cannot be accepted as success (including conflicting event/message reasons); closing preserves error/aborted snapshot status; one-shot/parallel/chain workers retain active identity during execution and are reclaimed afterward; send/wait/close and cold snapshot resume enforce parent-session isolation.

Verification: snapshot regression suite covers missing/corrupt/lost index writes, >40 workers, session isolation, read-only receipt preservation, existing main discovery, and a mocked JS test with three concurrent Node writers (60 snapshots). No coarse filesystem lock or per-tool full-directory reconstruction added.
