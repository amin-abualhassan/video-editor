"""Step 4 verify: re-transcribe every generated clip with WhisperX and compare it to the English script.

Normalises case, punctuation, hyphens and a few number/letter forms, then diffs word sequences.
A clip is flagged when words are missing/extra (or a known-transliteration was heard badly).

Usage: python tools/translate/verify_tts.py [--job <folder>] [--only t2,s51]
Writes work/tts/verify.json {id: {expected, heard, ok, diff}} and prints the flagged clips.
"""
from __future__ import annotations

import argparse
import difflib
import re

from tcommon import HERE, WHISPERX_PY, job_paths, load_json, run, save_json, whisperx_env

EQUIV = {"94": "ninetyfour", "ninety-four": "ninetyfour", "k-t-b": "k t b", "ktb": "k t b", "d e": "de",
         "maktoub": "maktoob", "kitab": "kitaab", "mukataba": "mukaataba", "katib": "kaatib", "kateb": "kaatib",
         "kaateb": "kaatib", "lichtverse": "lichtverse"}


def norm(s: str) -> list[str]:
    s = s.lower().replace("’", "'")
    s = re.sub(r"\{[a-z]\}", "", s)
    for k, v in EQUIV.items():
        s = re.sub(rf"(?<![\w-]){re.escape(k)}(?![\w-])", v, s)
    s = re.sub(r"[^\w' ]+", " ", s)
    toks = s.split()
    out = []
    for t in toks:
        out.append(EQUIV.get(t, t))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", default=None)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    job = job_paths(a.job)
    man = load_json(job["work"] / "tts" / "manifest.json")
    only = set(x for x in a.only.split(",") if x)
    clips = [c for c in man["clips"] if not only or c["id"] in only]
    lst = job["work"] / "tts" / "_verify_list.json"
    save_json(lst, [{"id": c["id"], "path": str(job["work"] / "tts" / c["file"])} for c in clips])
    outp = job["work"] / "tts" / "_verify_out.json"
    r = run([WHISPERX_PY, HERE / "_verify_worker.py", "--list", lst, "--out", outp, "--language", "en"],
            env=whisperx_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:])
        raise SystemExit("verify worker failed")
    heard = load_json(outp)
    vpath = job["work"] / "tts" / "verify.json"
    ver = load_json(vpath) if vpath.exists() else {}
    bad = []
    for c in clips:
        exp, got = norm(c["text"]), norm(heard.get(c["id"], ""))
        sm = difflib.SequenceMatcher(None, exp, got)
        diff = [f"{op}: {' '.join(exp[i1:i2])} -> {' '.join(got[j1:j2])}" for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal"]
        ok = not diff
        ver[c["id"]] = {"expected": c["text"], "heard": heard.get(c["id"], ""), "ok": ok, "diff": diff, "key": c["key"]}
        if not ok:
            bad.append(c["id"])
            print(f"FLAG {c['id']}: expected '{c['text']}' | heard '{heard.get(c['id'], '')}' | {diff}")
    save_json(vpath, ver)
    print(f"verified {len(clips)} clips; flagged {len(bad)}: {bad}")


if __name__ == "__main__":
    main()
