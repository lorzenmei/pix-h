// Pix-only round checkpoints. Custom entries stay out of the model context.
import { createHash, randomUUID } from "node:crypto";
import { createReadStream, createWriteStream, linkSync, renameSync } from "node:fs";
import { lstat, mkdir, readlink, opendir, realpath, unlink, writeFile } from "node:fs/promises";
import { Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import path from "node:path";
import { homedir } from "node:os";

// Include inode/device: a replacement with preserved size/mtime is not a cache hit.
const stampOf = (s) => `${s.dev}:${s.ino}:${s.size}:${s.mtimeNs}:${s.ctimeNs}:${s.mode}`;
const exec = promisify(execFile);
const OMIT_DIRS = new Set([
    ".git", ".hg", ".svn", ".codex-work", "node_modules", ".venv", "venv",
    "__pycache__", ".cache", ".pytest_cache", "build", "dist", "Debug", "Release",
    "zephyr", "modules", "west", "third_party", "vendor", "external", "twister-out",
]);
const MAX_ROOT_FILES = 2500;
const MAX_SNAPSHOT_FILE_BYTES = 4n * 1024n * 1024n;
const MAX_ROOT_BYTES = 64n * 1024n * 1024n;
const BASELINE_MS = 15000;
const FINISH_MS = 3000;
const gitEnv = () => Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));
const keyOf = (file) => process.platform === "win32" ? file.toLowerCase() : file;
const metadataPath = (file) => file.split(/[\\/]/).some((part) => [".git", ".hg", ".svn", ".codex-work"].includes(part.toLowerCase()));

export class RoundCapture {
    constructor(store, roots, { cache = new Map(), baselineMs = BASELINE_MS, finishMs = FINISH_MS } = {}) {
        this.store = path.resolve(store);
        this.id = randomUUID();
        this.roots = new Map(roots.filter(Boolean).map((root) => [keyOf(path.resolve(root)), path.resolve(root)]));
        this.before = new Map();
        this.explicit = new Map();
        this.errors = [];
        this.ready = null;
        this.rootJobs = new Map();
        this.startedAt = new Date().toISOString();
        this.cache = cache;
        this.pathJobs = new Map();
        this.baselineJobs = new Map();
        this.controller = new AbortController();
        this.cancelled = false;
        this.warningEmitted = false;
        this.deadlines = new Map();
        this.toolJobs = new Set();
        this.baselineMs = baselineMs;
        this.finishMs = finishMs;
        this.reasons = new Set();
        this.metrics = { cacheHits: 0, bytesRead: 0, blobsPublished: 0, manifests: 0 };
    }

    check() {
        for (const deadline of this.deadlines.values()) {
            if (Date.now() >= deadline) this.abort("Checkpoint time budget exceeded", { auxiliary: true });
        }
        this.controller.signal.throwIfAborted();
    }

    abort(reason = "Checkpoint cancelled", { auxiliary = false } = {}) {
        // Lifecycle cancellation stays fatal even if an auxiliary deadline fired first.
        if (!auxiliary) this.cancelled = true;
        this.controller.abort(new Error(reason));
    }

    partial(reason) {
        if (this.reasons.has(reason)) return;
        this.reasons.add(reason);
        this.errors.push(`Partial checkpoint coverage: ${reason}`);
    }

    coverage() {
        return {
            scope: "filtered-workspace-and-explicit-paths",
            complete: this.errors.length === 0 && !this.controller.signal.aborted,
            baselinePrepared: Boolean(this.ready), reasons: [...this.reasons],
            limits: { rootFiles: MAX_ROOT_FILES, fileBytes: Number(MAX_SNAPSHOT_FILE_BYTES), rootBytes: Number(MAX_ROOT_BYTES) },
            exclusions: { directories: [...OMIT_DIRS], gitIgnored: true, gitSubmodules: true },
        };
    }

