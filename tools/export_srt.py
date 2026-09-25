"""Export an SRT of the final cut from graphics/timeline_lines.tsv.

Long lines are split into cues of at most --max-chars characters (about 2 lines of 42).

Usage:
  python tools/export_srt.py <job> [--max-chars 84] [-o outputs/<job>.srt]
"""
from __future__ import annotations

import argparse
from pathlib import Path

from _common import job_dir, load_job


def ts(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--max-chars", type=int, default=84)
    ap.add_argument("-o", "--output")
    a = ap.parse_args()
    jd = job_dir(a.job)
    src = jd / "graphics" / "timeline_lines.tsv"
    if not src.exists():
        raise SystemExit("run tools/timeline_lines.py first")
    rows = []
    for ln in src.read_text(encoding="utf-8").splitlines():
        if ln.startswith("#") or ln.startswith("id\t"):
            continue
        p = ln.split("\t")
        rows.append((float(p[1]), float(p[2]), p[7]))
    cues = []
    for s, e, text in rows:
        words = text.split()
        chunks, cur = [], []
        for w in words:
            if cur and len(" ".join(cur + [w])) > a.max_chars:
                chunks.append(cur)
                cur = []
            cur.append(w)
        if cur:
            chunks.append(cur)
        total = sum(len(" ".join(c)) for c in chunks) or 1
        t = s
        for c in chunks:
            d = (e - s) * len(" ".join(c)) / total
            cues.append((t, t + d, " ".join(c)))
            t += d
    out = Path(a.output) if a.output else jd / "outputs" / f"{jd.name}.srt"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        for n, (s, e, t) in enumerate(cues, 1):
            f.write(f"{n}\n{ts(s)} --> {ts(e)}\n{t}\n\n")
    print(f"{len(cues)} cues -> {out.as_posix()}")


if __name__ == "__main__":
    main()
