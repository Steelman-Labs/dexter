import argparse
import logging
import sys
from pathlib import Path

from dexter_train.trainer import train

log = logging.getLogger("dexter_train")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dexter-train",
        description="fine-tune a Dexter-1 checkpoint on recorded GUI episodes",
    )
    parser.add_argument("--episodes", required=True, help="episode directory (episodes.jsonl + frames/)")
    parser.add_argument("--base", required=True, help="base checkpoint directory (model_settings.json + pretrained_model/)")
    parser.add_argument("--out", required=True, help="output checkpoint directory")
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--lr", type=float, default=1e-5)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--log-every", type=int, default=10)
    return parser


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
