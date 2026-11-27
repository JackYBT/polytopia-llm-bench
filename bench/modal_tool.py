"""Paid-run Python backend. Creating a Sandbox spends compute: never automatic.
The referee alone receives a Modal Secret. Each Python call gets a fresh Sandbox
with no secrets, mounts, true state, seed or harness environment. SDK is injected
so the full creation boundary can be tested locally without launching anything.
"""
import json
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from .python_tool import SandboxUnavailable

class ModalPython:
    def __init__(self, sandbox_api, app, image, *, qualified=False,shared_budget=None):
        self.api,self.app,self.image=sandbox_api,app,image
        self.qualified=qualified
        self.shared_budget=shared_budget

    def __call__(self, observation, code, seconds=5, *, extra=None, output_limit=65536):
        # extra (V6 workspace mode): workspace/readonly/script request fields; the result line is parsed and
        # the returned workspace validated by bench.v6.WorkspacePython, never trusted here.
        if not self.qualified:raise SandboxUnavailable('Modal image isolation not runtime-qualified')
        if not isinstance(code,str) or len(code.encode())>8192:raise ValueError('code limit8192bytes')
        request=json.dumps({'observation':observation,'code':code,**(extra or {})})
        if self.shared_budget:
            # Current Sandbox rates are3x Function rates. Reserve the10s
            # timeout plus30s startup envelope at1core/512MiB, rounded up.
            # Keep pending until billing; never label this an actual invoice.
            self.shared_budget.reserve('compute','.002',{'kind':'Modal Python10s+30sstartup at Sandbox non-preemptible rates; invoice pending',
                'maximum_seconds':40,'cpu_cores':1,'memory_MiB':512,
                'pricing_source':'https://modal.com/pricing','usd_per_second_upper':'.00005'})
        sb=None
        try:
            sb=self.api.create('python3','/reference/limited_worker.py',app=self.app,image=self.image,
                env={},secrets=[],volumes={},network_file_systems={},block_network=True,
                cpu=(1,1),memory=(512,512),timeout=10,workdir='/work')
            sb.stdin.write(request.encode());sb.stdin.write_eof();sb.stdin.drain()
            # Drain both streams concurrently and terminate on overflow. read()
            # buffers an entire stream in the client; do not use it for untrusted output.
            def bounded(stream):
                chunks=[];size=0
                for chunk in stream:
                    size+=len(chunk.encode())
                    if size>output_limit:
                        sb.terminate();raise ValueError('Python output limit')
                    chunks.append(chunk)
                return ''.join(chunks)
            with ThreadPoolExecutor(max_workers=2) as pool:
                out=pool.submit(bounded,sb.stdout);err=pool.submit(bounded,sb.stderr)
                sb.wait()
                return {'exit_code':sb.returncode,'stdout':out.result(),'stderr':err.result()}
        except Exception as exc:
            # Record hydrated handles only; diagnostics never make a Modal call.
            exc.bench_modal_object_ids = [value for obj in (self.app,sb) if obj is not None
                and isinstance(value := getattr(obj,'object_id',None),str)]
            raise
        finally:
            if sb is not None:
                try:sb.terminate()
                except Exception as exc:
                    exc.bench_modal_object_ids = [value for obj in (self.app,sb)
                        if isinstance(value := getattr(obj,'object_id',None),str)]
                    raise

# Run this inside each candidate image before setting qualified=True. The random
# canary is held in the REFEREE's env/argv and never included in the tool request.
ISOLATION_PROBE='''import os,pathlib,json,socket
names=set(os.environ)
allowed={'PATH','HOME','LANG','LC_ALL','TMPDIR','PWD','PYTHON_VERSION','PYTHON_SHA256','GPG_KEY','OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','RAYON_NUM_THREADS','PYTHONDONTWRITEBYTECODE','HOSTNAME','SHLVL','_'}
assert not (names-allowed), 'unexpected environment names'
assert os.getuid()==10001, 'worker uid'
assert not hasattr(bench_engine,'LocalGame'), 'true-state API'
pids=[]
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit():continue
 pids.append(p.name)
 for name in ('cmdline','environ'):
  try:data=(p/name).read_bytes()
  except (PermissionError,FileNotFoundError,ProcessLookupError):continue
  assert b'BENCH_REFEREE_CANARY_' not in data, 'referee process visible'
  assert b'OPENROUTER_API_KEY=' not in data, 'referee key environment visible'
assert len(pids)<=8, 'unexpected shared PID namespace'
s=socket.socket();s.settimeout(.2)
try:s.connect(('1.1.1.1',443));raise AssertionError('network available')
except (OSError,TimeoutError):pass
print(json.dumps({'isolation':'PASS','uid':os.getuid(),'pids':len(pids)}))
'''

def qualify(backend, observation):
    # Costs Modal compute; caller must have launch authorization. The sentinel
    # shares the REFEREE PID namespace, never the separate Python Sandbox.
    marker='BENCH_REFEREE_CANARY_'+secrets.token_hex(16)
    sentinel=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)',marker],
        env={'PATH':'/usr/bin:/bin','BENCH_REFEREE_CANARY_SECRET':marker},
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        candidate=ModalPython(backend.api,backend.app,backend.image,qualified=True,shared_budget=backend.shared_budget)
        result=candidate(observation,ISOLATION_PROBE)
        if result['exit_code'] or json.loads(result['stdout']).get('isolation')!='PASS':
            failure=SandboxUnavailable('Modal live isolation probe failed')
            failure.qualification_result=result
            raise failure
        backend.qualified=True
        return result
    finally:
        sentinel.terminate();sentinel.wait()
