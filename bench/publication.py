"""Private release preparation only. No upload, sharing or publication action."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import re

FORBIDDEN_IN_PUBLICATION=(b'sk-or-',b'sk-ant-',b'Authorization:',b'Bearer ')
EMAIL_PATTERN=re.compile(rb'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+')
UNSCANNED_ARCHIVES={'.gz','.zip','.tar','.zst','.xz','.bz2'}
# Adapted from BENCH-TRACK2 8b40277; retain private originals and rebuild only
# the redacted copy's chain rather than mutating the native evidence in place.
CLAUDE_CODE_DISCLOSURES=[
    'Claude models (Opus 5.5, Fable 5.2) play through the Claude Code CLI on the CLAUDE_PLAN subscription (claude-auto), not the API.',
    'Claude Code adds three blocks we cannot remove under a subscription login: an Agent SDK identity line, an account reminder (account email; redacted from published transcripts), and an Environment message with the date, the model name and a neutral working folder.',
    'Claude sees the six bench tools sorted alphabetically; all models now receive the same alphabetical order. MCP names have a transport prefix.',
    'Claude reasoning is adaptive at effort low with the common3072-token output ceiling; a1536-token reasoning budget cannot be pinned on the subscription, so its reasoning split is reported as unknown.',
    'Claude referees run on a local host (the login never leaves it); their Python tools run in the same qualified no-network Modal sandbox as every other model.',
]


def private_file(relative:Path)->bool:
    return any(part.startswith('.private')or part in ('claude-code-scratch','.claude','.git','__pycache__')for part in relative.parts)


def redact_for_publication(source:Path,staging:Path)->dict:
    """Create a fresh separate copy, never rewrite the native evidence.

    Credential-like data fails before any copy. Email redaction is recorded
    together with original/copy hashes; changed JSONL chains are rebuilt.
    """
    source=Path(source).resolve();staging=Path(staging).resolve()
    if source==staging or source in staging.parents or staging in source.parents or staging.exists():
        raise ValueError('fresh separate publication staging directory required')
    planned=[]
    for path in sorted(p for p in source.rglob('*')if p.is_file()):
        relative=path.relative_to(source)
        if private_file(relative)or relative.name=='PUBLISH-MANIFEST.json':continue
        if path.suffix in UNSCANNED_ARCHIVES:raise ValueError('extract archives before publication audit')
        if EMAIL_PATTERN.search(str(relative).encode()):raise ValueError('email-like publication path rejected')
        raw=path.read_bytes()
        if any(marker in raw for marker in FORBIDDEN_IN_PUBLICATION):raise ValueError('credential-like publication data rejected')
        clean,count=EMAIL_PATTERN.subn(b'[redacted account email]',raw);rebuilt=False
        if count and path.suffix=='.jsonl':
            rows=[json.loads(line)for line in clean.decode().splitlines()]
            if rows and all(isinstance(row,dict)and'event'in row and'chain'in row for row in rows):
                chain='0'*64
                for row in rows:
                    chain=hashlib.sha256((chain+json.dumps(row['event'],sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
                    row['chain']=chain
                clean=('\n'.join(json.dumps(row,ensure_ascii=False)for row in rows)+'\n').encode();rebuilt=True
        planned.append((relative,clean,{'path':str(relative),'private_sha256':hashlib.sha256(raw).hexdigest(),
            'copy_sha256':hashlib.sha256(clean).hexdigest(),'email_redactions':count,'copy_chain_rebuilt':rebuilt}))
    staging.mkdir(parents=True,exist_ok=False)
    for relative,clean,_ in planned:
        target=staging/relative;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(clean)
    manifest={'scope':'Private redacted copy only; no publication authorized','files':[row for _,_,row in planned]}
    (staging/'REDACTION-MANIFEST.json').write_text(json.dumps(manifest,indent=2))
    return manifest


def publish_manifest(root:Path,*,harness_commit:str,rules_sha256:str,preregistration_sha256:str,costs:dict)->dict:
    root=Path(root);files=[]
    for path in sorted(p for p in root.rglob('*')if p.is_file()):
        relative=path.relative_to(root)
        if private_file(relative)or relative.name=='PUBLISH-MANIFEST.json':continue
        if path.suffix in UNSCANNED_ARCHIVES:raise ValueError('extract archives before publication audit')
        data=path.read_bytes()
        if any(marker in data for marker in FORBIDDEN_IN_PUBLICATION):raise ValueError('credential-like publication data rejected')
        if EMAIL_PATTERN.search(data)or EMAIL_PATTERN.search(str(relative).encode()):raise ValueError('email-like publication data rejected')
        files.append({'path':str(relative),'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    manifest={'harness_commit':harness_commit,'rules_sha256':rules_sha256,'preregistration_sha256':preregistration_sha256,
        'costs':costs,'disclosed_differences':CLAUDE_CODE_DISCLOSURES,'files':files}
    (root/'PUBLISH-MANIFEST.json').write_text(json.dumps(manifest,indent=1))
    return manifest
