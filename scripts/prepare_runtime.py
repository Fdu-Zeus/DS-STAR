"""Create a project-contained Python runtime for low-UID chroot execution."""

import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sysconfig


root = Path(__file__).resolve().parents[1]
runtime = root / '.execution/root'
runtime.mkdir(parents=True, exist_ok=True)
boundary_record = root / 'configs/execution_boundary.json'
if boundary_record.exists():
    previous_runtime = json.loads(boundary_record.read_text()).get('runtime_root')
    if previous_runtime == str(runtime) and (runtime / 'usr/bin/python3.11').is_file():
        print('Existing execution runtime retained.')
        raise SystemExit(0)


def copy_runtime_file(source):
    source = Path(source)
    if source.is_relative_to(runtime):
        return
    target = runtime / source.relative_to('/')
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copy2(source, target)


copy_runtime_file('/usr/bin/python3.11')
stdlib = Path(sysconfig.get_path('stdlib'))
shutil.copytree(stdlib, runtime / stdlib.relative_to('/'), dirs_exist_ok=True,
                ignore=shutil.ignore_patterns('__pycache__', 'site-packages', 'dist-packages'))
packages = Path(sysconfig.get_path('purelib'))


shutil.copytree(packages, runtime / 'opt/site-packages', dirs_exist_ok=True,
                ignore=shutil.ignore_patterns('__pycache__'))


def dependencies(binary):
    output = subprocess.run(['ldd', str(binary)], capture_output=True, text=True).stdout
    return set(re.findall(r'(?:=>\s+)?(/[^\s]+)', output))


libraries = set()
binaries = [runtime / 'usr/bin/python3.11', *runtime.rglob('*.so'), *runtime.rglob('*.so.*')]
with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
    for found in executor.map(dependencies, binaries):
        libraries.update(found)
for library in sorted(libraries):
    copy_runtime_file(library)
for optional in ('/etc/ld.so.cache', '/etc/localtime'):
    if Path(optional).exists():
        copy_runtime_file(optional)
for directory in ('data', 'work', 'dev', 'tmp', 'etc'):
    (runtime / directory).mkdir(exist_ok=True)
(runtime / 'etc/passwd').write_text('root:x:0:0:root:/root:/bin/false\nnobody:x:65534:65534:execution:/tmp:/bin/false\n')
(runtime / 'etc/group').write_text('root:x:0:\nnobody:x:65534:\n')
for source in sorted((root / 'data/context').iterdir()):
    target = runtime / 'data' / source.name
    if not target.exists():
        shutil.copy2(source, target)
    os.chmod(target, 0o444)
for name, minor in (('null', 3), ('random', 8), ('urandom', 9)):
    target = runtime / 'dev' / name
    if not target.exists():
        subprocess.run(['sudo', '-n', 'mknod', '-m', '666', str(target), 'c', '1', str(minor)], check=True)
subprocess.run(['sudo', '-n', 'chown', '-R', '0:0', str(runtime)], check=True)
probe = """
import json, os, sys
sys.path.insert(0, '/opt/site-packages')
import numpy, pandas
assert os.geteuid() == 65534
assert 'DEEPSEEK_API_KEY' not in os.environ
assert not os.path.exists('/proc')
assert not os.path.exists('/host-mount')
try:
    open('/data/payments.csv', 'a')
except PermissionError:
    pass
else:
    raise RuntimeError('The business data is writable.')
print(json.dumps({'uid': os.geteuid(), 'numpy': numpy.__version__, 'pandas': pandas.__version__, 'filesystem_boundary_verified': True}))
"""
result = subprocess.run(['sudo', '-n', 'chroot', '--userspec=65534:65534', '--groups=65534', str(runtime), '/usr/bin/python3.11', '-c', probe],
                        capture_output=True, text=True, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
print(result.stdout, result.stderr, flush=True)
result.check_returncode()
(root / 'configs/execution_boundary.json').write_text(json.dumps({
    'runtime_root': str(runtime), 'mechanism': 'chroot with distinct task UID/GID and credential-free environment',
    'source_data': 'root-owned read-only business files', 'proc_mounted': False,
    'network_namespace': False, 'probe': json.loads(result.stdout),
}, indent=2))
print('EXECUTION_RUNTIME_READY', flush=True)
