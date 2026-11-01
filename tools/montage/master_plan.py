"""Turn a hand-written shot list into plan/master_vN.json, validate every range, and draw the storyboard.

  python tools/montage/master_plan.py <job> --shots plan/shots_v1.json [--version 1] [--no-sheet]

shots_vN.json:
  {"timeline": "...", "duration_frames": 1848, "picture_end": 1804, "exports_dir": "...", "mezzanine_stem": "...",
   "chapters": [{"name", "start"}], "shots": [{"clip": "C0569", "src_s": 1.0, "rec_in": 0, "rec_out": 141, "beat": "16.1",
   "why": "...", "intermediate": {"path": "...", "src0": <orig frame of the intermediate's first frame>}?}],
   "v2": [...], "a1": [...], "a2": [...]}
Checks per shot (from catalog/analysis.json + catalog/motion/<clip>.json, proxies only):
  - inside the clip's stable window (after the opening settle, >= 2 s before the end);
  - camera wobble over the exact range (px/frame @4K): wobbly if >= 0.8 for >= 12 consecutive frames or any frame
    >= 2.0 (a stabilised intermediate is exempt, reported as source wobble);
  - no repeated clip setup (same clip twice) unless "allow_repeat";
  - cuts land on grid frames (music/grid.json bars/beats); chapters start on a downbeat.
Writes plan/master_vN.json (frames, exclusive outs), plan/validation_vN.json and plan/storyboard.jpg
(per shot: first/middle/last proxy frames, number, capture date + time, record time + bar.beat).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, load_json, save_json  # noqa: E402

FPS = Fraction(24000, 1001)
WOB = 0.8          # px/frame @4K (smoothed high-frequency camera motion)
WOB_RUN = 12       # a range is wobbly if wob >= WOB for >= 12 consecutive frames (0.5 s) ...
WOB_SPIKE = 2.0    # ... or any frame >= 2.0


def wobbly(w) -> str | None:
    run = best = 0
    for x in w:
        run = run + 1 if x >= WOB else 0
        best = max(best, run)
    if best >= WOB_RUN:
        return f"wobble >= {WOB} for {best} frames"
    if len(w) and max(w) >= WOB_SPIKE:
        return f"wobble spike {max(w):.2f}"
    return None


def frame_at(path: str, f: int, w: int = 480, h: int = 270):
    import numpy as np
    ss = f * 1001 / 24000 - 0.002
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, ss):.4f}", "-i", path, "-frames:v", "1",
                        "-vf", f"scale={w}:{h}:flags=area,format=bgr24", "-f", "rawvideo", "-"], capture_output=True)
    a = np.frombuffer(r.stdout, np.uint8)
    return a[: w * h * 3].reshape(h, w, 3) if len(a) >= w * h * 3 else np.zeros((h, w, 3), np.uint8)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--shots", required=True)
    ap.add_argument("--version", type=int, default=1)
    ap.add_argument("--no-sheet", action="store_true")
    a = ap.parse_args()
    ensure_venv()
    import numpy as np
    jd = job_path(a.job)
    sp = load_json(jd / a.shots)
    an = load_json(jd / "catalog" / "analysis.json")["clips"]
    pool = load_json(jd / "resolve" / "pool.json")
    grid = load_json(jd / "music" / "grid.json")
    bar_f = {b["frame"]: b["bar"] for b in grid["bars"]}
    beat_f = {b["frame"]: f"{b['bar']}.{b['beat']}" for b in grid["beats"]}
    cp_p = jd / "music" / "cutpoints.json"
    if cp_p.exists():     # refined attacks (onset_cuts.py): the valid cut points, labelled with class and prominence
        beat_f = {}
        for h in load_json(cp_p):
            beat_f[h["frame"]] = f"{h['cls']} bar {h['bar']} p{h['prom']}"
    bj = jd / "music" / "beats.json"
    if bj.exists():       # quarter-note beats (4/4) snapped to attacks: valid cut points too
        for b in load_json(bj)["beats"]:
            beat_f.setdefault(b["frame"], f"beat {b['bar']}.{b['beat']}" + (" (attack)" if b["attack"] else ""))
    hits_p = jd / "music" / "hits.json"
    if hits_p.exists() and not cp_p.exists():   # audible hits (loudness jump >= 1 dB): valid cut points, labelled with their strength
        for h in load_json(hits_p):
            if h["jump_db"] >= 1.0 and 0.05 < h["t"]:
                f = int(round(Fraction(str(h["t"])) * FPS))
                beat_f[f] = f"hit {h['jump_db']}dB" + (f" (bar {bar_f[f]})" if f in bar_f else "")
    shots = sp["shots"]
    v1, val, seen, used = [], [], {}, []
    prev_out = 0
    for n, s in enumerate(shots, 1):
        c = an[s["clip"]]
        mot = load_json(jd / "catalog" / "motion" / f"{s['clip']}.json")
        L = s["rec_out"] - s["rec_in"]
        src_in = int(round(Fraction(str(s["src_s"])) * FPS))
        src_out = src_in + L
        w = np.array(mot["wob"][src_in:src_out])
        st = c["stable"]
        issues = []
        if s["rec_in"] != prev_out:
            issues.append(f"gap/overlap: rec_in {s['rec_in']} != previous out {prev_out}")
        prev_out = s["rec_out"]
        if s["rec_in"] not in beat_f and s["rec_in"] != 0:
            issues.append(f"cut at {s['rec_in']} not on a beat or hit")
        inter = s.get("intermediate")
        if st and (src_in < st["f0"] or src_out > st["f1"]) and not inter:
            issues.append(f"outside stable window {[st['f0'], st['f1']]}")
        if not st and (src_in < round(float(FPS)) or src_out > c["frames"] - round(2 * float(FPS))) and not inter:
            issues.append("handheld clip: inside its first 1 s or last 2 s")
        if src_out > c["frames"] - round(2 * float(FPS)):
            issues.append("inside the last 2 s")
        wb = wobbly(list(w)) if w.size else None
        if wb and not inter:
            issues.append(wb)
        prev = [(m, r) for m, (c, r) in enumerate(used, 1) if c == s["clip"]]
        for m, (a0, a1) in prev:
            if n - m < 4:
                issues.append(f"same clip as shot {m} only {n - m} shots earlier (near-duplicate)")
            if src_in < a1 and a0 < src_out:
                issues.append(f"source range overlaps shot {m}")
        used.append((s["clip"], (src_in, src_out)))
        media = Path(inter["path"]).name if inter else f"{s['clip']}.MP4"
        si, so = (src_in - inter["src0"], src_out - inter["src0"]) if inter else (src_in, src_out)
        v1.append({"n": n, "clip": s["clip"], "media": media, "src_in": si, "src_out": so, "orig_src_in": src_in,
                   "orig_src_out": src_out, "rec_in": s["rec_in"], "rec_out": s["rec_out"], "chapter": s.get("chapter"),
                   "cut": beat_f.get(s["rec_in"]), "why": s.get("why", ""), "intermediate": bool(inter)})
        val.append({"n": n, "clip": s["clip"], "src_s": [round(src_in / float(FPS), 3), round(src_out / float(FPS), 3)],
                    "rec": [s["rec_in"], s["rec_out"]], "dur_s": round(L / float(FPS), 2), "cut": beat_f.get(s["rec_in"]),
                    "wob_max": round(float(w.max()), 2) if w.size else None, "wob_p95": round(float(np.percentile(w, 95)), 2) if w.size else None,
                    "stable": st and [st["t0"], st["t1"]], "issues": issues})
    if prev_out != sp["picture_end"]:
        val.append({"n": "end", "issues": [f"picture ends at {prev_out}, plan says {sp['picture_end']}"]})
    hit_bars = {f for f, lab in beat_f.items() if "bar" in str(lab)}
    for ch in sp.get("chapters", []):
        if ch["start"] != 0 and "downbeat" not in str(beat_f.get(ch["start"], "")) and ch["start"] not in hit_bars                 and not any(abs(ch["start"] - b) <= 2 for b in bar_f):
            val.append({"n": f"chapter {ch['name']}", "issues": [f"starts at {ch['start']}, not a downbeat"]})
    markers = [{"frame": ch["start"], "color": "Blue", "name": f"Ch{i}: {ch['name']}", "note": ch.get("note", "")}
               for i, ch in enumerate(sp.get("chapters", []), 1)]
    markers += [{"frame": it["rec_in"], "color": "Green", "name": "VO caption", "note": "caption overlay (V2)"} for it in sp.get("v2", [])]
    markers += [{"frame": x["rec_in"], "color": "Red", "name": f"shot {x['n']} stabilised", "note": "vidstab DNxHR HQX intermediate"}
                for x in v1 if x["intermediate"]]
    plan = {"version": a.version, "timeline": sp["timeline"], "fps": "24000/1001", "width": 3840, "height": 2160,
            "duration_frames": sp["duration_frames"], "picture_end": sp["picture_end"], "v1": v1, "v2": sp.get("v2", []),
            "a1": sp.get("a1", []), "a2": sp.get("a2", []), "markers": markers, "chapters": sp.get("chapters", []),
            "track_names": {"video": {"1": "Shots", "2": "VO caption"}, "audio": {"1": "Music", "2": "VO"}},
            "exports_dir": sp["exports_dir"], "mezzanine_stem": sp["mezzanine_stem"],
            "intermediates": [s["intermediate"] | {"clip": s["clip"]} for s in shots if s.get("intermediate")]}
    save_json(jd / "plan" / f"master_v{a.version}.json", plan)
    save_json(jd / "plan" / f"validation_v{a.version}.json", val)
    bad = [x for x in val if x["issues"]]
    for x in val:
        if isinstance(x["n"], int):
            print(f"{x['n']:>2} {x['clip']} src {x['src_s'][0]:7.2f}-{x['src_s'][1]:7.2f} rec {x['rec'][0]:4d}-{x['rec'][1]:4d} "
                  f"{x['dur_s']:5.2f}s cut {str(x['cut']):>18} wob max {x['wob_max']} p95 {x['wob_p95']} {'!! ' + '; '.join(x['issues']) if x['issues'] else ''}")
        else:
            print(x)
    print(json.dumps({"shots": len(v1), "issues": len(bad)}))
    if a.no_sheet:
        return
    import cv2
    tiles = []
    for x in v1:
        c = an[x["clip"]]
        px = c["proxy"]
        fr = [x["orig_src_in"], (x["orig_src_in"] + x["orig_src_out"]) // 2, x["orig_src_out"] - 1]
        ims = [frame_at(px, f, 320, 180) for f in fr]
        strip = np.hstack([np.hstack([im, np.zeros((180, 2, 3), np.uint8)]) for im in ims])
        lab = np.full((44, strip.shape[1], 3), 20, np.uint8)
        cr = c["created"]
        t = x["rec_in"] / float(FPS)
        cv2.putText(lab, f"#{x['n']} {x['clip']}  {cr['date']} {cr['weekday'][:3]} {cr['time'][:5]}", (6, 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(lab, f"t {t:5.2f}s (bar {x['cut']})  {(x['rec_out'] - x['rec_in']) / float(FPS):.2f}s"
                    + ("  STAB" if x["intermediate"] else ""), (6, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 220, 255), 1, cv2.LINE_AA)
        tiles.append(np.vstack([lab, strip]))
    cols = 3
    rows = [tiles[i:i + cols] for i in range(0, len(tiles), cols)]
    Wt = tiles[0].shape[1]
    sheet = np.vstack([np.hstack(r + [np.zeros_like(tiles[0])] * (cols - len(r))) if True else None for r in rows])
    cv2.imwrite(str(jd / "plan" / "storyboard.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    print(f"storyboard: {(jd / 'plan' / 'storyboard.jpg').as_posix()} ({sheet.shape[1]}x{sheet.shape[0]})")


if __name__ == "__main__":
    main()
