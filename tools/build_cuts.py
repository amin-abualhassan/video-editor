"""Stage C, step 1: turn edit decisions (line/word IDs) into kept word runs with times.

Input: edit/decisions_vN.json, written by the editor (Claude) from lines.tsv:
  {
    "keep":     ["L1-L4", "L6", "L7:212-230", "w231-w240"],   # lines, line ranges, word ranges
    "reasons":  {"L5": "restart", "w241-w243": "filler", "L8-L9": "take 1/2", "L10": "ramble"},
    "judgment": [{"ref": "L5", "note": "take 1 has the cleaner delivery; kept take 2"}],
    "air_after": ["L12"],          # punchline / emphatic: leave 0.3-0.6 s after it
    "keep_pauses": ["L20"]         # never split dead air after these lines
  }
Refs: "L3", "L3-L7" (inclusive), "L7:212-230" or "w212-w230" (inclusive word indices).

Removed words with no reason get "cut". Inside kept material, any inter-word gap longer
than --max-pause becomes a [dead air] removal (unless the line is in keep_pauses/air_after).

Output: edit/draft_vN.json, then runs refine_cuts.py (unless --no-refine).

Usage:
  python tools/build_cuts.py <job> [--version N] [--max-pause 0.6] [--no-refine]
"""
from __future__ import annotations

import argparse
import re

from _common import job_dir, latest_version, load_job, load_json, load_lines, load_words, save_json

REF_LINE = re.compile(r"^L(\d+)(?:-L?(\d+))?$")
REF_WORDS = re.compile(r"^(?:L\d+:|w)(\d+)-w?(\d+)$")
REF_WORD = re.compile(r"^w(\d+)$")


def ref_to_words(ref: str, lines_by_id: dict) -> range:
    ref = ref.strip()
    m = REF_WORDS.match(ref)
    if m:
        return range(int(m.group(1)), int(m.group(2)) + 1)
    m = REF_WORD.match(ref)
    if m:
        return range(int(m.group(1)), int(m.group(1)) + 1)
    m = REF_LINE.match(ref)
    if m:
        a = lines_by_id.get(f"L{m.group(1)}")
        b = lines_by_id.get(f"L{m.group(2) or m.group(1)}")
        if not a or not b:
            raise SystemExit(f"unknown line in ref {ref!r}")
        return range(a["w0"], b["w1"] + 1)
    raise SystemExit(f"bad ref {ref!r}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--version", type=int, help="decisions version (default: latest decisions_vN.json)")
    ap.add_argument("--max-pause", type=float, default=0.6, help="split kept gaps longer than this (s)")
    ap.add_argument("--no-refine", action="store_true")
    a = ap.parse_args()

    jd = job_dir(a.job)
    ed = jd / "edit"
    v = a.version or latest_version(ed, "decisions", ".json")
    if not v:
        raise SystemExit(f"no decisions_vN.json in {ed.as_posix()}")
    dec = load_json(ed / f"decisions_v{v}.json")
    words = load_words(jd)
    lines = load_lines(jd)
    lines_by_id = {ln["id"]: ln for ln in lines}
    line_of = {}
    for ln in lines:
        for i in range(ln["w0"], ln["w1"] + 1):
            line_of[i] = ln["id"]
    meta = load_json(jd / "transcript" / "words.json")["meta"]
    dur = float(meta["duration_s"])

    kept = set()
    for ref in dec.get("keep", []):
        kept.update(ref_to_words(ref, lines_by_id))
    reason_of = {}
    for ref, why in (dec.get("reasons") or {}).items():
        for i in ref_to_words(ref, lines_by_id):
            reason_of[i] = why
    no_split = set()
    air = set()
    for ref in dec.get("keep_pauses", []):
        no_split.update(ref_to_words(ref, lines_by_id))
    for ref in dec.get("air_after", []):
        r = ref_to_words(ref, lines_by_id)
        air.add(r[-1])
        no_split.update(r)

    # kept runs: consecutive kept word indices, split at long gaps
    runs, cur = [], []
    for w in words:
        if w["i"] in kept:
            if cur and (w["i"] != cur[-1]["i"] + 1 or
                        (w["s"] - cur[-1]["e"] > a.max_pause and cur[-1]["i"] not in no_split)):
                runs.append(cur)
                cur = []
            cur.append(w)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    if not runs:
        raise SystemExit("nothing kept")

    out_runs = []
    for r in runs:
        out_runs.append({"w0": r[0]["i"], "w1": r[-1]["i"], "s": r[0]["s"], "e": r[-1]["e"],
                         "lines": sorted({line_of[x["i"]] for x in r}, key=lambda s: int(s[1:])),
                         "air_after": r[-1]["i"] in air, "text": " ".join(x["w"] for x in r)})

    # removals: every span between runs (and head/tail), grouped by reason
    removals = []

    def add_span(s: float, e: float, w0: int, w1: int) -> None:
        if w0 > w1:
            if e - s > 0.001:
                removals.append({"s": s, "e": e, "w0": None, "w1": None, "reason": f"dead air {e - s:.1f} s", "text": ""})
            return
        grp = []
        for i in range(w0, w1 + 1):
            why = reason_of.get(i, "cut")
            if grp and grp[-1]["reason"] == why:
                grp[-1]["w1"] = i
            else:
                grp.append({"w0": i, "w1": i, "reason": why})
        for g in grp:
            removals.append({"s": words[g["w0"]]["s"], "e": words[g["w1"]]["e"], "w0": g["w0"], "w1": g["w1"],
                             "reason": g["reason"],
                             "text": " ".join(words[i]["w"] for i in range(g["w0"], g["w1"] + 1))})

    prev_end, prev_w = 0.0, -1
    for r in out_runs:
        gap_s = r["s"] - prev_end
        if r["w0"] > prev_w + 1:
            add_span(prev_end, r["s"], prev_w + 1, r["w0"] - 1)
        elif gap_s > a.max_pause:
            add_span(prev_end, r["s"], 1, 0)  # pure dead air inside kept speech
        prev_end, prev_w = r["e"], r["w1"]
    if prev_w < len(words) - 1:
        add_span(prev_end, dur, prev_w + 1, len(words) - 1)
    elif dur - prev_end > a.max_pause:
        add_span(prev_end, dur, 1, 0)
    for n, rm in enumerate(removals, 1):
        rm["id"] = f"R{n}"

    draft = {"version": v, "job": load_job(jd)["job"], "source_duration": dur, "max_pause": a.max_pause,
             "runs": out_runs, "removals": removals, "judgment": dec.get("judgment", [])}
    save_json(ed / f"draft_v{v}.json", draft)
    print(f"draft v{v}: {len(out_runs)} kept runs, {len(removals)} removals -> {(ed / f'draft_v{v}.json').as_posix()}")
    if not a.no_refine:
        import refine_cuts
        refine_cuts.run(jd, v)


if __name__ == "__main__":
    main()
