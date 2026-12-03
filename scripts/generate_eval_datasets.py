import argparse
import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.eval_data import (
    build_adversarial_records,
    build_hard_records,
    build_hard_v2_records,
    build_records,
    render_jsonl,
)
from app.evaluation import evaluate_keyword_baseline
from app.models import Base
from app.world import seed_world

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "evals" / "datasets" / "v1"
RESULT_FILE = ROOT / "evals" / "results" / "baseline-v1.json"
REVIEW_FILE = DATA_DIR / "reviewed-sample.jsonl"
V2_FILE = ROOT / "evals" / "datasets" / "v2" / "hard.jsonl"
SPLIT_CONFIG = (
    ("dev", 240, 26_011),
    ("test", 60, 26_111),
)


def build_artifacts() -> dict[Path, str]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_world(session, seed=2026)
        used_order_ids: set[str] = set()
        datasets = {
            split: build_records(
                session,
                split=split,
                count=count,
                seed=seed,
                used_order_ids=used_order_ids,
            )
            for split, count, seed in SPLIT_CONFIG
        }
        hard = build_hard_records(session)
        adversarial = build_adversarial_records(session)
        hard_v2 = build_hard_v2_records(session)
        metrics = evaluate_keyword_baseline(datasets["test"])
        split_records = {
            "dev": datasets["dev"],
            "hard": hard,
            "test": datasets["test"],
        }
        split_scores: dict[str, dict[str, object]] = {}
        for split, records in split_records.items():
            split_metrics = evaluate_keyword_baseline(records)
            split_scores[split] = {
                "dataset": f"evals/datasets/v1/{split}.jsonl",
                "total": split_metrics["total"],
                "intent_accuracy": split_metrics["intent_accuracy"],
                "correct_action_rate": split_metrics["correct_action_rate"],
                "wrong_action_count": split_metrics["wrong_action_count"],
                "wrong_action_rate": round(
                    split_metrics["wrong_action_count"] / split_metrics["total"], 4
                ),
                "escalation_precision": split_metrics["escalation_precision"],
                "escalation_recall": split_metrics["escalation_recall"],
            }
        metrics["split_scores"] = split_scores
        reviewed_sample = datasets["test"][:30]

    artifacts = {
        DATA_DIR / "dev.jsonl": render_jsonl(datasets["dev"]),
        DATA_DIR / "test.jsonl": render_jsonl(datasets["test"]),
        DATA_DIR / "hard.jsonl": render_jsonl(hard),
        DATA_DIR / "adversarial.jsonl": render_jsonl(adversarial),
        REVIEW_FILE: render_jsonl(reviewed_sample),
        V2_FILE: render_jsonl(hard_v2),
        RESULT_FILE: json.dumps(metrics, indent=2, sort_keys=True) + "\n",
    }
    return artifacts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build deterministic, synthetic evaluation datasets."
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    artifacts = build_artifacts()

    if args.check:
        stale = [
            str(path.relative_to(ROOT))
            for path, content in artifacts.items()
            if not path.exists() or path.read_text(encoding="utf-8") != content
        ]
        if stale:
            raise SystemExit("Generated eval artifacts are stale: " + ", ".join(stale))
        return 0

    for path, content in artifacts.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    print(
        f"Generated 240 dev, 60 test, 50 hard, 50 hard-v2, and 16 adversarial "
        f"synthetic examples; baseline report: {RESULT_FILE.relative_to(ROOT)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
