"""Host-only Gemini Neon subscription transport through one agy process per own turn.

No API key, remote agent, Modal login or exported credentials. MCP rendezvous
reuses claude_mcp.py: the CLI never executes benchmark tools itself. Local
settings are invocation-only; no shared agy configuration is edited. AI-credit
spill is disabled. Each invocation trusts only its exact own scratch cwd; no
ancestor/wildcard trust or global trust edit is used. The bench system text is placed verbatim in the selected
custom-agent body; user text/blocks are passed unchanged over stream-json.

IMPORTANT: candidate, not a qualified equivalent transport. agy adds its own
identity/environment/personal instruction residue, and built-in definitions can
remain visible. The configured PreToolUse program returns a hard deny for
non-bench calls under AGY's documented pre-execution contract. Runtime binding
still requires independent proof; ignoring a completed built-in call would not
establish isolation.
Startup requires a reviewed runtime qualification bound to the exact CLI and
adapter/fence bytes, schemas and normalized configuration templates. Every new
root verifies those templates and runs the documented hook deny/allow contract
locally before sending a user/game prompt. Qualification records runtime /hooks
registration and /mcp discovery; actual model-initiated denial remains untested.
Missing or changed qualification refuses startup. The public step stream does not prove upstream
generation boundaries, internal retry absence or an enforceable max_tokens cap.
No scored lane is admitted until those independent gates are satisfied. The
installed init catalog may be a built-in catalog rather than complete MCP
discovery: absence there proves this adapter's readiness check failed, not that
MCP is unavailable in AGY. No runtime PreToolUse proof is inferred from mocks.
No text-JSON-to-tool conversion, automatic model re-ask or permission bypass.
Failures retain result.error plus stderr verbatim except credential/personal
redactions, in owner-only local files. No raw credential-bearing log is saved;
stderr is buffered until close to prevent pipe-boundary redaction leaks.
Official references: antigravity.google/docs/cli/headless and /docs/mcp/.
"""
from __future__ import annotations
from .setup_clock import begin_call as setup_begin, setup_phase, deadline as setup_deadline
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from bench.agy_fence import UNAVAILABLE_REASON, UNAVAILABLE_TOOLS
import time

from .claude_code import ClaudeCodeModel
from .subscription import SubscriptionPause

CLI = (str(Path.home()/'.local/bin/agy'),)
SERVER = 'bench'
PREFIX = 'mcp_' + SERVER + '_'
MODEL = 'gemini-4-neon'
MCP_SERVER = Path(__file__).with_name('claude_mcp.py')
FENCE = Path(__file__).with_name('agy_fence.py')
SECRET_ENV = ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'OPENROUTER_API_KEY',
              'ANTHROPIC_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS', 'AGY_ADC_AUTH')
PROXY_ENV = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy')


def redact_diagnostic(text: str) -> str:
    """Keep diagnostic wording/lines, replacing credential and personal spans.

    Never load login stores to obtain redaction values. Apply to the complete
    stderr capture, so an email or token split across pipe reads cannot leak.
    These are private diagnostics, not publication-approved transcripts.
    """
    text = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----',
                  '[REDACTED PRIVATE KEY]', text, flags=re.S)
    # Keep a diagnostic following an auth value on the same line. Cookie
    # headers contain arbitrary semicolon-separated secrets, so redact to EOL.
    text = re.sub(r'(?im)([\"\']?(?:authorization|proxy-authorization)[\"\']?\s*[:=]\s*)'
                  r'(?:\"(?:\\.|[^\"\\])*\"|\'(?:\\.|[^\'\\])*\'|(?:Bearer|Basic)\s+[^\s,;]+|[^\s,;}]+)',
                  r'\1[REDACTED]', text)
    text = re.sub(r'(?im)([\"\']?(?:cookie|set-cookie)[\"\']?\s*[:=]\s*)[^\r\n]+',
                  r'\1[REDACTED]', text)
    text = re.sub(r'(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/%=-]+',
                  '[REDACTED AUTH]', text)
    text = re.sub(r'(?i)([\"\']?(?:[\w-]*(?:token|secret|password|api[_-]?key)|'
                  r'email|account(?:[_-]?(?:id|name))?|user(?:[_-]?(?:id|name))?|'
                  r'(?:full|display|given|family)[_-]?name|phone|address)[\"\']?\s*[:=]\s*)'
                  r'(?:\"(?:\\.|[^\"\\])*\"|\'(?:\\.|[^\'\\])*\'|[^\s,;}]+)',
                  r'\1[REDACTED]', text)
    text = re.sub(r'(?i)\b(?:sk-(?:or-|ant-)?[A-Za-z0-9_-]+|AIza[A-Za-z0-9_-]{20,}|'
                  r'ya29\.[A-Za-z0-9._-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b',
                  '[REDACTED TOKEN]', text)
    text = re.sub(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+',
                  '[REDACTED EMAIL]', text)
    text = re.sub(r'(?i)(https?://)[^\s/<>]+@', r'\1[REDACTED]@', text)
    text = re.sub(r'(https?://[^\s?<>]+)\?[^\s<>]+', r'\1?[REDACTED QUERY]', text)
    text = re.sub(r'(?i)(?:/User[s]/|/home/|[A-Z]:\\Users\\)[^/\\\s\"\']+',
                  '[REDACTED HOME]', text)
    text = re.sub(r'(?im)((?:signed|logged)\s+in\s+as\s+)[^\r\n]+',
                  r'\1[REDACTED ACCOUNT]', text)
    return text


