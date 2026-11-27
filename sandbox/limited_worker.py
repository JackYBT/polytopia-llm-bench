"""Constant entrypoint; no game seed or credential in argv/env, only public stdin.

V6 workspace mode: before the identity drop, root reads the public request and stages it. The read-only public
files (current board, own-view history, own past-game logs) become root-owned 0444 files in root-owned 0755
directories under a root-owned /work, so the worker (uid 10001) can read them but cannot chmod, write, rename,
unlink or replace them. Only /work/ws (the model's workspace) is owned by the worker. Root never executes or
extracts model content; it only parses JSON and writes validated public text files.
"""
import json
import re
import resource
import runpy
import signal
import os
import sys

WORKER=10001
ROOT='/work'
REQUEST_DIR='/run/bench-request'
PUBLIC_NAME=re.compile(r'^(game|logs)/[A-Za-z0-9_.-]{1,64}$')

def stage_workspace(request:dict,root:str=ROOT,uid:int|None=WORKER)->dict:
    """Root side of workspace mode. ``uid=None`` (tests only) skips ownership changes."""
    readonly=request.pop('readonly',None) or {}
    owner=(lambda path,who:os.chown(path,who,who)) if uid is not None else (lambda path,who:None)
    os.makedirs(root,exist_ok=True);owner(root,0);os.chmod(root,0o755)
    for name in ('game','logs'):
        path=os.path.join(root,name);os.makedirs(path,exist_ok=True);owner(path,0);os.chmod(path,0o755)
    for name,text in readonly.items():
        if not isinstance(name,str) or not PUBLIC_NAME.match(name) or not isinstance(text,str):raise ValueError('read-only path')
        path=os.path.join(root,name)
        with open(path,'w') as handle:handle.write(text)
        owner(path,0);os.chmod(path,0o444)
    workspace=os.path.join(root,'ws');os.makedirs(workspace,exist_ok=True);owner(workspace,uid if uid is not None else 0);os.chmod(workspace,0o700)
    return request

def stage_request(request:dict,directory:str=REQUEST_DIR,uid:int|None=WORKER)->str:
    os.makedirs(directory,exist_ok=True);os.chmod(directory,0o755)
    path=os.path.join(directory,'request.json')
    with open(path,'w') as handle:json.dump(request,handle)
    if uid is not None:os.chown(path,0,0)
    os.chmod(path,0o444)
    return path

if __name__!='limited_worker_under_test':   # always the entrypoint, except when the staging unit test imports it
    # Modal ignores Dockerfile USER. No player code is run until the worker has dropped root and exec'd with a
    # fresh environment. Merely deleting os.environ entries would leave initial values readable in /proc/self/environ.
    if sys.argv[1:2]!=['--public-only']:
        request_path=None
        if os.getuid()==0:
            request=json.load(sys.stdin)
            workspace_mode='workspace' in request
            if workspace_mode:request=stage_workspace(request)
            request_path=stage_request(request)
            os.setgroups([])
            os.setgid(WORKER)
            os.setuid(WORKER)
        else:workspace_mode=False
        if os.getuid()!=WORKER or os.getgid()!=WORKER:raise PermissionError('worker identity')
        home=f'{ROOT}/ws' if workspace_mode else ROOT
        safe={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':home,'LANG':'C.UTF-8',
            'TMPDIR':home,'OMP_NUM_THREADS':'1','OPENBLAS_NUM_THREADS':'1',
            'MKL_NUM_THREADS':'1','RAYON_NUM_THREADS':'1','PYTHONDONTWRITEBYTECODE':'1'}
        os.execve(sys.executable,[sys.executable,'/reference/limited_worker.py','--public-only',*([request_path] if request_path else [])],safe)
    if os.getuid()!=WORKER or os.getgid()!=WORKER:raise PermissionError('worker identity')
    signal.alarm(5)
    resource.setrlimit(resource.RLIMIT_CPU,(3,3))
    resource.setrlimit(resource.RLIMIT_FSIZE,(16*1024**2,16*1024**2))   # V6: workspace files up to the 16 MiB file bound
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    resource.setrlimit(resource.RLIMIT_NPROC,(1,1))
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    runpy.run_path('/reference/view_worker.py',run_name='__main__',init_globals={'REQUEST_PATH':sys.argv[2] if len(sys.argv)>2 else None})
