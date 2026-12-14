# Modified for the DABstep reproduction. See SOURCES.md for the upstream revision and changes.
"""Original parsing and code extraction with credential-free, low-UID execution."""

import ast
import hashlib
import json
from pathlib import Path
import subprocess
import threading
import time


_execution_lock = threading.Lock()


class AlgorithmStalled(RuntimeError):
    pass


def parse_output(json_str):
    start_idx, end_idx = json_str.find('['), json_str.rfind(']') + 1
    try:
        return ast.literal_eval(json_str[start_idx:end_idx])
    except (ValueError, SyntaxError):
        return False


def run_python_code(P, response, py_filepath):
    code_text = response.replace('```python', '').replace('```', '')
    workspace = Path('tasks') / P.task
    (workspace / py_filepath).write_text(code_text, encoding='utf-8')
    with _execution_lock:
        P._execution_count = getattr(P, '_execution_count', 0) + 1
        sequence = P._execution_count
    history = Path(P.execution_log)
    prefix = history / f'{sequence:05d}'
    prefix.with_suffix('.py').write_text(code_text, encoding='utf-8')
    inside = f'/work/{P.workspace_name}'
    environment = {
        'PATH': '/usr/bin:/bin', 'HOME': inside, 'TMPDIR': inside + '/tmp',
        'MPLCONFIGDIR': inside + '/.mpl', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
        'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1',
        'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
    }
    launcher = (
        'import os,runpy,sys; '
        f'os.environ.clear(); os.environ.update({environment!r}); '
        'os.umask(0o002); os.chdir(sys.argv[1]); '
        "sys.path.insert(0, '/opt/site-packages'); "
        "runpy.run_path(sys.argv[2], run_name='__main__')"
    )
    command = [
        'sudo', '-n', 'timeout', '--kill-after=10', str(P.code_timeout),
        'chroot', f'--userspec={P.task_uid}:{P.task_uid}', f'--groups={P.task_uid}',
        str(P.runtime_root), '/usr/bin/python3.11', '-c', launcher, inside, py_filepath,
    ]
    started = time.time()
    stdout_path = prefix.with_suffix('.stdout.txt')
    stderr_path = prefix.with_suffix('.stderr.txt')
    with stdout_path.open('wb') as stdout_handle, stderr_path.open('wb') as stderr_handle:
        result = subprocess.run(command, stdout=stdout_handle, stderr=stderr_handle, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
    process_returncode = result.returncode
    stdout_bytes = stdout_path.stat().st_size
    stderr_bytes = stderr_path.stat().st_size
    output_limit = P.max_console_output_bytes
    adapter_error = None
    if stdout_bytes + stderr_bytes > output_limit:
        result.stdout = ''
        result.stderr = (
            f'The program produced {stdout_bytes + stderr_bytes} bytes of console output, exceeding '
            f'the configured {output_limit}-byte console output limit used to stay within the model context window. '
            'The complete original stdout and stderr are preserved in the execution records. '
            'Revise the program to print concise descriptions and a few examples, as required by the task prompts.'
        )
        result.returncode = 1
        adapter_error = 'console_output_exceeds_context_budget'
        prefix.with_suffix('.adapter_error.txt').write_text(result.stderr)
    else:
        result.stdout = stdout_path.read_text(encoding='utf-8', errors='replace')
        result.stderr = stderr_path.read_text(encoding='utf-8', errors='replace')
    if result.returncode in (124, 137):
        result.stderr += f'\nExecution reached its {P.code_timeout}-second operational timeout.\n'
    prefix.with_suffix('.json').write_text(json.dumps({
        'filename': py_filepath, 'returncode': result.returncode,
        'process_returncode': process_returncode, 'adapter_error': adapter_error,
        'stdout_bytes': stdout_bytes, 'stderr_bytes': stderr_bytes, 'max_console_output_bytes': output_limit,
        'elapsed_seconds': time.time() - started, 'uid': P.task_uid,
        'timeout_seconds': P.code_timeout,
    }, indent=2))
    with _execution_lock:
        streaks = getattr(P, '_failure_streaks', {})
        P._failure_streaks = streaks
    if result.returncode:
        signature = hashlib.sha256((code_text + '\n' + result.stderr).encode()).hexdigest()
        with _execution_lock:
            previous_signature, previous_count = streaks.get(py_filepath, (None, 0))
            count = previous_count + 1 if previous_signature == signature else 1
            streaks[py_filepath] = (signature, count)
            if count >= 3:
                raise AlgorithmStalled('An identical program and error repeated three times without progress.')
    else:
        with _execution_lock:
            streaks.pop(py_filepath, None)
    return result
