"""Checkpoint hotpath regression tests. All Node I/O uses temporary fixtures."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from bootstrap_paths import setup_paths  # noqa: E402
setup_paths(ROOT)
import config_store
import turn_changes


class DiffStatsCacheTest(unittest.TestCase):
    def test_warm_inspect_reuses_only_stats_and_still_detects_damage(self):
        from uuid import uuid4

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config_store, "PIX_DIR", root))
        store = turn_changes.store_dir()
        rounds = store / "rounds"
        rounds.mkdir(parents=True)
        cid = str(uuid4())
        after = {"blob": turn_changes._put_blob(b"one\ntwo\n"), "kind": "file", "mode": 420}
        record = {"version": 1, "id": cid, "files": [
            {"path": str(root / "test"), "before": None, "after": after},
        ]}
        path = rounds / f"{cid}.json"
        path.write_text(json.dumps(record))
        changes = turn_changes.load_changes(cid)
        self.assertEqual(changes.additions, 2)
        changes.files[0].additions = 10
        state = turn_changes._state_path((cid,))
        state.parent.mkdir()
        state.write_text('{"reverted":true}')
        record["coverage"] = {"complete": False}
        path.write_text(json.dumps(record))
        with patch.object(turn_changes, "_read_blob", side_effect=AssertionError("reread")):
            warm = turn_changes.load_changes(cid)
            self.assertEqual(warm.additions, 2)
            self.assertTrue(warm.reverted)
            self.assertTrue(warm.errors)
        after["kind"] = "symlink"
        path.write_text(json.dumps(record))
        self.assertTrue(turn_changes.load_changes(cid).files[0].binary)
        blob = store / "blobs" / after["blob"]
        blob.write_bytes(b"broken")
        with self.assertRaises(turn_changes.ChangeError):
            turn_changes.load_changes(cid)
        blob.unlink()
        with self.assertRaises(turn_changes.ChangeError):
            turn_changes.load_changes(cid)


@unittest.skipUnless(shutil.which("node"), "Node.js checkpoint fixture")
class CheckpointEfficiencyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="pix-checkpoint-efficiency-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "workspace"
        self.root.mkdir()
        self.store = self.base / "store"
        p = patch.object(config_store, "PIX_DIR", self.base / "pix")
        p.start()
        self.addCleanup(p.stop)
        self.store = turn_changes.store_dir()

    def node(self, body, *, trace=False):
        script = r"""
import assert from 'node:assert/strict';
import * as fs from 'node:fs/promises';
import { createHash } from 'node:crypto';
import path from 'node:path';
const {RoundCapture, default: install} = await import(process.argv[1]);
const root = process.env.FIXTURE_ROOT;
const store = process.env.PIX_TURN_CHANGES_DIR;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const list = async dir => fs.readdir(dir).catch(e => {if(e.code==='ENOENT') return []; throw e});
const hooks = new Map(), entries = [];
const tools = [{name:'declared-safe', annotations:{readOnlyHint:true}}];
const ctx = {cwd:root};
const pi = {on(n,f){hooks.set(n,f)}, getAllTools(){return tools},
    appendEntry(type,data){entries.push({type,data})}};
""" + body
        env = dict(os.environ, PIX_TURN_CHANGES_DIR=str(self.store),
                   PIX_WORKSPACE_FOLDERS=json.dumps([str(self.root)]),
                   FIXTURE_ROOT=str(self.root), PIX_PERF_TRACE="1" if trace else "0")
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script,
                                 (ROOT / "assets/extensions/turn_changes.mjs").as_uri()],
                                env=env, text=True, capture_output=True, timeout=35)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout), result.stderr

    def test_plain_and_git_file_and_byte_budgets_match(self):
        result, _ = self.node(r"""
