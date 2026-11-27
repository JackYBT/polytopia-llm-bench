"""Trusted, durable game-boundary checkpoints. Never a credential or paid launcher.

An interrupted game is retained and blocked, never silently replayed. Completed
games commit last; restarting can finish that filesystem commit without a model.
The live wallet is never restored from its archival backups.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Any, Iterator

from .budget import BudgetHold

ROOT = Path(__file__).resolve().parents[1]
SIZES = {11, 14, 16, 18}
OFFICIAL_SIZES = {11, 14, 16, 18, 20, 30}
PRESETS = {'Dryland', 'Lakes', 'Continents', 'Archipelago', 'Waterworld', 'Pangea'}


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try: os.fsync(descriptor)
    finally: os.close(descriptor)


def atomic(path: Path, value: Any, *, immutable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = encoded(value)
    descriptor, temporary = tempfile.mkstemp(prefix='.checkpoint-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(payload); handle.flush(); os.fsync(handle.fileno())
        if immutable:
            os.link(temporary, path)  # EEXIST refuses replacement, even after a crash.
            os.unlink(temporary)
        else: os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


@contextmanager
def locked(root: Path) -> Iterator[None]:
    with (root / '.series.lock').open('a') as handle:
        try: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc: raise BudgetHold('series already has a writer') from exc
        try: yield
        finally: fcntl.flock(handle, fcntl.LOCK_UN)


def normalize_deals(deals: list[dict], allowed_sizes: set[int] | None = None) -> list[dict]:
    allowed_sizes = SIZES if allowed_sizes is None else allowed_sizes
    if not allowed_sizes <= OFFICIAL_SIZES: raise ValueError('official sizes only')
    output = []
    for item in deals:
        if set(item) - {'seed', 'size', 'preset', 'seat'}:
            raise ValueError('deal fields are seed, size, preset, seat')
        value = {'seed': item['seed'], 'seat': item['seat'],
                 'size': item.get('size', 14), 'preset': item.get('preset', 'Dryland')}
        if type(value['seed']) is not int or not 0 <= value['seed'] < 2**63:
            raise ValueError('nonnegative bounded integer seed required')
        if type(value['seat']) is not int or value['seat'] not in (0, 1):
            raise ValueError('seat 0 or 1')
        if value['size'] not in allowed_sizes or value['preset'] not in PRESETS:
            raise ValueError('registered grid is sizes11/14/16/18 and six map types')
        output.append(value)
    if len({digest(encoded(d)) for d in output}) != len(output):
        raise ValueError('duplicate deal would replay the same seed/cell/seat')
    return output


def code_pins() -> dict[str, str]:
    files = [*sorted((ROOT / 'bench').glob('*.py')), ROOT / 'bench_engine.so']
    return {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in files}


def model_pin_safe(value: dict) -> dict:
    forbidden = {'key', 'api_key', 'access_token', 'password', 'authorization', 'headers', 'credentials'}
    def visit(item: Any) -> None:
        if isinstance(item, dict):
            if forbidden.intersection(str(k).lower() for k in item):
                raise ValueError('credentials may not enter model pins')
            for child in item.values(): visit(child)
        elif isinstance(item, list):
            for child in item: visit(child)
    visit(value)
    return json.loads(encoded(value))


def transport_pin(model: Any) -> dict:
    """Derive scientific identity from the actual admitted transport, never keys.

    The profile separately pins per-request effort/budget and A2 activation.
    Mutable accounting, session IDs, temporary paths and cache observations are
    excluded; endpoint/provider controls and implementation are immutable.
    """
    import inspect
    from .openrouter import OpenRouter
    from .claude_code import ClaudeCodeModel
    from .codex_app import CodexAppServerModel
    if not isinstance(model, (OpenRouter, ClaudeCodeModel, CodexAppServerModel)):
        raise BudgetHold('unrecognized admitted transport')
    methods = {}
    for name in ('__call__', '_send', '_private_http', '_native_http', '_start', '_reservation', '_launch'):
        if name in vars(model):
            raise BudgetHold('instance transport method override refused')
        method = getattr(type(model), name, None)
        if method is not None:
            try: source = inspect.getsource(method).encode()
            except (TypeError, OSError) as exc:
                raise BudgetHold('transport implementation is not inspectable') from exc
            methods[name] = {'implementation': method.__module__+'.'+method.__qualname__,
                             'source_sha256': digest(source)}
    policy = model.cache_policy
    cache = {name: getattr(policy, name) for name in (
        'provider_slug', 'provider_name', 'mode', 'model_id',
        'minimum_read_fraction', 'enforce_qualification', 'allowed_provider_names','allowed_model_ids')}
    settings = {name: getattr(model, name, None) for name in (
        'reasoning_effort', 'reasoning_max_tokens', 'reasoning_budget_supported',
        'transport_a2', 'fallback_providers', 'pilot_id', 'base_url')}
    if isinstance(model, OpenRouter):
        settings.update(pricing=model.pricing, initial_side_cap=str(model.remaining))
    if isinstance(model, ClaudeCodeModel): settings['cli'] = list(model.cli)
    if isinstance(model,CodexAppServerModel):
        settings['codex_plan']={k:str(getattr(model,k)) if getattr(model,k) is not None else None for k in ('codex','link_auth','codex_home','models_cache','quota_pause_percent')}
    if hasattr(model, 'proxy_env'):
        from urllib.parse import urlsplit
        proxies = {}
        for name, value in sorted(model.proxy_env.items()):
            try:
                parsed = urlsplit(value);port = parsed.port
            except ValueError:
                raise BudgetHold('native proxy route is malformed') from None
            if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or parsed.path not in ('','/'):
                raise BudgetHold('credential-bearing/opaque proxy route cannot be checkpointed')
            if parsed.scheme not in ('http','https') or not parsed.hostname:
                raise BudgetHold('native proxy route is not an absolute URL')
            proxies[name] = {'scheme': parsed.scheme.lower(), 'host': parsed.hostname.lower(),
                             'port': port}
        settings['native_proxy_routes'] = proxies
    # An RPC wrapper is part of the actual route, not its transient handle ID.
    remote = getattr(model, 'remote', None)
    if remote is not None:
        method = type(remote).spawn
        target = remote
        seen = set()
        while hasattr(target, 'remote'):
            if id(target) in seen:raise BudgetHold('cyclic remote route')
            seen.add(id(target));target = target.remote
        try: destination = target.object_id
        except (AttributeError, RuntimeError) as exc:
            raise BudgetHold('remote destination must be hydrated before registration') from exc
        if not isinstance(destination, str) or not destination:
            raise BudgetHold('actual remote destination required before registration')
        try: metadata = target._get_metadata()
        except (AttributeError, RuntimeError, AssertionError):
            raise BudgetHold('hydrated bound remote app/function metadata required') from None
        if not metadata.app_id or not metadata.function_name or not metadata.definition_id:
            raise BudgetHold('bound remote app/function identity missing')
        settings['remote_destination'] = {'app_id':metadata.app_id,
            'function':metadata.function_name,'function_id':destination,'deployment_id':metadata.definition_id}
        settings['remote_dispatch'] = {'implementation': method.__module__+'.'+method.__qualname__,
                                      'source_sha256': digest(inspect.getsource(method).encode())}
    return model_pin_safe({'runtime_id': model.model, 'methods': methods,
                           'cache': cache, 'settings': settings})


def verify_transport(model: Any, registered: dict) -> None:
    if registered.get('transport') != transport_pin(model):
        raise BudgetHold('actual transport/settings differ from immutable lineage pin; register a new lineage')


def wallet_pin(report: dict) -> dict:
    result = {k: report[k] for k in ('wallet_id', 'cap_usd', 'stop_at_usd')} | {
        'limits': {k: v['limit_usd'] for k, v in report['categories'].items()},
        'funding_mode': report.get('funding_mode')}
    if 'credit_budget' in report: result['credit_budget'] = wallet_pin(report['credit_budget'])
    return result


def check_ledger(previous: dict, current: dict) -> None:
    if wallet_pin(previous) != wallet_pin(current):
        raise BudgetHold('wallet identity, caps or stop changed')
    if 'credit_budget' in previous: check_ledger(previous['credit_budget'], current['credit_budget'])
    present = {r['id']: r for r in current['attempts']}
    for old in previous['attempts']:
        new = present.get(old['id'])
        if new is None or old['category'] != new['category']:
            raise BudgetHold('prior ledger row missing; never reset a wallet')
        if old['charged_usd'] is not None and old['charged_usd'] != new['charged_usd']:
            raise BudgetHold('settled ledger charge changed')
        if old['charged_usd'] is not None and old['generation_id'] != new['generation_id']:
            raise BudgetHold('settled generation binding changed')
        if old['category'] != 'compute' and old['reservation_usd'] != new['reservation_usd']:
            raise BudgetHold('prior API reservation changed')


def backup_database(source: Path, destination: Path) -> None:
    """SQLite's consistent online backup; never overwrite a live ledger."""
    if destination.exists(): raise ValueError('ledger archive already exists')
    source = source.resolve()
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as original:
        with sqlite3.connect(destination) as copy: original.backup(copy)
    destination.chmod(0o600)
    with destination.open('rb') as handle: os.fsync(handle.fileno())


