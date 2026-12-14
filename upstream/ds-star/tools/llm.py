# Modified for the DABstep reproduction. See SOURCES.md for the upstream revision and changes.
"""DeepSeek transport adapter for the unchanged official DS-STAR agents."""

import json
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import random
import re
import threading
import time
import urllib.request
import uuid

from openai import OpenAI


_log_lock = threading.Lock()
_client_lock = threading.Lock()


class ServiceBlocked(RuntimeError):
    pass


class RequestFailed(RuntimeError):
    pass


def deepseek_key(project):
    key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
    return key or (project / '.secrets/deepseek_api_key').read_text().strip()


def provider_balance(project):
    request = urllib.request.Request('https://api.deepseek.com/user/balance',
        headers={'Authorization': 'Bearer ' + deepseek_key(project)})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _write_json(path, value):
    temporary = path.with_name(f'.{path.name}-{os.getpid()}-{threading.get_ident()}.tmp')
    temporary.write_text(json.dumps(value, indent=2))
    temporary.replace(path)


def block_service(project, detail):
    path = project / 'runs/M0/blocked.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'.blocked-{os.getpid()}-{threading.get_ident()}.tmp')
    temporary.write_text(json.dumps(detail, indent=2))
    try:
        os.link(temporary, path)
    except FileExistsError:
        pass
    finally:
        temporary.unlink()


def _process_start(pid):
    try:
        fields = (Path('/proc') / str(pid) / 'stat').read_text().split()
        return None if fields[2] == 'Z' else fields[21]
    except (OSError, IndexError):
        return None


@contextmanager
def request_slot(project):
    directory = project / 'runs/M0'
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / 'request_concurrency.lock'
    state_path = directory / 'request_holders.json'
    control_path = project / 'configs/m0_request_concurrency.json'
    ticket = uuid.uuid4().hex
    started = time.time()
    acquired = False
    while not acquired:
        if (directory / 'blocked.json').exists():
            raise ServiceBlocked('The provider requires attention. See runs/M0/blocked.json.')
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            holders = json.loads(state_path.read_text()) if state_path.exists() else []
            holders = [holder for holder in holders if _process_start(holder['pid']) == holder['process_start']]
            limit = int(json.loads(control_path.read_text())['max_in_flight'])
            if len(holders) < max(1, limit):
                holders.append({'ticket': ticket, 'pid': os.getpid(), 'process_start': _process_start(os.getpid())})
                _write_json(state_path, holders)
                acquired = True
        if not acquired:
            time.sleep(random.uniform(0.2, 0.6))
    try:
        yield time.time() - started
    finally:
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            holders = json.loads(state_path.read_text()) if state_path.exists() else []
            _write_json(state_path, [holder for holder in holders if holder['ticket'] != ticket])


def lower_request_limit(project, message):
    match = re.search(r'concurrency limit of (\d+)', message)
    if match is None:
        return
    observed = int(match.group(1))
    control_path = project / 'configs/m0_request_concurrency.json'
    with (project / 'runs/M0/request_control.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        control = json.loads(control_path.read_text())
        reduced = min(int(control['max_in_flight']), max(1, observed - 1))
        if reduced != control['max_in_flight']:
            control['max_in_flight'] = reduced
            control['provider_limit_observed'] = observed
            control['source'] = 'provider_429'
            _write_json(control_path, control)
            with (project / 'runs/M0/request_concurrency.jsonl').open('a') as handle:
                handle.write(json.dumps({'time': time.time(), 'max_in_flight': reduced, 'provider_limit_observed': observed, 'reason': 'provider_429'}) + '\n')


def complete(P, prompt, temperature=1.0):
    if P.llm != 'deepseek-flash' or P.base_url != 'https://api.deepseek.com':
        raise ValueError('M0 requires the configured official DeepSeek endpoint and model.')
    project = Path(P.project_root)
    blocked_file = project / 'runs/M0/blocked.json'
    if blocked_file.exists():
        raise ServiceBlocked('The provider requires attention. See runs/M0/blocked.json.')
    with _client_lock:
        if not hasattr(P, '_deepseek_client'):
            key = deepseek_key(project)
            P._deepseek_client = OpenAI(api_key=key, base_url=P.base_url, timeout=600.0, max_retries=0)
            P._redaction_key = key
    parameters = {'model': P.llm, 'messages': [{'role': 'user', 'content': prompt}], 'temperature': temperature}
    for retry in range(3):
        if blocked_file.exists():
            raise ServiceBlocked('The provider requires attention. See runs/M0/blocked.json.')
        started = time.time()
        record = {'started_at': started, 'attempt': retry + 1, 'base_url': P.base_url, 'request': parameters, 'request_sent': False}
        fatal = False
        context_error = False
        rate_limited = False
        try:
            with request_slot(project) as queued_seconds:
                record['queue_wait_seconds'] = queued_seconds
                record['request_sent'] = True
                response = P._deepseek_client.chat.completions.create(**parameters)
            record['response'] = response.model_dump(mode='json')
            choice = response.choices[0]
            if choice.finish_reason == 'length':
                raise RequestFailed('The provider truncated its response at its output limit.')
            content = choice.message.content
            if not isinstance(content, str):
                raise RequestFailed('The provider returned no final text content.')
        except Exception as error:
            status = getattr(error, 'status_code', None)
            record['error'] = {
                'type': type(error).__name__, 'status_code': status,
                'message': str(error).replace(P._redaction_key, '[REDACTED]'),
            }
            context_error = status == 400 and 'context' in record['error']['message'].lower() and 'length' in record['error']['message'].lower()
            rate_limited = status == 429
            if rate_limited:
                lower_request_limit(project, record['error']['message'])
            fatal = isinstance(error, ServiceBlocked) or status in (400, 401, 402, 403, 404) and not context_error
            if fatal:
                block_service(project, {'task_id': P.task_id, 'error': record['error'], 'time': time.time()})
        finally:
            record['elapsed_seconds'] = time.time() - started
            with _log_lock, Path(P.api_log).open('a') as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
                handle.flush()
                os.fsync(handle.fileno())
        if 'error' not in record:
            return content.strip()
        if fatal:
            raise ServiceBlocked(record['error']['message'])
        if context_error:
            raise RequestFailed(record['error']['message'])
        if retry < 2:
            delay = 15 * (retry + 1) + random.uniform(0, 3) if rate_limited else 2 ** (retry + 1)
            time.sleep(delay)
    raise RequestFailed(record['error']['message'])
