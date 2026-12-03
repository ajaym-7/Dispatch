import argparse
import json
import math
from pathlib import Path

from app.eval_runner import run_eval

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the synthetic agent evaluation pipeline."
    )
    parser.add_argument(
        "--split",
        choices=("v1/dev", "v1/test", "v1/hard", "v1/adversarial", "v2/hard"),
        default="v2/hard",
    )
    parser.add_argument(
        "--provider",
        choices=("fake", "replay", "live"),
        default="fake",
    )
    parser.add_argument("--replay-file", type=Path)
    parser.add_argument("--record-replay", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--limit",
        type=int,
        help="Use a deterministic subset containing at most N records",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=0,
        help="Seed for deterministic subset selection",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned subset and worst-case cost without provider calls",
    )
    parser.add_argument(
        "--allow-sequence-fallback",
        action="store_true",
        help="Allow task-sequence replay fallback after a strict hash miss",
    )
    parser.add_argument("--max-requests", type=int)
    parser.add_argument(
        "--min-interval-seconds",
        type=float,
        default=0.0,
        help="Minimum seconds between live provider requests",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        help="Partial results file whose processed_record_ids should be skipped",
    )
    args = parser.parse_args()

    if args.provider == "replay" and args.replay_file is None:
        raise SystemExit("Replay provider requires --replay-file")
    if args.provider == "live" and args.output is None:
        raise SystemExit("Live provider requires --output")

    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be at least 1")
    if args.provider == "live" and args.max_requests is None:
        raise SystemExit("--max-requests is required in live mode")
    if args.max_requests is not None and args.max_requests < 1:
        raise SystemExit("--max-requests must be at least 1")
    if not math.isfinite(args.min_interval_seconds) or args.min_interval_seconds < 0:
        raise SystemExit("--min-interval-seconds must be finite and non-negative")

    result = run_eval(
        root=ROOT,
        split=args.split,
        mode=args.provider,
        replay_file=args.replay_file,
        record_replay_file=args.record_replay,
        allow_sequence_fallback=args.allow_sequence_fallback,
        limit=args.limit,
        seed=args.seed,
        dry_run=args.dry_run,
        max_requests=args.max_requests,
        min_interval_seconds=args.min_interval_seconds,
        resume_file=args.resume,
    )
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