const summary=[];
for (const git of [false, true]) {
    if(git) {
        const {promisify}=await import('node:util');
        const {execFile}=await import('node:child_process');
        try {await promisify(execFile)('git',['-C',root,'init','-q']);}
        catch(e) {if(e.code==='ENOENT') break; throw e;}
    }
    const many=path.join(root,'many'); await fs.mkdir(many,{recursive:true});
    for(let i=0;i<2501;i++) await fs.writeFile(path.join(many,`${i}.txt`),'x');
    let c=new RoundCapture(store,[root]);
    assert.equal((await c.filesIn(root)).length,2500);
    assert(c.reasons.has('root file limit exceeded'));
    await fs.rm(many,{recursive:true});
    const big=path.join(root,'big'); await fs.mkdir(big,{recursive:true});
    for(let i=0;i<17;i++) {
        const f=await fs.open(path.join(big,`${i}.bin`),'w');
        await f.truncate(4*1024*1024); await f.close();
    }
    c=new RoundCapture(store,[root]);
    assert.equal((await c.filesIn(root)).length,16);
    assert(c.reasons.has('root byte limit exceeded'));
    await fs.rm(big,{recursive:true});
    const huge=await fs.open(path.join(root,'huge'),'w');
    await huge.truncate(4*1024*1024+1); await huge.close();
    c=new RoundCapture(store,[root]); await c.prepare();
    const record=await c.finish();
    assert.equal(record.coverage.complete,false);
    assert(record.coverage.reasons.includes('file byte limit exceeded'));
    assert(record.errors.length>0);
    summary.push({git,limits:record.coverage.limits});
    await fs.unlink(path.join(root,'huge'));
}
console.log(JSON.stringify(summary));
""")
        self.assertGreaterEqual(len(result), 1)
        self.assertEqual(result[0]["limits"]["rootFiles"], 2500)
        if shutil.which("git"):
            self.assertEqual(len(result), 2)
            self.assertEqual(result[0]["limits"], result[1]["limits"])

    def test_atomic_blob_and_unchanged_cache_do_not_reread_or_republish(self):
        result, _ = self.node(r"""
const file=path.join(root,'file.txt'); const data='old text\n';
await fs.writeFile(file,data);
const cache=new Map(); const c=new RoundCapture(store,[root],{cache});
await c.prepare();
assert.equal(c.metrics.bytesRead,Buffer.byteLength(data));
assert.equal(c.metrics.blobsPublished,1);
assert.deepEqual((await list(path.join(store,'blobs'))),[createHash('sha256').update(data).digest('hex')]);
const record=await c.finish(); assert.equal(record.files.length,0);
assert.equal(c.metrics.bytesRead,Buffer.byteLength(data));
assert.equal(c.metrics.blobsPublished,1);
const next=new RoundCapture(store,[root],{cache}); await next.prepare();
assert.equal(next.metrics.bytesRead,0); assert.equal(next.metrics.cacheHits,1);
const replacement=path.join(root,'replacement'); await fs.writeFile(replacement,'new text\n');
await fs.rename(replacement,file);
const changed=await next.finish(); assert.equal(changed.files.length,1);
for(const name of await list(path.join(store,'blobs'))) {
    assert.equal(name,createHash('sha256').update(await fs.readFile(path.join(store,'blobs',name))).digest('hex'));
}
console.log(JSON.stringify(changed));
""")
        turn_changes.toggle_changes([result["id"]])
        self.assertEqual((self.root / "file.txt").read_text(), "old text\n")
        turn_changes.toggle_changes([result["id"]])
        self.assertEqual((self.root / "file.txt").read_text(), "new text\n")

    def test_atomic_rename_fallback_when_hardlinks_are_unavailable(self):
        result, _ = self.node(r"""
const native=(await import('node:fs')).default;
const {syncBuiltinESMExports}=await import('node:module');
const link=native.linkSync, rename=native.renameSync;
let renames=0;
native.linkSync=()=>{throw Object.assign(new Error('unsupported'),{code:'ENOTSUP'})};
native.renameSync=(from,to)=>{assert.equal(path.dirname(from),path.dirname(to));renames++;return rename(from,to)};
syncBuiltinESMExports();
const file=path.join(root,'file'); await fs.writeFile(file,'payload');
const c=new RoundCapture(store,[root]);
try {
    const state=await c.snapshot(file);
    assert.equal(await fs.readFile(path.join(store,'blobs',state.blob),'utf8'),'payload');
    assert.equal(c.metrics.bytesRead,7); assert.equal(renames,1);
    assert.deepEqual(await list(path.join(store,'blobs')),[state.blob]);
    console.log(JSON.stringify({renames}));
} finally {native.linkSync=link;native.renameSync=rename;syncBuiltinESMExports()}
""")
        self.assertEqual(result["renames"], 1)

    def test_timeout_drains_and_suppresses_late_writes_with_one_warning(self):
        result, _ = self.node(r"""
