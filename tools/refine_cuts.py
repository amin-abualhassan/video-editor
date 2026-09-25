"""Stage C, step 2: refine cut boundaries and write cuts_vN.json and cuts_vN.md.

From edit/draft_vN.json plus the transcript's energy envelope:
  - in-point  -> quietest 10 ms hop in [word_start - 150 ms, word_start + 20 ms]
  - out-point -> quietest 10 ms hop in [word_end - 20 ms, word_end + 250 ms]
  - handles: at least 2 frames of pre-roll and 3 of tail, never into neighbouring removed speech
  - pause at each cut shaped to 0.15-0.35 s (0.3-0.6 s after an air_after line), only over quiet audio
  - snap to frames: in-points down, out-points up (exclusive end), never across removed speech
  - merge segments separated by < --merge-frames (default 8); flag segments < 0.5 s
All frame math is exact (Fraction). Frames are SOURCE frames at --fps (default: the job's
fps model: timeline_fps > resolve_clip_fps > provisional).

Usage:
  python tools/refine_cuts.py <job> [--version N] [--fps 30000/1001] [--merge-frames 8]
Prints the chat summary (stats, judgment calls, removals > 3 s).
"""
from __future__ import annotations

import argparse
import math
from fractions import Fraction
from pathlib import Path

import build_cuts
from _common import (fmt_s, fmt_tc, frame_time, job_dir, latest_version, load_envelope, load_job,
                     load_json, load_lines, load_words, parse_rate, rate_str, save_job, save_json, sec)

LONG_REMOVAL_S = 3.0


def job_fps(job: dict) -> Fraction:
    fm = job.get("fps_model") or {}
    for k in ("timeline_fps", "resolve_clip_fps", "provisional"):
        if fm.get(k):
            return parse_rate(fm[k])
    raise SystemExit("job has no fps model; pass --fps")


