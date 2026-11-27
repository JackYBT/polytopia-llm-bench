import types
import unittest
from unittest.mock import patch
from bench.setup_clock import begin_call, setup_phase, prepare, deadline, finish_wait
from bench.grok_cli import GrokCliModel


class SetupClockTests(unittest.TestCase):
    def test_only_pre_request_scope_is_excluded(self):
        model=types.SimpleNamespace();now=[0.0]
        with patch('bench.setup_clock.time.monotonic',lambda:now[0]):
            begin_call(model)
            with setup_phase(model,'catalog'):
                now[0]=17
                self.assertEqual(deadline(model,900),917)
            now[0]=117
            self.assertEqual(model.infrastructure_pause_total,17)
            self.assertEqual(deadline(model,900),917)
            self.assertEqual(now[0]-model.infrastructure_pause_total,100)

    def test_nested_bootstrap_is_counted_once(self):
        m=types.SimpleNamespace();now=[0.0]
        with patch('bench.setup_clock.time.monotonic',lambda:now[0]):
            begin_call(m)
            with setup_phase(m,'catalog'):
                now[0]=2
                with setup_phase(m,'filesystem'):now[0]=4
                now[0]=11
            self.assertEqual(m.lane_setup_seconds,11)
            self.assertEqual(len(m.lane_setup_events),1)

    def test_native_dispatch_timestamp_never_excludes_inference(self):
        m=types.SimpleNamespace(_setup_wait=(0,1000));now=[50.0]
        with patch('bench.setup_clock.time.monotonic',lambda:now[0]):
            finish_wait(m,ended_epoch=1003)
        self.assertEqual(m.infrastructure_pause_total,3)
        self.assertIsNone(m._setup_wait)

    def test_missing_init_has_bounded_infrastructure_failure(self):
        m=types.SimpleNamespace(_setup_wait=(0,1000));
        with patch('bench.setup_clock.time.monotonic',lambda:901):
            with self.assertRaises(RuntimeError):deadline(m,900)
        self.assertFalse(hasattr(m,'infrastructure_pause_total'))

    def test_new_call_does_not_inherit_pending_bootstrap(self):
        m=types.SimpleNamespace(_setup_wait=(0,1000),lane_setup_seconds=4)
        begin_call(m)
        self.assertIsNone(m._setup_wait)
        self.assertEqual(m._setup_call_baseline,4)

    def test_grok_catalog_does_not_consume_game_request_deadline(self):
        now=[0.0];observed=[]
        class Fake(GrokCliModel):
            def __init__(self):
                self.wrapper_mode=True;self._catalog_ready=False;self._session_home=None
                self._proc=None;self._catalog_bootstrap=False;self._spec_names=set()
            def close(self):pass
            def _continues(self,m):return False
            def _start(self,*a):pass
            def _catalog_history(self):return ('session',[])
            def _read_reply(self,d):
                observed.append(d-now[0]);now[0]+=20 if self._catalog_bootstrap else 100
                return {'choices':[{'message':{},'finish_reason':'stop'}],
                        'usage':{'prompt_tokens':2,'completion_tokens':1},'grok_wrapper':{}}
        m=Fake()
        with patch('bench.setup_clock.time.monotonic',lambda:now[0]):
            m([{'role':'system','content':'exact'},{'role':'user','content':'game'}],[],10,900)
        self.assertEqual(observed,[900,900])
        self.assertEqual(m.infrastructure_pause_total,20)
        self.assertEqual(now[0]-m.infrastructure_pause_total,100)


if __name__=='__main__':unittest.main()