const file=path.join(root,'file'); await fs.writeFile(file,'before');
const c=new RoundCapture(store,[root],{finishMs:10}); await c.prepare();
await fs.writeFile(file,'after');
const original=c.snapshot.bind(c);
c.snapshot=async(...args)=>{await pause(35); return original(...args)};
const blobs=await list(path.join(store,'blobs'));
await assert.rejects(c.finish(),/budget/);
await pause(50);
assert.deepEqual(await list(path.join(store,'blobs')),blobs);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
// Exercise the actual lifecycle hook with its production three-second budget.
const finishOnce=RoundCapture.prototype.finishOnce;
RoundCapture.prototype.finishOnce=async function(){await pause(3050); return finishOnce.call(this)};
install(pi); await hooks.get('before_agent_start')({},ctx);
await hooks.get('agent_end')();
await pause(50);
assert.equal(entries.length,1);
assert.equal(entries[0].type,'pix-turn-changes-warning');
assert.equal(entries[0].data.coverage.available,false);
assert.equal(entries[0].data.coverage.automaticUndoAvailable,false);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
assert(!(await list(path.join(store,'blobs'))).some(n=>n.startsWith('.tmp-')));
console.log(JSON.stringify({cancelled:c.controller.signal.aborted}));
""")
        self.assertTrue(result["cancelled"])

    def test_new_round_and_shutdown_abort_inflight_finish(self):
        result, _ = self.node(r"""
let release, entered;
const gate=new Promise(r=>release=r), started=new Promise(r=>entered=r);
const original=RoundCapture.prototype.finishOnce;
let delayed;
RoundCapture.prototype.finishOnce=async function(){delayed=this; entered(); await gate; return original.call(this)};
install(pi); await hooks.get('before_agent_start')({},ctx);
const ending=hooks.get('agent_end')(); await started;
await hooks.get('before_agent_start')({},ctx);
assert(delayed.controller.signal.aborted);
release(); await ending;
assert.equal(entries.length,0);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
RoundCapture.prototype.finishOnce=original;
const file=path.join(root,'file'); await fs.writeFile(file,'before');
let releaseRead, enteredRead;
const readGate=new Promise(r=>releaseRead=r), readStarted=new Promise(r=>enteredRead=r);
const snapshot=RoundCapture.prototype.snapshot;
RoundCapture.prototype.snapshot=async function(...args){enteredRead(); await readGate; return snapshot.apply(this,args)};
const pending=hooks.get('tool_call')({toolName:'codemode',input:{}},ctx);
await readStarted; await hooks.get('session_shutdown')(); releaseRead();
const blocked=await pending; assert.equal(blocked.block,true);
assert.deepEqual(await list(path.join(store,'blobs')),[]);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
assert.equal(entries.length,0);
const late=await hooks.get('tool_call')({toolName:'edit',input:{path:'file'}},ctx);
assert.equal(late.block,true);
assert.equal(await hooks.get('tool_call')({toolName:'read',input:{path:'file'}},ctx),undefined);
console.log(JSON.stringify({blocked:blocked.block}));
""")
        self.assertTrue(result["blocked"])

    def test_parallel_unknown_bash_and_outer_codemode_wait_for_single_baseline(self):
        record, stderr = self.node(r"""
const file=path.join(root,'file'); await fs.writeFile(file,'before');
const external=path.join(path.dirname(root),'outside'); await fs.writeFile(external,'outside before');
let manifests=0, snapshots=0, externalDone=false;
const filesIn=RoundCapture.prototype.filesIn, snapshot=RoundCapture.prototype.snapshot;
RoundCapture.prototype.filesIn=async function(...args){manifests++; await pause(10); return filesIn.apply(this,args)};
RoundCapture.prototype.snapshot=async function(file,...args){
    snapshots++; await pause(20);
    const state=await snapshot.call(this,file,...args);
    if(file===external) externalDone=true;
    return state;
};
install(pi); await hooks.get('before_agent_start')({},ctx);
for(const toolName of ['read','grep','find','ls','declared-safe'])
    await hooks.get('tool_call')({toolName,input:{}},ctx);
