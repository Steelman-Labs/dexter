import argparse
import json
import logging
import sys
from pathlib import Path

from dexter_train.eval import POINTER_THRESHOLD, evaluate
from dexter_train.trainer import train

log = logging.getLogger("dexter_train")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dexter-train",
        description="fine-tune a Dexter-1 checkpoint on recorded GUI episodes",
    )
    parser.add_argument("--episodes", required=True, help="episode directory (episodes.jsonl + frames/)")
    parser.add_argument(
        "--base", required=True, help="base checkpoint directory (model_settings.json + pretrained_model/)"
    )
    parser.add_argument("--out", required=True, help="output checkpoint directory")
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--lr", type=float, default=1e-5)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--log-every", type=int, default=10)
    return parser


def build_eval_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dexter-train-eval",
        description="evaluate a Dexter-1 checkpoint on held-out episodes",
    )
    parser.add_argument("--base", required=True, help="checkpoint directory to evaluate")
    parser.add_argument("--episodes", required=True, help="held-out episode directory (episodes.jsonl + frames/)")
    parser.add_argument("--out", required=True, help="write metrics JSON to this path")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--pointer-threshold", type=float, default=POINTER_THRESHOLD)
    parser.add_argument(
        "--progress",
        default=None,
        help="per-episode progress JSONL; existing rows are resumed",
    )
    return parser


def main_eval(args: argparse.Namespace) -> int:
    metrics = evaluate(
        Path(args.base),
        Path(args.episodes),
        device=args.device,
        pointer_threshold=args.pointer_threshold,
        progress_path=Path(args.progress) if args.progress else None,
    )
    Path(args.out).write_text(json.dumps(metrics, indent=2) + "\n")
    log.info("metrics written to %s", args.out)
    return 0


def eval_main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        force=True,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    return main_eval(build_eval_parser().parse_args(argv))


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        force=True,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    args = build_parser().parse_args(argv)
    final = train(
        Path(args.base),
        Path(args.episodes),
        Path(args.out),
        steps=args.steps,
        lr=args.lr,
        device=args.device,
        seed=args.seed,
        log_every=args.log_every,
    )
    log.info("done: %s", final)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
