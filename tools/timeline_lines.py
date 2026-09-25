"""Stage E: map the transcript through cut vN into timeline time.

Writes graphics/timeline_lines.tsv:
  id  tl_start  tl_end  rec_in_f  rec_out_f  src_line  src_start  text
Times are seconds from the timeline start (frame-exact at the cut's fps). A source line
that spans a cut is split at the cut. Only words inside kept segments appear.

Usage:
  python tools/timeline_lines.py <job> [--version N]
"""
from __future__ import annotations

import argparse
import math

from _common import frame_time, job_dir, latest_version, load_json, load_lines, load_words, parse_rate, sec


def build(jd, v: int) -> list[dict]:
    cuts = load_json(jd / "edit" / f"cuts_v{v}.json")
    fps = parse_rate(cuts["fps"])
    words = load_words(jd)
    line_of = {}
    for ln in load_lines(jd):
        for i in range(ln["w0"], ln["w1"] + 1):
            line_of[i] = ln["id"]
    rows = []
    for s in cuts["segments"]:
        src_in = frame_time(s["src_in_f"], fps)
        cur = None
        for i in range(s["w0"], s["w1"] + 1):
            w = words[i]
            a = s["rec_in_f"] + max(0, math.floor((sec(w["s"]) - src_in) * fps))
            b = min(s["rec_in_f"] + s["dur_f"], s["rec_in_f"] + math.ceil((sec(w["e"]) - src_in) * fps))
            if cur is None or cur["src_line"] != line_of[i]:
                cur = {"src_line": line_of[i], "rec_in_f": a, "rec_out_f": b, "src_start": w["s"], "words": []}
                rows.append(cur)
            cur["rec_out_f"] = max(cur["rec_out_f"], b)
            cur["words"].append(w["w"])
    for n, r in enumerate(rows, 1):
        r["id"] = f"T{n}"
        r["tl_start"] = float(frame_time(r["rec_in_f"], fps))
        r["tl_end"] = float(frame_time(r["rec_out_f"], fps))
        r["text"] = " ".join(r.pop("words"))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--version", type=int)
    a = ap.parse_args()
    jd = job_dir(a.job)
    v = a.version or latest_version(jd / "edit", "cuts", ".json")
    rows = build(jd, v)
    out = jd / "graphics" / "timeline_lines.tsv"
    out.parent.mkdir(exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# cut v{v}\nid\ttl_start\ttl_end\trec_in_f\trec_out_f\tsrc_line\tsrc_start\ttext\n")
        for r in rows:
            f.write(f"{r['id']}\t{r['tl_start']:.3f}\t{r['tl_end']:.3f}\t{r['rec_in_f']}\t{r['rec_out_f']}\t"
                    f"{r['src_line']}\t{r['src_start']:.2f}\t{r['text']}\n")
    print(f"{len(rows)} timeline lines (cut v{v}) -> {out.as_posix()}")


if __name__ == "__main__":
    main()
