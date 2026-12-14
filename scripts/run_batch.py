"""Resume tasks, retain attempts, and export answers for one method and stage."""

import argparse
from collections import Counter
import concurrent.futures
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import time


root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'upstream/ds-star'))
from tools.llm import block_service
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--method', choices=['M0', 'B0'], default='M0')
parser.add_argument('--stage', choices=['dev', 'default'], required=True)
parser.add_argument('--workers', type=int, default=1)
parser.add_argument('--max-workers', type=int)
parser.add_argument('--concurrency-file', type=Path)
parser.add_argument('--limit', type=int, default=0)
arguments = parser.parse_args()
if arguments.method == 'B0':
    from b0_llm import block_service
if arguments.limit < 0:
    parser.error('--limit must be non-negative')
if arguments.workers < 1:
    parser.error('--workers must be positive')
maximum_workers = arguments.max_workers or arguments.workers
if maximum_workers < arguments.workers:
    parser.error('--max-workers must be at least --workers')
current_workers = arguments.workers
run_directory = root / 'runs' / arguments.method
worker_script = {'M0': 'run_task.py', 'B0': 'run_b0_task.py'}[arguments.method]
submission_name = 'ds_star_deepseek_flash'
if arguments.method == 'B0':
    submission_name = json.loads((root / 'configs/b0.json').read_text())['submission_stem']
run_directory.mkdir(parents=True, exist_ok=True)
lock = (run_directory / 'batch.lock').open('a')
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit(f'An {arguments.method} batch process is already running.')
manifest = json.loads((root / 'configs/task_manifest.json').read_text())
all_ids = manifest[arguments.stage]
selected_ids = all_ids[:arguments.limit] if arguments.limit else all_ids
results = {}
for stage in ('dev', 'default'):
    results[stage] = {}
    for task_id in manifest[stage]:
        path = run_directory / stage / task_id / 'result.json'
        if path.exists():
            results[stage][task_id] = json.loads(path.read_text())
def record_concurrency():
    event = {'time': time.time(), 'stage': arguments.stage, 'workers': current_workers, 'limit': arguments.limit}
    with (run_directory / 'concurrency.jsonl').open('a') as handle:
        handle.write(json.dumps(event) + '\n')


record_concurrency()


def save_progress():
    summary = {'method': arguments.method, 'updated_at': time.time(), 'stage': arguments.stage, 'workers': current_workers, 'stages': {}}
    for stage in ('dev', 'default'):
        rows = results[stage]
        usage = {'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
        attempt_statuses = Counter()
        for row in rows.values():
            attempt_statuses.update(row.get('attempt_status_counts', {row['status']: 1}))
            for name in usage:
                usage[name] += row.get('aggregate_usage', row.get('usage', {})).get(name, 0)
        summary['stages'][stage] = {
            'total': len(manifest[stage]), 'completed': sum(row['status'] == 'completed' for row in rows.values()),
            'failed': sum(row['status'] != 'completed' for row in rows.values()),
            'pending': len(manifest[stage]) - len(rows), 'usage': usage,
            'attempt_status_counts': dict(attempt_statuses),
        }
    temporary = run_directory / 'summary.tmp'
    temporary.write_text(json.dumps(summary, indent=2))
    temporary.replace(run_directory / 'summary.json')


def run_one(task_id):
    directory = run_directory / arguments.stage / task_id
    directory.mkdir(parents=True, exist_ok=True)
    for retry in range(3):
        if (run_directory / 'blocked.json').exists():
            return task_id, None
        with (directory / 'worker.log').open('a') as log:
            process = subprocess.run([sys.executable, str(root / 'scripts' / worker_script), '--stage', arguments.stage, '--task-id', task_id],
                                     cwd=root, stdout=log, stderr=subprocess.STDOUT)
        path = directory / 'result.json'
        if not path.exists():
            failed = {'task_id': task_id, 'status': 'infrastructure_failed', 'agent_answer': None,
                      'error_message': 'Worker exited before saving a task result.', 'returncode': process.returncode}
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(failed, indent=2))
            temporary.replace(path)
        result = json.loads(path.read_text())
        if result['status'] != 'infrastructure_failed':
            return task_id, result
        if retry < 2:
            time.sleep(5 * (retry + 1))
    return task_id, result


pending_ids = [task_id for task_id in selected_ids if results[arguments.stage].get(task_id, {}).get('status') not in ('completed', 'algorithm_stalled')]
save_progress()
iterator = iter(pending_ids)
consecutive_failures = 0
with concurrent.futures.ThreadPoolExecutor(max_workers=maximum_workers) as executor:
    active = {}
    exhausted = False
    while active or not exhausted:
        if arguments.concurrency_file is not None:
            target = int(json.loads(arguments.concurrency_file.read_text())['workers'])
            if not 1 <= target <= maximum_workers:
                raise ValueError('Configured task concurrency is outside the declared range.')
            if target != current_workers:
                current_workers = target
                record_concurrency()
                save_progress()
        while len(active) < current_workers and not exhausted and not (run_directory / 'blocked.json').exists():
            task_id = next(iterator, None)
            if task_id is None:
                exhausted = True
                break
            active[executor.submit(run_one, task_id)] = task_id
        if not active:
            break
        completed, _ = concurrent.futures.wait(active, timeout=5, return_when=concurrent.futures.FIRST_COMPLETED)
        for future in completed:
            active.pop(future)
            task_id, result = future.result()
            if result is not None:
                results[arguments.stage][task_id] = result
                print(json.dumps({'stage': arguments.stage, 'task_id': task_id, 'status': result['status']}), flush=True)
                consecutive_failures = consecutive_failures + 1 if result['status'] == 'infrastructure_failed' else 0
                if consecutive_failures >= 3:
                    block_service(root, {'reason': 'Three consecutive infrastructure failures require repair.', 'time': time.time()})
            save_progress()
for stage in ('dev', 'default'):
    for task_id in manifest[stage]:
        selected = run_directory / stage / task_id / 'result.json'
        if selected.exists():
            results[stage][task_id] = json.loads(selected.read_text())
save_progress()
if (run_directory / 'blocked.json').exists():
    raise SystemExit(2)
if arguments.stage == 'default' and all(task_id in results['default'] for task_id in all_ids):
    from export_answers import export_answers
    output = root / 'submissions' / f'{submission_name}.jsonl'
    validation = export_answers(output, all_ids, results['default'])
    print(json.dumps({'submission': str(output.relative_to(root)), 'validation': validation}), flush=True)
