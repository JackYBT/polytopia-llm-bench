"""JSON process adapter. Untrusted entries must run inside Docker with --network none.
Local mode exists solely for the trusted scripted P0 author, never model code.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
from typing import Any

class ProcessBot:
    def __init__(self, command: list[str], trusted_local: bool = False):
        if not trusted_local and command[:2] != ['docker','run']:
            raise ValueError('untrusted bots require an isolated Docker invocation')
        self.command=command

    def __call__(self, view: dict[str, Any]) -> int:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            p=subprocess.Popen(self.command,stdin=subprocess.PIPE,stdout=out,stderr=err,
                               start_new_session=True,env={'PATH':os.environ.get('PATH',''),'OMP_NUM_THREADS':'1','RAYON_NUM_THREADS':'1'})
            try:
                p.communicate(json.dumps(view).encode(),timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL);p.wait()
                raise TimeoutError('decision exceeded 15 seconds')
            if p.returncode:
                raise RuntimeError(f'bot exited {p.returncode}')
            if out.tell()>65536:
                raise ValueError('bot output exceeded 64KiB')
            out.seek(0)
            try: reply=json.loads(out.read())
            except (json.JSONDecodeError,UnicodeDecodeError) as exc: raise ValueError('bot output must be JSON') from exc
            if not isinstance(reply,dict) or set(reply)!={'index'}: raise ValueError('expected only index')
            return reply['index']

def docker_command(image: str, submission_volume: str) -> list[str]:
    if not submission_volume.replace('-','').replace('_','').isalnum():
        raise ValueError('use a named submission volume')
    return ['docker','run','--rm','--network','none','--read-only','--cap-drop','ALL',
            '--security-opt','no-new-privileges','--pids-limit','32','--cpus','1',
            '--memory','512m','--memory-swap','512m','--ulimit','cpu=10:10',
            '--ulimit','fsize=65536:65536','--user','10001:10001',
            '--tmpfs','/tmp:size=16m,noexec,nosuid','-v',submission_volume+':/work:ro',
            '-i',image,'python3','/work/bot.py']