def inventory(root: Path, folders: list[Path]) -> dict[str, str]:
    output = {}
    for folder in folders:
        for file in sorted(folder.rglob('*')):
            if file.is_symlink(): raise BudgetHold('checkpoint symlink refused')
            if file.is_file() and file.name != 'commit.json':
                with file.open('rb') as handle: os.fsync(handle.fileno())
                output[str(file.relative_to(root))] = digest(file.read_bytes())
    return output


class SeriesStore:
    """One model/condition lineage; caller holds ``locked(root)`` throughout play."""
    def __init__(self, root: Path, *, profile, deals: list[dict], rules: Path,
                 model_pin: dict, wallet, resume: bool, announced_horizon: int | None = None,
                 allowed_sizes: set[int] | None = None):
        self.root = root; self.path = root / 'series-checkpoint.json'; self.wallet = wallet
        self.profile = profile; self.rules = rules
        requested = normalize_deals(deals, allowed_sizes)
        pin = {'profile': asdict(profile), 'rules_sha256': digest(rules.read_bytes()),
               'source_sha256': code_pins(), 'model': model_pin_safe(model_pin),
               'wallet': wallet_pin(wallet.report())}
        if resume:
            self.state = read(self.path); self.base = read(root / 'series-manifest.json')
            if self.base['pin'] != pin: raise BudgetHold('resume changed frozen profile/model/source/rules/wallet')
            self.revision = read(root / 'revisions' / (self.state['revision'] + '.json'))
            if requested != self.revision['deals']: raise BudgetHold('register an append-only extension before resume')
            self.verify()
            self.recover_committed()
            if self.state['inflight'] is not None:
                raise BudgetHold('incomplete game retained; reviewed recovery required, never automatic replay')
        else:
            if self.path.exists(): raise BudgetHold('existing series requires explicit resume')
            horizon = len(requested) if announced_horizon is None else announced_horizon
            if type(horizon) is not int or horizon < len(requested): raise ValueError('announced horizon covers committed deals')
            self.base = {'version': 1, 'pin': pin, 'game_boundary_only': True}
            atomic(root / 'series-manifest.json', self.base, immutable=True)
            self.revision = {'parent': None, 'deals': requested, 'announced_horizon': horizon,
                             'allowed_sizes': sorted(SIZES if allowed_sizes is None else allowed_sizes),
                             'reason': 'initial preregistration before outcomes'}
            rev = digest(encoded(self.revision)); atomic(root / 'revisions' / (rev+'.json'), self.revision, immutable=True)
            self.state = {'manifest': digest(encoded(self.base)), 'revision': rev, 'completed': [], 'inflight': None}
            self.save()
            protocol = root / 'protocol'; protocol.mkdir()
            shutil.copyfile(rules, protocol / 'rules.md')
            shutil.copyfile(ROOT/'bench_engine.so', protocol/'bench_engine.so')
            for name in pin['source_sha256']:
                if name.endswith('.py'):
                    target = protocol/name; target.parent.mkdir(exist_ok=True); shutil.copyfile(ROOT/name, target)
            for file in protocol.rglob('*'):
                if file.is_file():
                    with file.open('rb') as handle: os.fsync(handle.fileno())
            sync_directory(protocol)
        self.verify_protocol()

    def verify_protocol(self) -> None:
        archive = self.root/'protocol'
        if digest((archive/'rules.md').read_bytes()) != self.base['pin']['rules_sha256']:
            raise BudgetHold('archived full rulebook changed')
        for name, sha in self.base['pin']['source_sha256'].items():
            if digest((archive/name).read_bytes()) != sha:
                raise BudgetHold('archived runtime source changed: '+name)

    @property
    def next_index(self) -> int: return len(self.state['completed'])

    @property
    def deals(self) -> list[dict]: return self.revision['deals']

    def save(self) -> None: atomic(self.path, self.state)

    def verify(self) -> None:
        if digest(encoded(self.base)) != self.state['manifest'] or digest(encoded(self.revision)) != self.state['revision']:
            raise BudgetHold('series manifest/revision digest mismatch')
        revision = self.revision
        while revision['parent'] is not None:
            parent = read(self.root/'revisions'/(revision['parent']+'.json'))
            if digest(encoded(parent)) != revision['parent'] or revision['deals'][:len(parent['deals'])] != parent['deals']:
                raise BudgetHold('extension changed a preregistered prefix')
            if revision['announced_horizon'] < parent['announced_horizon']:
                raise BudgetHold('extension shrank the announced horizon')
            if not set(parent['allowed_sizes']) <= set(revision['allowed_sizes']):
                raise BudgetHold('extension removed a preregistered size')
            revision = parent
        previous = None
        for index, expected in enumerate(self.state['completed']):
            commit = self.load_commit(index, expected, previous)
            previous = expected
            report = read(self.root/f'checkpoints/game-{index:03d}/wallet.json')
            check_ledger(report, self.wallet.report())

    def load_commit(self, index: int, expected: str | None, previous: str | None) -> dict:
        commit = read(self.root/f'checkpoints/game-{index:03d}/commit.json')
        if expected is not None and digest(encoded(commit)) != expected: raise BudgetHold('completed game commit changed')
        if commit['index'] != index or commit['previous'] != previous or commit['deal'] != self.deals[index] or commit['manifest'] != self.state['manifest']:
            raise BudgetHold('completed game counter/deal/chain mismatch')
        revision = read(self.root/'revisions'/(commit['revision']+'.json'))
        if digest(encoded(revision)) != commit['revision'] or revision['deals'][index] != commit['deal']:
            raise BudgetHold('completed game revision binding changed')
        for name, sha in commit['files'].items():
            file = self.root/name
            if file.is_symlink() or not file.is_file() or digest(file.read_bytes()) != sha:
                raise BudgetHold('completed game evidence changed: '+name)
        return commit

    def recover_committed(self) -> None:
        index = self.next_index
        if self.state['inflight'] is None: return
        path = self.root/f'checkpoints/game-{index:03d}/commit.json'
        if not path.exists(): return
        previous = self.state['completed'][-1] if index else None
        commit = self.load_commit(index, None, previous)
        check_ledger(read(path.parent/'wallet.json'), self.wallet.report())
        self.state['completed'].append(digest(encoded(commit))); self.state['inflight'] = None; self.save()

    def restore(self, workspace, past) -> None:
        """Restore only model memory; the current billing ledger is NEVER rolled back."""
        if self.next_index and self.profile.condition == 'B':
            archive = read(self.root/f'checkpoints/game-{self.next_index-1:03d}/workspace-after.json')['archive']
            workspace.replace(archive)
        else: workspace.wipe()
        if past.root is not None:
            # Only verified own-public logs go into the model-visible archive.
            staging = Path(tempfile.mkdtemp(prefix='.past-', dir=self.root))
            from .v6 import PastGames
            rebuilt = PastGames(staging)
            for index in range(self.next_index): rebuilt.add(read(self.root/f'game-{index:03d}/public_log.json'))
            old = self.root/'.past-old'
            if old.exists(): shutil.rmtree(old)
            past.root.rename(old); staging.rename(past.root); shutil.rmtree(old); past._index = None

    def begin(self, index: int, workspace) -> None:
        if index != self.next_index or self.state['inflight'] is not None: raise BudgetHold('game counter is not at a clean boundary')
        if (self.root/f'game-{index:03d}').exists(): raise BudgetHold('uncommitted game exists; never rerun it')
        folder = self.root/f'checkpoints/game-{index:03d}'; folder.mkdir(parents=True, exist_ok=False)
        atomic(folder/'start.json', {'index': index, 'deal': self.deals[index],
            'revision': self.state['revision'], 'workspace_before': workspace.archive()}, immutable=True)
        self.state['inflight'] = index; self.save()

    def complete(self, index: int, row: dict, workspace, model) -> None:
        if self.state['inflight'] != index: raise BudgetHold('game commit counter mismatch')
        folder = self.root/f'checkpoints/game-{index:03d}'
        atomic(folder/'workspace-after.json', {'archive': workspace.archive(), 'sha256': workspace.digest()}, immutable=True)
        atomic(folder/'wallet.json', self.wallet.report(), immutable=True)
        backup_database(self.wallet.path, folder/'wallet.sqlite')
        if hasattr(self.wallet, 'credit_path'): backup_database(self.wallet.credit_path, folder/'credit-budget.sqlite')
        credit = getattr(model, 'credit_ledger', getattr(model, 'ledger', None))
        if credit is not None: backup_database(credit.path, folder/'native-credit.sqlite')
        commit = {'index': index, 'deal': self.deals[index], 'row': row,
                  'manifest': self.state['manifest'], 'revision': self.state['revision'],
                  'previous': self.state['completed'][-1] if index else None,
                  'files': inventory(self.root, [self.root/f'game-{index:03d}', folder])}
        atomic(folder/'commit.json', commit, immutable=True)  # Commit marker LAST.
        self.state['completed'].append(digest(encoded(commit))); self.state['inflight'] = None; self.save()

    def pause(self, index: int, workspace, history: list, reason: str) -> None:
        """Retain interrupted state without authorizing a generated re-ask."""
        if self.state['inflight'] != index: raise BudgetHold('pause counter mismatch')
        folder = self.root/f'checkpoints/game-{index:03d}'
        atomic(folder/'incomplete.json', {'classification': reason, 'workspace': workspace.archive(),
               'public_history': history, 'wallet': self.wallet.report()}, immutable=True)
        backup_database(self.wallet.path, folder/'incomplete-wallet.sqlite')

    def rows(self) -> list[dict]:
        return [read(self.root/f'checkpoints/game-{i:03d}/commit.json')['row'] for i in range(self.next_index)]