class Env:
    def __init__(self, hop: float, vals):
        self.hop, self.v = hop, vals
        srt = sorted(vals)
        self.floor = srt[len(srt) // 10] if srt else -90.0
        self.quiet = self.floor + 12.0

    def quietest(self, a: float, b: float, prefer_late: bool) -> float:
        ha, hb = max(0, math.ceil(a / self.hop)), min(len(self.v) - 1, math.floor(b / self.hop) - 1)
        if hb < ha:
            return (a + b) / 2
        seg = [(self.v[h], h) for h in range(ha, hb + 1)]
        lo = min(x for x, _ in seg)
        cands = [h for x, h in seg if x <= lo + 1.0]
        h = max(cands) if prefer_late else min(cands)
        return (h + 0.5) * self.hop

    def quiet_until(self, t: float, limit: float, step: int) -> float:
        """Walk from t in direction step (+1/-1) over quiet hops, up to limit. Returns reach."""
        h = int(t / self.hop)
        while 0 <= h < len(self.v):
            nt = (h + (1 if step > 0 else 0)) * self.hop
            if (step > 0 and nt > limit) or (step < 0 and nt < limit) or self.v[h] > self.quiet:
                break
            t = nt
            h += step
        return t


def run(jd: Path, v: int | None = None, fps: Fraction | None = None, merge_frames: int = 8) -> dict:
    job = load_job(jd)
    ed = jd / "edit"
    v = v or latest_version(ed, "draft", ".json")
    draft = load_json(ed / f"draft_v{v}.json")
    words = load_words(jd)
    lines = load_lines(jd)
    env = Env(*load_envelope(jd))
    fps = fps or job_fps(job)
    one = float(1 / fps)
    dur = draft["source_duration"]
    n_words = len(words)

    segs = []
    for r in draft["runs"]:
        s, e = r["s"], r["e"]
        prev_b = words[r["w0"] - 1]["e"] if r["w0"] > 0 else 0.0
        next_b = words[r["w1"] + 1]["s"] if r["w1"] + 1 < n_words else dur
        in_q = env.quietest(max(s - 0.150, prev_b), min(s + 0.020, e), prefer_late=True)
        out_q = env.quietest(max(e - 0.020, s), min(e + 0.250, next_b), prefer_late=False)
        in_t = max(prev_b, 0.0, min(in_q, s - 2 * one))
        out_t = min(next_b, dur, max(out_q, e + 3 * one))
        segs.append({"r": r, "in_t": in_t, "out_t": out_t, "prev_b": prev_b, "next_b": next_b})

    # shape the pause at every cut
    for A, B in zip(segs, segs[1:]):
        lo, hi = (0.30, 0.60) if A["r"]["air_after"] else (0.15, 0.35)
        tail, pre = A["out_t"] - A["r"]["e"], B["r"]["s"] - B["in_t"]
        if tail + pre > hi:
            cut = tail + pre - hi
            new_tail = max(3 * one, tail - cut)
            cut -= tail - new_tail
            tail = new_tail
            pre = max(2 * one, pre - max(0.0, cut))
        elif tail + pre < lo:
            need = lo - tail - pre
            reach = env.quiet_until(A["out_t"], min(A["next_b"], A["r"]["e"] + 0.6), +1)
            add = min(need, max(0.0, reach - A["out_t"]))
            tail += add
            need -= add
            if need > 0:
                reach = env.quiet_until(B["in_t"], max(B["prev_b"], B["r"]["s"] - 0.3), -1)
                pre += min(need, max(0.0, B["in_t"] - reach))
        A["out_t"] = min(A["next_b"], A["r"]["e"] + tail)
        B["in_t"] = max(B["prev_b"], B["r"]["s"] - pre)

    # snap to frames (exact), never across removed speech
    for g in segs:
        fi = math.floor(sec(g["in_t"]) * fps)
        if frame_time(fi, fps) < sec(g["prev_b"]) - Fraction(1, 1000):
            fi += 1
        fo = math.ceil(sec(g["out_t"]) * fps)
        if frame_time(fo, fps) > sec(g["next_b"]) + Fraction(1, 1000):
            fo -= 1
        g["in_f"], g["out_f"] = max(0, fi), fo

    # merge micro-gaps / overlaps
    merged = [dict(segs[0], w0=segs[0]["r"]["w0"], w1=segs[0]["r"]["w1"], runs=[segs[0]["r"]])]
    for g in segs[1:]:
        m = merged[-1]
        if g["in_f"] - m["out_f"] < merge_frames:
            m["out_f"], m["w1"], m["next_b"] = g["out_f"], g["r"]["w1"], g["next_b"]
            m["runs"].append(g["r"])
        else:
            merged.append(dict(g, w0=g["r"]["w0"], w1=g["r"]["w1"], runs=[g["r"]]))

    # removals: mark those swallowed by merges as restored
    removals = draft["removals"]
    for rm in removals:
        if rm["w0"] is None:  # dead air: restored only if a merged segment covers all of it
            s_f, e_f = math.floor(sec(rm["s"]) * fps), math.ceil(sec(rm["e"]) * fps)
            rm["restored"] = any(m["in_f"] <= s_f and e_f <= m["out_f"] for m in merged)
        else:
            rm["restored"] = any(m["w0"] <= rm["w0"] <= m["w1"] for m in merged)
        rm["dur_s"] = round(rm["e"] - rm["s"], 3)

    rec = 0
    out_segs = []
    for k, m in enumerate(merged, 1):
        d = m["out_f"] - m["in_f"]
        seg = {"id": f"S{k}", "src_in_f": m["in_f"], "src_out_f": m["out_f"], "dur_f": d,
               "src_in_s": float(frame_time(m["in_f"], fps)), "src_out_s": float(frame_time(m["out_f"], fps)),
               "rec_in_f": rec, "w0": m["w0"], "w1": m["w1"],
               "lines": sorted({ln for r in m["runs"] for ln in r["lines"]}, key=lambda s: int(s[1:])),
               "text": " ".join(words[i]["w"] for i in range(m["w0"], m["w1"] + 1)),
               "removed_before": [], "removed_after": []}
        rec += d
        out_segs.append(seg)
    for rm in removals:
        if rm["restored"]:
            continue
        before = [s for s in out_segs if s["src_out_s"] <= rm["s"] + 1e-6]
        after = [s for s in out_segs if s["src_in_s"] >= rm["e"] - 1e-6]
        if before:
            before[-1]["removed_after"].append({"id": rm["id"], "reason": rm["reason"], "dur_s": rm["dur_s"], "text": rm["text"]})
        if after:
            after[0]["removed_before"].append({"id": rm["id"], "reason": rm["reason"], "dur_s": rm["dur_s"], "text": rm["text"]})

    def src_to_rec(t: float) -> int:
        for s in out_segs:
            if s["src_in_s"] <= t < s["src_out_s"]:
                return s["rec_in_f"] + math.floor((sec(t) - frame_time(s["src_in_f"], fps)) * fps)
            if t < s["src_in_s"]:
                return s["rec_in_f"]
        return rec

    lines_by_id = {ln["id"]: ln for ln in lines}
    judgment = []
    for n, j in enumerate(draft["judgment"], 1):
        rng = build_cuts.ref_to_words(j["ref"], lines_by_id)
        t = words[rng[0]]["s"]
        judgment.append({"n": n, "ref": j["ref"], "note": j["note"], "rec_f": src_to_rec(t)})
    for s in out_segs:
        if s["dur_f"] < 0.5 * float(fps):
            judgment.append({"n": len(judgment) + 1, "ref": f"{s['id']}", "rec_f": s["rec_in_f"],
                             "note": f"short segment {s['dur_f'] / float(fps):.2f} s: \"{s['text']}\" (keep, extend or cut?)"})

    total_f = rec
    raw_f = math.floor(sec(dur) * fps)
    stats = {"raw_s": round(dur, 3), "cut_s": round(float(frame_time(total_f, fps)), 3),
             "removed_pct": round(100 * (1 - total_f / raw_f), 1) if raw_f else 0.0,
             "segments": len(out_segs), "cuts": max(0, len(out_segs) - 1),
             "removals": sum(1 for r in removals if not r["restored"]),
             "restored_micro": sum(1 for r in removals if r["restored"])}
    cuts = {"version": v, "job": job["job"], "fps": rate_str(fps), "source_file": job["raw_file"],
            "source_sha256": job["raw_sha256"], "frames": "SOURCE frames at fps; out is exclusive",
            "stats": stats, "segments": out_segs, "removals": removals, "judgment": judgment,
            "total_frames": total_f}
    save_json(ed / f"cuts_v{v}.json", cuts)
    md = review_md(cuts, words, lines, fps)
    (ed / f"cuts_v{v}.md").write_text(md, encoding="utf-8", newline="\n")
    job["stage"] = "cut_review"
    job.setdefault("versions", {})["cuts"] = v
    save_job(jd, job)
    print(summary(cuts, fps))
    print(f"review sheet: {(ed / f'cuts_v{v}.md').as_posix()}")
    return cuts


def summary(c: dict, fps: Fraction) -> str:
    st = c["stats"]
    out = [f"cut v{c['version']}: {fmt_s(st['raw_s'])} -> {fmt_s(st['cut_s'])} "
           f"(-{st['removed_pct']}%), {st['cuts']} cuts, {st['removals']} removals, fps {c['fps']}"]
    if c["judgment"]:
        out.append("Judgment calls:")
        for j in c["judgment"]:
            out.append(f"  {j['n']}. [{j['ref']} @ {fmt_tc(j['rec_f'], fps, 3600 * round(fps))}] {j['note']}")
    longs = [r for r in c["removals"] if not r["restored"] and r["dur_s"] > LONG_REMOVAL_S]
    if longs:
        out.append(f"Removals > {LONG_REMOVAL_S:.0f} s:")
        for r in longs:
            txt = (r["text"][:90] + "...") if len(r["text"]) > 90 else r["text"]
            out.append(f"  {r['id']} [{r['reason']}] {r['dur_s']:.1f} s" + (f": \"{txt}\"" if txt else ""))
    return "\n".join(out)


def review_md(c: dict, words: list, lines: list, fps: Fraction) -> str:
    kept = set()
    for s in c["segments"]:
        kept.update(range(s["w0"], s["w1"] + 1))
    rm_of = {}
    air_after_word = {}
    for r in c["removals"]:
        if r["restored"]:
            continue
        if r["w0"] is None:
            k = max((w["i"] for w in words if w["e"] <= r["s"] + 1e-3), default=-1)
            air_after_word.setdefault(k, []).append(r)
        else:
            for i in range(r["w0"], r["w1"] + 1):
                rm_of[i] = r
    body = []
    for r in air_after_word.get(-1, []):
        body.append(f"[{r['reason']} {r['id']}]")
    for ln in lines:
        parts, i = [], ln["w0"]
        while i <= ln["w1"]:
            if i in kept or i not in rm_of:
                parts.append(words[i]["w"])
                i += 1
            else:
                r = rm_of[i]
                j = i
                while j + 1 <= ln["w1"] and rm_of.get(j + 1) is r:
                    j += 1
                parts.append("~~" + " ".join(words[x]["w"] for x in range(i, j + 1)) + f"~~ `[{r['reason']} {r['id']}]`")
                i = j + 1
            for r in air_after_word.get(i - 1, []):
                parts.append(f"`[{r['reason']} {r['id']}]`")
        body.append(f"**{ln['id']}** " + " ".join(parts))
    head = [f"# {c['job']}: cut v{c['version']}", "", "```", summary(c, fps), "```", "",
            "Reply with e.g. \"restore R4, R9; cut L12; tighter overall\".", "", "## Script as it will play", ""]
    return "\n".join(head) + "\n\n".join(body) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--version", type=int)
    ap.add_argument("--fps", help="override frame rate, e.g. 30 or 30000/1001")
    ap.add_argument("--merge-frames", type=int, default=8)
    a = ap.parse_args()
    run(job_dir(a.job), a.version, parse_rate(a.fps) if a.fps else None, a.merge_frames)


if __name__ == "__main__":
    main()
