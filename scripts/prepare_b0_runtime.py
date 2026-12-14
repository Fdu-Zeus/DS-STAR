"""Add B0's independent packages and official baseline to the existing chroot."""

import concurrent.futures
from pathlib import Path
import re
import shutil
import subprocess
import sys
import os


root = Path(__file__).resolve().parents[1]
if os.geteuid() != 0:
    raise SystemExit(subprocess.call(['sudo', '-n', '/usr/bin/python3.11', __file__]))
runtime = root / '.execution/root'
packages = root / '.venv-b0/lib/python3.11/site-packages'
destination = runtime / 'opt/b0-site-packages'


shutil.copytree(packages, destination, dirs_exist_ok=True, copy_function=link_file,
                ignore=shutil.ignore_patterns('__pycache__'))
shutil.copytree(root / 'upstream/dabstep/baseline', runtime / 'opt/b0-baseline', dirs_exist_ok=True,
                ignore=shutil.ignore_patterns('__pycache__'))
(runtime / 'opt/b0').mkdir(exist_ok=True)
shutil.copy2(root / 'scripts/b0_agent.py', runtime / 'opt/b0/b0_agent.py')


def dependencies(binary):
    output = subprocess.run(['ldd', str(binary)], capture_output=True, text=True).stdout
    return set(re.findall(r'(?:=>\s+)?(/[^\s]+)', output))


libraries = set()
with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
    for result in executor.map(dependencies, [*destination.rglob('*.so'), *destination.rglob('*.so.*')]):
        libraries.update(result)
for library in libraries:
    source = Path(library)
    if source.is_relative_to(runtime):
        continue
    target = runtime / source.relative_to('/')
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
for directory in (destination, runtime / 'opt/b0-baseline', runtime / 'opt/b0'):
    subprocess.run(['chown', '-R', '0:0', str(directory)], check=True)
print('B0_RUNTIME_READY', flush=True)
