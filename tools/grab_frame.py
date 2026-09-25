"""Grab a still from the raw at a SOURCE time (or a timeline time through cut vN), to look at
before placing a graphic.

Usage:
  python tools/grab_frame.py <job> --src 83.4 [-o graphics/frames/b3.jpg]
  python tools/grab_frame.py <job> --tl 41.2 [--version N]
"""
from __future__ import annotations

import argparse
import subprocess

from _common import frame_time, job_dir, latest_version, load_json, parse_rate, raw_file, sec


def tl_to_src(jd, t: float, v: int) -> float:
    cuts = load_json(jd / "edit" / f"cuts_v{v}.json")
    fps = parse_rate(cuts["fps"])
    f = int(sec(t) * fps)
    for s in cuts["segments"]:
        if s["rec_in_f"] <= f < s["rec_in_f"] + s["dur_f"]:
            return float(frame_time(s["src_in_f"] + f - s["rec_in_f"], fps))
    raise SystemExit(f"timeline time {t}s is past the end of cut v{v}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--src", type=float)
    g.add_argument("--tl", type=float)
    ap.add_argument("--version", type=int)
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("-o", "--output")
    a = ap.parse_args()
    jd = job_dir(a.job)
    t = a.src if a.src is not None else tl_to_src(jd, a.tl, a.version or latest_version(jd / "edit", "cuts", ".json"))
    out = a.output or (jd / "graphics" / "frames" / f"src_{t:08.2f}.jpg").as_posix()
    from pathlib import Path
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(raw_file(jd)), "-frames:v", "1",
                    "-vf", f"scale={a.width}:-2", "-q:v", "3", out], check=True)
    print(out)


if __name__ == "__main__":
    main()
