"""Fetch a fixed DABstep snapshot and keep development labels outside agent inputs."""

import argparse
import json
from pathlib import Path
import shutil
import urllib.parse
import urllib.request


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare_inputs(root: Path):
    manifest = read_json(root / "configs/task_manifest.json")
    for stage, name in (("dev", "dev"), ("default", "all")):
        rows = {}
        gold = {}
        source = root / f"data/tasks/{name}.jsonl"
        for line in source.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip():
                continue
            task = json.loads(line)
            task_id = str(task["task_id"])
            if task_id in rows:
                raise ValueError(f"Duplicate task ID in {stage}: {task_id}")
            rows[task_id] = {
                "task_id": task_id,
                "question": task["question"],
                "guidelines": task["guidelines"],
                "level": task.get("level"),
            }
            if stage == "dev":
                if task.get("answer") is None:
                    raise ValueError(f"Missing development label for task {task_id}")
                gold[task_id] = task["answer"]

        ids = manifest[stage]
        if len(set(ids)) != len(ids) or set(rows) != set(ids):
            raise ValueError(f"Downloaded {stage} task IDs differ from the frozen manifest.")
        output = root / f"data/inputs/{stage}.jsonl"
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", encoding="utf-8") as handle:
            for task_id in ids:
                handle.write(json.dumps(rows[task_id], ensure_ascii=False) + "\n")
        if stage == "dev":
            target = root / "evaluation/dev_gold.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(gold, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Prepared {len(ids)} {stage} tasks")


def download_data(root: Path):
    source = read_json(root / "configs/data_source.json")
    base = f"https://huggingface.co/datasets/{source['repo_id']}/resolve/{source['revision']}/"
    for filename in source["files"]:
        if not filename.startswith(("data/context/", "data/tasks/")):
            continue
        destination = root / filename
        if destination.is_file() and destination.stat().st_size:
            print("Retained", filename)
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        request = urllib.request.Request(base + urllib.parse.quote(filename))
        with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output)
        temporary.replace(destination)
        print("Downloaded", filename)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Use previously downloaded data/tasks files.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if not args.offline:
        download_data(root)
    prepare_inputs(root)
