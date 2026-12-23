"""Pipe transport for the native scheduler. All scheduler mutations run on one loop."""
import asyncio
import json
import os
import shlex
import subprocess
import threading
import tempfile
from pathlib import Path
import config_store
from host_events import Event
from pi_backend import resolve_pi_argv
from engine_routes import prepare_engine_launch

class WorkerRpc:
    def __init__(self, owner):
        self.loop = asyncio.get_running_loop()
        self.eventReceived, self.processExited = Event(), Event()
        self.proc = None
        self.requests = {}
        self.seq = 0
        self.temp = None

    def start(self, cwd, extra_args, *, isolated_source=None, acceptance_only=False):
        argv = resolve_pi_argv()
        env = dict(os.environ, PIX_TURN_CHANGES_DIR=str(config_store.PIX_DIR / 'turn_changes'), PIX_WORKSPACE_FOLDERS=json.dumps([cwd]))
        if isolated_source: env['PIX_SUPERAGENT_ISOLATED_SOURCE'] = isolated_source
        if acceptance_only:
            self.temp = tempfile.TemporaryDirectory(prefix='pix_accept_')
            cache_dir = shlex.quote(str(Path(self.temp.name) / 'pytest_cache'))
            existing_opts = env.get('PYTEST_ADDOPTS', '')
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            env['PYTEST_ADDOPTS'] = f'{existing_opts} -o cache_dir={cache_dir}'.strip()
        try:
            command = [*argv, *extra_args, '--extension', config_store.asset_path('extensions/turn_changes.mjs')]
            prepare_engine_launch(command, env, skills_mode='off', advanced=True)
            self.proc = subprocess.Popen(command, cwd=cwd, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except (TypeError,OSError) as e: return False, str(e)
        threading.Thread(target=self._read,args=(self.proc,),daemon=True).start()
        return True, ''

    def _read(self,p):
        try:
            for line in p.stdout:
                try: evt=json.loads(line)
                except ValueError: continue
                self.loop.call_soon_threadsafe(self._accept,evt)
            self.loop.call_soon_threadsafe(self.processExited.emit,p.wait(),'Worker exited')
        except (RuntimeError,OSError): pass
        finally: p.stdout.close()

    def _accept(self,evt):
        if evt.get('type')=='response' and (item:=self.requests.pop(evt.get('id'),None)):
            cb, timer=item; timer.cancel(); cb(evt.get('success'),evt.get('data'),evt.get('error'))
        elif evt.get('type')=='extension_ui_request' and evt.get('method') in ('select','confirm','input','editor'):
            self._write({'type':'extension_ui_response','id':evt.get('id'),'cancelled':True})
        else: self.eventReceived.emit(evt)

    def _write(self,obj):
        if not self.is_running(): return False
        try:
            self.proc.stdin.write((json.dumps(obj)+'\n').encode()); self.proc.stdin.flush(); return True
        except OSError: return False

    def _cmd(self,obj,on_done=None,timeout_ms=20000):
        self.seq+=1; rid=str(self.seq)
        if not self._write(dict(obj,id=rid)): return None
        if on_done:
            def expired():
                if self.requests.pop(rid,None): on_done(False,None,'RPC timeout')
            self.requests[rid]=(on_done,self.loop.call_later(timeout_ms/1000,expired))
        return rid

    def prompt(self,text,streaming_behavior=None,**kw):
        obj={'type':'prompt','message':text}
        if streaming_behavior: obj['streamingBehavior']=streaming_behavior
        return self._cmd(obj,**kw)

    def get_state(self,on_done=None): return self._cmd({'type':'get_state'},on_done)
    def abort(self): return self._cmd({'type':'abort'})
    def is_running(self): return self.proc is not None and self.proc.poll() is None

    def stop(self):
        for _,timer in self.requests.values(): timer.cancel()
        self.requests.clear()
        if self.proc:
            try: self.proc.stdin.close()
            except OSError: pass
            if self.is_running():
                self.proc.terminate()
                try: self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired: self.proc.kill(); self.proc.wait(timeout=1)
        if self.temp: self.temp.cleanup()
