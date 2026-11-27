"""Host-only Grok subscription candidate; no model prompt before effective-tool proof.

The CLI keeps the normal host login through a local symlink in a private GROK_HOME;
this module never reads or copies credentials and never runs inside Modal. Each
own turn starts a new private CLI session through its own MCP rendezvous.
The authorized catalog-only setup discovers all nine exact schemas before game input.
The game prompt resumes its catalog-only setup session within that own turn.
Prior own-turn CLI histories are preserved as evidence but never imported.
The benchmark session remains the sole tool executor. Text blocks use --prompt-json,
the exact system text uses --system-prompt-override, and effort is medium.

The explicitly approved shipped-wrapper mode exposes search_tool/use_tool over one
bench MCP. Discovery calls are counted as assistant generations, separately from
actual benchmark tool calls. CLI-injected user guidance and an automatic same-model
title sidecall are disclosed overhead; no 1:1/native-parity claim is made. The title
call is outside main assistant usage events and its subscription quota overhead is
unknown until measured. The main stream's output_tokens includes reasoning in the
Responses projection; its reasoning split is unknown when the CLI omits it. CLI skill
names are explicitly disabled; inherited permission gates are disclosed, not claimed
inactive. A served grok-4.7-build is accepted and recorded separately. Unknown
per-response token accounting refuses instead of treating fallback zeros as free.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import select
import subprocess
import tempfile
import time

from .setup_clock import begin_call as setup_begin, prepare as setup_prepare, deadline as setup_deadline, finish_wait as setup_finish, setup_phase
from .cache_policy import CachePolicy
from .claude_code import ClaudeCodeModel, FINISH, MCP_SERVER, MCP_WAIT_SECONDS
from .subscription import SubscriptionPause
from .grok_diagnostics import write_private_diagnostic

CLI = ('grok',)
PREFIX = 'bench__'
SERVED_MODELS = frozenset(('grok-4.7', 'grok-4.7-build'))
PROXY_NAMES = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy')
SECRET_ENV = ('XAI_API_KEY', 'OPENROUTER_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY',
              'GOOGLE_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS')
DENIED_TOOLS = ','.join(('Agent', 'Task', 'task', 'spawn_subagent', 'run_terminal_cmd',
    'run_terminal_command', 'read_file', 'write', 'search_replace', 'grep', 'list_dir',
    'glob', 'web_search', 'web_fetch', 'search_tool', 'use_tool', 'CallMcpTool',
    'GetMcpTools', 'FetchMcpResource', 'ListMcpResources', 'workflow', 'Execute',
    'UpdateGoal', 'CreateGoal', 'ask_user_question', 'image_gen', 'image_edit',
    'todo_write', 'monitor', 'update_goal', 'enter_plan_mode', 'exit_plan_mode',
    'send_feedback', 'image_to_video', 'reference_to_video'))
NAME = re.compile(r'^[A-Za-z0-9_.:@/-]{1,160}$')


class GrokTransportNotReady(SubscriptionPause):
    """A pre-generation or accounting gate is unproven; never a model loss."""


class GrokCliModel(ClaudeCodeModel):
    def __init__(self, model_id: str = 'grok-4.7', *, shared_budget=None, cli: tuple = CLI,
                 scratch: Path | None = None, effort: str = 'medium', cwd: Path | None = None,
                 login_home: Path = Path.home() / '.grok', wrapper_mode: bool = False):
        if model_id not in ('grok-4.7', 'x-ai/grok-4.7') or effort != 'medium':
            raise ValueError('Grok subscription pins grok-4.7 at medium effort')
        super().__init__('grok-4.7', shared_budget=shared_budget, cli=cli,
                         scratch=scratch, effort=effort, cwd=cwd)
        self.cache_policy = CachePolicy('grok-cli', 'Grok CLI subscription',
                                       model_id=self.model, enforce_qualification=False)
        self.login_home = Path(login_home)
        self.isolation_readbacks = []
        self._grok_env = None
        self._completion_limit = None
        self.wrapper_mode = wrapper_mode
        self.wrapper_discovery_generations = 0
        self._grok_initialized = False
        self._stderr_capture = bytearray()
        self._session_home = None
        self._session_id = None
        self._catalog_ready = False
        self._catalog_bootstrap = False

    def _catalog_history(self) -> tuple[str, list]:
        files = list(self._session_home.glob('sessions/*/*/chat_history.jsonl'))
        if len(files) != 1:
            raise GrokTransportNotReady('Grok persistent catalog session is missing or ambiguous')
        rows = [json.loads(line) for line in files[0].read_text().splitlines()]
        expected = {PREFIX + spec['name']: spec for spec in self._catalog_specs}
        actual = {}
        for row in rows:
            if row.get('type') != 'tool_result':
                continue
            try:
                result = json.loads(row['content'])
            except (KeyError, TypeError, ValueError):
                continue
            if not isinstance(result, dict) or result.get('status') != 'ready':
                continue
            for server in result.get('results', []):
                if server.get('server') != 'bench':
                    continue
                for tool in server.get('tools', []):
                    name = tool.get('tool_name')
                    if name in expected:
                        actual[name] = tool
        if set(actual) != set(expected) or any(
                actual[name].get('description') != spec.get('description', '') or
                actual[name].get('input_schema') != (spec.get('parameters') or {'type': 'object'})
                for name, spec in expected.items()):
            raise GrokTransportNotReady('Grok resumed history lacks the exact complete benchmark catalog')
        return files[0].parent.name, rows

    def __call__(self, messages: list, tools: list, max_tokens: int, seconds: float) -> dict:
        setup_begin(self)
        deadline = time.monotonic() + seconds
        bootstrap = None
        refresh_reason = None
        if self.wrapper_mode and not self._continues(messages):
            # The common prompt already supplies the allowed game history.
            # Keeping prior CLI game prompts eventually exhausts native context.
            # A fresh session gets the same catalog-only exchange before input.
            self.close()
            self._session_home = None
            self._session_id = None
            self._catalog_ready = False
            refresh_reason = 'fresh own-turn session with catalog-only setup'
        if self.wrapper_mode and not self._catalog_ready:
            with setup_phase(self, 'Mandatory complete catalog discovery before game prompt'):
                self._catalog_bootstrap = True
                try:
                    setup = [messages[0], {'role': 'user', 'content':
                        'Discover the complete tool catalog from the bench MCP server with search_tool. '
                        'Use query bench and limit 9. Do not call any benchmark tool. Finish after discovery.'}]
                    self._start(setup, tools, max_tokens)
                    bootstrap = self._read_reply(deadline)
                    if bootstrap['choices'][0]['message'].get('tool_calls'):
                        raise GrokTransportNotReady('Grok catalog setup attempted a benchmark action')
                    self.close()
                    self._session_id, _ = self._catalog_history()
                    self._catalog_ready = True
                finally:
                    self._catalog_bootstrap = False
        reply = super().__call__(messages, tools, max_tokens, seconds)
        if bootstrap is not None:
            for key in ('prompt_tokens', 'completion_tokens'):
                reply['usage'][key] += bootstrap['usage'][key]
            reply['grok_wrapper']['catalog_setup_usage'] = bootstrap['usage']
            reply['grok_wrapper']['catalog_refresh_reason'] = refresh_reason or 'initial catalog setup'
        if self.wrapper_mode:
            reply['grok_wrapper']['turn_start_catalog'] = 'fresh own-turn CLI session resumes its exact nine-tool discovery history'
            reply['grok_wrapper']['retained_native_history'] = False
        return reply

    def _environment(self, home: Path) -> dict:
        env = {k: v for k, v in os.environ.items()
               if k not in (*PROXY_NAMES, *SECRET_ENV, 'GROK_HOME', 'GROK_CONFIG', 'GROK_CONFIG_PATH')
               and not k.startswith(('GROK_', 'XAI_', 'ANTHROPIC_', 'CLAUDE_', 'OPENROUTER_', 'GOOGLE_', 'GEMINI_'))}
        env.update(GROK_HOME=str(home), GROK_DISABLE_AUTOUPDATER='1',
                   GROK_DISABLE_EXPERIMENTS='1', DISABLE_TELEMETRY='1',
                   DISABLE_ERROR_REPORTING='1', GROK_MEMORY='0', GROK_SUBAGENTS='0',
                   GROK_WORKFLOWS='0', GROK_BACKEND_SEARCH='0', GROK_TITLE_REFRESH='0', GROK_TURN_SUMMARY='0',
                   GROK_MANAGED_MCPS_ENABLED='0', GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED='0')
        for vendor in ('CLAUDE', 'CURSOR', 'CODEX'):
            for surface in ('AGENTS', 'HOOKS', 'MCPS', 'RULES', 'SKILLS'):
                env[f'GROK_{vendor}_{surface}_ENABLED'] = '0'
        return env

    def _flags(self, specs: list) -> list[str]:
        return ['--cwd', str(self.cwd), '--model', self.model, '--effort', 'medium',
                '--no-memory', '--no-subagents', '--no-plan', '--disable-web-search',
                '--tools', 'search_tool,use_tool' if self.wrapper_mode else ','.join(PREFIX + s['name'] for s in specs),
                '--allow', 'search_tool', '--allow', 'use_tool',
                '--deny', 'Read(**)', '--permission-mode', 'bypassPermissions']

    def _inspect(self, specs: list) -> dict:
        result = subprocess.run([*self.cli, *self._flags(specs), 'inspect', '--json'],
                                cwd=self.cwd, env=self._grok_env, capture_output=True,
                                text=True, timeout=30)
        if result.returncode:
            raise GrokTransportNotReady('Grok config inspect failed; raw output withheld')
        try:
            return json.loads(result.stdout)
        except (TypeError, ValueError):
            raise GrokTransportNotReady('Grok inspect returned invalid JSON') from None

    @staticmethod
    def _effective_schema(readback: dict, specs: list) -> None:
        # A discovered MCP catalog is not an effective model-facing tool schema.
        offered = readback.get('offeredTools')
        if not isinstance(offered, list):
            raise GrokTransportNotReady('Grok inspect omits effective tool schemas; native-tool gate unmet')
        expected = {PREFIX + s['name']: (s.get('description', ''), s.get('parameters') or {'type': 'object'})
                    for s in specs}
        actual = {}
        for item in offered:
            if not isinstance(item, dict) or item.get('name') in actual:
                raise GrokTransportNotReady('Invalid or duplicate effective Grok tool')
            actual[item.get('name')] = (item.get('description', ''),
                                       item.get('inputSchema', item.get('parameters')))
        if actual != expected:
            raise GrokTransportNotReady('Effective Grok schemas differ from exact bench tools')

    def _preflight(self, home: Path, specs: list, config: str) -> None:
        before = self._inspect(specs)
        disabled = sorted({s['name'] for s in before.get('skills', [])
                           if isinstance(s, dict) and isinstance(s.get('name'), str)
                           and NAME.fullmatch(s['name'])})
        (home / 'config.toml').write_text(config + '\n[skills]\ndisabled = ' + json.dumps(disabled) + '\n')
        after = self._inspect(specs)
        instructions = [x for x in after.get('projectInstructions', []) if not x.get('disabled')]
        skills = [x for x in after.get('skills', []) if not x.get('disabled')]
        servers = [x.get('name') for x in after.get('mcpServers', []) if not x.get('disabled')]
        self.isolation_readbacks.append({'grok_version': after.get('grokVersion'),
            'enabled_instruction_count': len(instructions), 'enabled_skill_count': len(skills),
            'enabled_mcp_names': servers, 'inherited_permission_rule_count':
                (after.get('permissions') or {}).get('loaded'),
            'effective_schema_present': isinstance(after.get('offeredTools'), list)})
        if instructions or skills or servers != ['bench'] or (after.get('hooks') and not self.wrapper_mode) or after.get('plugins'):
            raise GrokTransportNotReady('Grok rules, skills, hooks, plugins or MCP isolation failed')
        if not self.wrapper_mode:
            self._effective_schema(after, specs)

    @setup_prepare('CLI filesystem and process bootstrap', wait_for_init=True)
    def _start(self, messages: list, tools: list, max_tokens: int) -> None:
        self.close()
        user = messages[1].get('content') if len(messages) == 2 else None
        blocks = isinstance(user, list) and all(isinstance(b, dict) and b.get('type') == 'text'
            and isinstance(b.get('text'), str) and set(b) <= {'type', 'text'} for b in user)
        if [m.get('role') for m in messages] != ['system', 'user'] or not isinstance(messages[0].get('content'), str) or not (isinstance(user, str) or blocks):
            raise ValueError('Grok starts from exactly system/user text or text blocks')
        if type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError('Grok completion ceiling must be a positive integer')
        self._completion_limit = max_tokens
        self._root = Path(tempfile.mkdtemp(prefix='grok-turn-', dir=self.scratch)); self._seq = 0
        specs = [{'name': t['function']['name'], 'description': t['function'].get('description', ''),
                  'parameters': t['function'].get('parameters')} for t in tools]
        self._spec_names = {s['name'] for s in specs}
        if len(self._spec_names) != len(specs):
            raise ValueError('Duplicate bench tools')
        (self._root / 'spec.json').write_text(json.dumps({'tools': specs, 'harness_pid': os.getpid(),
                                                       'wait_seconds': MCP_WAIT_SECONDS}))
        self.cwd.mkdir(parents=True, exist_ok=True)
        owner = self.cwd / '.grok' / 'bench-owner.json'
        if any(self.cwd.iterdir()) and (not owner.is_file() or json.loads(owner.read_text()) != {'scratch': str(self.scratch.resolve())}):
            raise GrokTransportNotReady("Grok cwd is not this adapter's empty owned scratch")
        home = self._root / 'grok-home'
        if self.wrapper_mode and self._session_home is not None:
            home.symlink_to(self._session_home, target_is_directory=True)
        else:
            home.mkdir()
            if self.wrapper_mode:
                self._session_home = home
        self._catalog_specs = specs
        auth = self.login_home / 'auth.json'
        if not auth.is_file():
            raise GrokTransportNotReady('Host Grok login is unavailable')
        # Metadata-only link. No credentials are read, copied, exported or logged.
        if not (home / 'auth.json').exists():
            (home / 'auth.json').symlink_to(auth)
        cache = self.login_home / 'models_cache.json'
        if cache.is_file() and not (home / 'models_cache.json').exists():
            (home / 'models_cache.json').symlink_to(cache)
        config = ('[cli]\nauto_update = false\n[memory]\nenabled = false\n'
                  '[memory_v2]\nenabled = false\n'
                  '[features]\ntelemetry = false\nmanaged_config = false\ncampaigns = false\n'
                  'backend_tools = false\nauto_wake = false\nask_user_question = false\ncloud_agents = false\n'
                  '[subagents]\nenabled = false\n[workflows]\nenabled = false\n'
                  '[models]\nmax_retries = 0\nsession_summary = "grok-4.7"\n'
                  '[model."grok-4.7"]\nsupports_tool_schema_root_union = false\nauto_compact_threshold_percent = 100\nmax_completion_tokens = ' + str(max_tokens) + '\n'
                  '[mcp_servers.bench]\ncommand = ' + json.dumps(os.sys.executable) + '\nargs = ' +
                  json.dumps(['-I', '-B', str(MCP_SERVER), str(self._root)]) + '\nenabled = true\n')
        (home / 'config.toml').write_text(config)
        if self.wrapper_mode:
            hooks = home / 'hooks'; hooks.mkdir(exist_ok=True)
            fence = Path(__file__).with_name('grok_tool_fence.py')
            (hooks / 'bench-fence.json').write_text(json.dumps({'hooks': {'PreToolUse': [{'matcher': '*', 'hooks': [{'type': 'command', 'command': os.sys.executable, 'args': ['-I', '-B', str(fence), str(self._root / 'spec.json')], 'failClosed': True}]}]}}))
        self._grok_initialized = False
        self._native_response_seq = 0
        if self.wrapper_mode and self._session_id:
            if self._catalog_bootstrap:
                files = list(self._session_home.glob('sessions/*/*/chat_history.jsonl'))
                if len(files) != 1:
                    raise GrokTransportNotReady('Grok catalog refresh has no unique native session')
                session_id = files[0].parent.name
                history = [json.loads(line) for line in files[0].read_text().splitlines()]
            else:
                session_id, history = self._catalog_history()
            if session_id != self._session_id:
                raise GrokTransportNotReady('Grok persistent catalog session changed')
            self._native_response_seq = sum(row.get('type') == 'assistant' for row in history)
            write_private_diagnostic(self._root / 'turn-start-catalog.json', {
                'option': 'resume same private CLI session', 'session_id': session_id,
                'qualified_tools': sorted(PREFIX + name for name in self._spec_names),
                'retained_native_history': True, 'catalog_refresh_setup': self._catalog_bootstrap})
        self._grok_env = self._environment(home)
        project = self.cwd / '.grok'; project.mkdir(exist_ok=True)
        (project / 'bench-owner.json').write_text(json.dumps({'scratch': str(self.scratch.resolve())}))
        # The private GROK_HOME already registers the sole benchmark server.
        # A duplicate project definition shadows it and is disabled by the
        # CLI's project-trust gate, even when inspect reports it as configured.
        if (project / 'config.toml').exists():
            raise GrokTransportNotReady('Unexpected project MCP configuration in owned scratch')
        self._preflight(home, specs, config)  # MUST complete before any -p process.
        command = [*self.cli, *self._flags(specs),
                   *(['--resume', self._session_id] if self.wrapper_mode and self._session_id else []),
                   '--system-prompt-override', messages[0]['content'],
                   '--verbatim', '--output-format',
                   'streaming-json' if self.wrapper_mode else 'streaming-messages-json',
                   '--prompt-json', json.dumps(user if blocks else [{'type': 'text', 'text': user}])]
        self._last_stream_chunk_monotonic = None
        self._proc = subprocess.Popen(command, cwd=self.cwd, env=self._grok_env,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True, start_new_session=True)

    def _record_stream_timing(self, stream_name: str, size: int) -> None:
        """Record pipe arrival times and sizes, never pipe contents or arguments."""
        now = time.monotonic()
        previous = getattr(self, '_last_stream_chunk_monotonic', None)
        row = {'epoch': time.time(), 'monotonic_seconds': now,
               'stream': stream_name, 'bytes': size,
               'idle_before_chunk_seconds': None if previous is None else now - previous,
               'measurement': 'local CLI pipe arrival; not upstream socket bytes'}
        if size:
            self._last_stream_chunk_monotonic = now
        try:
            with (self._root / 'stream-timing.jsonl').open('a') as output:
                output.write(json.dumps(row, sort_keys=True) + '\n')
        except OSError:
            # Observation must never turn an otherwise valid game into a failure.
            pass

    def _events(self, deadline: float):
        """Read both pipes; raw CLI diagnostics never reach an artifact or exception."""
        stderr_open = True
        diagnostic_tail = ''
        while self._proc is not None:
            if callable(getattr(self, 'on_transport_wait', None)):
                self.on_transport_wait()
            remaining = setup_deadline(self, deadline) - time.monotonic()
            if remaining <= 0:
                self.close(); raise TimeoutError('Grok reply deadline')
            ready, _, _ = select.select([self._proc.stdout, *([self._proc.stderr] if stderr_open else [])], [], [], min(remaining, 1.))
            for stream in ready:
                raw = os.read(stream.fileno(), 65536)
                self._record_stream_timing('stderr' if stream is self._proc.stderr else 'stdout', len(raw))
                if stream is self._proc.stderr:
                    self._stderr_capture.extend(raw)
                chunk = raw.decode(errors='replace')
                if not chunk:
                    if stream is self._proc.stderr:
                        stderr_open = False
                        continue
                    self.close(); raise GrokTransportNotReady('Grok stream closed without a complete reply')
                if stream is self._proc.stderr:
                    diagnostic_tail = (diagnostic_tail + chunk)[-1024:]
                    if self._quota({'type': 'error', 'message': diagnostic_tail}):
                        self.close(); raise SubscriptionPause('Grok quota/rate limit; wait for reset')
                    self.noise_lines += len(chunk.splitlines())
                    continue
                self._buffer += chunk
            while '\n' in self._buffer:
                line, self._buffer = self._buffer.split('\n', 1)
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    self.close(); raise GrokTransportNotReady('Grok emitted non-JSON stdout') from None
                if not isinstance(event, dict):
                    self.close(); raise GrokTransportNotReady('Grok emitted a non-object event')
                yield event

    def _native_assistant(self, deadline: float) -> dict:
        """Bind pre-tool numeric usage to this CLI's next durable model response.

        Messages framing defers usage until an MCP result, which deadlocks a
        non-executing rendezvous. ACP streaming-json emits usage before dispatch.
        Its usage line omits the served model and the complete call body, so those
        fields come from the same isolated CLI's ordered native assistant row.
        No model call, tool name, argument, or token count is inferred or repaired.
        """
        until = min(setup_deadline(self, deadline), time.monotonic() + 2)
        while True:
            files = list(self._root.glob('grok-home/sessions/*/*/chat_history.jsonl'))
            if len(files) > 1:
                self.close(); raise GrokTransportNotReady('Grok has multiple native assistant histories')
            try:
                rows = [json.loads(line) for line in files[0].read_text().splitlines()] if files else []
                assistants = [row for row in rows if row.get('type') == 'assistant']
                seq = getattr(self, '_native_response_seq', 0)
                if seq < len(assistants):
                    self._native_response_seq = seq + 1
                    return assistants[seq]
            except (OSError, ValueError):
                pass  # The CLI may be finishing one atomic journal append.
            if time.monotonic() >= until:
                self.close(); raise GrokTransportNotReady('Grok numeric usage lacks its native assistant row')
            time.sleep(.01)

    def _wrapper_events(self, deadline: float):
        final = None
        for event in self._events(deadline):
            kind = event.get('type')
            if self._quota(event):
                yield event
                continue
            if kind == 'available_commands':
                yield {'type': 'system', 'subtype': 'init', 'tools': event.get('tools'),
                       'model': self.model, 'mcp_servers': [{'name': 'bench', 'status': 'pending'}],
                       'catalog_source': 'CLI streaming-json available_commands'}
            elif kind == 'usage':
                if final is not None:
                    self.close(); raise GrokTransportNotReady('Grok text reply has another usage boundary')
                row = self._native_assistant(deadline)
                content = row.get('content')
                calls = row.get('tool_calls') or []
                if not isinstance(content, str) or not isinstance(calls, list):
                    self.close(); raise GrokTransportNotReady('Grok native assistant shape is unsupported')
                blocks = [{'type': 'text', 'text': content}] if content else []
                for call in calls:
                    if (not isinstance(call, dict) or not isinstance(call.get('id'), str)
                            or not isinstance(call.get('name'), str) or not isinstance(call.get('arguments'), str)):
                        self.close(); raise GrokTransportNotReady('Grok native tool call is malformed')
                    try:
                        arguments = json.loads(call['arguments'])
                    except ValueError:
                        self.close(); raise GrokTransportNotReady('Grok native tool arguments are not JSON') from None
                    blocks.append({'type': 'tool_use', 'id': call['id'], 'name': call['name'], 'input': arguments})
                reason = event.get('stopReason')
                if calls and reason not in (None, 'tool_use'):
                    self.close(); raise GrokTransportNotReady('Grok usage reason contradicts native tools')
                message = {'id': event.get('messageId') or 'native-response-' + str(self._native_response_seq - 1),
                           'model': row.get('model_id'), 'usage': event.get('usage'),
                           'content': blocks, 'stop_reason': 'tool_use' if calls else reason}
                if calls:
                    yield {'type': 'assistant', 'message': message}
                else:
                    final = message  # Preserve the CLI's final cutoff/refusal reason.
            elif kind == 'end':
                if event.get('error') or final is None:
                    yield {'type': 'error', 'message': 'Grok stream ended without a complete accounted reply'}
                else:
                    final['stop_reason'] = event.get('stopReason')
                    yield {'type': 'assistant', 'message': final}
                return
            elif kind == 'error':
                yield event
            elif kind and (kind.startswith('auto_compact') or kind == 'max_turns_reached'):
                self.close(); raise GrokTransportNotReady('Grok compacted or limited the benchmark request')
            # Tool updates only describe execution. The exact native pending
            # request remains mandatory before the benchmark executes anything.

    def _read_reply(self, deadline: float) -> dict:
        aggregate = {'prompt_tokens': 0, 'completion_tokens': 0}
        generations = 0
        for event in (self._wrapper_events(deadline) if self.wrapper_mode else self._events(deadline)):
            if self._quota(event):
                write_private_diagnostic(self._root/'quota-error-redacted.json', event)
                self.close(); raise SubscriptionPause('Grok quota/rate limit; wait for reset')
            kind = event.get('type')
            if kind == 'system' and event.get('subtype') == 'init':
                setup_finish(self)
                if self._root is not None:
                    write_private_diagnostic(self._root/'init-catalog.json', {
                        'tools': event.get('tools'), 'model': event.get('model'),
                        'mcp_servers': event.get('mcp_servers')})
                expected = {PREFIX + x for x in self._spec_names}
                offered = set(event.get('tools') or [])
                if self.wrapper_mode:
                    wrappers = {'search_tool', 'use_tool'}
                    servers = event.get('mcp_servers') or []
                    server_ok = (len(servers) == 1 and servers[0].get('name') == 'bench'
                                 and servers[0].get('status') in ('pending', 'connected'))
                    # The CLI's init is a startup snapshot. Its own docs say
                    # MCP names may still be pending here. Only the two
                    # shipped wrappers are model-facing built-ins. The exact
                    # nine-tool MCP is independently fenced and every native
                    # pending request is verified before bench execution.
                    catalog_ok = (wrappers <= offered <= (expected | wrappers)
                                  and (servers[0].get('status') != 'connected'
                                       or offered == expected | wrappers)) if server_ok else False
                else:
                    catalog_ok = offered == expected
                if not catalog_ok:
                    self.close(); raise GrokTransportNotReady('Grok init tools differ from qualified wrapper/catalog')
                self._grok_initialized = True
                continue
            if kind == 'system' and event.get('subtype') in ('compact_boundary', 'compaction', 'auto_compact'):
                self.close(); raise GrokTransportNotReady('Grok compacted the benchmark request')
            if kind == 'assistant':
                if not self._grok_initialized:
                    self.close(); raise GrokTransportNotReady('Grok assistant arrived before validated init')
                if self._root is not None:
                    metadata = event.get('message') or {}
                    write_private_diagnostic(self._root/'response-metadata.jsonl', {
                        'model': metadata.get('model'), 'message_id': metadata.get('id'),
                        'stop_reason': metadata.get('stop_reason'), 'usage': metadata.get('usage'),
                        'tool_names': [block.get('name') for block in metadata.get('content', [])
                                       if block.get('type') == 'tool_use']}, append=True)
                reply = self._normalize(event.get('message') or {})
                generations += 1
                for k in aggregate: aggregate[k] += reply['usage'][k]
                if reply.pop('_wrapper_discovery', False):
                    self.wrapper_discovery_generations += 1
                    continue
                invalid_wrapper = reply.pop('_invalid_wrapper', False)
                observed_completion = aggregate['completion_tokens']
                if self._completion_limit is not None and observed_completion > self._completion_limit:
                    # Same post-hoc ceiling as the scored Codex transport:
                    # never dispatch an action obtained beyond the common cap.
                    reply['choices'][0] = {'message': {'role': 'assistant', 'content': ''},
                                           'finish_reason': 'length'}
                    aggregate['completion_tokens'] = self._completion_limit
                elif self.wrapper_mode and not invalid_wrapper and reply['choices'][0]['message'].get('tool_calls'):
                    self._verify_pending(reply['choices'][0]['message']['tool_calls'], deadline)
                reply['usage'].update(aggregate)
                reply['grok_wrapper'] = {'main_assistant_generations': generations,
                    'discovery_generations_total': self.wrapper_discovery_generations,
                    'declared_tool_calls': len(reply['choices'][0]['message'].get('tool_calls') or []),
                    'batch_validation': 'complete native assistant declaration plus initial MCP invocation',
                    'observed_main_completion_tokens': observed_completion,
                    'title_sidecall_usage': 'not exposed by CLI main stream',
                    'label': 'xAI shipped wrapper (MCP via search_tool/use_tool)'}
                return reply
            if kind == 'result':
                if self._root is not None:
                    write_private_diagnostic(self._root/'result-error-redacted.json', event)
                self.close(); raise GrokTransportNotReady('Grok ended without a fully accounted bench reply')
            if kind == 'error':
                if self._root is not None:
                    write_private_diagnostic(self._root/'result-error-redacted.json', event)
                self.close(); raise GrokTransportNotReady('Grok emitted an error; private diagnostic retained')
        raise GrokTransportNotReady('Grok stream ended without a reply')

    def _verify_pending(self, calls: list, deadline: float) -> None:
        # The complete, accounted native assistant row is the authority for
        # every call in this reply. _normalize validates all names and inline
        # arguments before returning any of them to the common session.
        # Match the initial MCP invocation as an additional transport check.
        # A serial MCP server cannot publish invocation N+1 until N receives a
        # result. Requiring every pending file here would deadlock a valid batch.
        # The common session executes the whole declared batch in order under
        # its unchanged tool limits. Continuations use the inherited ordered
        # result-delivery checks; self-contained V6 requests start fresh.
        if not calls:
            self.close(); raise GrokTransportNotReady('Grok returned an empty tool batch')
        if len(calls) > 1 and calls != getattr(self, '_declared_tool_batch', None):
            self.close(); raise GrokTransportNotReady('Grok tool batch differs from its exact native assistant reply')
        pending = self._root / 'pending' / f'{self._seq}.json'
        while not pending.exists():
            if time.monotonic() >= setup_deadline(self, deadline):
                self.close(); raise TimeoutError('Grok MCP rendezvous deadline')
            if self._proc is None or self._proc.poll() is not None:
                self.close(); raise GrokTransportNotReady('Grok exited before the exact bench rendezvous')
            time.sleep(.01)
        issued = json.loads(pending.read_text())
        call = calls[0]['function']
        if issued.get('name') != call['name'] or issued.get('arguments') != json.loads(call['arguments']):
            self.close(); raise GrokTransportNotReady('Grok wrapper and bench rendezvous differ')

    @staticmethod
    def _quota(event: dict) -> bool:
        # Error payloads are checked in memory and never copied to logs.
        if event.get('type') not in ('error', 'rate_limit_event', 'quota_warning') and not event.get('is_error'):
            return False
        if event.get('type') in ('rate_limit_event', 'quota_warning'):
            return True
        # Paths, timestamps and session metadata are not provider error codes.
        error_fields = ('message', 'error', 'errors', 'reason', 'detail',
                        'description', 'code', 'status', 'status_code',
                        'http_status', 'http_status_code')
        pending: list[object] = [event]
        parts: list[str] = []
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(value[key] for key in error_fields if key in value)
            elif isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, (str, int)) and not isinstance(value, bool):
                parts.append(str(value))
        text = ' '.join(parts).lower()
        return (bool(re.search(r'(?<!\d)(?:402|429)(?!\d)', text))
                or 'payment required' in text or 'balance exhausted' in text
                or 'insufficient balance' in text or 'resource_exhausted' in text
                or 'rate limit' in text or 'rate_limit' in text
                or 'too many requests' in text
                or ('quota' in text and any(x in text for x in ('limit', 'exhaust', 'warning'))))


    def _normalize(self, message: dict) -> dict:
        served = message.get('model')
        if served not in SERVED_MODELS:
            self.close(); raise GrokTransportNotReady('Grok served an unpinned model')
        u = message.get('usage') or {}
        required = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens') + (() if self.wrapper_mode else ('total_tokens',))
        if any(type(u.get(k)) is not int or u[k] < 0 for k in required):
            self.close(); raise GrokTransportNotReady('Grok per-response total token accounting is unavailable')
        prompt = u['input_tokens'] + u['cache_read_input_tokens'] + u['cache_creation_input_tokens']
        completion = u['output_tokens'] if self.wrapper_mode else u['total_tokens'] - prompt
        if completion < u['output_tokens'] or completion <= 0:
            self.close(); raise GrokTransportNotReady('Grok token counters are contradictory or fallback zero')
        text = ''; calls = []; discovery = False; invalid_wrapper = False
        for block in message.get('content') or []:
            if block.get('type') == 'text': text += block.get('text', '')
            elif block.get('type') == 'tool_use':
                name = block.get('name', '')
                arguments = block.get('input') or {}
                if self.wrapper_mode and name == 'search_tool':
                    if not isinstance(arguments, dict):
                        self.close(); raise GrokTransportNotReady('Invalid Grok catalog search')
                    discovery = True
                    continue
                if self.wrapper_mode and name == 'use_tool':
                    from .grok_tool_fence import validate
                    if not validate('use_tool', arguments, self._spec_names):
                        if (isinstance(arguments, dict) and set(arguments) == {'tool_name', 'tool_input'}
                                and isinstance(arguments['tool_name'], str)
                                and isinstance(arguments['tool_input'], dict)):
                            # Preserve the invalid wrapper, never alias its target
                            # onto a valid benchmark name. The unchanged A3
                            # classifier forfeits this turn for every lane.
                            calls.append({'id': block['id'], 'type': 'function', 'function': {
                                'name': 'use_tool', 'arguments': json.dumps(arguments)}})
                            invalid_wrapper = True
                            continue
                        self.close(); raise GrokTransportNotReady('Grok wrapper target or inline arguments refused')
                    if self._catalog_bootstrap:
                        self.close(); raise GrokTransportNotReady('Grok catalog setup attempted a benchmark action')
                    name = arguments['tool_name']; arguments = arguments['tool_input']
                if not name.startswith(PREFIX) or name[len(PREFIX):] not in self._spec_names:
                    self.close(); raise GrokTransportNotReady('Grok emitted a non-benchmark tool')
                calls.append({'id': block['id'], 'type': 'function', 'function': {
                    'name': name[len(PREFIX):], 'arguments': json.dumps(arguments)}})
            elif block.get('type') != 'thinking':
                self.close(); raise GrokTransportNotReady('Grok emitted an unsupported or server-tool content block')
        usage = {'prompt_tokens': prompt, 'completion_tokens': completion,
                 'prompt_tokens_details': {'cached_tokens': u['cache_read_input_tokens'],
                                          'cache_write_tokens': u['cache_creation_input_tokens']}, 'cost': '0'}
        self.requests += 1
        self.attempts.append({'state': 'success', 'charged_usd': '0', 'reservation_usd': '0',
            'generation_id': message.get('id'), 'usage': usage, 'served_model': served,
            'transport': 'grok_cli_subscription_wrapper' if self.wrapper_mode else 'grok_cli_subscription_candidate',
            'reasoning_tokens': u.get('reasoning_tokens'), 'reasoning_split_known': 'reasoning_tokens' in u})
        # Preserve the fully normalized native declaration before the common
        # classifier can inspect or execute any member of a multiple-call reply.
        self._declared_tool_batch = copy.deepcopy(calls)
        reply = {'role': 'assistant', 'content': text or None}
        if calls: reply['tool_calls'] = calls
        return {'_wrapper_discovery': discovery and not calls, '_invalid_wrapper': invalid_wrapper, '_generation_count': 1, 'id': message.get('id'), 'provider': 'Grok CLI subscription', 'model': served,
                'choices': [{'message': reply, 'finish_reason': 'length' if self._completion_limit is not None and completion > self._completion_limit else FINISH.get(message.get('stop_reason'), message.get('stop_reason'))}], 'usage': usage}

    def close(self) -> None:
        process = getattr(self, '_proc', None)
        if process is None:
            super().close()
            return
        stderr = process.stderr
        def drain() -> None:
            if stderr is None or stderr.closed:
                return
            try:
                while select.select([stderr], [], [], 0)[0]:
                    chunk = os.read(stderr.fileno(), 65536)
                    if not chunk:
                        break
                    self._stderr_capture.extend(chunk)
            except (OSError, ValueError, TypeError):
                pass
        try:
            drain()
            if process.poll() is not None:
                # macOS returns EPERM for a group containing only an unreaped
                # exited child. Reap our child and never signal that group.
                process.wait()
                self._proc = None
            else:
                try:
                    process_group = os.getpgid(process.pid)
                except ProcessLookupError:
                    # The child may exit after poll but before this lookup.
                    # Reap only our child and never signal a vanished group.
                    process.wait()
                    self._proc = None
                else:
                    if process_group != process.pid:
                        raise GrokTransportNotReady('Grok child no longer owns its expected process group; no signal sent')
            super().close()
        finally:
            drain()
            if self._root is not None:
                write_private_diagnostic(self._root/'stderr-redacted.log',
                    self._stderr_capture.decode('utf-8', errors='backslashreplace'))
                code = process.poll()
                write_private_diagnostic(self._root/'process-exit.json',
                    {'pid': process.pid, 'exit_code': code if type(code) is int else None})
                self._stderr_capture.clear()
            for stream in (process.stdout, stderr):
                if stream is not None and not stream.closed:
                    stream.close()