def extend_series(root: Path, additions: list[dict], *, expected_revision: str,
                  reason: str, announced_horizon: int | None = None, new_sizes: list[int] | None = None) -> dict:
    """Register only; no factory, network, money, replay or automatic execution."""
    root = Path(root)
    with locked(root):
        state = read(root/'series-checkpoint.json')
        if state['revision'] != expected_revision or state['inflight'] is not None:
            raise BudgetHold('extension requires current revision and clean game boundary')
        prior = read(root/'revisions'/(expected_revision+'.json'))
        if digest(encoded(prior)) != expected_revision: raise BudgetHold('prior revision changed')
        if not reason.strip() or not additions: raise ValueError('nonempty extension and preregistration reason required')
        sizes = set(prior['allowed_sizes']) if new_sizes is None else set(new_sizes)
        if not set(prior['allowed_sizes']) <= sizes: raise ValueError('cannot remove existing grid sizes')
        deals = normalize_deals(prior['deals'] + additions, sizes)
        horizon = prior['announced_horizon'] if announced_horizon is None else announced_horizon
        if type(horizon) is not int or horizon < len(deals) or horizon < prior['announced_horizon']:
            raise ValueError('extension cannot shrink its announced horizon')
        revision = {'parent': expected_revision, 'deals': deals, 'announced_horizon': horizon,
                    'allowed_sizes': sorted(sizes), 'reason': reason}
        sha = digest(encoded(revision)); atomic(root/'revisions'/(sha+'.json'), revision, immutable=True)
        state['revision'] = sha; atomic(root/'series-checkpoint.json', state)
        return {'revision': sha, 'games': len(deals), 'completed': len(state['completed']), 'dispatch': False}
