"""Run one real task through the official DS-STAR pipeline."""

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace


root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--stage', choices=['dev', 'default'], required=True)
parser.add_argument('--task-id', required=True)
arguments = parser.parse_args()
manifest = json.loads((root / 'configs/task_manifest.json').read_text())
task_index = manifest[arguments.stage].index(arguments.task_id)
task_directory = root / 'runs/M0' / arguments.stage / arguments.task_id
task_directory.mkdir(parents=True, exist_ok=True)
lock = (task_directory / 'task.lock').open('a')
fcntl.flock(lock, fcntl.LOCK_EX)
selected_path = task_directory / 'result.json'
if selected_path.exists():
    previous = json.loads(selected_path.read_text())
    if previous['status'] in ('completed', 'algorithm_stalled'):
        print(json.dumps({'task_id': arguments.task_id, 'status': 'retained_existing_result'}), flush=True)
        raise SystemExit(0)

attempt_number = len(list(task_directory.glob('attempt-*'))) + 1
attempt = task_directory / f'attempt-{attempt_number:03d}'
attempt.mkdir()
(attempt / 'executions').mkdir()
workspace_name = f'M0_{arguments.stage}_{arguments.task_id}_{attempt_number:03d}'
task_uid = 2000000000 + (10000000 if arguments.stage == 'default' else 0) + task_index * 1000 + attempt_number
workspace = root / '.execution/root/work' / workspace_name
prepare = """
import os, pathlib, sys
workspace = pathlib.Path(sys.argv[1])
assert workspace.parent == pathlib.Path(sys.argv[4]) / '.execution/root/work'
for path in (workspace, workspace / 'tmp', workspace / '.mpl'):
    path.mkdir(exist_ok=True)
    os.chown(path, int(sys.argv[2]), int(sys.argv[3]))
    os.chmod(path, 0o2770)
"""
subprocess.run(['sudo', '-n', '/usr/bin/python3.11', '-c', prepare, str(workspace), str(os.getuid()), str(task_uid), str(root)], check=True)
(workspace / 'data').symlink_to('../../data', target_is_directory=True)
filenames = sorted(path.name for path in (root / 'data/context').iterdir() if path.is_file())
for filename in filenames:
    (workspace / filename).symlink_to('data/' + filename)
tasks = [json.loads(line) for line in (root / 'data/inputs' / (arguments.stage + '.jsonl')).read_text().splitlines()]
task = next(task for task in tasks if str(task['task_id']) == arguments.task_id)
(workspace / 'question.txt').write_text(task['question'])
(workspace / 'guidelines.txt').write_text(task['guidelines'])
(attempt / 'tasks').mkdir()
(attempt / 'tasks/task').symlink_to(workspace, target_is_directory=True)
configuration = json.loads((root / 'configs/m0.json').read_text())
defaults = configuration['upstream_defaults']
P = SimpleNamespace(
    project_root=str(root), task_id=arguments.task_id, task='task', llm=configuration['model'],
    base_url=configuration['base_url'], debug_round=defaults['--debug_round'],
    max_workers=defaults['--max_workers'], max_round=defaults['--max_round'],
    runtime_root=str(root / '.execution/root'), task_uid=task_uid, workspace_name=workspace_name,
    api_log=str(attempt / 'api_calls.jsonl'), execution_log=str(attempt / 'executions'),
    code_timeout=configuration['code_timeout_seconds'],
    max_console_output_bytes=configuration['max_console_output_bytes'],
)
(attempt / 'config.json').write_text(json.dumps({**configuration, 'stage': arguments.stage,
    'task_id': arguments.task_id, 'task_uid': task_uid, 'workspace': str(workspace),
    'adapter_version': (root / 'configs/adapter_version.txt').read_text().strip()}, indent=2))
sys.path.insert(0, str(root / 'upstream/ds-star'))
os.chdir(attempt)
from agents.analyzer import agent_analyze_parallel
from agents.ds_star import run_agent
from tools.llm import ServiceBlocked
from tools.utils import AlgorithmStalled

started = time.time()
result = {'method': 'M0', 'stage': arguments.stage, 'task_id': arguments.task_id,
          'attempt': attempt_number, 'started_at': started, 'status': 'started', 'agent_answer': None,
          'adapter_version': (root / 'configs/adapter_version.txt').read_text().strip()}
try:
    agent_analyze_parallel(P, filenames)
    contexts = [(workspace / 'analytics' / (name + '.txt')).read_text() for name in filenames]
    result['agent_answer'] = run_agent(P, task['question'], task['guidelines'], filenames, contexts)
    result['status'] = 'completed'
except Exception as error:
    result['status'] = 'infrastructure_failed'
    if isinstance(error, ServiceBlocked):
        result['status'] = 'blocked_api'
    if isinstance(error, AlgorithmStalled):
        result['status'] = 'algorithm_stalled'
    key = getattr(P, '_redaction_key', '')
    detail = traceback.format_exc()
    if key:
        detail = detail.replace(key, '[REDACTED]')
    (attempt / 'error.txt').write_text(detail)
    result['error_type'] = type(error).__name__
    result['error_message'] = str(error).replace(key, '[REDACTED]') if key else str(error)
result['elapsed_seconds'] = time.time() - started
def recorded_usage(path):
    usage = {'calls': 0, 'responses_with_usage': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
    if not path.exists():
        return usage
    with path.open() as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not record.get('request_sent', True):
                continue
            usage['calls'] += 1
            tokens = record.get('response', {}).get('usage')
            if tokens:
                usage['responses_with_usage'] += 1
                for name in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                    usage[name] += tokens.get(name, 0) or 0
    return usage


usage = recorded_usage(attempt / 'api_calls.jsonl')
result['usage'] = usage
(attempt / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
aggregate_usage = dict(usage)
for previous_path in task_directory.glob('attempt-*/api_calls.jsonl'):
    if previous_path.parent == attempt:
        continue
    for name, count in recorded_usage(previous_path).items():
        aggregate_usage[name] = aggregate_usage.get(name, 0) + count
result['aggregate_usage'] = aggregate_usage
attempt_statuses = Counter()
for previous_path in task_directory.glob('attempt-*'):
    saved = previous_path / 'result.json'
    status = json.loads(saved.read_text())['status'] if saved.exists() else 'interrupted'
    attempt_statuses[status] += 1
result['attempt_status_counts'] = dict(attempt_statuses)
temporary = selected_path.with_suffix('.tmp')
temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2))
temporary.replace(selected_path)
print(json.dumps({'task_id': arguments.task_id, 'status': result['status'], 'usage': usage, 'elapsed_seconds': result['elapsed_seconds']}), flush=True)
raise SystemExit(0 if result['status'] == 'completed' else 2)