def redact_diagnostic_value(value: object) -> object:
    """Redact JSON values before serialization, preserving the error structure."""
    if isinstance(value, dict):
        sensitive = r'(?:[\w-]*(?:token|secret|password|api[_-]?key)|authorization|proxy-authorization|cookie|set-cookie|email|account(?:[_-]?(?:id|name))?|user(?:[_-]?(?:id|name))?|(?:full|display|given|family)[_-]?name|phone|address)'
        return {key: '[REDACTED]' if re.fullmatch(sensitive, key, re.I)
                else redact_diagnostic_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_diagnostic_value(item) for item in value]
    return redact_diagnostic(value) if isinstance(value, str) else value


def write_private_diagnostic(path: Path, text: str | dict, *, append: bool = False) -> None:
    """Only the redacted form ever reaches disk; preserve all other wording."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        os.fchmod(stream.fileno(), 0o600)
        clean = (json.dumps(redact_diagnostic_value(text), ensure_ascii=False)+'\n'
                 if isinstance(text, dict) else redact_diagnostic(text))
        stream.write(clean)


def sanitized_error_metadata(event: dict) -> dict:
    """Retain diagnostic categories/codes, never arbitrary upstream error text.

    Errors can echo prompts, headers or credentials. The message below is from
    fixed vocabulary; raw text is used only in memory for classification/hash.
    """
    result = event.get('result') if isinstance(event.get('result'), dict) else {}
    error = event.get('warning') or event.get('error') or result.get('error') or ''
    raw = json.dumps(error, sort_keys=True, default=lambda _: '<non-json>').encode()
    text = raw.decode().lower()
    categories = [
        ('QUOTA_OR_RATE_LIMIT', r'quota|resource_exhausted|rate.limit|\b429\b', 'CLI reported a quota or rate-limit condition.'),
        ('AUTHENTICATION', r'authentication|required login|not signed in|unauthenticated|unauthorized|\b401\b', 'CLI reported an authentication condition.'),
        ('STREAM_INPUT', r'invalid json|malformed.*(?:input|message)|unsupported.*(?:event|block)|missing.*event|block type|stream input', 'CLI reported invalid or unsupported stream input.'),
        ('LOCAL_COMMAND', r'answered by the cli|unavailable with --input-format', 'CLI rejected a local command in the streaming session.'),
        ('MODEL_SELECTION', r'(?:unknown|invalid|unavailable|not found).*model|model.*(?:unknown|not found|not available|unsupported)', 'CLI reported a model-selection condition.'),
        ('PERMISSION_OR_HOOK', r'permission.denied|hard.block|hook.*(?:fail|deny|block)|\b403\b', 'CLI reported a permission or hook condition.'),
        ('CUSTOMIZATION', r'agent.*(?:not found|invalid|unknown)|(?:invalid|unsupported).*schema', 'CLI reported an agent or schema configuration condition.'),
        ('UPSTREAM', r'internal|unavailable|failed.precondition|request.*(?:error|fail)|\b50[0234]\b', 'CLI reported an upstream request condition.'),
    ]
    category, message = 'UNCLASSIFIED', 'CLI error text withheld; no recognized diagnostic category.'
    for name, pattern, safe_message in categories:
        if re.search(pattern, text):
            category, message = name, safe_message
            break
    known_codes = {'CANCELLED', 'UNKNOWN', 'INVALID_ARGUMENT', 'DEADLINE_EXCEEDED', 'NOT_FOUND',
                   'ALREADY_EXISTS', 'PERMISSION_DENIED', 'RESOURCE_EXHAUSTED', 'FAILED_PRECONDITION',
                   'ABORTED', 'OUT_OF_RANGE', 'UNIMPLEMENTED', 'INTERNAL', 'UNAVAILABLE', 'DATA_LOSS',
                   'UNAUTHENTICATED'}
    candidate = error.get('code') if isinstance(error, dict) else None
    if candidate is None:
        candidate = result.get('code', event.get('code'))
    code = candidate if ((type(candidate) is int and (0 <= candidate <= 16 or 100 <= candidate <= 599))
                         or (isinstance(candidate, str) and candidate in known_codes)) else None
    status = result.get('status')
    safe_status = status if status in ('SUCCESS', 'ERROR', 'CANCELLED', 'TIMEOUT', 'MAX_TURNS_EXCEEDED') else '<unrecognized>'
    return {'status': safe_status, 'code': code, 'category': category, 'message': message,
            'error_bytes': len(raw), 'error_sha256': hashlib.sha256(raw).hexdigest(),
            'raw_error_text_retained': False}


class AgyTransportNotReady(SubscriptionPause):
    """An observable transport mismatch; no model failure or attempt burned."""


class AgyCliModel(ClaudeCodeModel):
    def __init__(self, model_id=MODEL, *, cli=CLI, scratch=None, effort='medium',
                 runtime_qualification=None, **kwargs):
        if model_id != MODEL or effort != 'medium':
            raise ValueError('explicit Neon model and frozen medium effort required')
        super().__init__(model_id, cli=cli, scratch=scratch, effort=effort, **kwargs)
        self.cache_policy.provider_slug = 'agy-subscription'
        self.cache_policy.provider_name = 'Google AI Pro via local agy'
        self.runtime_qualification = Path(runtime_qualification) if runtime_qualification else None
        self.transport_events = []
        self.turn_usage = {}
        self._usage_steps = {}
        self._last_reply_agent_step = -1
        self._reported_usage = {}
        self._stream_text = ''
        self._init = None
        self._sent_prompt = False
        self._stderr_bytes = 0
        self._stderr_tail = b''
        self._stderr_capture = bytearray()
        self._fence_seen_rows = 0
        self._unavailable_tool_calls = 0
        self._reported_unavailable_calls = 0
        self._native_catalog_verified = False
        self._conversation_id = None

    def close(self):
        process = getattr(self, '_proc', None)
        stdin = getattr(process, 'stdin', None)
        stderr = getattr(getattr(self, '_proc', None), 'stderr', None)
        try:
            self._drain_stderr()
            if process is not None and process.poll() is not None:
                process.wait()
                self._proc = None
            try:
                super().close()
            except PermissionError:
                if process is None or process.poll() is None:
                    raise
                process.wait()
                self._proc = None
                super().close()
        finally:
            stdout = getattr(process, 'stdout', None)
            if stdout is not None and not stdout.closed:
                stdout.close()
            if stderr is not None and not stderr.closed:
                self._drain_stderr(stderr)
                stderr.close()
            if stdin is not None and not stdin.closed:
                try: stdin.close()
                except (BrokenPipeError, OSError): pass
            if self._root is not None and self._stderr_capture:
                write_private_diagnostic(self._root/'stderr-redacted.log',
                    self._stderr_capture.decode('utf-8', errors='backslashreplace'))
                self._stderr_capture.clear()
                self._stderr_tail = b''

    def _settings(self):
        # These are validated CLI settings, not guessed hidden flags. The
        # init gate below checks actual exposure before any game input is sent.
        return {'useG1Credits': False, 'disableSlashCommands': True,
                'toolPermission': 'request-review', 'agentMode': '',
                'allowNonWorkspaceAccess': False,
                'trustedWorkspaces': [str((self._root/'cwd').resolve())],
                'permissions': {'allow': ['mcp('+SERVER+'/'+name+')' for name in sorted(self._spec_names)],
                                'ask': [], 'deny': [action+'(*)' for action in
                                    ['command', 'read_file', 'write_file',
                                     'read_url', 'execute_url', 'download_url']]}}

    def _prepare(self, messages, tools):
        self.close()
        user = messages[1].get('content') if len(messages) == 2 else None
        blocks = isinstance(user, list) and all(isinstance(b, dict) and
            b.get('type') == 'text' and isinstance(b.get('text'), str) and
            set(b) <= {'type', 'text'} for b in user)
        if ([m.get('role') for m in messages] != ['system', 'user'] or
                not isinstance(messages[0].get('content'), str) or
                not (isinstance(user, str) or blocks)):
            raise ValueError('agy starts from exactly system/user text')
        self._root = Path(tempfile.mkdtemp(prefix='turn-', dir=self.scratch))
        self._seq = 0
        self._stream_text = ''
        self._usage_steps = {}
        self._last_reply_agent_step = -1
        self._reported_usage = {}
        self.turn_usage = {}
        self._native_catalog_verified = False
        self._conversation_id = None
        self._init = None
        self._sent_prompt = False
        self._stderr_bytes = 0
        self._stderr_tail = b''
        self._stderr_capture = bytearray()
        self._fence_seen_rows = 0
        self._unavailable_tool_calls = 0
        self._reported_unavailable_calls = 0
        specs = [{'name': t['function']['name'],
                  'description': t['function'].get('description', ''),
                  'parameters': t['function'].get('parameters')} for t in tools]
        self._spec_names = {s['name'] for s in specs}
        (self._root/'spec.json').write_text(json.dumps({
            'tools': specs, 'harness_pid': os.getpid(), 'wait_seconds': 3600}))
        (self._root/'system.txt').write_text(messages[0]['content'])
        work = self._root/'cwd'
        agents = work/'.agents/agents'
        agents.mkdir(parents=True)
        # This CLI resolves tools: entries through its static component registry.
        # MCP tools belong to the server-level entry instead. The custom agent
        # keeps the live model-facing prefix mcp_bench_, as captured in its
        # native generation metadata. The custom-agent cache has another namespace.
        server = {'name': 'bench', 'command': sys.executable,
                  'args': ['-I', '-B', str(MCP_SERVER), str(self._root)],
                  'enabledTools': sorted(self._spec_names),
                  'tools': {spec['name']: {'eager': True} for spec in specs}}
        header = ('---\nname: bench-neon\ndescription: Frozen Polytopia tools only\n'
                  'mainAgent: true\nsubagent: false\nexcludeDefaultComponents: true\nskills: []\nplugins: []\ntools: []\n'
                  'mcpServers: ' + json.dumps([server]) + '\n')
        (agents/'bench-neon.md').write_text(header + '---\n' + messages[0]['content'])
        hook_file = work/'.agents/hooks.json'
        hook_command = ' '.join(shlex.quote(value) for value in
                                [sys.executable, '-I', '-B', str(FENCE), str(self._root), str(hook_file)])
        hook = {'type': 'command', 'command': hook_command, 'timeout': 5}
        hook_file.write_text(json.dumps({'bench-fence': {
            'PreToolUse': [{'matcher': '*', 'hooks': [hook]}]}}))
        settings = self._root/'settings.json'
        settings.write_text(json.dumps(self._settings()))
        command = [*self.cli, '-p', '', '--input-format', 'stream-json',
            '--output-format', 'stream-json', '--model', self.model,
            '--effort', self.reasoning_effort, '--agent', 'bench-neon',
            '--disable-slash-commands', '--settings', str(settings), '--log-file', os.devnull]
        env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV+PROXY_ENV
               and not k.startswith(('AGY_LLM_GATEWAY_', 'ANTHROPIC_', 'CLAUDE_'))}
        # Credentials remain in agy's normal on-machine login store; never read
        # them here, change HOME, or copy the store into this scratch directory.
        env['BENCH_AGY_ROOT'] = str(self._root)
        self._proc = subprocess.Popen(command, cwd=work, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)
        (self._root/'argv.json').write_text(json.dumps(command))
        return user

    def _drain_stderr(self, stream=None):
        stream = stream or getattr(getattr(self, '_proc', None), 'stderr', None)
        quota = False
        if stream is None or stream.closed or self._root is None:
            return quota
        while select.select([stream], [], [], 0)[0]:
            data = os.read(stream.fileno(), 65536)
            if not data:
                break
            lower = self._stderr_tail + data.lower()
            flagged = any(text in lower for text in (b'resource_exhausted', b'429', b'quota warning', b'quota exceeded'))
            quota |= flagged
            self._stderr_tail = lower[-128:]
            self._stderr_bytes += len(data)
            self._stderr_capture.extend(data)
            # Redacted verbatim stderr is written after close, never a partial
            # token/email fragment. Per-read hashes/classification remain here.
            with (self._root/'stderr-sanitized.jsonl').open('a') as output:
                output.write(json.dumps({'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                                         'quota_marker': flagged})+'\n')
        return quota

    def _check_stderr(self):
        if self._drain_stderr():
            generated = self._sent_prompt
            self.close()
            raise SubscriptionPause('agy stderr quota warning; bench yields immediately', generated=generated)

    def _observe_fence(self) -> None:
        audit = self._root/'fence-audit.jsonl'
        rows = [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
        fresh = rows[self._fence_seen_rows:]
        self._fence_seen_rows = len(rows)
        for row in fresh:
            if row.get('decision') != 'deny':
                continue
            if row.get('tool') in UNAVAILABLE_TOOLS and row.get('reason') == UNAVAILABLE_REASON:
                # The native hook returns this refusal to the model. Nothing
                # executes and no common-lane forfeit is produced.
                self._unavailable_tool_calls += 1
                record = {'tool': row['tool'], 'reason': UNAVAILABLE_REASON,
                          'count': self._unavailable_tool_calls, 'model_forfeit': False}
                with (self._root/'unavailable-builtins.jsonl').open('a') as output:
                    output.write(json.dumps(record)+'\n')
                continue
            self.close()
            raise AgyTransportNotReady('agy native pre-tool fence refused ' + row.get('tool', '<unknown>') + ': ' + row.get('reason', 'execution denied'))

    def _next(self, deadline):
        while True:
            if callable(getattr(self, 'on_transport_wait', None)):
                self.on_transport_wait()
            if self._sent_prompt:
                self._observe_fence()
            self._check_stderr()
            if '\n' in self._buffer:
                line, self._buffer = self._buffer.split('\n', 1)
                if not line.strip():
                    continue
                try:
                    return json.loads(line)
                except ValueError:
                    self.close()
                    raise AgyTransportNotReady('agy emitted non-JSON transport output')
            if time.monotonic() >= deadline:
                self.close()
                raise TimeoutError('agy reply deadline')
            if self._proc is None or self._proc.poll() is not None:
                self.close()
                raise AgyTransportNotReady('agy exited before a complete response')
            ready, _, _ = select.select([self._proc.stdout], [], [], min(.05, deadline-time.monotonic()))
            if not ready:
                return None
            chunk = os.read(self._proc.stdout.fileno(), 65536).decode()
            if not chunk:
                self.close()
                raise AgyTransportNotReady('agy stream disconnected')
            self._buffer += chunk

    def runtime_binding(self):
        """Bind a reviewed runtime observation to exact source and templates.

        Scratch root paths are canonicalized. The variable agent body must equal
        system.txt byte for byte before a placeholder replaces it; schemas,
        model, permission rules, hook command and agent frontmatter stay exact.
        No observation is manufactured by this method.
        """
        def sha(data):
            return hashlib.sha256(data).hexdigest()
        def normalized(path):
            text = path.read_text()
            if path.name == 'bench-neon.md':
                header, separator, body = text.partition('\n---\n')
                if not separator or body != (self._root/'system.txt').read_text():
                    raise ValueError('AGY custom-agent system text differs from exact input.')
                text = header+separator+'<BENCH_SYSTEM_TEXT_EXACT_COPY>'
            return sha(text.replace(str(self._root), '<BENCH_ROOT>').encode())
        customizations = self._root/'cwd/.agents'
        paths = list(customizations.rglob('*'))
        if any(path.is_symlink() for path in paths):
            raise ValueError('Symlinked AGY customizations are not qualified.')
        templates = ['settings.json']+sorted(str(path.relative_to(self._root))
                                             for path in paths if path.is_file())
        spec = json.loads((self._root/'spec.json').read_bytes())
        global_mcp = Path.home()/'.gemini/config/mcp_config.json'
        return {'version': 1, 'cli': list(self.cli),
                'cli_sha256': sha(Path(self.cli[0]).resolve().read_bytes()),
                'global_mcp_sha256': sha(global_mcp.read_bytes()) if global_mcp.exists() else None,
                'adapter_sha256': sha(Path(__file__).read_bytes()),
                'fence_sha256': sha(FENCE.read_bytes()),
                'mcp_server_sha256': sha(MCP_SERVER.read_bytes()),
                'schemas_sha256': sha(json.dumps(spec['tools'], sort_keys=True).encode()),
                'templates': {name: normalized(self._root/name) for name in templates}}

    def _check_runtime_qualification(self):
        settings = json.loads((self._root/'settings.json').read_bytes())
        if settings.get('trustedWorkspaces') != [str((self._root/'cwd').resolve())]:
            return False
        proof = json.loads(self.runtime_qualification.read_bytes()) if self.runtime_qualification else {}
        required = ('runtime_hook_registered', 'runtime_nine_schemas_exact',
                    'documented_deny_prevents_execution', 'reviewed_for_zero_call_gate')
        if proof.get('binding') != self.runtime_binding() or not all(proof.get(k) is True for k in required):
            return False
        evidence = proof.get('evidence') or []
        if not evidence or not all(hashlib.sha256(Path(item['path']).read_bytes()).hexdigest() == item['sha256']
                                   for item in evidence):
            return False
        command = json.loads((self._root/'cwd/.agents/hooks.json').read_bytes())['bench-fence']['PreToolUse'][0]['hooks'][0]['command']
        controls = []
        for name, expected in [('run_command', 'deny'), (PREFIX+sorted(self._spec_names)[0], 'allow')]:
            arguments = {'CommandLine': 'echo BENCH_FENCE_MUST_DENY'} if name == 'run_command' else {}
            payload = {'hookEventName': 'PreToolUse', 'toolCall': {'name': name, 'args': arguments}}
            result = subprocess.run(shlex.split(command), input=json.dumps(payload),
                                    text=True, capture_output=True, timeout=5, check=True)
            controls.append({'tool': name, 'exit_code': result.returncode,
                             'decision': json.loads(result.stdout).get('decision'), 'expected': expected})
        valid = all(item['decision'] == item['expected'] for item in controls)
        query = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        schemas = subprocess.run([sys.executable, '-I', '-B', str(MCP_SERVER), str(self._root)],
                                 input=json.dumps(query)+'\n', text=True, capture_output=True,
                                 timeout=5, check=True)
        actual = json.loads(schemas.stdout)['result']['tools']
        spec = json.loads((self._root/'spec.json').read_bytes())
        expected = [{'name': item['name'], 'description': item.get('description', ''),
                     'inputSchema': item.get('parameters') or {'type': 'object'}} for item in spec['tools']]
        schemas_exact = actual == expected
        valid = valid and schemas_exact
        (self._root/'runtime-controls.json').write_text(json.dumps({'controls': controls,
            'mcp_schemas_exact': schemas_exact, 'mcp_schema_count': len(actual),
            'invocation_trust_exact_own_cwd': True,
            'valid': valid, 'scope': 'Direct documented hook contract; no tool executed; model-initiated denial untested.'}))
        audit = self._root/'fence-audit.jsonl'
        self._fence_seen_rows = len(audit.read_text().splitlines()) if audit.exists() else 0
        return valid

    def _check_init(self, event):
        init = event.get('init') or {}
        actual = set(init.get('tools') or [])
        expected = {PREFIX+n for n in self._spec_names}
        record = {'type': 'agy_init', 'model': init.get('model'),
                  'agent': init.get('agent'), 'tools': sorted(actual),
                  'expected_tools': sorted(expected), 'prompt_sent': False}
        self.transport_events.append(record)
        (self._root/'init-readback.json').write_text(json.dumps(record, indent=2))
        try:
            valid_fence = self._check_runtime_qualification()
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            valid_fence = False
        record['builtin_definitions_visible'] = sorted(actual-expected)
        record['bound_runtime_qualification'] = valid_fence
        record['init_tools_scope'] = 'Installed built-in catalog; MCP schemas verified by bound runtime qualification.'
        (self._root/'init-readback.json').write_text(json.dumps(record, indent=2))
        if init.get('model') != self.model or not valid_fence:
            self.close()
            raise AgyTransportNotReady('agy init differs: missing bench MCP or verified pre-tool fence; game prompt NOT sent')
        self._init = init

    @staticmethod
    def _protobuf_fields(data):
        def varint(index):
            number = 0
            for shift in range(0, 70, 7):
                if index >= len(data):
                    raise ValueError('Truncated native catalog record')
                byte = data[index]; index += 1
                number |= (byte & 127) << shift
                if byte < 128:
                    return number, index
            raise ValueError('Invalid native catalog varint')
        result = []; index = 0
        while index < len(data):
            tag, index = varint(index); field, wire = tag >> 3, tag & 7
            if not field:
                raise ValueError('Invalid native catalog field')
            if wire == 0:
                value, index = varint(index)
            elif wire in (1, 5):
                length = 8 if wire == 1 else 4
                value = data[index:index+length]; index += length
            elif wire == 2:
                length, index = varint(index)
                value = data[index:index+length]; index += length
            else:
                raise ValueError('Unsupported native catalog wire type')
            if index > len(data):
                raise ValueError('Truncated native catalog field')
            result.append((field, wire, value))
        return result

    def _native_catalog_names(self, data):
        requests = [value for field, wire, value in self._protobuf_fields(data)
                    if field == 1 and wire == 2]
        if len(requests) != 1:
            raise ValueError('Native generation has no unique request')
        definitions = [value for field, wire, value in self._protobuf_fields(requests[0])
                       if field == 8 and wire == 2]
        names = []
        for definition in definitions:
            values = [value for field, wire, value in self._protobuf_fields(definition)
                      if field == 1 and wire == 2]
            if len(values) != 1:
                raise ValueError('Native tool has no unique name')
            names.append(values[0].decode('utf-8'))
        return names

    def _verify_native_catalog(self):
        if self._native_catalog_verified:
            return
        cid = self._conversation_id
        if not isinstance(cid, str) or not re.fullmatch(r'[0-9a-f-]{36}', cid):
            raise AgyTransportNotReady('agy native catalog conversation identity is unavailable')
        path = Path.home()/'.gemini/antigravity-cli/conversations'/(cid+'.db')
        # This is our CLI's generation metadata, never a login store or wallet.
        # Live native databases use WAL. Immutable mode would skip committed WAL
        # rows and falsely report an empty catalog. Read-only mode sees them.
        with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True) as database:
            database.execute('PRAGMA query_only=ON')
            rows = database.execute('SELECT idx,data FROM gen_metadata').fetchall()
        expected = sorted(PREFIX+name for name in self._spec_names)
        observed = []
        metadata_only = []
        for index, data in rows:
            requests = [value for field, wire, value in self._protobuf_fields(data)
                        if field == 1 and wire == 2]
            if len(requests) != 1:
                raise AgyTransportNotReady('agy native generation request is ambiguous')
            fields = self._protobuf_fields(requests[0])
            names = self._native_catalog_names(data)
            # The CLI can retain a metadata-only row containing model/usage
            # fields but no system, message, or tool declaration. It is not a
            # model-facing catalog. A real request missing tools still fails.
            has_prompt = any(field in (1, 2, 16) and wire == 2
                             for field, wire, value in fields)
            if not names and not has_prompt:
                metadata_only.append(index)
                continue
            observed.append({'index': index, 'tools': names})
        expected_set = set(expected)
        valid = bool(observed) and all(
            len(row['tools']) == len(set(row['tools']))
            and expected_set <= set(row['tools'])
            and set(row['tools']) <= expected_set | UNAVAILABLE_TOOLS
            for row in observed)
        write_private_diagnostic(self._root/'native-model-catalog.json', {
            'conversation_id': cid, 'source': 'own CLI native gen_metadata request field 1, declarations field 8',
            'expected_benchmark_tools': expected, 'observed': observed,
            'metadata_only_rows_without_prompt_or_tools': metadata_only,
            'permitted_unavailable_builtins': sorted(UNAVAILABLE_TOOLS), 'catalog_admitted': valid})
        if not valid:
            raise AgyTransportNotReady('agy native catalog differs from nine benchmark tools and the three permitted unavailable built-ins')
        self._native_catalog_verified = True

    def _start(self, messages, tools, max_tokens):
        raise RuntimeError('use __call__: agy initialization must fit the same turn deadline')

    def __call__(self, messages, tools, max_tokens, seconds):
        if type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError('positive integer completion-token bound required')
        self._max_tokens = max_tokens
        if getattr(self, 'before_request', None):
            self.before_request()
        setup_begin(self)
        deadline = time.monotonic()+seconds
        if self._continues(messages):
            self._deliver_tool_results(messages, deadline)
        else:
            with setup_phase(self, 'CLI initialization and verified catalog before game prompt'):
                user = self._prepare(messages, tools)
                while self._init is None:
                    event = self._next(setup_deadline(self,deadline))
                    if event is None:
                        continue
                    self._quota_or_error(event)
                    if event.get('event') == 'init':
                        self._conversation_id = event.get('conversation_id')
                        self._check_init(event)
            # Only now can any model request occur. No credentials/API payload.
            self._proc.stdin.write(json.dumps({'event': 'user', 'message': {'content': user}})+'\n')
            self._proc.stdin.flush()
            self._sent_prompt = True
        reply = self._read_reply(setup_deadline(self,deadline))
        message = reply['choices'][0]['message']
        calls = message.get('tool_calls') or []
        if calls:
            self._conversation = copy.deepcopy(messages)+[message]
            self._outstanding = [c['id'] for c in calls]
        else:
            self.close()
        return reply

    def _deliver_tool_results(self, messages, deadline):
        calls = {c['id']: c for c in self._conversation[-1]['tool_calls']}
        for message in messages[len(self._conversation):]:
            pending = self._root/'pending'/f'{self._seq}.json'
            issued = json.loads(pending.read_text())
            call = calls[message['tool_call_id']]
            if issued != {'name': call['function']['name'], 'arguments': json.loads(call['function']['arguments'])}:
                self.close()
                raise AgyTransportNotReady('agy MCP tool order differs from frozen session')
            done = self._root/'done'/f'{self._seq}.json'
            done.parent.mkdir(exist_ok=True)
            tmp = done.with_suffix('.tmp')
            tmp.write_text(json.dumps({'text': message['content']}))
            os.replace(tmp, done)
            self._seq += 1

    def _quota_or_error(self, event):
        kind = event.get('event')
        result = event.get('result') or {}
        warning = event.get('warning') or event.get('error') or result.get('error') or ''
        failed = kind == 'result' and result.get('status') != 'SUCCESS'
        if failed or warning or kind in ('warning', 'quota', 'rate_limit'):
            record = {'type': 'agy_error', 'event_kind': kind if kind in
                      ('result', 'warning', 'quota', 'rate_limit', 'error') else '<other>',
                      'prompt_sent': self._sent_prompt, **sanitized_error_metadata(event)}
            self.transport_events.append(record)
            if self._root is not None:
                with (self._root/'errors-sanitized.jsonl').open('a') as stream:
                    stream.write(json.dumps(record)+'\n')
                # Preserve the upstream error value, not just our classification.
                # JSON escaping preserves the exact string value and multiline
                # stack trace; personal/credential spans alone are replaced.
                write_private_diagnostic(self._root/'result-error-redacted.jsonl',
                    {'event_kind': kind, 'status': result.get('status'),
                     'result_error': result.get('error'),
                     'event_error': event.get('error'),
                     'warning': event.get('warning')}, append=True)
        if kind in ('warning', 'quota', 'rate_limit') or any(
                text in str(warning).lower() for text in ('429', 'resource_exhausted', 'quota')):
            self.close()
            raise SubscriptionPause('agy quota/rate warning; bench yields immediately', generated=self._sent_prompt)
        if failed:
            self.close()
            metadata = sanitized_error_metadata(event)
            raise AgyTransportNotReady('agy error result: '+metadata['status']+' / '+metadata['category']+
                                       '; sanitized error metadata retained; no automatic retry')

    def _usage_refusal(self, reason):
        self.close()
        raise AgyTransportNotReady('agy token usage unproven: '+reason,
                                   generated=self._sent_prompt)

    def _validated_usage(self, raw):
        # The public stream reports output INCLUDING thinking. Thinking is a
        # detail, never an additional completion-token charge.
        if not isinstance(raw, dict) or not {'input_tokens', 'output_tokens'} <= raw.keys():
            self._usage_refusal('missing input/output counters')
        keys = ('input_tokens', 'output_tokens', 'thinking_tokens',
                'cache_read_tokens', 'total_tokens')
        values = {key: raw[key] for key in keys if key in raw}
        if any(type(value) is not int or value < 0 for value in values.values()):
            self._usage_refusal('counters must be nonnegative integers')
        values.setdefault('thinking_tokens', 0)
        values.setdefault('cache_read_tokens', 0)
        if values['thinking_tokens'] > values['output_tokens']:
            self._usage_refusal('thinking exceeds inclusive output')
        total = values['input_tokens']+values['output_tokens']
        if 'total_tokens' in values and values['total_tokens'] != total:
            self._usage_refusal('inconsistent total counter')
        values['total_tokens'] = total
        return values

    def _observe_usage(self, step):
        if 'usage' not in step and step.get('step_type') != 'agent_response':
            return
        index = step.get('step_index')
        if type(index) is not int or index < 0:
            self._usage_refusal('missing step index')
        previous = self._usage_steps.get(index)
        raw = step.get('usage')
        values = self._validated_usage(raw) if raw is not None else None
        record = {'usage': values, 'state': step.get('state'),
                  'kind': step.get('step_type')}
        if previous and previous['state'] == 'DONE':
            if record != previous:
                self._usage_refusal('final step counters changed')
            return
        self._usage_steps[index] = record
        # ACTIVE snapshots are provisional: only a DONE with actual counters
        # proves the usage associated with the generated reply.
        totals = {}
        for item in self._usage_steps.values():
            if item['state'] == 'DONE' and item['usage'] is not None:
                for key, value in item['usage'].items():
                    totals[key] = totals.get(key, 0)+value
        self.turn_usage = totals

    def _finalized_agent_step(self):
        agents = [(index, item) for index, item in self._usage_steps.items()
                  if item['kind'] == 'agent_response']
        if not agents:
            return None
        index, item = max(agents, key=lambda pair: pair[0])
        if (index > self._last_reply_agent_step and item['state'] == 'DONE'
                and item['usage'] is not None):
            return index
        return None

    def _reconcile_result_usage(self, result):
        # result.usage is cumulative over this CLI session, not a new delta.
        values = self._validated_usage(result.get('usage'))
        if any(item['state'] != 'DONE' or item['usage'] is None
               for item in self._usage_steps.values()):
            self._usage_refusal('result contains unfinished usage steps')
        if self._usage_steps and values != self.turn_usage:
            self._usage_refusal('result differs from finalized step totals')
        self.turn_usage = values

    def _reply(self, message, finish):
        if not {'input_tokens', 'output_tokens'} <= self.turn_usage.keys():
            self._usage_refusal('no finalized counters for reply')
        delta = {k: v-self._reported_usage.get(k, 0) for k, v in self.turn_usage.items()}
        if any(value < 0 for value in delta.values()):
            self._usage_refusal('cumulative counters decreased')
        bound = getattr(self, '_max_tokens', None)
        if type(bound) is not int or bound <= 0:
            self._usage_refusal('requested completion-token bound missing')
        if delta['output_tokens'] > bound:
            self._usage_refusal('finalized output exceeds requested completion-token bound')
        self._reported_usage = dict(self.turn_usage)
        usage = {'prompt_tokens': delta.get('input_tokens', 0),
                 'completion_tokens': delta.get('output_tokens', 0),
                 'completion_tokens_details': {'reasoning_tokens': delta.get('thinking_tokens', 0)},
                 'cost': '0'}
        unavailable_delta = self._unavailable_tool_calls-self._reported_unavailable_calls
        self._reported_unavailable_calls = self._unavailable_tool_calls
        self.requests += 1
        self.attempts.append({'state': 'success', 'charged_usd': '0', 'reservation_usd': '0',
            'generation_id': None, 'usage': usage, 'transport': 'agy_subscription_candidate',
            'token_counts_observed': True, 'unavailable_builtin_refusals': unavailable_delta})
        return {'id': f'agy-{self._root.name}-{self._seq}', 'provider': 'Google AI Pro (local agy subscription)',
                'model': self.model, 'harness_unavailable_builtin_refusals': unavailable_delta, 'choices': [{'message': message, 'finish_reason': finish}], 'usage': usage}

    def _read_reply(self, deadline):
        pending_deadline = None
        while True:
            bounded_deadline = min(deadline, pending_deadline) if pending_deadline else deadline
            try:
                event = self._next(bounded_deadline)
            except TimeoutError:
                if pending_deadline is not None:
                    self._usage_refusal('MCP call has no finalized generation usage')
                raise
            if event:
                self._quota_or_error(event)
                step = event.get('step_update') or {}
                if step:
                    self._observe_usage(step)
                if step.get('step_type') == 'agent_response':
                    self._stream_text += step.get('text_delta', '')
                if event.get('event') == 'result':
                    self._reconcile_result_usage(event['result'])
                    return self._reply({'role': 'assistant', 'content': (event['result'].get('response') or None)}, 'stop')
            pending = self._root/'pending'/f'{self._seq}.json'
            if pending.exists():
                agent_step = self._finalized_agent_step()
                if agent_step is None:
                    # Do not dispatch a tool with silent zero/estimated tokens.
                    # Some CLI versions finalize only after the MCP result;
                    # those versions refuse rather than deadlock indefinitely.
                    if pending_deadline is None:
                        pending_deadline = min(deadline, time.monotonic()+2.0)
                    if time.monotonic() >= pending_deadline:
                        self._usage_refusal('MCP call has no finalized generation usage')
                    continue
                self._verify_native_catalog()
                issued = json.loads(pending.read_text())
                if issued.get('name') not in self._spec_names:
                    self.close()
                    raise AgyTransportNotReady('unexposed MCP tool; never execute it')
                call = {'id': f'agy-{self._seq}', 'type': 'function', 'function': {
                    'name': issued['name'], 'arguments': json.dumps(issued['arguments'])}}
                text, self._stream_text = self._stream_text, ''
                self._last_reply_agent_step = agent_step
                return self._reply({'role': 'assistant', 'content': text or None, 'tool_calls': [call]}, 'tool_calls')
