"""Build transcript/lines.tsv from transcript/words.json.

A new line starts after a pause >= --pause seconds (default 0.30), after a sentence end
(. ? !), or once a line reaches --max-words words. Columns:

  id  start  end  words  text

`words` is the inclusive word-index range "a-b" into words.json, so a cut can land
mid-line (see tools/words.py).

Usage:
  python tools/make_lines.py <job> [--pause 0.3] [--max-words 40]
"""
from __future__ import annotations

import argparse
from pathlib import Path

from _common import job_dir, load_words

SENT_END = (".", "?", "!", "…")


def build_lines(words: list[dict], pause: float = 0.30, max_words: int = 40) -> list[dict]:
    lines, cur = [], []
    for k, w in enumerate(words):
        if cur:
            gap = w["s"] - cur[-1]["e"]
            prev = cur[-1]["w"].rstrip('"\')]')
            if gap >= pause or prev.endswith(SENT_END) or len(cur) >= max_words:
                lines.append(cur)
                cur = []
        cur.append(w)
    if cur:
        lines.append(cur)
    out = []
    for n, ws in enumerate(lines, 1):
        out.append({"id": f"L{n}", "s": ws[0]["s"], "e": ws[-1]["e"], "w0": ws[0]["i"], "w1": ws[-1]["i"],
                    "text": " ".join(x["w"] for x in ws)})
    return out


def write_lines(path: Path, lines: list[dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("id\tstart\tend\twords\ttext\n")
        for ln in lines:
            f.write(f"{ln['id']}\t{ln['s']:.2f}\t{ln['e']:.2f}\t{ln['w0']}-{ln['w1']}\t{ln['text']}\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--pause", type=float, default=0.30)
    ap.add_argument("--max-words", type=int, default=40)
    a = ap.parse_args()
    jd = job_dir(a.job)
    lines = build_lines(load_words(jd), a.pause, a.max_words)
    write_lines(jd / "transcript" / "lines.tsv", lines)
    print(f"{len(lines)} lines -> {(jd / 'transcript' / 'lines.tsv').as_posix()}")


if __name__ == "__main__":
    main()
