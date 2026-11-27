"""Host wallet with a remote, secret-bound HTTPS referee.

Only the trusted Modal function receives a real key. The host's OpenRouter
object uses a non-secret marker and the existing reservation/accounting code.
No generation or Modal creation happens on import.
"""
from __future__ import annotations

import copy
import time
from decimal import Decimal

from .budget import BudgetHold
from .openrouter import OpenRouter, ProviderHTTPError, assert_offline_payload

REMOTE_MARKER = 'key-held-only-by-modal-referee'


class ModalOpenRouter(OpenRouter):
    def __init__(self, *args, remote, pilot_id: str, **kwargs):
        if kwargs.pop('key', None) is not None:
            raise ValueError('host proxy must never receive a real API key')
        super().__init__(*args, key=REMOTE_MARKER, **kwargs)
        self.remote = remote
        self.pilot_id = pilot_id

    def _private_http(self, request: dict, seconds: float) -> dict:
        request = copy.deepcopy(request)
        if request.pop('key', None) != REMOTE_MARKER:
            raise BudgetHold('remote marker mismatch; no host-key forwarding')
        # The same guard reserves before OpenRouter calls this method.
        # Numeric key preflight is read-only and has no generation payload.
        started=time.monotonic()
        call=self.remote.spawn({'infra_v6pilot_go_reference':'Jack22:29+22:36PT Nov11',
                                'pilot_id':self.pilot_id,'request':request,'seconds':min(900,max(.1,seconds))})
        try:return call.get(timeout=max(.01,seconds-(time.monotonic()-started)))
        except TimeoutError:
            call.cancel(terminate_containers=request.get('operation')!='key')
            raise TimeoutError('remote referee deadline; generation cost remains reserved') from None


def remote_http(payload: dict, *, key: str) -> dict:
    """Called only inside the Modal referee; never returns/logs headers or key."""
    request = copy.deepcopy(payload['request'])
    if 'key' in request or not payload.get('pilot_id'):
        raise BudgetHold('untrusted credential field or absent pilot identity')
    operation = request.get('operation')
    if operation == 'qualify':
        # Positive isolation evidence while this actual referee holds its
        # mounted secret in memory. The Python sandbox receives only public
        # observation plus the standard probe, no key/env/argv or host mounts.
        import json
        import modal
        from .modal_tool import ModalPython, qualify
        tools = modal.App.lookup(request['tools_app_name'], create_if_missing=True)
        backend = ModalPython(modal.Sandbox, tools, modal.Image.from_id(request['worker_image_id']))
        result = qualify(backend, request['observation'])
        return {'isolation':json.loads(result['stdout']), 'tools_app_id':tools.app_id,
                'worker_image_id':request['worker_image_id'], 'key_visible_to_tool':False}
    if operation not in (None, 'key'):
        raise BudgetHold('pilot proxy permits numeric key GET or registered chat only')
    if operation is None:
        outgoing = request['payload']
        assert_offline_payload(outgoing)
        if outgoing.get('model') not in ('openai/gpt-6.1-sol', 'qwen/qwen3.8-flash'):
            raise BudgetHold('model outside the approved pilot roster')
        if outgoing.get('max_tokens', 0) not in (6144, 12288, 16384):
            raise BudgetHold('reply ceiling outside preregistration')
    request['key'] = key
    request['timeout'] = min(1190, float(payload['seconds']))
    transport = OpenRouter('metadata-only', {}, Decimal(0), key=key)
    try:return transport._private_http(request, request['timeout'])
    except ProviderHTTPError as exc:
        # Cross the RPC boundary as sanitized data, not a custom exception
        # whose pickle constructor could lose the A2 classification/receipt.
        return {'transport_error':{'status':exc.status,'generation_id':exc.generation_id,
                'generation_present':exc.has_generation,'pre_generation':exc.pre_generation,
                'retry_after':exc.retry_after,'diagnostic':exc.diagnostic}}
