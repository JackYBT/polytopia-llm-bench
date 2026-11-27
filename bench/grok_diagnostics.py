"""Qualified private diagnostic redaction reused from the Neon adapter."""
import json
import os
from pathlib import Path
import re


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
