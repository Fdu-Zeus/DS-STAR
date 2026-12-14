"""Evaluate completed development answers with the pinned official scorer."""

import argparse
import json
from pathlib import Path
import sys


root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--method', choices=['M0', 'B0'], default='M0')
arguments = parser.parse_args()
sys.path.insert(0, str(root / 'evaluation'))
from official_scorer import question_scorer

gold = json.loads((root / 'evaluation/dev_gold.json').read_text())
ids = json.loads((root / 'configs/task_manifest.json').read_text())['dev']
rows = []
for task_id in ids:
    path = root / 'runs' / arguments.method / 'dev' / task_id / 'result.json'
    row = json.loads(path.read_text()) if path.exists() else {'status': 'pending', 'agent_answer': None}
    correct = row['status'] == 'completed' and question_scorer(str(row['agent_answer']), str(gold[task_id]))
    rows.append({'task_id': task_id, 'status': row['status'], 'correct': bool(correct)})
completed = sum(row['status'] == 'completed' for row in rows)
pending = sum(row['status'] == 'pending' for row in rows)
correct = sum(row['correct'] for row in rows)
report = {'method': arguments.method, 'total': len(ids), 'completed': completed, 'pending': pending,
          'correct': correct, 'accuracy': None if pending else correct / len(ids),
          'scorer_source': json.loads((root / 'evaluation/evaluator_source.json').read_text()), 'tasks': rows}
output = root / 'runs' / arguments.method / 'dev_scores.json'
output.parent.mkdir(exist_ok=True, parents=True)
output.write_text(json.dumps(report, indent=2))
print(json.dumps({key: value for key, value in report.items() if key != 'tasks'}, indent=2))
