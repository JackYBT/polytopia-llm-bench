"""Explicit append-only compute items; immutable base caps and old rows stay intact.

The original category map remains the checkpoint identity. Effective compute
capacity is exposed separately. Only the reviewed atomic funder may publish
this one-time allowance after both legacy primaries are positively terminal.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
import sqlite3
import hashlib
import subprocess
from typing import Any

from bench.budget import BudgetHold, dollars, units
from bench.series_store import digest, encoded
from tools.cash_host_history import bound

AUTHORITY = Path('evidence/AUTHORITY-1055.json')
AUTHORITY_SHA = 'e5595cafe6461e6f35a90e16f8bfd7d82d913372c925b8bde0204973d1c810cc'
TABLE = 'bench_compute_allowance_20261115'
BASE = {'api': '1020', 'compute': '50', 'fees': '61', 'qualification': '19'}
EFFECTIVE_COMPUTE = units('63.5')
INCREMENT = units('13.5')
REVIEW_DIR = Path('evidence/review-b')
CANONICAL = Path('evidence/full-g1-20261112.sqlite')
PARTITION_SHA = '00eed18f6550f275efdb0e6750df921f0cc4bff4cadbaf31e85c4b48a4a1cadb'
# TRACK2 compute13 component (infra 19:05, BENCH 19:08): ONE separate, append-only night item on top of the
# original allowance. The original table/row/proposal are never changed; old readers never see the night table.
NIGHT_AUTHORITY = Path('evidence/AUTHORITY-1846.json')
NIGHT_AUTHORITY_SHA = 'cf4918928133166b1afd76b6c1d4c4969abe074736cb98e6cb98451938b60977'   # direct user/infra 18:46
NIGHT_TABLE = 'bench_compute_allowance_night13_20261116'
NIGHT_INCREMENT = units('13')
EFFECTIVE_WITH_NIGHT = units('76.5')
NIGHT_REVIEW_PREFIX = 'REVIEW-B-COMPUTE-ALLOWANCE-NIGHT13-'


# Infra01:56 single +3 item, append-only after the exact night13 payload.
BATCH_AUTHORITY = Path('evidence/20261117T095615Z-claude-1abdb7.md')
BATCH_AUTHORITY_SHA = '609d5ea23b770e9b0533603459201f93af636ba542576d86323e43e963347f4e'
BATCH_TABLE = 'bench_compute_allowance_batch3_20261117'
BATCH_INCREMENT = units('3')
EFFECTIVE_WITH_BATCH = units('79.5')
BATCH_REVIEW_PREFIX = 'REVIEW-B-COMPUTE-ALLOWANCE-BATCH3-'


def batch_proposal() -> dict:
    require(BATCH_AUTHORITY.is_file() and not BATCH_AUTHORITY.is_symlink()
        and digest(BATCH_AUTHORITY.read_bytes()) == BATCH_AUTHORITY_SHA,
        'exact raw infra01:56 compute3 authority required')
    return {'kind': 'COMPUTE_ALLOWANCE_BATCH3_20261117',
        'authority': {'path': str(BATCH_AUTHORITY), 'sha256': BATCH_AUTHORITY_SHA},
        'prior_proposal': night_proposal(), 'increment_usd': '3', 'effective_limit_usd': '79.5',
        'base_limit_usd': '50', 'total_cap_usd': '1150', 'notify_usd': '920',
        'effective_hard_stop_usd': '1104', 'base_categories_usd': dict(BASE),
        'no_release_or_renewal': True, 'canonical_wallet_path': str(CANONICAL),
        'wallet_id': wallet_identity(), 'model_partition_sha256': PARTITION_SHA}


def wallet_identity() -> str:
    return hashlib.sha256(str(CANONICAL.resolve()).encode()).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise BudgetHold(message)


def proposal() -> dict:
    authority = bound({'path': str(AUTHORITY), 'sha256': AUTHORITY_SHA})
    require(authority.get('kind') == 'USER_BENCH_COMPUTE_ALLOWANCE_20261115'
        and authority.get('approved') is True
        and authority.get('increment_usd') == '13.5'
        and authority.get('base_compute_usd') == '50'
        and authority.get('effective_compute_usd') == '63.5'
        and authority.get('base_categories_usd') == BASE
        and authority.get('run_lines_usd') == {'report': '920', 'effective_hard_stop': '1104', 'total_cap': '1150'}
        and authority.get('reserve_release_authorized') is False
        and authority.get('reserve_renewal_authorized') is False
        and authority.get('activation_requires_legacy_terminal') is True
        and authority.get('remaining_pairs') == 9 and authority.get('Q_usd') == '0.3'
        and authority.get('P_usd') == '1.2',
        'exact infra13.50 compute authority required')
    return {'kind': 'COMPUTE_ALLOWANCE_20261115',
        'authority': {'path': str(AUTHORITY), 'sha256': AUTHORITY_SHA},
        'base_limit_usd': '50', 'increment_usd': '13.5', 'effective_limit_usd': '63.5',
        'total_cap_usd': '1150', 'notify_usd': '920', 'effective_hard_stop_usd': '1104',
        'base_categories_usd': dict(BASE), 'no_release_or_renewal': True,
        'canonical_wallet_path': str(CANONICAL), 'wallet_id': wallet_identity(),
        'model_partition_sha256': PARTITION_SHA, 'remaining_pairs':9, 'Q_usd':'0.3', 'P_usd':'1.2'}


def night_proposal() -> dict:
    authority = bound({'path': str(NIGHT_AUTHORITY), 'sha256': NIGHT_AUTHORITY_SHA})
    require(authority.get('kind') == 'INFRA_BENCH_NIGHT_COMPUTE_ALLOWANCE_20261116_1846'
        and authority.get('approved') is True and authority.get('approver') == 'infra'
        and authority.get('increment_usd') == '13.00'
        and authority.get('base_compute_usd') == '50'
        and authority.get('prior_effective_compute_usd') == '63.50'
        and authority.get('effective_compute_usd') == '76.50'
        and authority.get('base_categories_usd') == BASE
        and authority.get('run_lines_usd') == {'report': '920', 'effective_hard_stop': '1104', 'total_cap': '1150'}
        and authority.get('old_rows_untouched') is True
        and authority.get('reserve_release_authorized_by_this_item') is False
        and authority.get('reserve_renewal_authorized') is False
        and authority.get('remaining_pairs') == 9 and authority.get('Q_usd') == '0.30' and authority.get('P_usd') == '1.20',
        'exact infra night13 compute authority required')
    return {'kind': 'COMPUTE_ALLOWANCE_NIGHT13_20261116',
        'authority': {'path': str(NIGHT_AUTHORITY), 'sha256': NIGHT_AUTHORITY_SHA},
        'prior_proposal': proposal(), 'increment_usd': '13', 'effective_limit_usd': '76.5', 'base_limit_usd': '50',
        'total_cap_usd': '1150', 'notify_usd': '920', 'effective_hard_stop_usd': '1104',
        'base_categories_usd': dict(BASE), 'no_release_or_renewal': True,
        'canonical_wallet_path': str(CANONICAL), 'wallet_id': wallet_identity(),
        'model_partition_sha256': PARTITION_SHA}


def _configuration(db: sqlite3.Connection) -> None:
    config = db.execute('SELECT total,limits,hold FROM config WHERE id=1').fetchone()
    stop = db.execute('SELECT threshold FROM stops WHERE id=1').fetchone()
    require(config is not None and config[0] == units(1150)
        and json.loads(config[1]) == {k: units(v) for k, v in BASE.items()}
        and stop == (units(920),), 'original compute allowance wallet configuration differs')
    policy = db.execute('SELECT policy_sha256,policy FROM model_partition_policy WHERE id=1').fetchone()
    require(policy is not None and policy[0] == PARTITION_SHA, 'compute allowance cannot change original model policy')
    from tools.model_partition import require as require_partition
    parsed=json.loads(policy[1])
    require_partition(parsed)
    require(parsed.get('sha256') == PARTITION_SHA, 'compute allowance model policy bytes differ')


def read_allowance(db: sqlite3.Connection, wallet_id: str) -> dict | None:
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()
    if not exists:
        require(not _fallback_exists(db), 'fallback requires original allowance')
        return None
    require(wallet_id == wallet_identity(), 'compute allowance is canonical-wallet only')
    rows = db.execute('SELECT id,payload_sha256,payload FROM ' + TABLE).fetchall()
    require(len(rows) == 1 and rows[0][0] == 1, 'exactly one durable compute allowance required')
    _, sha, raw = rows[0]
    require(isinstance(raw, str) and digest(raw.encode()) == sha, 'durable compute allowance digest differs')
    value = json.loads(raw)
    require(value.get('kind') == 'QUALIFIED_COMPUTE_ALLOWANCE_V1'
        and value.get('proposal') == proposal() and value.get('wallet_id') == wallet_id,
        'compute allowance identity/authority differs')
    _configuration(db)
    review_ref = value.get('source_review', {})
    review_path = Path(review_ref.get('path', ''))
    require(review_path.parent == REVIEW_DIR and review_path.name.startswith('REVIEW-B-COMPUTE-ALLOWANCE-'),
        'immutable independent compute review required')
    review = bound(review_ref)
    require(review.get('kind') == 'COMPUTE_ALLOWANCE_SOURCE_REVIEW'
        and review.get('reviewer_independent') is True
        and review.get('verdict') in ('PASS', 'SOURCE_PASS')
        and review.get('proposal') == proposal()
        and review.get('source_commit') == value.get('source_commit')
        and review.get('source_sha256') == value.get('source_sha256'),
        'independent compute source review differs')
    bound(value['legacy_terminal'])
    night = read_night(db, wallet_id, base_sha=sha)
    if night is None:
        require(not _fallback_exists(db), 'fallback requires night13 predecessor')
        require(not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (BATCH_TABLE,)).fetchone(),
            'batch3 item requires exact night13 predecessor')
        return {**value, 'payload_sha256': sha}
    batch = read_batch(db, wallet_id, night_sha=night['payload_sha256'])
    result = {**value, 'payload_sha256': sha, 'night13': night}
    if batch is not None:
        result['batch3'] = batch
        fallback = read_fallback15(db, wallet_id, batch_sha=batch['payload_sha256'])
        if fallback is not None:result['fallback15'] = fallback
    else:require(not _fallback_exists(db), 'fallback requires batch3 predecessor')
    return result


def read_night(db: sqlite3.Connection, wallet_id: str, *, base_sha: str) -> dict | None:
    """The optional night item; only valid on top of the exact original allowance it names."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (NIGHT_TABLE,)).fetchone()
    if not exists:
        return None
    rows = db.execute('SELECT id,payload_sha256,payload FROM ' + NIGHT_TABLE).fetchall()
    require(len(rows) == 1 and rows[0][0] == 1, 'exactly one durable night13 compute item required')
    _, sha, raw = rows[0]
    require(isinstance(raw, str) and digest(raw.encode()) == sha, 'durable night13 compute item digest differs')
    value = json.loads(raw)
    require(value.get('kind') == 'QUALIFIED_COMPUTE_ALLOWANCE_NIGHT13_V1'
        and value.get('proposal') == night_proposal() and value.get('wallet_id') == wallet_id
        and value.get('base_allowance_payload_sha256') == base_sha,
        'night13 compute item identity/authority differs')
    _night_review(value)
    return {**value, 'payload_sha256': sha}


