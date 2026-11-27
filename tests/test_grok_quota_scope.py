import unittest
from bench.grok_cli import GrokCliModel


class QuotaScope(unittest.TestCase):
    def test_transport_error_metadata_never_becomes_quota(self):
        for metadata in ({'cwd': '/run/1795597402/cell-005'},
                         {'session_id': '429', 'request_id': '402'},
                         {'error': {'cwd': '/run/402'}, 'elapsed_ms': 429}):
            event = {'type': 'error', 'message': 'reqwest error decoding response body', **metadata}
            self.assertFalse(GrokCliModel._quota(event))

    def test_true_status_and_subscription_warnings_still_pause(self):
        payloads = [
            {'type': 'error', 'message': 'HTTP 402 Payment Required'},
            {'type': 'error', 'error': {'status_code': 429}},
            {'type': 'error', 'message': 'RESOURCE_EXHAUSTED quota warning'},
            {'type': 'error', 'message': 'insufficient balance'},
            {'type': 'quota_warning'}, {'type': 'rate_limit_event'},
        ]
        for event in payloads:
            with self.subTest(event=event):
                self.assertTrue(GrokCliModel._quota(event))

    def test_large_identifiers_in_error_messages_are_not_http_status(self):
        self.assertFalse(GrokCliModel._quota({'type': 'error', 'message': 'request 1795597402 failed'}))

    def test_normal_model_content_does_not_pause(self):
        self.assertFalse(GrokCliModel._quota({'type': 'assistant', 'message': '402 payment required'}))
