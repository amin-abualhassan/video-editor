"""Cut points from the music's real attacks: onset-envelope peaks (prominence), refined to the attack at 48 kHz,
classified against the bar grid, converted to frames so the new shot is on screen when the note sounds.

  python tools/montage/onset_cuts.py <job> --bar 2.92627 --t0 0.010 [--first-bar 16] [--min-prom 0.5]
  python tools/montage/onset_cuts.py <job> --audit plan/master_vN.json      # cuts vs attacks

Detection: librosa onset_strength (hop 128 @ 22.05 kHz, lag 1, max_size 3) on the section mix, normalised by its 99th
percentile; peaks with scipy find_peaks (prominence >= --min-prom, >= 0.2 s apart). Each peak is refined on the 48 kHz
signal: steepest rise of a 2 ms-hop, 4 ms RMS envelope within [peak - 80 ms, peak + 15 ms], walked back to where the
rise starts. Class: "downbeat" if within 1/16 bar of a bar line, "pickup" if 0.4-0.7 s before the next bar line,
else "other". Frame = floor(attack * fps): the cut lands on the frame that is on screen when the attack sounds
(video at most one frame early, never late).
-> music/cutpoints.json [{t, frame, prom, cls, bar}]
Audit: for every V1 cut, the nearest attack and its distance in frames; every attack with prominence >= 1.0 that has no
cut within 1 frame (the misses). -> qa/cut_audit_vN.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, load_json, save_json  # noqa: E402

FPS = Fraction(24000, 1001)


def detect(jd: Path, P: float, T0: float, first_bar: int, min_prom: float) -> list[dict]:
    import librosa
    import numpy as np
    import soundfile as sf
    from scipy.signal import find_peaks
    sr, hop = 22050, 128
    y, _ = librosa.load(str(jd / "music" / "section.wav"), sr=sr, mono=True)
    e = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, lag=1, max_size=3)
    e = e / np.percentile(e, 99)
    pk, pr = find_peaks(e, prominence=min_prom, distance=int(0.2 * sr / hop))
    y48, sr48 = sf.read(str(jd / "music" / "section.wav"), always_2d=True)
    m48 = y48.mean(1)
    h2, w4 = int(0.002 * sr48), int(0.004 * sr48)
    rms = np.sqrt(np.convolve(m48 ** 2, np.ones(w4) / w4, mode="same"))[::h2]
    d = np.diff(rms, prepend=rms[0])
    out = []
    for i, p in zip(pk, pr["prominences"]):
        tp = i * hop / sr
        a, b = max(1, int((tp - 0.080) / 0.002)), min(len(d) - 1, int((tp + 0.015) / 0.002))
        j = a + int(np.argmax(d[a:b])) if b > a else int(tp / 0.002)
        while j > a and d[j - 1] > 0.25 * d[j]:
            j -= 1
        ta = round(j * 0.002, 4)
        k = round((ta - T0) / P)
        off = ta - (T0 + k * P)
        nxt = T0 + math.ceil((ta - T0) / P + 1e-9) * P
        cls = "downbeat" if abs(off) <= P / 16 else ("pickup" if 0.40 <= nxt - ta <= 0.70 else "other")
        out.append({"t": ta, "peak_t": round(tp, 4), "frame": int(math.floor(Fraction(str(ta)) * FPS)), "prom": round(float(p), 2),
                    "cls": cls, "bar": first_bar + k if cls == "downbeat" else first_bar + int((ta - T0) // P)})
    return out


def beats(jd: Path, first_bar: int, last_frame: int, win: float = 0.050) -> dict:
    """Quarter-note beats (4/4) from the downbeat attacks: least-squares bar line through the clear downbeats, quarter
    grid, each beat snapped to a detected attack within +-win s (else the grid time). Cross-checked with beat_this."""
    import numpy as np
    cps = load_json(jd / "music" / "cutpoints.json")
    db = [c for c in cps if c["cls"] == "downbeat" and c["prom"] >= 1.0]
    K = np.array([c["bar"] for c in db], float)
    T = np.array([c["t"] for c in db])
    A = np.vstack([K - first_bar, np.ones_like(K)]).T
    (P, T0), *_ = np.linalg.lstsq(A, T, rcond=None)
    resid = T - (T0 + (K - first_bar) * P)
    fine = detect(jd, P, T0, first_bar, 0.12)            # every audible attack, small prominence
    bt = load_json(jd / "music" / "beatmap.json").get("beat_this", {}).get("raw", {}).get("beats", [])
    out, k = [], 0
    while True:
        g = T0 + k * P / 4
        f = int(math.floor(Fraction(str(round(g, 4))) * FPS))
        if f >= last_frame:
            break
        near = [c for c in fine if abs(c["t"] - g) <= win]
        best = max(near, key=lambda c: c["prom"]) if near else None
        t = best["t"] if best else round(g, 4)
        nb = min(bt, key=lambda x: abs(x - t)) if bt else None
        out.append({"k": k, "bar": first_bar + k // 4, "beat": k % 4 + 1, "t": round(t, 4), "grid_t": round(g, 4),
                    "frame": int(math.floor(Fraction(str(round(t, 4))) * FPS)), "attack": bool(best),
                    "prom": best["prom"] if best else 0.0, "beat_this_ms": round((nb - t) * 1000) if nb is not None and abs(nb - t) < 0.2 else None})
        k += 1
    res = {"bar_s": round(float(P), 5), "t0": round(float(T0), 4), "downbeat_resid_ms": [round(float(r) * 1000) for r in resid],
           "beats": out, "with_attack": sum(b["attack"] for b in out), "n": len(out),
           "beat_this_agree_within_40ms": sum(1 for b in out if b["beat_this_ms"] is not None and abs(b["beat_this_ms"]) <= 40),
           "beat_this_matched": sum(1 for b in out if b["beat_this_ms"] is not None)}
    save_json(jd / "music" / "beats.json", res)
    return res


def audit(jd: Path, plan_p: Path, cps: list[dict]) -> dict:
    plan = load_json(plan_p)
    cuts = [it["rec_in"] for it in plan["v1"][1:]]
    bj = jd / "music" / "beats.json"
    beat_frames = {b["frame"]: f"{b['bar']}.{b['beat']}" for b in load_json(bj)["beats"]} if bj.exists() else {}
    rows = []
    for c in cuts:
        nb = min(cps, key=lambda x: abs(x["frame"] - c))
        on_attack = abs(c - nb["frame"]) <= 1
        rows.append({"cut": c, "on": "attack" if on_attack else ("beat " + beat_frames[c] if c in beat_frames else "NONE"),
                     "attack_t": nb["t"], "attack_frame": nb["frame"], "delta_frames": c - nb["frame"], "prom": nb["prom"], "cls": nb["cls"]})
    pend = plan.get("picture_end", 10 ** 9)
    misses = [x for x in cps if x["prom"] >= 1.0 and x["frame"] < pend and x["t"] > 0.1 and all(abs(x["frame"] - c) > 1 for c in cuts)]
    return {"cuts": rows, "off_attack": [r for r in rows if r["on"] == "NONE"], "misses_prom_ge_1": misses,
            "on_attack": sum(1 for r in rows if r["on"] == "attack"), "on_beat_grid": sum(1 for r in rows if r["on"].startswith("beat"))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--bar", type=float, default=2.92627)
    ap.add_argument("--t0", type=float, default=0.010)
    ap.add_argument("--first-bar", type=int, default=16)
    ap.add_argument("--min-prom", type=float, default=0.5)
    ap.add_argument("--audit")
    ap.add_argument("--beats", action="store_true", help="write music/beats.json (quarter-note grid snapped to attacks)")
    ap.add_argument("--last-frame", type=int, default=1804)
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    cp_path = jd / "music" / "cutpoints.json"
    if a.beats:
        r = beats(jd, a.first_bar, a.last_frame)
        print(json.dumps({k: r[k] for k in ("bar_s", "t0", "downbeat_resid_ms", "n", "with_attack", "beat_this_matched",
                                            "beat_this_agree_within_40ms")}))
        return
    if a.audit:
        cps = load_json(cp_path)
        res = audit(jd, jd / a.audit, cps)
        v = Path(a.audit).stem.split("_v")[-1]
        save_json(jd / "qa" / f"cut_audit_v{v}.json", res)
        print(json.dumps({"cuts": len(res["cuts"]), "on_attack": res["on_attack"], "on_beat_grid": res["on_beat_grid"],
                          "off_beat_and_attack": res["off_attack"],
                          "misses": [(m["t"], m["prom"], m["cls"]) for m in res["misses_prom_ge_1"]]}))
        return
    cps = detect(jd, a.bar, a.t0, a.first_bar, a.min_prom)
    save_json(cp_path, cps)
    for c in cps:
        if c["prom"] >= 0.5:
            print(f"{c['t']:7.3f}s f{c['frame']:5d} prom {c['prom']:4.2f} {c['cls']:8s} bar {c['bar']}")


if __name__ == "__main__":
    main()
