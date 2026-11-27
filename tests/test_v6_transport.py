"""No real credentials, network, Modal workers or model calls."""
from decimal import Decimal
from unittest.mock import patch
import unittest

from bench.budget import BudgetHold
from bench.openrouter import ProviderHTTPError
from bench.v6_transport import ModalOpenRouter, REMOTE_MARKER, remote_http


class FakeRemote:
    def __init__(self): self.sent = []
    def remote(self, payload):
        self.sent.append(payload)
        return {'limit': 10, 'limit_remaining': 9, 'usage': 1, 'is_free_tier': False}
    def spawn(self,payload):
        result=self.remote(payload)
        class Call:
            def get(self,**kwargs):return result
        return Call()


class V6TransportTests(unittest.TestCase):
    def test_only_marker_exists_on_host_and_never_crosses_boundary(self):
        remote = FakeRemote()
        model = ModalOpenRouter('openai/gpt-6.1-sol', {}, Decimal(1), remote=remote, pilot_id='fake')
        self.assertEqual(model.key, REMOTE_MARKER)
        result = model.read_key_usage()
        self.assertEqual(result['usage'], 1)
        self.assertNotIn(REMOTE_MARKER, str(remote.sent))
        self.assertNotIn('key', remote.sent[0]['request'])

    def test_host_proxy_rejects_actual_key_argument(self):
        with self.assertRaises(ValueError):
            ModalOpenRouter('x', {}, Decimal(1), remote=FakeRemote(), pilot_id='fake', key='DUMMY_KEY')

    def test_remote_accepts_only_registered_models_and_reply_ceilings(self):
        p = {'pilot_id': 'fake', 'seconds': 1, 'request': {'payload': {'model': 'other', 'max_tokens': 6144}}}
        with self.assertRaises(BudgetHold): remote_http(p, key='DUMMY_KEY')
        p['request']['payload']['model'] = 'openai/gpt-6.1-sol'
        p['request']['payload']['max_tokens'] = 3072
        with self.assertRaises(BudgetHold): remote_http(p, key='DUMMY_KEY')

    def test_real_key_is_added_only_inside_remote_private_stdin(self):
        p = {'pilot_id': 'fake', 'seconds': 1, 'request': {'operation': 'key'}}
        with patch('bench.openrouter.OpenRouter._private_http', return_value={'usage': 0}) as send:
            self.assertEqual(remote_http(p, key='DUMMY_REMOTE_ONLY'), {'usage': 0})
            self.assertEqual(send.call_args.args[0]['key'], 'DUMMY_REMOTE_ONLY')
            self.assertNotIn('key', p['request'])

    def test_A2_error_survives_remote_boundary_as_sanitized_data(self):
        p={'pilot_id':'fake','seconds':1,'request':{'payload':{'model':'openai/gpt-6.1-sol','max_tokens':6144}}}
        error=ProviderHTTPError({'status':429,'pre_generation':True,'retry_after':5,'diagnostic':{'class':'rate_limit'}})
        with patch('bench.openrouter.OpenRouter._private_http',side_effect=error):
            r=remote_http(p,key='DUMMY_KEY')
        self.assertEqual(r['transport_error']['status'],429)
        self.assertTrue(r['transport_error']['pre_generation'])
        self.assertNotIn('DUMMY_KEY',str(r))

    def test_common_a05_reply_ceiling_reaches_remote_http(self):
        payload = {'pilot_id': 'fake', 'seconds': 1, 'request': {'payload': {
            'model': 'qwen/qwen3.8-flash', 'max_tokens': 16384}}}
        with patch('bench.openrouter.OpenRouter._private_http', return_value={'fixture': True}) as send:
            self.assertEqual(remote_http(payload, key='DUMMY_KEY'), {'fixture': True})
        self.assertEqual(send.call_args.args[0]['payload']['max_tokens'], 16384)


if __name__ == '__main__':
    unittest.main()
