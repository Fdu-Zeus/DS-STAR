"""Validate a full task set without exposing answers in the summary."""

import json
from pathlib import Path


def export_answers(output: Path, task_ids: list[str], results: dict) -> dict:
    if not task_ids or len(task_ids) != len(set(task_ids)):
        raise ValueError("The manifest must contain a nonempty set of unique IDs.")
    if set(results) != set(task_ids):
        raise ValueError("The result set does not match the manifest.")

    rows = []
    for task_id in task_ids:
        result = results[task_id]
        if result.get("status") != "completed" or str(result.get("task_id")) != task_id:
            raise ValueError(f"Task {task_id} is incomplete or mismatched.")
        answer = result.get("agent_answer")
        if not isinstance(answer, str):
            raise ValueError(f"Task {task_id} has no text answer.")
        rows.append({"task_id": task_id, "agent_answer": answer})

    # Preserve blank answers verbatim. Flag them for review without inventing a replacement.
    empty = sum(not row["agent_answer"].strip() for row in rows)
    validation = {
        "rows": len(rows),
        "unique_ids": len(set(task_ids)),
        "nonempty_answers": len(rows) - empty,
        "empty_or_whitespace": empty,
        "null_answers": 0,
        "failed_tasks": 0,
        "order_matches_manifest": True,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix(".jsonl.part")
    with temp.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    saved = [json.loads(line) for line in temp.read_text(encoding="utf-8").splitlines()]
    if saved != rows:
        raise ValueError("Export validation failed.")
    temp.replace(output)
    output.with_suffix(".validation.json").write_text(
        json.dumps(validation, indent=2) + "\n", encoding="utf-8"
    )
    return validation
