
import time
import requests as req_lib  # чтобы не конфликтовать с именем модуля

import traceback
from django.conf import settings
from .models import LogEntry


def _log(level, category, message, details=None, error=None):
    """Базовая функция логирования."""
    if details is None:
        details = {}
    
    if error:
        details['error'] = str(error)
        details['traceback'] = traceback.format_exc()
    
    try:
        LogEntry.objects.create(
            level=level,
            category=category,
            node_id=getattr(settings, 'NODE_ID', 'unknown'),
            message=message,
            details=details,
        )
    except Exception as e:
        # Если логирование упало — не ломаем основную логику
        print(f"[LOGGER FAILED] {e}")


# === АУТЕНТИФИКАЦИЯ ===

def log_auth(action, username=None, success=True, details=None):
    """
    Логирует события аутентификации.
    action: 'register', 'login', 'logout', 'sync_user'
    """
    level = 'success' if success else 'error'
    msg = f"Auth: {action}"
    if username:
        msg += f" user='{username}'"
    msg += f" [{'OK' if success else 'FAIL'}]"
    _log(level, 'auth', msg, details)


# === СИНХРОНИЗАЦИЯ ===

def log_sync(direction, peer=None, data_type=None, success=True, details=None):
    """
    Логирует события синхронизации.
    direction: 'send', 'receive'
    data_type: 'user', 'doctor_patients', 'chain', 'block'
    """
    level = 'info' if success else 'warning'
    msg = f"Sync: {direction}"
    if peer:
        msg += f" {peer}"
    if data_type:
        msg += f" [{data_type}]"
    _log(level, 'sync', msg, details)


# === БЛОКЧЕЙН ===

def log_block(action, index=None, details=None, success=True):
    """
    Логирует события работы с блоками.
    action: 'create', 'receive', 'validate', 'finalize', 'reject'
    """
    level = 'success' if success else ('warning' if action == 'reject' else 'info')
    msg = f"Block: {action}"
    if index is not None:
        msg += f" #{index}"
    _log(level, 'block', msg, details)


# === КОНСЕНСУС ===

def log_consensus(action, block_index=None, node_id=None, details=None):
    """
    Логирует события консенсуса.
    action: 'propose', 'vote_approve', 'vote_reject', 'quorum_reached', 'finalize', 'timeout'
    """
    level = 'info'
    if action in ('vote_reject', 'timeout'):
        level = 'warning'
    elif action == 'quorum_reached':
        level = 'success'
    
    msg = f"Consensus: {action}"
    if block_index is not None:
        msg += f" block#{block_index}"
    if node_id:
        msg += f" from {node_id}"
    _log(level, 'consensus', msg, details)


# === СЕТЬ ===

def log_network(method, url, status_code=None, duration_ms=None, success=True, details=None):
    """
    Логирует HTTP-запросы между нодами.
    """
    level = 'info' if success and (status_code is None or status_code < 400) else 'error'
    msg = f"Network: {method} {url}"
    if status_code is not None:
        msg += f" → {status_code}"
    if duration_ms is not None:
        msg += f" ({duration_ms}ms)"
    _log(level, 'network', msg, details)


# === СИСТЕМА ===

def log_system(message, level='info', details=None):
    """Общие системные события."""
    _log(level, 'system', message, details)

def network_request(method, url, **kwargs):
    """
    Обертка над requests.request, которая автоматически логирует все HTTP-запросы.
    Использование: log.network_request('POST', 'http://node1:8000/...', json={...}, headers={...})
    """
    timeout = kwargs.get('timeout', 5)
    start = time.time()
    status_code = None
    error = None
    response = None
    
    try:
        response = req_lib.request(method, url, **kwargs)
        status_code = response.status_code
        return response
    except req_lib.exceptions.RequestException as e:
        error = e
        raise
    finally:
        duration_ms = int((time.time() - start) * 1000)
        log_network(
            method=method,
            url=url,
            status_code=status_code,
            duration_ms=duration_ms,
            success=(error is None and status_code is not None and status_code < 400),
            details={'error': str(error)} if error else {}
        )