assert.equal(manifests,0);
const calls=[
    {toolName:'bash',input:{command:'mutation'}},
    {toolName:'codemode',input:{code:'mutation'}},
    {toolName:'unknown',input:{path:external}},
    {toolName:'edit',input:{path:'../outside'}},
];
await Promise.all(calls.map(async event=>{
    const result=await hooks.get('tool_call')(event,ctx);
    assert.equal(result,undefined); assert(externalDone);
    assert.equal((await fs.readFile(file,'utf8')),'before');
}));
assert.equal(manifests,1); assert.equal(snapshots,2);
await fs.writeFile(file,'after'); await fs.writeFile(external,'outside after');
await hooks.get('agent_end')(); await hooks.get('agent_settled')();
assert.equal(entries.length,1);
const record=JSON.parse(await fs.readFile(path.join(store,'rounds',entries[0].data.changeId+'.json'),'utf8'));
assert.equal(record.coverage.complete,true); assert.equal(record.files.length,2);
console.log(JSON.stringify(record));
""", trace=True)
        metrics = [json.loads(line) for line in stderr.splitlines()]
        self.assertTrue(metrics)
        self.assertTrue(all(event["type"] == "pix-perf" for event in metrics))
        self.assertNotIn(str(self.root), stderr)
        self.assertNotIn("outside before", stderr)
        turn_changes.toggle_changes([record["id"]])
        self.assertEqual((self.root / "file").read_text(), "before")
        self.assertEqual((self.base / "outside").read_text(), "outside before")

    def test_oversized_project_file_allows_edit_and_partial_record_disables_undo(self):
        record, stderr = self.node(r"""
const f=await fs.open(path.join(root,'oversize'),'w');
await f.truncate(4*1024*1024+1); await f.close();
const file=path.join(root,'editable.txt'); await fs.writeFile(file,'before');
install(pi); await hooks.get('before_agent_start')({},ctx);
for (const toolName of ['edit','bash','codemode']) {
    const allowed=await hooks.get('tool_call')({toolName,input:{path:'editable.txt'}},ctx);
    assert.equal(allowed,undefined);
    assert.equal(await fs.readFile(file,'utf8'),toolName==='edit'?'before':'after');
    await fs.writeFile(file,'after'); // Execute the legitimate model tool.
}
assert.equal(entries.length,1);
assert.equal(entries[0].type,'pix-turn-changes-warning');
assert.equal(entries[0].data.coverage.mutationBlocked,false);
assert.equal(entries[0].data.coverage.automaticUndoAvailable,false);
assert.equal(entries[0].data.coverage.available,true);
assert(entries[0].data.coverage.reasons.includes('file byte limit exceeded'));
// Even an explicitly targeted over-budget file must not veto the model tool.
assert.equal(await hooks.get('tool_call')({toolName:'edit',input:{path:'oversize'}},ctx),undefined);
const huge=await fs.open(path.join(root,'oversize'),'r+');
await huge.write(Buffer.from('edited'),0,6,0); await huge.close();
const probe=await fs.open(path.join(root,'oversize'),'r'); const bytes=Buffer.alloc(6);
await probe.read(bytes,0,6,0); await probe.close(); assert.equal(bytes.toString(),'edited');
assert.equal(entries.length,1);
await hooks.get('agent_end')();
assert.equal(entries.length,2);
const record=JSON.parse(await fs.readFile(path.join(store,'rounds',entries[1].data.changeId+'.json'),'utf8'));
assert.equal(record.coverage.complete,false);
assert.equal(record.files.length,1);
assert.equal(await fs.readFile(path.join(store,'blobs',record.files[0].before.blob),'utf8'),'before');
assert.equal(await fs.readFile(path.join(store,'blobs',record.files[0].after.blob),'utf8'),'after');
assert(record.errors.length);
// Simulate a producer omitting errors: coverage alone must disable undo-all.
record.errors=[];
await fs.writeFile(path.join(store,'rounds',record.id+'.json'),JSON.stringify(record));
console.log(JSON.stringify(record));
""")
        self.assertEqual(stderr, "")
        self.assertTrue(turn_changes.load_changes([record["id"]]).errors)
        with self.assertRaises(turn_changes.ChangeError):
            turn_changes.toggle_changes([record["id"]])
        self.assertEqual((self.root / "editable.txt").read_text(), "after")

    def test_traversal_cancellation_blocks_but_baseline_deadline_allows_tool(self):
        result, _ = self.node(r"""
