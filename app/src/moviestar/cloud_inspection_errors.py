"""Preserve shared account allowance decisions across source-inspection clients."""
from urllib.parse import urlsplit
from moviestar import cloud as service
CODES=frozenset(('cloud_processing_limit','cloud_output_limit','cloud_concurrency_limit','cloud_usage_busy','cloud_usage_unavailable','cloud_usage_blocked','cloud_job_limit','storage_limit'))

def _safe_handoff_url(value):
    if not isinstance(value, str) or not (1 <= len(value) <= 512):
        return None
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7f for ch in value):
        return None
    parsed = urlsplit(value)
    if parsed.username or parsed.password or not parsed.hostname:
        return None
    if parsed.scheme == 'https':
        return value
    if parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1', '::1'):
        return value
    return None

def account_error(command,body,**fields):
    error=body.get('error')
    if isinstance(error,dict) and error.get('code') in CODES:
        handoffs={}
        for name in ('billing_url','manage_url'):
            safe=_safe_handoff_url(error.get(name))
            if safe:
                handoffs[name]=safe
        service._fail(command,error['code'],error.get('message') or 'Check account allowance and retry the same retained request.',
            **fields,**handoffs,**({'usage':body['usage']} if isinstance(body.get('usage'),dict) else {}),
            retryable=error.get('retryable') is True)
