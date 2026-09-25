"""Show word-level detail for lines or word ranges, for mid-line cuts.

Prints: index, start, end, gap before the word, confidence, and the word
(* = timing interpolated by the aligner).

Usage:
  python tools/words.py <job> L12 L13
  python tools/words.py <job> w200-w260
"""
from __future__ import annotations

import argparse

from _common import job_dir, load_lines, load_words
from build_cuts import ref_to_words


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("refs", nargs="+")
    a = ap.parse_args()
    jd = job_dir(a.job)
    words = load_words(jd)
    lines = {ln["id"]: ln for ln in load_lines(jd)}
    for ref in a.refs:
        print(f"== {ref}")
        for i in ref_to_words(ref, lines):
            w = words[i]
            gap = w["s"] - words[i - 1]["e"] if i > 0 else w["s"]
            p = f"{w['p']:.2f}" if w.get("p") is not None else "  - "
            print(f"w{i}\t{w['s']:.2f}\t{w['e']:.2f}\t+{gap:.2f}\t{p}\t{w['w']}{'*' if w.get('interp') else ''}")


if __name__ == "__main__":
    main()