    async drainBaseline() {
        // Abort is cooperative: wait for streams, Git, traversal and temp cleanup,
        // not just the first rejecting hook, before allowing a model tool to write.
        await Promise.allSettled([this.ready, ...this.toolJobs, ...this.pathJobs.values(),
            ...this.rootJobs.values(), ...this.baselineJobs.values()]);
        while (this.toolJobs.size) await Promise.allSettled([...this.toolJobs]);
    }

    async budget(ms, work) {
        this.check();
        const token = Symbol();
        this.deadlines.set(token, Date.now() + ms);
        const timer = setTimeout(() => this.abort("Checkpoint time budget exceeded", { auxiliary: true }), ms);
        try { const result = await work(); this.check(); return result; }
        finally { clearTimeout(timer); this.deadlines.delete(token); }
    }

    async snapshot(file, previous, { maxBytes = MAX_SNAPSHOT_FILE_BYTES } = {}) {
        this.check();
        // Only an initially absent path means "not present". Disappearance during
        // capture is an error, never a fabricated deletion in the baseline.
        const stat = await lstat(file, { bigint: true }).catch((error) => {
            if (error.code === "ENOENT" || error.code === "ENOTDIR") return null;
            throw error;
        });
        this.check();
        if (!stat) return null;
        if (!stat.isFile() && !stat.isSymbolicLink()) throw new Error("Unsupported checkpoint file type");
        if (stat.size > MAX_SNAPSHOT_FILE_BYTES) throw new Error("Checkpoint file byte limit exceeded");
        if (stat.size > maxBytes) throw new Error("Checkpoint root byte limit exceeded");
        const stamp = stampOf(stat);
        const cacheKey = `${this.store}\0${keyOf(file)}`;
        const cached = previous ?? this.cache.get(cacheKey);
        if (cached?.stamp === stamp) { this.metrics.cacheHits++; return cached; }
        const kind = stat.isSymbolicLink() ? "symlink" : "file";
        const mode = Number(stat.mode & 0o777n);
        // Staging beside the blob guarantees same-volume atomic publication.
        const temp = path.join(this.store, "blobs", `.tmp-${randomUUID()}`);
        await mkdir(path.dirname(temp), { recursive: true });
        try {
            this.check();
            const hash = createHash("sha256");
            if (kind === "symlink") {
                const data = await readlink(file);
                this.check();
                hash.update(data);
                await writeFile(temp, data, { encoding: "utf8", flag: "wx", signal: this.controller.signal });
            } else {
                let bytes = 0n;
                const capture = this;
                const hashing = new Transform({ transform(chunk, _encoding, done) {
                    try {
                        capture.check();
                        bytes += BigInt(chunk.length);
                        if (bytes > MAX_SNAPSHOT_FILE_BYTES || bytes > maxBytes) {
                            throw new Error("Checkpoint byte limit exceeded");
                        }
                        capture.metrics.bytesRead += chunk.length;
                        hash.update(chunk);
                        done(null, chunk);
                    } catch (error) { done(error); }
                } });
                await pipeline(createReadStream(file), hashing, createWriteStream(temp, { flags: "wx" }),
                    { signal: this.controller.signal });
                if (bytes !== stat.size) throw new Error("File size changed during checkpoint capture");
            }
            this.check();
            const blob = hash.digest("hex");
            if (stampOf(await lstat(file, { bigint: true })) !== stamp) {
                throw new Error("File changed while its checkpoint was being captured");
            }
            this.check();
            const target = path.join(this.store, "blobs", blob);
            // No await between the cancellation barrier and atomic commit. Rename
            // is the fallback on filesystems without hard links; bytes are already
            // hashed and source identity verified, so no second content copy/read.
            try { linkSync(temp, target); }
            catch (error) {
                if (error.code !== "EEXIST") renameSync(temp, target);
            }
            this.metrics.blobsPublished++;
            const state = { blob, kind, mode, stamp, bytes: Number(stat.size) };
            if (this.cache.size >= MAX_ROOT_FILES * 2) this.cache.delete(this.cache.keys().next().value);
            this.cache.set(cacheKey, state);
            return state;
        } finally {
            await unlink(temp).catch(() => {});
        }
    }