def _night_review(value: dict) -> dict:
    review_ref = value.get('source_review', {})
    review_path = Path(review_ref.get('path', ''))
    require(review_path.parent == REVIEW_DIR and review_path.name.startswith(NIGHT_REVIEW_PREFIX),
        'immutable independent night13 compute review required')
    review = bound(review_ref)
    require(review.get('kind') == 'COMPUTE_ALLOWANCE_NIGHT13_SOURCE_REVIEW'
        and review.get('reviewer_independent') is True
        and review.get('verdict') in ('PASS', 'SOURCE_PASS')
        and review.get('proposal') == night_proposal()
        and review.get('source_commit') == value.get('source_commit')
        and review.get('source_sha256') == value.get('source_sha256'),
        'independent night13 compute source review differs')
    return review


def read_batch(db: sqlite3.Connection, wallet_id: str, *, night_sha: str) -> dict | None:
    """Optional +3 item bound to the exact immutable night13 payload."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (BATCH_TABLE,)).fetchone()
    if not exists:
        return None
    rows = db.execute('SELECT id,payload_sha256,payload FROM ' + BATCH_TABLE).fetchall()
    require(len(rows) == 1 and rows[0][0] == 1, 'exactly one durable batch3 compute item required')
    _, sha, raw = rows[0]
    require(isinstance(raw, str) and digest(raw.encode()) == sha, 'durable batch3 compute item digest differs')
    value = json.loads(raw)
    require(isinstance(value, dict) and set(value) == BATCH_FIELDS, 'exact durable batch3 fields required')
    require(value.get('kind') == 'QUALIFIED_COMPUTE_ALLOWANCE_BATCH3_V1'
        and value.get('proposal') == batch_proposal() and value.get('wallet_id') == wallet_id
        and value.get('night_allowance_payload_sha256') == night_sha,
        'batch3 compute item identity/authority differs')
    _batch_review(value)
    return {**value, 'payload_sha256': sha}


def _batch_review(value: dict) -> dict:
    review_ref = value.get('source_review', {})
    review_path = Path(review_ref.get('path', ''))
    require(review_path.parent == REVIEW_DIR and review_path.name.startswith(BATCH_REVIEW_PREFIX),
        'immutable independent batch3 compute review required')
    review = bound(review_ref)
    require(review.get('kind') == 'COMPUTE_ALLOWANCE_BATCH3_SOURCE_REVIEW'
        and review.get('reviewer_independent') is True
        and review.get('verdict') in ('PASS', 'SOURCE_PASS')
        and review.get('proposal') == batch_proposal()
        and review.get('source_commit') == value.get('source_commit')
        and review.get('source_sha256') == value.get('source_sha256'),
        'independent batch3 compute source review differs')
    return review


def effective_limit(value: dict | None) -> int:
    """50 base, then63.5/76.5/79.5/92.45 only through their verified durable items."""
    if value is None:
        return units(50)
    if value.get('fallback15') is not None:
        require(value.get('batch3') is not None and value.get('night13') is not None, 'fallback requires exact predecessors')
        return EFFECTIVE_WITH_FALLBACK15
    if value.get('batch3') is not None:
        require(value.get('night13') is not None, 'batch3 requires night13')
        return EFFECTIVE_WITH_BATCH
    return EFFECTIVE_WITH_NIGHT if value.get('night13') is not None else EFFECTIVE_COMPUTE


def summary(value: dict) -> dict:
    result = {'base_limit_usd': '50', 'increment_usd': '13.5', 'effective_limit_usd': '63.5',
        'wallet_id': value['wallet_id'], 'proposal': value['proposal'],
        'payload_sha256': value['payload_sha256'], 'source_review': value['source_review'],
        'legacy_terminal': value['legacy_terminal']}
    night = value.get('night13')
    if night is not None:   # absent night item: byte-identical original summary
        result['effective_limit_usd'] = '76.5'
        result['night13'] = {'increment_usd': '13', 'proposal': night['proposal'],
            'payload_sha256': night['payload_sha256'], 'source_review': night['source_review']}
    batch = value.get('batch3')
    if batch is not None:
        result['effective_limit_usd'] = '79.5'
        result['batch3'] = {'increment_usd': '3', 'proposal': batch['proposal'],
            'payload_sha256': batch['payload_sha256'], 'source_review': batch['source_review']}
    fallback = value.get('fallback15')
    if fallback is not None:
        result['effective_limit_usd'] = '92.45'
        result['fallback15'] = {k:fallback[k] for k in ('proposal','payload_sha256','source_review','operator_disposition','activated_epoch')}
    return result


def annotate_report(report: dict, value: dict | None) -> None:
    if value is not None:
        require(report['cap_usd'] == '1150' and report['stop_at_usd'] == '920'
            and {k: v['limit_usd'] for k, v in report['categories'].items()} == BASE,
            'compute allowance cannot normalize changed base caps')
        report['compute_allowance'] = summary(value)
        category = report['categories']['compute']
        limit = effective_limit(value)
        category['effective_limit_usd'] = dollars(limit)
        category['effective_available_usd'] = dollars(max(0,
            limit - units(category['charged_usd']) - units(category['pending_usd'])))


def category_limit(report: dict, category: str) -> int:
    base = units(report['categories'][category]['limit_usd'])
    value = report.get('compute_allowance')
    if category != 'compute' or value is None:
        return base
    from bench.wallet_sqlite import reader
    db = reader(CANONICAL)
    try:
        durable = read_allowance(db, report['wallet_id'])
    finally:
        db.close()
    require(durable is not None and summary(durable) == value, 'effective compute report has no matching durable allowance')
    limit = effective_limit(durable)
    require(base == units(50) and value.get('proposal') == proposal()
        and value.get('wallet_id') == report['wallet_id']
        and value.get('effective_limit_usd') == dollars(limit)
        and report['categories']['compute'].get('effective_limit_usd') == dollars(limit),
        'effective compute report differs from durable allowance')
    return limit


def reservation_limit(db: sqlite3.Connection, wallet_id: str, category: str, base: int) -> int:
    if category != 'compute':
        return base
    value = read_allowance(db, wallet_id)
    if value is None:
        return base
    require(base == units(50), 'compute allowance base must remain50')
    return effective_limit(value)


def verify_publication_inputs(payload: dict) -> None:
    """All inputs remain bound; no caller-provided boolean can waive a gate."""
    require(payload.get('kind') == 'QUALIFIED_COMPUTE_ALLOWANCE_V1'
        and payload.get('proposal') == proposal(), 'exact compute publication proposal required')
    review = bound(payload['source_review'])
    require(Path(payload['source_review']['path']).parent == REVIEW_DIR
        and Path(payload['source_review']['path']).name.startswith('REVIEW-B-COMPUTE-ALLOWANCE-')
        and review.get('kind') == 'COMPUTE_ALLOWANCE_SOURCE_REVIEW'
        and review.get('reviewer_independent') is True
        and review.get('verdict') in ('PASS', 'SOURCE_PASS')
        and review.get('proposal') == proposal()
        and review.get('source_commit') == payload.get('source_commit')
        and review.get('source_sha256') == payload.get('source_sha256'), 'review does not bind compute publisher')
    # The operator's identical-entry proof is a pre-launch gate. It cannot be
    # a prerequisite of its own scratch-wallet preparation. No source/terminal
    # or financial predicate is replaced when preparing that scratch wallet.
    from tools.compute_allowance_terminal import validate
    validate(payload['legacy_terminal'])


def publication_source(root: Path, payload: dict, *, marker: str = 'compute_allowance', expected: dict | None = None) -> None:
    """Executing source, manifest, independent review and current QA are exact."""
    root = Path(root).resolve()
    require(root == Path(__file__).resolve().parents[1], 'publisher must run from its frozen source root')
    from tools.cash_successor_plan import exact_review
    from tools.cash_successor_entry import _qa
    from tools.stop7_disposition import complete_pins
    plan = bound(payload['source_manifest'])
    require(Path(payload['source_manifest']['path']) == root / 'evidence/full-run/manifest.json'
        and plan['source_commit'] == payload['source_commit']
        and plan['source_sha256'] == payload['source_sha256']
        and complete_pins(root).items() <= plan['source_sha256'].items()
        and subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True,timeout=5).strip() == plan['source_commit'],
        'executing compute publisher source/manifest differs')
    independent = exact_review(plan,root)
    require(independent.get(marker) == (proposal() if expected is None else expected),
        'exact successor review must bind compute allowance')
    _qa(plan,root,bound(payload['admission']))


def _booked_unknown_valid(reserve: int, charged: int | None, raw_meta: str) -> bool:
    """Accept the existing conservative booking, without certifying its bill."""
    if charged != reserve or reserve <= 0:
        return False
    try:
        meta = json.loads(raw_meta)
        if 'timeout_booking' not in meta:
            booking = meta['process_exit_booking']
            epoch = booking['booked_at_epoch']
            pid = booking['child_pid']
            session = booking['session_id']
            return (isinstance(meta.get('model'), str) and bool(meta['model'].strip())
                and type(pid) is int and pid > 0
                and session == meta.get('session_id') == 'fullg1-' + str(pid)
                and set(booking) == {'classification', 'booked_at_epoch', 'child_pid',
                                     'session_id', 'actual_provider_cost_known'}
                and booking['classification'] == 'unknown, booked at reserve'
                and booking['actual_provider_cost_known'] is False
                and type(epoch) in (int, float) and math.isfinite(epoch) and epoch > 0)
        booking = meta['timeout_booking']
        epoch = booking['booked_at_epoch']
        evidence = booking['evidence']
        # Earlier reviewed bookings stored an authority reference, later ones
        # store text. Preserve both; archive verification attests references.
        evidence_valid = ((isinstance(evidence, str) and bool(evidence.strip()))
            or (isinstance(evidence, dict) and set(evidence) == {'path', 'sha256'}
                and isinstance(evidence['path'], str) and Path(evidence['path']).is_absolute()
                and isinstance(evidence['sha256'], str) and len(evidence['sha256']) == 64
                and all(ch in '0123456789abcdef' for ch in evidence['sha256'])))
        return (isinstance(meta.get('model'), str) and bool(meta['model'].strip())
            and isinstance(meta.get('session_id'), str) and bool(meta['session_id'].strip())
            and set(booking) == {'classification', 'evidence', 'booked_at_epoch', 'actual_provider_cost_known'}
            and booking['classification'] == 'unknown, booked at reserve'
            and booking['actual_provider_cost_known'] is False
            and evidence_valid
            and type(epoch) in (int, float) and math.isfinite(epoch) and epoch > 0)
    except (ValueError, KeyError, TypeError):
        return False


def publish(wallet: Any, payload: dict, *, root: Path) -> dict:
    """One atomic table insert through the funder; no config/attempt UPDATE."""
    require(isinstance(payload,dict) and set(payload)=={'kind','proposal','wallet_id','source_manifest',
        'source_commit','source_sha256','source_review','legacy_terminal','admission'},
        'exact compute publication payload fields required')
    publication_source(root,payload)
    verify_publication_inputs(payload)
    require(Path(wallet.path).resolve() == CANONICAL.resolve()
        and wallet.report()['wallet_id'] == payload.get('wallet_id') == wallet_identity(), 'publication wallet identity differs')
    serialized = encoded(payload).decode(); sha = digest(serialized.encode())
    with wallet.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        _configuration(db)
        require(db.execute('SELECT hold FROM config WHERE id=1').fetchone() == (None,), 'compute allowance retains global hold')
        require(not db.execute("SELECT 1 FROM cash_holds WHERE id=1").fetchone(),
            'compute allowance retains shared cash hold')
        require(not db.execute("SELECT 1 FROM attempts WHERE category='api' AND charged IS NULL").fetchone(),
            'legacy pending API prevents compute activation')
        raw_rows = db.execute('SELECT category,reserve,charged,state,meta FROM attempts').fetchall()
        require(all(category in BASE and type(reserve) is int and reserve >= 0
            and (charged is None or type(charged) is int and 0 <= charged <= reserve)
            and (state in ('pending','settled','uncertain')
                or (state == 'unknown_booked_at_reserve' and category == 'api'
                    and _booked_unknown_valid(reserve,charged,meta)))
            for category,reserve,charged,state,meta in raw_rows),
            'corrupt individual ledger row prevents compute activation')
        rows = [(category,reserve if charged is None else charged) for category,reserve,charged,_,_ in raw_rows]
        require(sum(v for _, v in rows) < units(1104), 'compute activation cannot bypass effective stop')
        caps = {**{k: units(v) for k, v in BASE.items()}, 'compute': EFFECTIVE_COMPUTE}
        require(all(k in caps and sum(v for c, v in rows if c == k) <= caps[k]
            for k in {c for c, _ in rows}), 'existing category exposure exceeds allowance')
        db.execute('CREATE TABLE IF NOT EXISTS ' + TABLE +
            '(id INTEGER PRIMARY KEY CHECK(id=1),payload_sha256 TEXT NOT NULL,payload TEXT NOT NULL)')
        saved = db.execute('SELECT payload_sha256,payload FROM ' + TABLE + ' WHERE id=1').fetchone()
        require(saved is None or saved == (sha, serialized), 'existing compute allowance cannot renew/change')
        if saved is None:
            db.execute('INSERT INTO ' + TABLE + ' VALUES(1,?,?)', (sha, serialized))
        read_allowance(db, payload['wallet_id'])
    wallet.flush()
    return {'kind': 'COMPUTE_ALLOWANCE_PUBLICATION', 'payload_sha256': sha,
        'base_limits_unchanged': True, 'old_attempts_unchanged': True, 'reservation_created': False}


NIGHT_FIELDS = {'kind', 'proposal', 'wallet_id', 'base_allowance_payload_sha256', 'source_manifest',
                'source_commit', 'source_sha256', 'source_review', 'admission'}


def verify_night_publication_inputs(payload: dict) -> None:
    """All inputs remain bound; no caller-provided boolean can waive a gate."""
    require(payload.get('kind') == 'QUALIFIED_COMPUTE_ALLOWANCE_NIGHT13_V1'
        and payload.get('proposal') == night_proposal(), 'exact night13 publication proposal required')
    _night_review(payload)


def publish_night(wallet: Any, payload: dict, *, root: Path) -> dict:
    """One atomic insert of the separate night item; no config/attempt/original-allowance UPDATE.

    Same guards as the original publication, at the 76.5 effective compute line. Compare-and-set: absent -> insert,
    byte-identical -> idempotent, anything else -> refuse (no renewal, no second item)."""
    require(isinstance(payload, dict) and set(payload) == NIGHT_FIELDS, 'exact night13 publication payload fields required')
    publication_source(root, payload, marker='compute_allowance_night13', expected=night_proposal())
    verify_night_publication_inputs(payload)
    require(Path(wallet.path).resolve() == CANONICAL.resolve()
        and wallet.report()['wallet_id'] == payload.get('wallet_id') == wallet_identity(), 'publication wallet identity differs')
    serialized = encoded(payload).decode(); sha = digest(serialized.encode())
    with wallet.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        _configuration(db)
        base = read_allowance(db, payload['wallet_id'])
        require(base is not None and base['payload_sha256'] == payload['base_allowance_payload_sha256'],
            'night13 requires the exact published original allowance')
        require(db.execute('SELECT hold FROM config WHERE id=1').fetchone() == (None,), 'night13 retains global hold')
        require(not db.execute("SELECT 1 FROM cash_holds WHERE id=1").fetchone(), 'night13 retains shared cash hold')
        require(not db.execute("SELECT 1 FROM attempts WHERE category='api' AND charged IS NULL").fetchone(),
            'legacy pending API prevents night13 activation')
        raw_rows = db.execute('SELECT category,reserve,charged,state,meta FROM attempts').fetchall()
        require(all(category in BASE and type(reserve) is int and reserve >= 0
            and (charged is None or type(charged) is int and 0 <= charged <= reserve)
            and (state in ('pending','settled','uncertain')
                or (state == 'unknown_booked_at_reserve' and category == 'api'
                    and _booked_unknown_valid(reserve,charged,meta)))
            for category,reserve,charged,state,meta in raw_rows),
            'corrupt individual ledger row prevents night13 activation')
        rows = [(category,reserve if charged is None else charged) for category,reserve,charged,_,_ in raw_rows]
        require(sum(v for _, v in rows) < units(1104), 'night13 activation cannot bypass effective stop')
        caps = {**{k: units(v) for k, v in BASE.items()}, 'compute': EFFECTIVE_WITH_NIGHT}
        require(all(k in caps and sum(v for c, v in rows if c == k) <= caps[k]
            for k in {c for c, _ in rows}), 'existing category exposure exceeds night13 allowance')
        db.execute('CREATE TABLE IF NOT EXISTS ' + NIGHT_TABLE +
            '(id INTEGER PRIMARY KEY CHECK(id=1),payload_sha256 TEXT NOT NULL,payload TEXT NOT NULL)')
        saved = db.execute('SELECT payload_sha256,payload FROM ' + NIGHT_TABLE + ' WHERE id=1').fetchone()
        require(saved is None or saved == (sha, serialized), 'existing night13 item cannot renew/change')
        if saved is None:
            db.execute('INSERT INTO ' + NIGHT_TABLE + ' VALUES(1,?,?)', (sha, serialized))
        value = read_allowance(db, payload['wallet_id'])
        require(value is not None and value.get('night13', {}).get('payload_sha256') == sha, 'night13 read-back differs')
    wallet.flush()
    return {'kind': 'COMPUTE_ALLOWANCE_NIGHT13_PUBLICATION', 'payload_sha256': sha, 'effective_limit_usd': '76.5',
        'original_allowance_unchanged': True, 'base_limits_unchanged': True, 'old_attempts_unchanged': True,
        'reservation_created': False}


BATCH_FIELDS = {'kind', 'proposal', 'wallet_id', 'night_allowance_payload_sha256', 'source_manifest',
                'source_commit', 'source_sha256', 'source_review', 'admission'}


def verify_batch_publication_inputs(payload: dict) -> None:
    """All inputs remain bound; no caller-provided boolean can waive a gate."""
    require(payload.get('kind') == 'QUALIFIED_COMPUTE_ALLOWANCE_BATCH3_V1'
        and payload.get('proposal') == batch_proposal(), 'exact batch3 publication proposal required')
    _batch_review(payload)


def publish_batch(wallet: Any, payload: dict, *, root: Path) -> dict:
    """One atomic insert of the separate +3 item; no config/attempt/original-allowance UPDATE.

    Same guards as the original publication, at the 79.5 effective compute line. Compare-and-set: absent -> insert,
    byte-identical -> idempotent, anything else -> refuse (no renewal, no second item)."""
    require(isinstance(payload, dict) and set(payload) == BATCH_FIELDS, 'exact batch3 publication payload fields required')
    publication_source(root, payload, marker='compute_allowance_batch3', expected=batch_proposal())
    verify_batch_publication_inputs(payload)
    require(Path(wallet.path).resolve() == CANONICAL.resolve()
        and wallet.report()['wallet_id'] == payload.get('wallet_id') == wallet_identity(), 'publication wallet identity differs')
    serialized = encoded(payload).decode(); sha = digest(serialized.encode())
    with wallet.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        _configuration(db)
        base = read_allowance(db, payload['wallet_id'])
        require(base is not None and base.get('night13', {}).get('payload_sha256') == payload['night_allowance_payload_sha256'],
            'batch3 requires the exact published night13 allowance')
        from tools.compute_allowance_terminal import validate as validate_terminal
        validate_terminal(base['legacy_terminal'])
        require(db.execute('SELECT hold FROM config WHERE id=1').fetchone() == (None,), 'batch3 retains global hold')
        require(not db.execute("SELECT 1 FROM cash_holds WHERE id=1").fetchone(), 'batch3 retains shared cash hold')
        require(not db.execute("SELECT 1 FROM attempts WHERE category='api' AND charged IS NULL").fetchone(),
            'legacy pending API prevents batch3 activation')
        raw_rows = db.execute('SELECT category,reserve,charged,state,meta FROM attempts').fetchall()
        require(all(category in BASE and type(reserve) is int and reserve >= 0
            and (charged is None or type(charged) is int and 0 <= charged <= reserve)
            and (state in ('pending','settled','uncertain')
                or (state == 'unknown_booked_at_reserve' and category == 'api'
                    and _booked_unknown_valid(reserve,charged,meta)))
            for category,reserve,charged,state,meta in raw_rows),
            'corrupt individual ledger row prevents batch3 activation')
        rows = [(category,reserve if charged is None else charged) for category,reserve,charged,_,_ in raw_rows]
        require(sum(v for _, v in rows) < units(1104), 'batch3 activation cannot bypass effective stop')
        caps = {**{k: units(v) for k, v in BASE.items()}, 'compute': EFFECTIVE_WITH_BATCH}
        require(all(k in caps and sum(v for c, v in rows if c == k) <= caps[k]
            for k in {c for c, _ in rows}), 'existing category exposure exceeds batch3 allowance')
        db.execute('CREATE TABLE IF NOT EXISTS ' + BATCH_TABLE +
            '(id INTEGER PRIMARY KEY CHECK(id=1),payload_sha256 TEXT NOT NULL,payload TEXT NOT NULL)')
        saved = db.execute('SELECT payload_sha256,payload FROM ' + BATCH_TABLE + ' WHERE id=1').fetchone()
        require(saved is None or saved == (sha, serialized), 'existing batch3 item cannot renew/change')
        if saved is None:
            db.execute('INSERT INTO ' + BATCH_TABLE + ' VALUES(1,?,?)', (sha, serialized))
        value = read_allowance(db, payload['wallet_id'])
        require(value is not None and value.get('batch3', {}).get('payload_sha256') == sha, 'batch3 read-back differs')
    wallet.flush()
    return {'kind': 'COMPUTE_ALLOWANCE_BATCH3_PUBLICATION', 'payload_sha256': sha, 'effective_limit_usd': '79.5',
        'original_allowance_unchanged': True, 'base_limits_unchanged': True, 'old_attempts_unchanged': True,
        'reservation_created': False}


# Exact conditional fallback only. the operator's unapproved26.10 alternative is NOT a publisher choice.
FALLBACK_MARKER = 'compute_cohort_fallback15'
FALLBACK_TABLE = 'bench_compute_cohort_choice_20261117'
FALLBACK_AUTHORITY = Path('evidence/PRIMARY-USER-0830-GLM-AND-COMPUTE-AUTHORITY.json')
FALLBACK_AUTHORITY_SHA = '010763042ef249a3dba13fde089a9520eb324df8801cd6d92afd484ba648f050'
FALLBACK_NOT_BEFORE = 1794936900  # 2026-11-17 09:35 PT /17:35 UTC.
EFFECTIVE_WITH_FALLBACK15 = units('92.45')
FALLBACK_FIELDS = {'kind','proposal','wallet_id','batch_allowance_payload_sha256',
    'source_manifest','source_commit','source_sha256','source_review','admission','operator_disposition'}


def fallback_proposal() -> dict:
    authority = bound({'path':str(FALLBACK_AUTHORITY),'sha256':FALLBACK_AUTHORITY_SHA})
    require(authority.get('kind') == 'BENCH_RETAINED_PRIMARY_USER_MESSAGE'
        and isinstance(authority.get('followup_0834_primary_verbatim'), str), 'exact primary08:34 authority required')
    return {'kind':'CONDITIONAL_COMPUTE_FALLBACK15_20261117',
        'authority':{'path':str(FALLBACK_AUTHORITY),'sha256':FALLBACK_AUTHORITY_SHA},
        'cohort_item':'BENCH-COMPUTE-20261117-0935','choice':'FALLBACK_6H_15',
        'not_before_epoch':FALLBACK_NOT_BEFORE,'operator_no_Jack_confirmation_required':True,
        'prior_proposal':batch_proposal(),'prior_effective_limit_usd':'79.5',
        'increment_usd':'12.95','effective_limit_usd':'92.45','absolute_ceiling_usd':'95.4',
        'cohort_compute_quote_usd':'15','model_count':10,'Q_usd':'0.3','P_usd':'1.2',
        'P_window_seconds':21600,'do_not_fund_both_choices':True,
        'base_categories_usd':dict(BASE),'total_cap_usd':'1150','notify_usd':'920',
        'effective_hard_stop_usd':'1104','old_rows_untouched':True,'no_release_or_renewal':True}


COHORT_AUTHORITY = {'path':'evidence/PRIMARY-USER-1002-ALLA6H-AUTHORITY.json',
                    'sha256':'74c28aaecca4705679d229ddf7aaa2d9a35aeb55cf6c3a9c28ae860fd9ea6f44'}


def cohort_proposal() -> dict:
    """New infra10:02/10:14 input; the old two-A authority stays unchanged."""
    authority=bound(COHORT_AUTHORITY)
    require(authority.get('kind')=='BENCH_RETAINED_PRIMARY_USER_MESSAGE'
        and authority.get('message_time_PT')=='2026-11-17 10:02'
        and authority.get('approved') is True and authority.get('approver')=='infra',
        'exact all-A six-hour authority required')
    return {**fallback_proposal(),'kind':'COMPUTE_ALL_A_BPRIME_6H_20261117',
        'authority':dict(COHORT_AUTHORITY),'cohort_item':'BENCH-COMPUTE-20261117-1002',
        'choice':'ALL_A_BPRIME_6H_15','not_before_epoch':1794938520,
        'selection_mode':'all_remaining_A','maximum_A_cells':authority['maximum_A_cells'],
        'B_prime_cells':authority['Bprime_cells'],'per_new_game_window_fit':True,
        'maximum_active_per_model':2,'maximum_shared':13,'renewal_authorized':False}


MIXED_AUTHORITY = Path('evidence/20261117T185420Z-claude-951bb9.md')
MIXED_AUTHORITY_SHA = '43c714235ca47c752d4e06726169d92c95963324f81f5235fc7e3c27dae28503'


def mixed_proposal() -> dict:
    """One exact seven-model allocation inside the same immutable15 choice."""
    require(MIXED_AUTHORITY.is_file() and not MIXED_AUTHORITY.is_symlink()
        and digest(MIXED_AUTHORITY.read_bytes()) == MIXED_AUTHORITY_SHA,
        'exact raw infra10:54 mixed-window authority required')
    six = ('deepseek/deepseek-v4.1-flash-1017','minimax/minimax-m3.1-flash',
           'meta/muse-spark-1.3','qwen/qwen3.8-max-prime')
    twelve = ('google/gemini-4-carbon','mistralai/mistral-large-4-0','z-ai/glm-5.3')
    quotes = {model:{'Q_usd':'0.3','Q_window_seconds':5000,'P_usd':amount,
                     'P_window_seconds':seconds}
              for models,amount,seconds in ((six,'1.2',21600),(twelve,'2.31',43200))
              for model in models}
    return {**cohort_proposal(),'kind':'COMPUTE_ALL_A_BPRIME_MIXED_20261117',
        'authority':{'path':str(MIXED_AUTHORITY),'sha256':MIXED_AUTHORITY_SHA},
        'cohort_item':'BENCH-COMPUTE-20261117-1054','choice':'ALL_A_BPRIME_MIXED_15',
        'not_before_epoch':1794941640,'cohort_compute_quote_usd':'13.83',
        'cohort_budget_usd':'15','model_count':7,'model_quotes':quotes,
        'Q_usd':None,'P_usd':None,'P_window_seconds':None}


def _selected_proposal(value: dict) -> dict:
    if value==fallback_proposal():return value
    if value==cohort_proposal():return value
    require(value==mixed_proposal(),'unknown compute cohort authority input')
    return value


def _fallback_exists(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (FALLBACK_TABLE,)).fetchone() is not None


def _fallback_disposition(ref: dict, *, at: float, publication: bool, proposal: dict | None = None) -> None:
    expected=_selected_proposal(fallback_proposal()if proposal is None else proposal)
    value = bound(ref)
    required = {'kind','authority','cohort_item','choice','jack_answer','approved','approver',
        'observed_epoch','issued_epoch','expires_epoch','cohort_compute_quote_usd','effective_compute_limit_usd'}
    require(isinstance(value,dict) and set(value) == required, 'exact fallback operator disposition required')
    require(value['kind'] == 'COMPUTE_FALLBACK15_OPERATOR_DISPOSITION_V1'
        and value['authority'] == expected['authority']
        and value['cohort_item'] == expected['cohort_item']
        and value['choice'] == expected['choice']
        and value['jack_answer'] == ({'ALL_A_BPRIME_6H_15':'NO_ANSWER_AS_OF_1002',
            'ALL_A_BPRIME_MIXED_15':'NO_ANSWER_AS_OF_1054'}.get(expected['choice'],'NO_ANSWER_AS_OF_0935'))
        and value['approved'] is True and value['approver'] == 'infra'
        and value['cohort_compute_quote_usd'] == expected['cohort_compute_quote_usd'] and value['effective_compute_limit_usd'] == '92.45',
        'fallback needs explicit no-the operator infra confirmation; no26.10/dual funding')
    epochs = [value[k] for k in ('observed_epoch','issued_epoch','expires_epoch')]
    require(all(type(v) in (int,float) and math.isfinite(v) for v in [at,*epochs])
        and expected['not_before_epoch'] <= epochs[0] <= epochs[1] <= at <= epochs[2]
        and 0 < epochs[2]-epochs[1] <= 300, 'fallback disposition time is early, stale or foreign')
    if publication:require(time.time() >= expected['not_before_epoch'], 'cohort cannot activate before its authority')


def _fallback_review(value: dict) -> None:
    expected=_selected_proposal(value['proposal'])
    ref = value['source_review']; path = Path(ref['path']); review = bound(ref)
    require(path.parent == REVIEW_DIR and path.name.startswith('REVIEW-B-COMPUTE-FALLBACK15-')
        and review.get('kind') == 'COMPUTE_FALLBACK15_SOURCE_REVIEW'
        and review.get('reviewer_independent') is True and review.get('verdict') in ('PASS','SOURCE_PASS')
        and review.get('proposal') == expected
        and review.get('source_commit') == value['source_commit']
        and review.get('source_sha256') == value['source_sha256'], 'independent exact fallback source review required')


def read_fallback15(db: sqlite3.Connection, wallet_id: str, *, batch_sha: str) -> dict | None:
    if not _fallback_exists(db):return None
    rows = db.execute('SELECT id,payload_sha256,payload FROM '+FALLBACK_TABLE).fetchall()
    require(len(rows) == 1 and rows[0][0] == 1, 'one immutable compute cohort choice required')
    _,sha,raw = rows[0]; require(isinstance(raw,str) and digest(raw.encode()) == sha, 'fallback payload digest differs')
    value = json.loads(raw)
    require(isinstance(value,dict) and set(value) == FALLBACK_FIELDS | {'activated_epoch'}
        and value['kind'] == 'QUALIFIED_COMPUTE_FALLBACK15_V1'
        and value['proposal'] == _selected_proposal(value['proposal']) and value['wallet_id'] == wallet_id == wallet_identity()
        and value['batch_allowance_payload_sha256'] == batch_sha, 'fallback choice/predecessor/authority differs')
    _fallback_review(value)
    _fallback_disposition(value['operator_disposition'], at=value['activated_epoch'], publication=False,proposal=value['proposal'])
    return {**value,'payload_sha256':sha}


def validate_fallback_plan(plan: dict) -> None:
    """Each distinct authority input retains its exact operation scope."""
    marker=plan.get('cash_terminal_successor',{})
    proposal=_selected_proposal(marker.get(FALLBACK_MARKER))
    from tools.cash_work_package import all_remaining_A
    cohort=all_remaining_A(plan)
    package=plan.get('cash_work_package',{})
    selected=package.get('A')
    if proposal['choice']in('ALL_A_BPRIME_6H_15','ALL_A_BPRIME_MIXED_15'):
        from tools.bprime import marker as bprime_marker
        model=package.get('model_id')
        maximum=proposal['maximum_A_cells'].get(model)
        if proposal['choice']=='ALL_A_BPRIME_MIXED_15':
            require(model in proposal['model_quotes'],'mixed allocation excludes this model')
        require(cohort is not None and cohort['selection_mode']=='all_remaining_A'
            and isinstance(maximum,list) and isinstance(selected,list)
            and selected==sorted(set(selected)) and all(type(i)is int and i in maximum for i in selected)
            and package.get('B')==[] and marker.get('required_model_ids')==[model]
            and bprime_marker(plan) is not None,
            'all-A cohort requires approved model/cells and exact named B-prime')
        return
    require(cohort is not None and cohort['selection_mode']=='next_two_A'
        and isinstance(selected,list) and 1<=len(selected)<=2
        and package.get('B')==[] and marker.get('bprime') is None,
        'fallback permits only next-two-A, no named B-prime cohort')


def validate_fallback_window(binding: dict, role: str, amount: str, seconds: int) -> None:
    if binding.get(FALLBACK_MARKER) is None:return
    proposal=_selected_proposal(binding[FALLBACK_MARKER])
    if proposal['choice']=='ALL_A_BPRIME_MIXED_15':
        models=binding.get('selected_model_ids')
        require(isinstance(models,list) and len(models)==1 and models[0] in proposal['model_quotes'],
            'mixed item requires its single approved model')
        quote=proposal['model_quotes'][models[0]]
        expected={'qualification':(quote['Q_usd'],quote['Q_window_seconds']),
                  'production':(quote['P_usd'],quote['P_window_seconds'])}
        require(role in expected and (amount,seconds)==expected[role],
            'mixed item differs from its exact model-bound quote/window')
        return
    expected={'qualification':('0.3',5000),'production':('1.2',21600)}
    require(role in expected and (amount,seconds)==expected[role],
        'fallback item requires Q0.30/5000s or P1.20/21600s')


def fallback_binding(plan: dict, wallet: Any) -> dict:
    marker = plan.get('cash_terminal_successor',{}).get(FALLBACK_MARKER)
    if marker is None:return {}
    _selected_proposal(marker)
    validate_fallback_plan(plan)
    with wallet.read_connect() as db:
        value = read_allowance(db,wallet_identity())
    item = value.get('fallback15') if value else None
    require(item is not None and item['proposal']==marker, 'matching compute choice has not been published')
    return {FALLBACK_MARKER:marker,'compute_cohort_choice_payload_sha256':item['payload_sha256'],
        'compute_cohort_choice':marker['choice'],'cohort_compute_quote_usd':marker['cohort_compute_quote_usd'],
        'effective_compute_category_cap_usd':'92.45'}


def publish_fallback15(wallet: Any, payload: dict, *, root: Path) -> dict:
    """One conditional cohort choice, atomic/CAS. Never reserves or renews a row."""
    require(isinstance(payload,dict) and set(payload) == FALLBACK_FIELDS
        and payload['kind'] == 'QUALIFIED_COMPUTE_FALLBACK15_V1', 'exact fallback payload required')
    proposal=_selected_proposal(payload['proposal'])
    publication_source(root,payload,marker=FALLBACK_MARKER,expected=proposal)
    plan = bound(payload['source_manifest'])
    validate_fallback_plan(plan)
    require(plan.get('cash_terminal_successor',{}).get(FALLBACK_MARKER) == proposal,
        'exact fallback marker must be frozen before review/nonces')
    _fallback_review(payload)
    require(Path(wallet.path).resolve() == CANONICAL.resolve()
        and payload['wallet_id'] == wallet_identity(), 'canonical fallback wallet required')
    with wallet.connect() as db:
        db.execute('BEGIN IMMEDIATE'); _configuration(db)
        base = read_allowance(db,payload['wallet_id'])
        require(base is not None and base.get('batch3',{}).get('payload_sha256') == payload['batch_allowance_payload_sha256'],
            'fallback requires exact published79.5 predecessor')
        from tools.compute_allowance_terminal import validate
        validate(base['legacy_terminal'])
        require(db.execute('SELECT hold FROM config WHERE id=1').fetchone() == (None,)
            and not db.execute('SELECT 1 FROM cash_holds WHERE id=1').fetchone(), 'holds prevent fallback activation')
        require(not db.execute("SELECT 1 FROM attempts WHERE category='api' AND charged IS NULL").fetchone(),
            'pending API prevents fallback activation')
        raw_rows = db.execute('SELECT category,reserve,charged,state,meta FROM attempts').fetchall()
        require(all(k in BASE and type(r) is int and r >= 0 and (c is None or type(c) is int and 0 <= c <= r)
            and (s in ('pending','settled','uncertain') or k == 'api' and s == 'unknown_booked_at_reserve'
                and _booked_unknown_valid(r,c,m)) for k,r,c,s,m in raw_rows), 'corrupt ledger row prevents fallback')
        rows = [(k,r if c is None else c) for k,r,c,_,_ in raw_rows]
        require(sum(v for _,v in rows) < units(1104), 'fallback cannot bypass conservative global stop')
        caps = {**{k:units(v) for k,v in BASE.items()},'compute':EFFECTIVE_WITH_FALLBACK15}
        require(all(sum(v for c,v in rows if c == k) <= limit for k,limit in caps.items()), 'existing category exceeds fallback cap')
        if base.get('fallback15') is not None:
            saved = base['fallback15']; actual = {k:saved[k] for k in FALLBACK_FIELDS}
            require(actual == payload, 'existing cohort choice cannot change/renew or fundboth')
            sha = saved['payload_sha256']
        else:
            _fallback_disposition(payload['operator_disposition'],at=time.time(),publication=True,proposal=proposal)
            value = {**payload,'activated_epoch':time.time()}; raw = encoded(value).decode(); sha = digest(raw.encode())
            db.execute('CREATE TABLE '+FALLBACK_TABLE+'(id INTEGER PRIMARY KEY CHECK(id=1),payload_sha256 TEXT NOT NULL,payload TEXT NOT NULL)')
            db.execute('INSERT INTO '+FALLBACK_TABLE+' VALUES(1,?,?)',(sha,raw))
            require(read_allowance(db,payload['wallet_id'])['fallback15']['payload_sha256'] == sha,'fallback readback differs')
    wallet.flush()
    return {'kind':'COMPUTE_FALLBACK15_PUBLICATION','payload_sha256':sha,'effective_limit_usd':'92.45',
        'cohort_compute_quote_usd':proposal['cohort_compute_quote_usd'],'choice':proposal['choice'],'old_rows_untouched':True,'reservation_created':False}
