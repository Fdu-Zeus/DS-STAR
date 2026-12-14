"""Model transport used outside the credential-free B0 execution process."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import random
import re
import time
from urllib.parse import urlsplit

import httpx
from openai import OpenAI, APIConnectionError, APITimeoutError, APIStatusError


MODEL = 'glm-5.3-flash'


class InfrastructureFailure(RuntimeError):
    pass


class ServiceBlocked(InfrastructureFailure):
    pass


def process_identity(pid):
    try:
        fields = (Path('/proc') / str(pid) / 'stat').read_text().split()
        return None if fields[2] == 'Z' else fields[21]
    except (OSError, IndexError):
        return None


def write_json(path, value):
    temporary = path.with_name(f'.{path.name}-{os.getpid()}.tmp')
    temporary.write_text(json.dumps(value, indent=2))
    temporary.replace(path)


@contextmanager
def request_slot(root):
    directory = root / 'runs/B0'
    state_path = directory / 'request_state.json'
    pid = str(os.getpid())
    identity = process_identity(pid)
    started = time.monotonic()
    while True:
        if (directory / 'blocked.json').exists():
            raise ServiceBlocked('The B0 service is blocked. See runs/B0/blocked.json.')
        with (directory / 'request_state.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            state = {owner: token for owner, token in state.items() if token is not None and process_identity(owner) == token}
            maximum = int(json.loads((root / 'configs/b0_request_concurrency.json').read_text())['max_in_flight'])
            if maximum < 1:
                raise InfrastructureFailure('The configured B0 request concurrency must be positive.')
            acquired = len(state) < maximum
            if acquired:
                assert pid not in state, 'B0 permits one synchronous API request per task process.'
                state[pid] = identity
            write_json(state_path, state)
        if acquired:
            break
        time.sleep(.25)
    try:
        yield time.monotonic() - started
    finally:
        with (directory / 'request_state.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(state_path.read_text())
            state.pop(pid, None)
            write_json(state_path, state)


def reduce_concurrency(root, message):
    directory = root / 'runs/B0'
    path = root / 'configs/b0_request_concurrency.json'
    with (directory / 'request_state.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = int(json.loads(path.read_text())['max_in_flight'])
        observed = re.search(r'concurrency limit of (\d+)', message)
        maximum = max(1, int(observed[1]) - 1) if observed else max(1, previous // 2)
        maximum = min(maximum, previous)
        write_json(path, {'max_in_flight': maximum, 'source': 'b0_provider_429'})
        with (directory / 'request_concurrency.jsonl').open('a') as handle:
            handle.write(json.dumps({'time': time.time(), 'previous': previous, 'max_in_flight': maximum,
                                     'reason': 'b0_provider_429', 'message': message}) + '\n')


def block_service(root, detail):
    destination = root / 'runs/B0/blocked.json'
    temporary = destination.with_name(f'.blocked-{os.getpid()}.tmp')
    temporary.write_text(json.dumps(detail, indent=2))
    try:
        os.link(temporary, destination)
    except FileExistsError:
        pass
    finally:
        temporary.unlink()


class ProviderClient:
    def __init__(self, root, attempt):
        self.root = root
        self.attempt = attempt
        self.configuration = json.loads((root / 'configs/b0.json').read_text())
        self.key = os.environ.get(self.configuration['api_key_env'], '').strip()
        url = os.environ.get(self.configuration['base_url_env'], '').strip()
        parts = urlsplit(url)
        if not self.key or not parts.hostname or parts.scheme != 'https':
            raise ValueError('Set B0_API_KEY and B0_BASE_URL to use an HTTPS model service.')
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            raise ValueError('B0_BASE_URL must not contain credentials, a query or a fragment.')
        if self.configuration['model'] != MODEL:
            raise ValueError('B0 model configuration does not match the adapter.')
        self.client = OpenAI(base_url=url, api_key=self.key,
                             http_client=httpx.Client(trust_env=False), max_retries=0,
                             timeout=httpx.Timeout(600, connect=30))

    def complete(self, request):
        parameters = dict(request)
        for name in ('api_key', 'api_base', 'base_url', 'extra_headers', 'extra_query'):
            parameters.pop(name, None)
        parameters['model'] = MODEL
        if self.configuration.get('omit_native_output_limit', False):
            parameters.pop('max_tokens', None)
            parameters.pop('max_completion_tokens', None)
        for number in range(1, 4):
            if (self.root / 'runs/B0/blocked.json').exists():
                raise ServiceBlocked('The B0 service is blocked. See runs/B0/blocked.json.')
            started = time.time()
            record = {'started_at': started, 'attempt': number,
                      'trust_env': False, 'request_sent': False, 'request': parameters}
            failure = None
            try:
                with request_slot(self.root) as queue_wait:
                    record['queue_wait_seconds'] = queue_wait
                    record['request_sent'] = True
                    response = self.client.chat.completions.create(**parameters)
                record['response'] = response.model_dump(mode='json')
                if not response.choices:
                    raise InfrastructureFailure('The B0 provider response contains no assistant choice.')
                # The official agent parses model text and feeds format errors back into its loop.
                return record['response']
            except (APIConnectionError, APITimeoutError, APIStatusError, InfrastructureFailure) as error:
                status = getattr(error, 'status_code', None)
                message = str(error).replace(self.key, '[REDACTED]')
                record['error'] = {'type': type(error).__name__, 'status_code': status, 'message': message}
                if isinstance(error, APIStatusError):
                    record['error']['response_body'] = error.response.text.replace(self.key, '[REDACTED]')
                    record['error']['request_url'] = str(error.request.url).replace(self.key, '[REDACTED]')
                if isinstance(error, ServiceBlocked):
                    raise
                if status == 429:
                    reduce_concurrency(self.root, message)
                exhausted = any(word in message.lower() for word in ('insufficient', 'quota_exceeded', 'quota exceeded', '余额不足', '额度不足'))
                if status in (401, 402, 403, 404) or (status == 429 and exhausted):
                    detail = {'reason': 'b0_service_unavailable', 'time': time.time(), 'requested_model': MODEL, **record['error']}
                    block_service(self.root, detail)
                    raise ServiceBlocked(message) from None
                if isinstance(error, InfrastructureFailure) or (status is not None and status != 429 and status < 500):
                    raise InfrastructureFailure(message) from None
                failure = message
            finally:
                record['elapsed_seconds'] = time.time() - started
                with (self.attempt / 'api_calls.jsonl').open('a') as handle:
                    handle.write(json.dumps(record, ensure_ascii=False).replace(self.key, '[REDACTED]') + '\n')
            if number < 3:
                time.sleep(15 * number + random.uniform(0, 3))
        raise InfrastructureFailure(failure)

    def close(self):
        self.client.close()