    async filesIn(root, visited = new Set(), budget = { files: 0, bytes: 0n, full: false }) {
        this.check();
        this.metrics.manifests++;
        let canonical;
        try { canonical = await realpath(root); }
        catch (error) {
            if (error.code === "ENOENT") return [];
            throw error;
        }
        this.check();
        const key = keyOf(canonical);
        if (visited.has(key) || keyOf(canonical) === keyOf(this.store)) return [];
        visited.add(key);
        const result = [];
        const accept = async (file) => {
            this.check();
            if (metadataPath(file) || keyOf(file) === keyOf(this.store) ||
                keyOf(file).startsWith(keyOf(this.store) + path.sep)) return;
            const stat = await lstat(file, { bigint: true }).catch((error) => {
                if (error.code === "ENOENT" || error.code === "ENOTDIR") return null;
                throw error;
            });
            this.check();
            // Git can return submodule directories; never traverse those.
            if (!stat || stat.isDirectory()) return;
            if (budget.files >= MAX_ROOT_FILES) {
                this.partial("root file limit exceeded"); budget.full = true; return;
            }
            budget.files++;
            if (stat.size > MAX_SNAPSHOT_FILE_BYTES) { this.partial("file byte limit exceeded"); return; }
            if (budget.bytes + stat.size > MAX_ROOT_BYTES) {
                this.partial("root byte limit exceeded"); budget.full = true; return;
            }
            budget.bytes += stat.size;
            result.push(file);
        };
        let names;
        try {
            const { stdout } = await exec("git", ["-C", canonical, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                { env: gitEnv(), encoding: "utf8", timeout: 15000, maxBuffer: 32 * 1024 * 1024,
                    windowsHide: true, signal: this.controller.signal });
            names = stdout.split("\0").filter(Boolean);
        } catch (error) {
            this.check();
            // No Git executable / no repository: use the SAME shared budget,
            // including nested Git roots. opendir avoids unbounded readdir arrays.
            if (error.code !== "ENOENT" && !String(error.stderr ?? "").includes("not a git repository")) throw error;
            const walk = async (dir) => {
                this.check();
                if (keyOf(dir) === keyOf(this.store)) return;
                for await (const entry of await opendir(dir)) {
                    this.check();
                    if (budget.full) break;
                    if (OMIT_DIRS.has(entry.name)) continue;
                    const file = path.join(dir, entry.name);
                    if (entry.isDirectory()) {
                        const nested = await lstat(path.join(file, ".git")).catch((error) => {
                            if (error.code === "ENOENT") return null;
                            throw error;
                        });
                        this.check();
                        if (nested) result.push(...await this.filesIn(file, visited, budget));
                        else await walk(file);
                    } else if (entry.isFile() || entry.isSymbolicLink()) await accept(file);
                }
            };
            await walk(canonical);
            this.check();
            return result;
        }
        for (const name of names) {
            this.check();
            if (budget.full) break;
            if (name.split(/[\\/]/).some((part) => OMIT_DIRS.has(part))) continue;
            await accept(path.resolve(canonical, name));
        }
        return result;
    }

    async captureBaseline(file, maxBytes = MAX_SNAPSHOT_FILE_BYTES) {
        this.check();
        const key = keyOf(file);
        if (this.before.has(key)) return this.before.get(key).state;
        if (!this.baselineJobs.has(key)) {
            this.baselineJobs.set(key, (async () => {
                const state = await this.snapshot(file, undefined, { maxBytes });
                this.check();
                this.before.set(key, { path: file, state });
            })());
        }
        await this.baselineJobs.get(key);
        return this.before.get(key)?.state;
    }

    async captureRoot(root) {
        this.check();
        const key = keyOf(root);
        if (!this.rootJobs.has(key)) {
            this.roots.set(key, root);
            this.rootJobs.set(key, (async () => {
                let bytes = 0n;
                try {
                    for (const file of await this.filesIn(root)) {
                        this.check();
                        try {
                            // Re-enforce the byte budget at snapshot time: files
                            // may have grown since manifest enumeration.
                            const state = await this.captureBaseline(file, MAX_ROOT_BYTES - bytes);
                            bytes += BigInt(state?.bytes ?? 0);
                            if (bytes > MAX_ROOT_BYTES) {
                                this.partial("root byte limit exceeded");
                                break;
                            }
                        } catch (error) {
                            this.check();
                            this.partial(`${file}: ${error.message}`);
                        }
                    }
                } catch (error) {
                    this.check();
                    this.partial(`${root}: ${error.message}`);
                }
            })());
        }
        await this.rootJobs.get(key);
    }

    async prepare() {
        // Parallel tool_call hooks must all wait for the same baseline.
        this.check();
        this.ready ??= this.budget(this.baselineMs, async () => {
            for (const root of [...this.roots.values()]) {
                this.check();
                await this.captureRoot(root);
            }
        });
        await this.ready;
        this.check();
    }

    async capturePath(raw, cwd) {
        this.check();
        const key = `${path.resolve(cwd)}\0${raw}`;
        // Explicit paths also singleflight: a second tool cannot recapture a
        // post-write state after the first parallel hook releases its barrier.
        if (!this.pathJobs.has(key)) {
            this.pathJobs.set(key, this.budget(this.baselineMs, () => this.capturePathOnce(raw, cwd)));
        }
        await this.pathJobs.get(key);
        this.check();
    }

    async capturePathOnce(raw, cwd) {
        if (typeof raw !== "string" || !raw.trim() || /^(https?|data):/i.test(raw)) return;
        if (raw === "~" || /^~[\\/]/.test(raw)) raw = path.join(homedir(), raw.slice(2));
        let file = path.resolve(cwd, raw);
        if (metadataPath(file)) return;
        try {
            // Canonicalize existing parents, but do not follow the final symlink.
            let parent = path.dirname(file);
            const missing = [];
            while (true) {
                this.check();
                try { parent = await realpath(parent); break; }
                catch (error) {
                    if (error.code !== "ENOENT") throw error;
                    missing.unshift(path.basename(parent));
                    const next = path.dirname(parent);
                    if (next === parent) throw error;
                    parent = next;
                }
            }
            this.check();
            file = path.join(parent, ...missing, path.basename(file));
            const key = keyOf(file);
            // A manifest-captured path already has repository coverage. Avoid a
            // fresh Git subprocess on every normal edit/write hook.
            if (!this.before.has(key)) {
                // Explicit edits in another repository also protect later shell edits there.
                try {
                    const { stdout } = await exec("git", ["-C", parent, "rev-parse", "--show-toplevel"],
                        { env: gitEnv(), encoding: "utf8", timeout: 10000, windowsHide: true,
                            signal: this.controller.signal });
                    await this.captureRoot(path.resolve(stdout.trim()));
                } catch (error) {
                    this.check();
                    if (error.code !== "ENOENT" && !String(error.stderr ?? "").includes("not a git repository")) throw error;
                }
            }
            this.check();
            this.explicit.set(key, file);
            await this.captureBaseline(file);
            const entry = await lstat(file).catch((error) => {
                if (error.code === "ENOENT") return null;
                throw error;
            });
            this.check();
            if (entry?.isSymbolicLink()) {
                // File tools can write through a link without changing the link itself.
                await this.capturePath(await realpath(file), cwd);
            }
        } catch (error) {
            this.check();
            this.partial(`${file}: ${error.message}`);
        }
    }

    async finish() {
        this.finished ??= this.budget(this.finishMs, () => this.finishOnce());
        return this.finished;
    }

    async finishOnce() {
        if (this.ready) await this.ready;
        await Promise.all([...this.toolJobs, ...this.pathJobs.values()]);
        this.check();
        const candidates = new Map([...this.before].map(([key, item]) => [key, item.path]));
        if (this.ready) {
            for (const root of this.roots.values()) {
                this.check();
                try { for (const file of await this.filesIn(root)) candidates.set(keyOf(file), file); }
                catch (error) { this.check(); this.partial(`${root}: ${error.message}`); }
            }
        }
        for (const [key, file] of this.explicit) candidates.set(key, file);
        const files = [];
        for (const [key, file] of candidates) {
            this.check();
            try {
                const before = this.before.get(key)?.state ?? null;
                const after = await this.snapshot(file, before);
                this.check();
                if (before?.blob === after?.blob && before?.mode === after?.mode && before?.kind === after?.kind) continue;
                files.push({ path: file, before, after });
            } catch (error) { this.check(); this.partial(`${file}: ${error.message}`); }
        }
        this.check();
        const coverage = this.coverage();
        const record = { version: 1, id: this.id, startedAt: this.startedAt, files,
            errors: [...new Set(this.errors)], coverage };
        await mkdir(path.join(this.store, "rounds"), { recursive: true });
        this.check();
        const target = path.join(this.store, "rounds", `${this.id}.json`);
        const temp = target + ".tmp";
        try {
            await writeFile(temp, JSON.stringify(record), { encoding: "utf8", flag: "wx", signal: this.controller.signal });
            this.check();
            renameSync(temp, target);
            return record;
        } finally { await unlink(temp).catch(() => {}); }
    }
}

export default function (pi) {
    const isolatedSource = process.env.PIX_SUPERAGENT_ISOLATED_SOURCE;
    if (isolatedSource) {
        // The Manager snapshots the real integration. Do not checkpoint private paths twice.
        const pathText = (s) => process.platform === "win32" ? s.replaceAll("\\", "/").toLowerCase() : s;
        pi.on("tool_call", async (event, ctx) => {
            const deny = { block: true, reason: "Use a relative path inside this Worker’s temporary workspace." };
            if (event.toolName === "bash" && pathText(String(event.input?.command ?? "")).includes(pathText(isolatedSource))) return deny;
            if (!["write", "edit"].includes(event.toolName)) return;
            const root = path.resolve(ctx.cwd);
            const target = path.resolve(root, String(event.input?.path ?? ""));
            const rel = path.relative(root, target);
            const parts = rel.split(path.sep);
            if (!rel || path.isAbsolute(rel) || parts.some((p) => ["..", ".git", ".hg", ".svn"].includes(p.toLowerCase()))) return deny;
            let current = root;
            for (const part of parts) {
                current = path.join(current, part);
                try {
                    if ((await lstat(current)).isSymbolicLink()) return deny;
                } catch (error) {
                    if (error?.code !== "ENOENT") return deny;
                }
            }
        });
        return;
    }
    const store = process.env.PIX_TURN_CHANGES_DIR;
    if (!store) return;
    let round = null;
    let generation = 0;
    let shutdown = false;
    const finishing = new Set();
    // Cache ownership is per installed extension, never process-global. Store and
    // absolute path are part of every key, isolating workspace/session changes.
    const cache = new Map();
    const trace = (capture, phase, started) => {
        if (process.env.PIX_PERF_TRACE !== "1") return;
        process.stderr.write(JSON.stringify({ type: "pix-perf", component: "turn_changes", phase,
            durationMs: Date.now() - started, partial: capture.errors.length > 0,
            cancelled: capture.controller.signal.aborted, ...capture.metrics }) + "\n");
    };
    const warnOnce = (capture) => {
        if (capture.warningEmitted) return;
        capture.warningEmitted = true;
        pi.appendEntry("pix-turn-changes-warning", {
            changeId: capture.id,
            coverage: { ...capture.coverage(), complete: false, mutationBlocked: false,
                available: !capture.controller.signal.aborted, automaticUndoAvailable: false },
            reason: "Checkpoint coverage incomplete or unavailable; tools may continue, but automatic undo is unavailable.",
        });
    };
    const blocked = () => ({ block: true, reason: "Checkpoint lifecycle cancelled; stale or shutdown mutation blocked." });
    pi.on("before_agent_start", (_event, ctx) => {
        // Retries and recovery may start another low-level run before settlement.
        if (!round && !shutdown) {
            generation++;
            for (const capture of finishing) capture.abort("Superseded by a new round");
            const roots = JSON.parse(process.env.PIX_WORKSPACE_FOLDERS ?? "[]");
            round = new RoundCapture(store, roots.length ? roots : [ctx.cwd], { cache });
        }
    });
    pi.on("tool_call", async (event, ctx) => {
        const tool = pi.getAllTools().find((item) => item.name === event.toolName);
        if (tool?.annotations?.readOnlyHint === true || ["read", "grep", "find", "ls"].includes(event.toolName)) return;
        if (shutdown) return blocked();
        if (!round) return;
        // Bash, codemode (including its outer call), and unknown tools all need
        // the barrier. Do not infer read-only behavior from arbitrary tool input.
        const capture = round;
        const hookGeneration = generation;
        const started = Date.now();
        const job = (async () => {
            await capture.prepare();
            const input = event.input ?? {};
            for (const field of ["path", "file_path", "file", "filename"]) {
                if (typeof input[field] === "string") await capture.capturePath(input[field], ctx.cwd);
            }
        })();
        capture.toolJobs.add(job);
        // Remove settled jobs without creating an unhandled rejected promise.
        job.then(() => capture.toolJobs.delete(job), () => capture.toolJobs.delete(job));
        try {
            await job;
            // Concurrent hooks share both the root manifest and the entire batch
            // of explicit-path baselines before any one hook permits a write.
            while (capture.toolJobs.size) await Promise.all([...capture.toolJobs]);
            capture.check();
        } catch {
            // Snapshotting is auxiliary. Cancel and drain it before proceeding;
            // otherwise a late read could silently replace a pre-write baseline.
            capture.partial(capture.controller.signal.reason?.message ?? "Checkpoint baseline unavailable");
            capture.abort("Checkpoint baseline unavailable", { auxiliary: true });
            await capture.drainBaseline();
        } finally { trace(capture, "prepare", started); }
        if (shutdown || generation !== hookGeneration || round !== capture || capture.cancelled) return blocked();
        if (capture.errors.length || capture.controller.signal.aborted) warnOnce(capture);
    });
    const finishRound = async () => {
        if (!round) return;
        const completed = round;
        const currentGeneration = generation;
        const started = Date.now();
        round = null;
        finishing.add(completed);
        try {
            // Cooperative deadline cancels traversal, Git and stream I/O, then
            // drains cleanup. No Promise.race leaving a late writer behind.
            const record = await completed.finish();
            completed.check();
            if (!shutdown && generation === currentGeneration && record?.id) {
                if (!record.coverage.complete) warnOnce(completed);
                pi.appendEntry("pix-turn-changes", { changeId: record.id, coverage: record.coverage });
            }
        } catch {
            completed.partial(completed.controller.signal.reason?.message ?? "Checkpoint finish unavailable");
            completed.abort("Checkpoint finish failed", { auxiliary: true });
            await completed.drainBaseline();
            if (!shutdown && generation === currentGeneration && !completed.cancelled) warnOnce(completed);
        } finally {
            finishing.delete(completed);
            trace(completed, "finish", started);
        }
    };
    pi.on("agent_end", finishRound);
    pi.on("agent_settled", finishRound);
    pi.on("session_shutdown", () => {
        shutdown = true;
        generation++;
        round?.abort("Session shutdown");
        for (const capture of finishing) capture.abort("Session shutdown");
        round = null;
        cache.clear();
    });
}
