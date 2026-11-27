"""Escrow, route identity and recovery precede uncancellable batch dispatch."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from bench.batch_wave import BatchWave, PrivateBatchHTTP
from bench.budget import BudgetHold, SharedBudget
from bench.openrouter_worker import batch_request


class BatchWaveTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.wallet=SharedBudget(self.root/'w.sqlite',15,{'api':15},stop_at=12)
        self.wave=BatchWave(self.root/'wave',self.wallet)
        self.body={'model':'fixture','messages':[{'role':'system','content':'full rules'}],
                   'tools':[],'max_tokens':3072,'reasoning':{'max_tokens':1536},'provider':{'only':['wrong']}}
        self.jobs=[{'custom_id':f'g{i}_t0','game_id':f'g{i}','body':self.body}for i in range(2)]
        self.price={'prompt':'.000001','completion':'.000001','input_cache_read':'.0000001'}

    def tearDown(self):self.temp.cleanup()

    def prepare(self):return self.wave.prepare('fixture','native',self.jobs,self.price,qualified_provider_names=('Native',))

    def submit(self):
        self.prepare();return self.wave.submit(lambda payload:{'id':'batch_test','provider':'Native'})

    def receipt(self,*,cost='.001',status='completed'):
        return {'id':'batch_test','provider':'Native','status':status,'usage':{'cost':cost},
            'results':[{'custom_id':f'g{i}_t0','response':{'status_code':200,
                       'body':{'model':'fixture','choices':[]}}}for i in reversed(range(2))]}

    def test_normal_slug_top_level_route_and_fields_precede_requests(self):
        payload=self.prepare()
        self.assertEqual(list(payload)[-1],'requests')
        self.assertEqual(payload['model'],'fixture')
        self.assertEqual(payload['provider'],{'only':['native'],'allow_fallbacks':False})
        self.assertNotIn('provider',payload['requests'][0]['body'])
        with self.assertRaises(BudgetHold):self.prepare()

    def test_entire_wave_reserved_before_post_and_matching_ids_after_reordering(self):
        self.prepare()
        def post(payload):
            self.assertGreater(float(self.wallet.report()['pending_usd']),0)
            return {'id':'batch_test','provider':'Native'}
        self.wave.submit(post)
        result=self.wave.poll(lambda identifier:self.receipt())
        self.assertEqual(set(result['results']),{'g0_t0','g1_t0'})
        self.assertEqual(self.wallet.report()['charged_usd'],'0.001')
        self.assertEqual(self.wallet.report()['pending_usd'],'0')

    def test_post_timeout_cannot_resubmit_even_after_reopen(self):
        self.prepare()
        def timeout(payload):raise TimeoutError('uncertain post')
        with self.assertRaises(TimeoutError):self.wave.submit(timeout)
        reopened=BatchWave(self.root/'wave',self.wallet)
        with self.assertRaises(BudgetHold):reopened.submit(lambda p:self.fail('must not send'))
        self.assertIsNotNone(self.wallet.report()['hold'])

    def test_cap_refuses_before_any_batch_dispatch(self):
        reservation=self.wallet.reserve('api','11.999');self.wallet.settle(reservation,'11.999')
        self.prepare()
        with self.assertRaises(BudgetHold):self.wave.submit(lambda p:self.fail('over cap'))

    def test_generated_failure_cost_counted_missing_result_is_not_loss(self):
        self.submit();receipt=self.receipt();receipt['results']=receipt['results'][:1]
        result=self.wave.poll(lambda identifier:receipt)
        self.assertTrue(result['results']['g0_t0']['infrastructure_error'])
        self.assertEqual(self.wallet.report()['charged_usd'],'0.001')

    def test_unknown_final_cost_keeps_whole_reservation(self):
        self.submit();receipt=self.receipt();receipt['usage']=None
        with self.assertRaises(BudgetHold):self.wave.poll(lambda identifier:receipt)
        self.assertGreater(float(self.wallet.report()['pending_usd']),0)
        self.assertIsNotNone(self.wallet.report()['hold'])

    def test_foreign_result_and_model_fail_closed(self):
        self.submit();receipt=self.receipt();receipt['results'][0]['response']['body']['model']='substitute'
        with self.assertRaises(BudgetHold):self.wave.poll(lambda identifier:receipt)
        self.assertEqual(self.wallet.report()['charged_usd'],'0')
        self.assertGreater(float(self.wallet.report()['pending_usd']),0)

    def test_no_second_game_request_or_reduced_reasoning(self):
        jobs=copy.deepcopy(self.jobs);jobs[1]['game_id']='g0'
        with self.assertRaises(ValueError):self.wave.prepare('fixture','native',jobs,self.price,qualified_provider_names=('Native',))
        jobs=copy.deepcopy(self.jobs);jobs[0]['body']['reasoning']={'max_tokens':1024}
        with self.assertRaises(ValueError):self.wave.prepare('fixture','native',jobs,self.price,qualified_provider_names=('Native',))

    def test_private_http_fixed_host_method_and_no_url_injection(self):
        post=batch_request({'operation':'batch_submit','key':'synthetic','payload':{'model':'fixture'}})
        self.assertEqual(post.full_url,'https://openrouter.ai/api/v1/batches');self.assertEqual(post.method,'POST')
        get=batch_request({'operation':'batch_get','key':'synthetic','batch_id':'batch_test'})
        self.assertEqual(get.method,'GET');self.assertTrue(get.full_url.endswith('/batch_test'))
        with self.assertRaises(ValueError):batch_request({'operation':'batch_get','key':'synthetic','batch_id':'../../api/key'})

    def test_private_batch_transport_never_uses_host_key_discovery(self):
        transport=Mock(enabled=False,key=None)
        with self.assertRaises(BudgetHold):PrivateBatchHTTP(transport)
        transport.enabled=True;transport.key='synthetic'
        client=PrivateBatchHTTP(transport);client.get('batch_test')
        request,seconds=transport._private_http.call_args.args
        self.assertEqual(request['operation'],'batch_get');self.assertEqual(seconds,30)


if __name__=='__main__':unittest.main()
