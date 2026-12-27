import argparse
import io
import json
import logging
import sys
from pathlib import Path

import pandas as pd
from PIL import Image

from dexter_train.dataset import EPISODES_FILE, FRAMES_DIR

log = logging.getLogger("dexter_train.screenspot")

STATUS_COMPLETE = 1
STATUS_IN_PROGRESS = 0
EPISODES_PER_IMAGE = 1


def convert(
    parquet_paths: list[Path], out_root: Path, *, limit: int | None = None
) -> int:
    frames = out_root / FRAMES_DIR
    frames.mkdir(parents=True, exist_ok=True)
    lines = []
    count = 0
    for path in parquet_paths:
        frame = pd.read_parquet(path)
        for number, row in frame.iterrows():
            if limit is not None and count >= limit:
                break
            image = Image.open(io.BytesIO(row["image"]["bytes"])).convert("RGB")
            width, height = image.size
            name = f"screenspot-{path.stem}-{number:05d}.jpg"
            image.save(frames / name, "JPEG", quality=90)
            point = row["coordinates"]
            n_states = 60
            episode = {
                "task": row["instruction"],
                "status": STATUS_COMPLETE,
                "source_wh": [width, height],
                "frames": [f"{FRAMES_DIR}/{name}", f"{FRAMES_DIR}/{name}"],
                "states": [[0.5, 0.5, 0.0, 0.0, 0.0]] * n_states,
                "actions": [
                    [point["x"], point["y"], 1.0, 0.0, 0.0],
                    [point["x"], point["y"], 0.0, 0.0, 0.0],
                    [point["x"], point["y"], 0.0, 0.0, 0.0],
                    [point["x"], point["y"], 0.0, 0.0, 0.0],
                ],
                "times": [row_index / 30 for row_index in range(n_states)],
                "held": False,
            }
            lines.append(json.dumps(episode))
            count += 1
            if count % 200 == 0:
                log.info("converted %d episodes", count)
        if limit is not None and count >= limit:
            break
    (out_root / EPISODES_FILE).write_text("\n".join(lines) + "\n")
    log.info("wrote %d episodes to %s", count, out_root)
    return count


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        force=True,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    parser = argparse.ArgumentParser(
        prog="dexter-train-screenspot",
        description="convert ScreenSpot parquet shards into training episodes",
    )
    parser.add_argument("--data", required=True, nargs="+", help="parquet shards")
    parser.add_argument("--out", required=True, help="output episode directory")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args(argv)
    count = convert(
        [Path(p) for p in args.data], Path(args.out), limit=args.limit
    )
    log.info("done: %d episodes", count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
