"""Rename a job folder to a short kebab-case content title (after transcription).

Never name a job after the camera file, a date or a stage.

Usage:
  python tools/rename_job.py _incoming/8f5200cb morning-routine-breakdown
"""
from __future__ import annotations

import argparse
import re

from _common import PROJECTS, job_dir, load_job, save_job

SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+){0,6}$")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("name")
    a = ap.parse_args()
    if not SLUG.match(a.name) or re.search(r"\d{4,}|(^|-)(img|dsc|mvi|gopr|pxl|clip|final|draft|cut|edit|raw|v\d+)(-|$)", a.name):
        raise SystemExit(f"bad job name {a.name!r}: short kebab-case content title, no camera/date/stage words")
    jd = job_dir(a.job)
    dst = PROJECTS / a.name
    if dst.exists():
        raise SystemExit(f"{dst.as_posix()} already exists")
    job = load_job(jd)
    if job.get("resolve", {}).get("project"):
        raise SystemExit("job already has a Resolve project; renaming now would desync names")
    jd.rename(dst)
    job["job"] = a.name
    save_job(dst, job)
    print(f"renamed -> {dst.as_posix()}")


if __name__ == "__main__":
    main()