for(let i=0;i<20;i++) await fs.writeFile(path.join(root,`${i}.txt`),'before');
const c=new RoundCapture(store,[root]); const check=c.check.bind(c);
let checks=0;
c.check=()=>{if(++checks===20)c.abort('traversal cancelled'); check()};
await assert.rejects(c.filesIn(root),/traversal cancelled/);
assert.deepEqual(await list(path.join(store,'blobs')),[]);
const prepare=RoundCapture.prototype.prepare, filesIn=RoundCapture.prototype.filesIn;
RoundCapture.prototype.prepare=function(){this.baselineMs=10;return prepare.call(this)};
RoundCapture.prototype.filesIn=async function(...args){await pause(30);return filesIn.apply(this,args)};
install(pi);await hooks.get('before_agent_start')({},ctx);
const allowed=await hooks.get('tool_call')({toolName:'codemode',input:{}},ctx);
assert.equal(allowed,undefined);
assert.equal(entries.length,1);assert.equal(entries[0].type,'pix-turn-changes-warning');
assert.equal(entries[0].data.coverage.mutationBlocked,false);
assert.equal(entries[0].data.coverage.available,false);
await fs.writeFile(path.join(root,'0.txt'),'after');
await hooks.get('agent_end')();await pause(40);
assert.equal(entries.length,1);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
assert.deepEqual(await list(path.join(store,'blobs')),[]);
console.log(JSON.stringify({checks,allowed:allowed===undefined}));
""")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["checks"], 20)

    def test_file_count_budget_reuses_partial_warning_without_repeated_barrier(self):
        result, _ = self.node(r"""
for(let i=0;i<2501;i++) await fs.writeFile(path.join(root,`${i}.txt`),'');
let manifests=0;
const filesIn=RoundCapture.prototype.filesIn;
RoundCapture.prototype.filesIn=async function(...args){manifests++;return filesIn.apply(this,args)};
install(pi); await hooks.get('before_agent_start')({},ctx);
for(let i=0;i<3;i++) {
    const allowed=await hooks.get('tool_call')({toolName:'edit',input:{path:'0.txt'}},ctx);
    assert.equal(allowed,undefined);
    await fs.writeFile(path.join(root,'0.txt'),`edit ${i}`);
}
assert.equal(manifests,1);
assert.equal(entries.length,1);
assert.equal(entries[0].data.coverage.mutationBlocked,false);
assert(entries[0].data.coverage.reasons.includes('root file limit exceeded'));
await hooks.get('agent_end')();
assert.equal(entries.filter(e=>e.type==='pix-turn-changes-warning').length,1);
const record=JSON.parse(await fs.readFile(path.join(store,'rounds',entries[1].data.changeId+'.json'),'utf8'));
assert.equal(record.coverage.complete,false);
const changed=record.files.find(f=>f.path===path.join(root,'0.txt'));
assert(changed.before); assert(changed.after);
assert.equal(await fs.readFile(path.join(store,'blobs',changed.before.blob),'utf8'),'');
console.log(JSON.stringify({manifests,warnings:1}));
""")
        self.assertEqual(result["warnings"], 1)

    def test_parallel_auxiliary_failure_drains_before_allowing_any_tool(self):
        result, _ = self.node(r"""
await fs.writeFile(path.join(root,'file'),'before');
const outside=path.join(path.dirname(root),'outside'); await fs.writeFile(outside,'outside before');
let entered, cleaned=false, manifests=0;
const started=new Promise(r=>entered=r);
const snapshot=RoundCapture.prototype.snapshot, capturePath=RoundCapture.prototype.capturePathOnce;
const filesIn=RoundCapture.prototype.filesIn;
RoundCapture.prototype.filesIn=async function(...args){manifests++;return filesIn.apply(this,args)};
RoundCapture.prototype.snapshot=async function(file,...args){
    if(file!==outside) return snapshot.call(this,file,...args);
    entered();
    try {await pause(40); return await snapshot.call(this,file,...args)}
    finally {cleaned=true}
};
RoundCapture.prototype.capturePathOnce=async function(raw,...args){
    if(raw==='failure') {await started; throw new Error('checkpoint auxiliary I/O failure')}
    return capturePath.call(this,raw,...args);
};
install(pi); await hooks.get('before_agent_start')({},ctx);
const allowed=await Promise.all([outside,'failure'].map(async raw=>{
    const answer=await hooks.get('tool_call')({toolName:'edit',input:{path:raw}},ctx);
    assert.equal(answer,undefined); assert(cleaned);
    return answer===undefined;
}));
assert.equal(manifests,1); assert.equal(entries.length,1);
assert.equal(entries[0].data.coverage.available,false);
const blobs=await list(path.join(store,'blobs'));
await fs.writeFile(outside,'tool executed');
assert.equal(await hooks.get('tool_call')({toolName:'bash',input:{}},ctx),undefined);
await pause(60);
assert.deepEqual(await list(path.join(store,'blobs')),blobs);
assert(!(await list(path.join(store,'blobs'))).some(n=>n.startsWith('.tmp-')));
assert.equal(manifests,1); assert.equal(entries.length,1);
await hooks.get('agent_end')(); assert.equal(entries.length,1);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
console.log(JSON.stringify({allowed}));
""")
        self.assertEqual(result["allowed"], [True, True])

    def test_stale_generation_blocks_pending_mutation_without_warning_new_round(self):
        result, _ = self.node(r"""
