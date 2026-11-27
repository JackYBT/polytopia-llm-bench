import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from bench.grok_cli import GrokCliModel

class StreamTiming(unittest.TestCase):
    def test_pipe_observation_does_not_save_content(self):
        with tempfile.TemporaryDirectory() as directory:
            model=object.__new__(GrokCliModel)
            model._root=Path(directory)
            model._buffer='';model._stderr_capture=bytearray();model.noise_lines=0
            model._proc=subprocess.Popen([sys.executable,'-c',"import sys,time;sys.stderr.write('PRIVATE_SENTINEL\\n');sys.stderr.flush();time.sleep(.05);print('{\\\"type\\\":\\\"test\\\"}',flush=True);time.sleep(.2)"],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            generator=model._events(time.monotonic()+3)
            self.assertEqual(next(generator),{'type':'test'})
            model._proc.terminate();model._proc.wait();model._proc.stdout.close();model._proc.stderr.close();model._proc=None
            rows=[json.loads(x) for x in (model._root/'stream-timing.jsonl').read_text().splitlines()]
            self.assertEqual([r['stream'] for r in rows],['stderr','stdout'])
            self.assertIsNone(rows[0]['idle_before_chunk_seconds'])
            self.assertGreater(rows[1]['idle_before_chunk_seconds'],.02)
            self.assertNotIn('PRIVATE_SENTINEL',json.dumps(rows))
            self.assertEqual(set(rows[0]),{'epoch','monotonic_seconds','stream','bytes','idle_before_chunk_seconds','measurement'})

    def test_observer_write_failure_does_not_change_transport(self):
        model=object.__new__(GrokCliModel);model._root=Path('/nonexistent-bench-timing-path')
        model._record_stream_timing('stdout',4)

if __name__=='__main__':unittest.main()
