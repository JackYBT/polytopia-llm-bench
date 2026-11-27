"""Host-owned real-clock snapshots independent of model/tool response timing.
Archives are opaque untrusted tar streams: never extract them on the host.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import threading
import time

class DockerSupervisor:
    def __init__(self, container: str, output: Path, seconds: float, interval: float = 3600):
        if seconds<=0 or interval<=0: raise ValueError('positive time limits required')
        self.container,self.output,self.seconds,self.interval=container,output,seconds,interval
        self.output.mkdir(parents=True,exist_ok=False)
        self._lock=threading.Lock();self._stop=threading.Event();self.error=None
        self.deadline=0.0;self.thread=None

    def snapshot(self, label: str, final: bool = False) -> dict:
        with self._lock:
            subprocess.run(['docker','pause',self.container],check=True,capture_output=True,timeout=15)
            started=time.monotonic()
            try:
                path=self.output/(label+'.tar')
                with path.open('xb') as stream:
                    subprocess.run(['docker','cp',self.container+':/work/.','-'],stdout=stream,
                                   stderr=subprocess.PIPE,check=True,timeout=60)
                # No allocation proportional to an untrusted workspace archive.
                with path.open('rb') as archive:
                    digest=hashlib.file_digest(archive,'sha256').hexdigest()
                receipt={'label':label,'sha256':digest,'bytes':path.stat().st_size,
                         'captured_monotonic':started,'deadline':self.deadline,'frozen_final':final}
                path.with_suffix('.json').write_text(json.dumps(receipt,indent=2))
                return receipt
            finally:
                if not final:
                    subprocess.run(['docker','unpause',self.container],check=True,capture_output=True,timeout=15)

    def start(self) -> None:
        start=time.monotonic();self.deadline=start+self.seconds
        def watch() -> None:
            hour=1
            try:
                while not self._stop.is_set():
                    target=min(start+hour*self.interval,self.deadline)
                    if self._stop.wait(max(0,target-time.monotonic())):return
                    if target>=self.deadline:
                        self.snapshot('final',final=True);return
                    self.snapshot(f'hour-{hour}');hour+=1
            except (OSError,subprocess.SubprocessError) as exc:
                self.error=repr(exc)
                # Freeze on checkpoint infrastructure failure, not a bot loss.
                subprocess.run(['docker','pause',self.container],capture_output=True,timeout=15)
        self.thread=threading.Thread(target=watch,daemon=True);self.thread.start()

    def finish(self) -> None:
        self._stop.set()
        if self.thread:self.thread.join(timeout=80)
        if self.thread and self.thread.is_alive():raise RuntimeError('snapshot worker did not terminate')
        if self.error:raise RuntimeError('snapshot infrastructure: '+self.error)
