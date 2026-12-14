"""Check arithmetic and provenance in the published summaries without an API."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def main():
    tasks = load("configs/task_manifest.json")
    dev = set(tasks["dev"])
    formal = set(tasks["default"])
    require(len(dev) == len(tasks["dev"]) == 10, "Development IDs")
    require(len(formal) == len(tasks["default"]) == 450, "Formal IDs")
    require(len(dev & formal) == 6, "Split overlap")
    print(f"dev={len(dev)}, formal={len(formal)}, overlap={len(dev & formal)}")

    for method, correct, blanks in (("M0", 5, 6), ("B0", 4, 13)):
        report = load(f"reports/{method}.json")
        config = load(f"configs/{method.lower()}.json")
        require(config["data_revision"] == load("configs/data_source.json")["revision"], "Data revision")
        require(report["method"] == config["method"] == method, "Method name")
        require(report["model"] == config["model"], "Model name")
        require(report["official_formal_accuracy"] is None, "Unexpected formal score")
        for stage in ("dev", "default"):
            row = report["stages"][stage]
            count = len(tasks[stage])
            require(row["total"] == count, f"{method}/{stage} total")
            require(row["status_counts"] == {"completed": count}, "Task completion")
            require(sum(row["selected_adapter_version_counts"].values()) == count, "Adapter counts")
            require(row["attempt_status_counts"]["completed"] == count, "Completed attempts")
            usage = row["known_usage"]
            require(usage["prompt_tokens"] + usage["completion_tokens"] == usage["total_tokens"], "Tokens")
            missing = row["calls_without_reported_usage"]
            require(usage["responses_with_usage"] + missing == usage["calls"], "Calls")

        score = report["development_evaluation"]
        require(score["total"] == score["completed"] == len(dev), "Dev completion")
        require(score["correct"] == correct and score["accuracy"] == correct / len(dev), "Dev score")
        export = report["export"]
        require(export["rows"] == export["unique_ids"] == len(formal), "Export IDs")
        require(export["order_matches_manifest"], "Export order")
        require(export["null_answers"] == export["failed_tasks"] == 0, "Missing records")
        require(export["empty_strings"] == blanks, "Empty answers")
        require(export["nonempty_answers"] + blanks == len(formal), "Answer counts")
        print(f"{method}: dev={correct}/{len(dev)}, formal rows={len(formal)}, "
              f"nonempty={export['nonempty_answers']}, empty={blanks}, formal score=unknown")


if __name__ == "__main__":
    main()