await fs.writeFile(path.join(root,'file'),'before');
let release, entered, delay=true;
const gate=new Promise(r=>release=r), started=new Promise(r=>entered=r);
const filesIn=RoundCapture.prototype.filesIn;
RoundCapture.prototype.filesIn=async function(...args){
    if(delay){delay=false;entered();await gate}
    return filesIn.apply(this,args);
};
install(pi); await hooks.get('before_agent_start')({},ctx);
const pending=hooks.get('tool_call')({toolName:'edit',input:{path:'file'}},ctx);
await started;
const ending=hooks.get('agent_end')();
await hooks.get('before_agent_start')({},ctx); release();
const answer=await pending; await ending;
assert.equal(answer.block,true); assert.equal(entries.length,0);
assert.deepEqual(await list(path.join(store,'rounds')),[]);
assert.equal(await hooks.get('tool_call')({toolName:'edit',input:{path:'file'}},ctx),undefined);
await fs.writeFile(path.join(root,'file'),'after');
await hooks.get('agent_end')();
assert.equal(entries.length,1); assert.equal(entries[0].type,'pix-turn-changes');
assert.equal(entries[0].data.coverage.complete,true);
console.log(JSON.stringify({blocked:answer.block}));
""")
        self.assertTrue(result["blocked"])

    def test_explicit_capture_cancellation_still_blocks(self):
        result, _ = self.node(r"""
const prepare=RoundCapture.prototype.prepare;
RoundCapture.prototype.prepare=function(){this.abort('explicit lifecycle cancellation');return prepare.call(this)};
install(pi); await hooks.get('before_agent_start')({},ctx);
const answer=await hooks.get('tool_call')({toolName:'edit',input:{path:'file'}},ctx);
assert.equal(answer.block,true); assert.equal(entries.length,0);
assert.deepEqual(await list(path.join(store,'blobs')),[]);
console.log(JSON.stringify({blocked:answer.block}));
""")
        self.assertTrue(result["blocked"])

    def test_midstream_abort_and_source_identity_change_never_publish(self):
        result, _ = self.node(r"""
const {writeFileSync}=await import('node:fs');
const file=path.join(root,'large'); await fs.writeFile(file,Buffer.alloc(512*1024,65));
const c=new RoundCapture(store,[root]); const check=c.check.bind(c);
c.check=()=>{if(c.metrics.bytesRead>0)c.abort('explicit cancellation'); check()};
await assert.rejects(c.snapshot(file),/cancellation|aborted/);
assert(c.metrics.bytesRead>0); assert(c.metrics.bytesRead<512*1024);
assert.deepEqual(await list(path.join(store,'blobs')),[]);
const changed=new RoundCapture(store,[root]); const checkChanged=changed.check.bind(changed);
let replaced=false;
changed.check=()=>{
    if(changed.metrics.bytesRead>0&&!replaced){replaced=true; writeFileSync(file,Buffer.alloc(512*1024,66))}
    checkChanged();
};
await assert.rejects(changed.snapshot(file),/changed/);
assert.deepEqual(await list(path.join(store,'blobs')),[]);
console.log(JSON.stringify({cancelled:c.controller.signal.aborted,replaced}));
""")
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["replaced"])


if __name__ == "__main__":
    unittest.main()
