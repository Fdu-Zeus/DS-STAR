"""Run one official baseline task with a parent API bridge."""

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import time
import traceback

from b0_llm import ProviderClient, InfrastructureFailure, ServiceBlocked


root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--stage', choices=['dev', 'default'], required=True)
parser.add_argument('--task-id', required=True)
arguments = parser.parse_args()
manifest = json.loads((root / 'configs/task_manifest.json').read_text())
task_index = manifest[arguments.stage].index(arguments.task_id)
directory = root / 'runs/B0' / arguments.stage / arguments.task_id
directory.mkdir(parents=True, exist_ok=True)
lock = (directory / 'task.lock').open('a')
fcntl.flock(lock, fcntl.LOCK_EX)
selected = directory / 'result.json'
if selected.exists() and json.loads(selected.read_text())['status'] in ('completed', 'algorithm_stalled'):
    print('Retained the existing B0 task result.', flush=True)
    raise SystemExit(0)
number = len(list(directory.glob('attempt-*'))) + 1
attempt = directory / f'attempt-{number:03d}'
attempt.mkdir()
name = f'B0_{arguments.stage}_{arguments.task_id}_{number:03d}'
uid = 2030000000 + (10000000 if arguments.stage == 'default' else 0) + task_index * 1000 + number
workspace = root / '.execution/root/work' / name
prepare = """
import os,pathlib,sys
workspace=pathlib.Path(sys.argv[1])
for path in [workspace,workspace/'data',workspace/'executions',workspace/'tmp',workspace/'.mpl']:
 path.mkdir(exist_ok=True)
 os.chown(path,int(sys.argv[2]),int(sys.argv[3]));os.chmod(path,0o2770)
"""
subprocess.run(['sudo', '-n', '/usr/bin/python3.11', '-c', prepare, str(workspace), str(os.getuid()), str(uid)], check=True)
(workspace / 'data/context').symlink_to('../../../data', target_is_directory=True)
tasks = [json.loads(line) for line in (root / 'data/inputs' / f'{arguments.stage}.jsonl').read_text().splitlines()]
task = next(task for task in tasks if str(task['task_id']) == arguments.task_id)
(workspace / 'question.txt').write_text(task['question'])
(workspace / 'guidelines.txt').write_text(task['guidelines'])
configuration = json.loads((root / 'configs/b0.json').read_text())
version = (root / 'configs/b0_adapter_version.txt').read_text().strip()
(attempt / 'config.json').write_text(json.dumps({**configuration, 'adapter_version': version,
    'task_id': arguments.task_id, 'stage': arguments.stage, 'workspace': str(workspace), 'task_uid': uid}, indent=2))
inside = '/work/' + name
prefix = 'B0_BRIDGE_' + secrets.token_hex(16) + ' '
bootstrap = {'task': task, 'workspace': inside, 'protocol_prefix': prefix,
             'model': configuration['model'], 'max_steps': configuration['max_steps'],
             'code_timeout_seconds': configuration['code_timeout_seconds'],
             'environment': {'PATH': '/usr/bin:/bin', 'HOME': inside, 'TMPDIR': inside + '/tmp',
                             'MPLCONFIGDIR': inside + '/.mpl', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
                             'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1',
                             'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
                             'LITELLM_LOCAL_MODEL_COST_MAP': 'True'}}
started = time.time()
result = {'method': 'B0', 'stage': arguments.stage, 'task_id': arguments.task_id,
          'attempt': number, 'started_at': started, 'adapter_version': version,
          'status': 'infrastructure_failed', 'agent_answer': None}
process = None
client = None
received_final = False
try:
    client = ProviderClient(root, attempt)
    with (attempt / 'console.log').open('w') as console, (attempt / 'stderr.txt').open('w') as stderr:
        process = subprocess.Popen(['sudo', '-n', 'chroot', f'--userspec={uid}:{uid}', f'--groups={uid}',
                                    str(root / '.execution/root'), '/usr/bin/python3.11', '/opt/b0/b0_agent.py'],
                                   cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                   text=True, bufsize=1, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                                   start_new_session=True)
        process.stdin.write(json.dumps(bootstrap) + '\n')
        process.stdin.flush()
        for line in process.stdout:
            if not line.startswith(prefix):
                console.write(line)
                console.flush()
                continue
            event = json.loads(line[len(prefix):])
            if event['type'] == 'final':
                event.pop('type')
                result.update(event)
                received_final = True
                break
            if event['type'] != 'completion':
                raise InfrastructureFailure('The B0 execution process sent an unknown event.')
            try:
                reply = {'response': client.complete(event['request'])}
            except InfrastructureFailure as error:
                reply = {'error': str(error), 'status': 'blocked_api' if isinstance(error, ServiceBlocked) else 'infrastructure_failed'}
            process.stdin.write(json.dumps(reply, ensure_ascii=False) + '\n')
            process.stdin.flush()
        process.wait(timeout=10)
        result['returncode'] = process.returncode
        if not received_final:
            result['error_message'] = 'The execution process exited before returning a final result. See stderr.txt.'
except Exception as error:
    result.update({'status': 'infrastructure_failed', 'error_type': type(error).__name__, 'error_message': str(error)})
    (attempt / 'error.txt').write_text(traceback.format_exc())
finally:
    if process is not None and process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    if client is not None:
        client.close()
result['elapsed_seconds'] = time.time() - started
for filename in ('agent_logs.json', 'error.txt', 'log_serialization_error.txt'):
    if (workspace / filename).exists():
        shutil.copy2(workspace / filename, attempt / filename)
(attempt / 'executions').symlink_to(workspace / 'executions', target_is_directory=True)


def recorded_usage(path):
    usage = Counter()
    if not path.exists():
        return usage
    for line in path.open():
        record = json.loads(line)
        if not record.get('request_sent', True):
            continue
        usage['calls'] += 1
        tokens = record.get('response', {}).get('usage')
        if tokens:
            usage['responses_with_usage'] += 1
            for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                usage[key] += tokens.get(key, 0) or 0
    return usage


result['usage'] = dict(recorded_usage(attempt / 'api_calls.jsonl'))
(attempt / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
usage = Counter()
statuses = Counter()
for previous in directory.glob('attempt-*'):
    usage.update(recorded_usage(previous / 'api_calls.jsonl'))
    saved = previous / 'result.json'
    statuses[json.loads(saved.read_text())['status'] if saved.exists() else 'interrupted'] += 1
result['aggregate_usage'] = dict(usage)
result['attempt_status_counts'] = dict(statuses)
temporary = selected.with_suffix('.tmp')
temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2))
temporary.replace(selected)
print(json.dumps({'task_id': arguments.task_id, 'status': result['status'],
                  'usage': result['usage'], 'elapsed_seconds': result['elapsed_seconds']}), flush=True)
raise SystemExit(0 if result['status'] == 'completed' else 2)
