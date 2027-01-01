"""Offline thumbnail cache sweep, against a trusted previous asset_media.py.

Run python -m tests.benchmark_thumbnail_sweep --baseline PATH.
Each implementation uses its own cache format and the same real files.
Only the sweep itself is timed, including queries and filesystem operations.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from PIL import Image

from mediagent.core import db
from mediagent.server import asset_media
from tests.benchmark_catalog import seed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--assets", type=int, default=2000)
    parser.add_argument("--cached", type=int, default=48)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if not 0 < args.cached <= args.assets or args.runs < 1:
        parser.error("expected positive counts, with cached no larger than assets")
    spec = importlib.util.spec_from_file_location("previous_asset_media", args.baseline)
    if not spec or not spec.loader:
        parser.error("expected a Python file as the baseline")
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "catalog.sqlite3"
        library = Path(tmp) / "library"
        library.mkdir()
        seed(path, args.assets)
        with db.connect(path) as con:
            con.execute("UPDATE library_entries SET local_path = ? || local_path", (str(Path(tmp)) + "/",))
            filenames = con.execute("SELECT local_path FROM library_entries").fetchall()
        with io.BytesIO() as image:
            Image.new("RGB", (160, 120), "white").save(image, format="JPEG")
            for row in filenames:
                Path(row[0]).write_bytes(image.getvalue())
        times = []
        for index, module in enumerate((baseline, asset_media)):
            data = Path(tmp) / f"data-{index}"
            for i in range(1, args.cached + 1):
                module.get_or_create_thumbnail(path, library, data, f"asset_{i:06d}")
            timings = []
            for _ in range(args.runs):
                start = perf_counter_ns()
                result = module.cleanup_thumbnail_cache(path, library, data, grace_seconds=0)
                timings.append((perf_counter_ns() - start) / 1e6)
                if result != {"scanned": args.cached, "kept": args.cached, "removed": 0}:
                    raise AssertionError(result)
            print(f"{module.__name__} ms: {timings}", flush=True)
            times.append(median(timings))
        print(f"{args.assets} files, {args.cached} thumbnails, median ms of {args.runs} runs")
        print(f"baseline {times[0]:.3f}, current {times[1]:.3f} ({times[0] / times[1]:.1f}x)")


if __name__ == "__main__":
    main()
