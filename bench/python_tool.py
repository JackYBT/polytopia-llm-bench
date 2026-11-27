"""No-network macOS Python tool. Fails closed on hosts without sandbox-exec.
Linux/Modal deployment uses a container with the same stdin-only boundary.
"""
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import pwd
from typing import Any

ROOT=Path(__file__).resolve().parents[1]
VIEW_ROOT=ROOT/'.build/view-python'

class SandboxUnavailable(ValueError):
    """The dedicated operating-system identity has not been provisioned."""

def worker_identity() -> tuple[str,int]:
    expected=json.loads((ROOT/'sandbox/identity.json').read_text())
    try: account=pwd.getpwnam(expected['user'])
    except KeyError as exc:raise SandboxUnavailable('dedicated Python worker identity unavailable') from exc
    if account.pw_uid!=expected['uid'] or account.pw_gid!=expected['gid'] or account.pw_uid==os.getuid():
        raise SandboxUnavailable('Python worker identity is not isolated')
    return account.pw_name,account.pw_uid

def profile(work: str, writable: str | None = None) -> str:
    """``writable`` (V6 workspace mode): only that subpath of ``work`` may be written; the rest of ``work``
    (the staged read-only ../game and ../logs) is read-only for the worker, whatever the file ownership."""
    def q(s: str) -> str:return json.dumps(s)
    paths=['/System/Library','/usr/lib','/usr/local',str(ROOT/'.venv'),str(ROOT/'.build/engine/src')]
    files=[str(VIEW_ROOT),str(VIEW_ROOT/'bench_engine.so'),str(ROOT/'sandbox/view_worker.py'),'/dev/urandom','/dev/null','/private/etc/localtime']
    ancestors=sorted({str(parent) for path in paths+files+[work] for parent in Path(path).parents})
    return '\n'.join(['(version 1)','(deny default)','(allow process-exec)',
        '(allow sysctl-read (sysctl-name "hw.ncpu") (sysctl-name "hw.logicalcpu") (sysctl-name "hw.physicalcpu") (sysctl-name "hw.memsize") (sysctl-name "kern.ostype") (sysctl-name "kern.hostname") (sysctl-name "kern.osrelease") (sysctl-name "kern.version") (sysctl-name "hw.machine"))',
        '(deny process-info*)',
        '(allow file-read-data (literal "/"))',
        *['(allow file-read-metadata (literal '+q(p)+'))' for p in ancestors],
        *['(allow file-read* (subpath '+q(p)+'))' for p in paths],
        *['(allow file-read* (literal '+q(p)+'))' for p in files],
        *(['(allow file-read* file-write* (subpath '+q(work)+'))'] if writable is None else
          ['(allow file-read* (subpath '+q(work)+'))','(allow file-write* (subpath '+q(writable)+'))']),'(deny network*)'])

import re
PUBLIC_NAME=re.compile(r'^(game|logs)/[A-Za-z0-9_.-]{1,64}$')   # same rule as sandbox/limited_worker.py
WORKSPACE_FILE_LIMIT=16*1024**2   # V6 workspace mode only: a workspace file may be as large as the workspace cap

def limits(file_size:int=65536) -> None:
    resource.setrlimit(resource.RLIMIT_CPU,(3,3))
    resource.setrlimit(resource.RLIMIT_FSIZE,(file_size,file_size))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    if sys.platform!='darwin':resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))

def run_python(observation: dict[str,Any], code: str, seconds: float = 5, *, _test_same_uid: bool = False, extra: dict|None = None, output_limit: int = 65536) -> dict[str,Any]:
    """``extra`` (V6 workspace mode) adds workspace/readonly/script fields to the stdin request; the referee wrapper
    (bench.v6.WorkspacePython) parses the marked result line and validates the returned workspace."""
    if sys.platform!='darwin' or not Path('/usr/bin/sandbox-exec').exists():
        raise RuntimeError('no qualified Python sandbox on this host')
    if not (VIEW_ROOT/'bench_engine.so').exists():raise RuntimeError('view-only native module not built')
    if not isinstance(code,str) or len(code.encode())>8192:raise ValueError('code limit8192bytes')
    seconds=min(5,max(.1,seconds))
    file_size=WORKSPACE_FILE_LIMIT if extra else 65536
    identity=None if _test_same_uid else worker_identity()
    parent=ROOT/'.sandbox-work';parent.mkdir(mode=0o711,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='view-',dir=parent) as directory:
        work=str(Path(directory).resolve())
        # This directory contains public-only scratch data. No keys, true state,
        # seeds or transcripts are ever placed here. The sandbox restricts it to
        # one worker even when the dedicated uid is shared by successive calls.
        writable=None;request_extra=dict(extra or {})
        if extra:
            # V6: stage the public read-only files as the referee user, outside the worker's writable ./ws.
            readonly=request_extra.pop('readonly',None) or {}
            for name,text in readonly.items():
                if not isinstance(name,str) or not PUBLIC_NAME.match(name) or not isinstance(text,str):raise ValueError('read-only path')
                path=Path(work)/name;path.parent.mkdir(mode=0o755,exist_ok=True);path.write_text(text);path.chmod(0o444)
            for name in ('game','logs'):(Path(work)/name).mkdir(mode=0o755,exist_ok=True)
            writable=str(Path(work)/'ws');Path(writable).mkdir(mode=0o777 if identity else 0o700)
            if identity:os.chmod(writable,0o777)
        elif identity:os.chmod(work,0o777)
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            home=writable or work
            env={'PATH':'/usr/bin:/bin','HOME':home,'TMPDIR':home,'PYTHONPATH':str(VIEW_ROOT),
                 'PYTHONDONTWRITEBYTECODE':'1','OMP_NUM_THREADS':'1','RAYON_NUM_THREADS':'1','OPENBLAS_NUM_THREADS':'1'}
            command=['/usr/bin/sandbox-exec','-p',profile(work,writable),sys.executable,str(ROOT/'sandbox/view_worker.py')]
            if identity:command=['/usr/bin/sudo','-n','-u',identity[0],*command]
            p=subprocess.Popen(command,cwd=work,env=env,stdin=subprocess.PIPE,stdout=out,stderr=err,
                               start_new_session=True,preexec_fn=lambda:limits(file_size))
            try:p.communicate(json.dumps({'observation':observation,'code':code,**request_extra}).encode(),timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL);p.wait();raise TimeoutError('Python tool wall limit')
            # A submitted child must not outlive its tool call.
            try:os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            out.seek(0);err.seek(0)
            return {'exit_code':p.returncode,'stdout':out.read(output_limit).decode(errors='replace'),
                    'stderr':err.read(65536).decode(errors='replace')}
