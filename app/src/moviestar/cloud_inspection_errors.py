"""Preserve shared account allowance decisions across source-inspection clients."""
from moviestar import cloud as service
CODES=frozenset(('cloud_processing_limit','cloud_output_limit','cloud_concurrency_limit','cloud_usage_busy','cloud_usage_unavailable','cloud_usage_blocked','cloud_job_limit','storage_limit'))

def account_error(command,body,**fields):
    error=body.get('error')
    if isinstance(error,dict) and error.get('code') in CODES:
        service._fail(command,error['code'],error.get('message') or 'Check account allowance and retry the same retained request.',
            **fields,**({'usage':body['usage']} if isinstance(body.get('usage'),dict) else {}),
            retryable=error.get('retryable') is True)
