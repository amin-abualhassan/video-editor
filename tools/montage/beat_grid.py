"""Exact frame grid for a constant-tempo section: bars (measured attacks where they agree with the fit),
beats and eighths, as timeline frames at an exact rational fps.

  python tools/montage/beat_grid.py <job> --bar 2.92627 --d0 0.1239 --start 46.910 --bars 16-40 \
         [--beats-per-bar 3] [--fps 24000/1001] [--attacks music/attacks.json] [--phrase 4]
Writes music/grid.json: times in section seconds (t=0 at --start in the original song) and frames
(round(t * fps), Fraction arithmetic). Attack refinement: a bar uses its measured attack when it lies within
30 ms of the fitted line, else the fitted time.
"""
from __future__ import annotations
import argparse, json, sys
from fractions import Fraction
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import job_path, save_json, load_json  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job"); ap.add_argument("--bar", type=float, required=True); ap.add_argument("--d0", type=float, required=True)
    ap.add_argument("--start", type=float, required=True); ap.add_argument("--bars", required=True)
    ap.add_argument("--beats-per-bar", type=int, default=3); ap.add_argument("--fps", default="24000/1001")
    ap.add_argument("--attacks"); ap.add_argument("--phrase", type=int, default=4)
    a = ap.parse_args()
    jd = job_path(a.job)
    fps = Fraction(a.fps)
    k0, k1 = [int(x) for x in a.bars.split("-")]
    att = {int(k): v for k, v in load_json(jd / a.attacks).items()} if a.attacks else {}
    fr = lambda t: int((Fraction(t).limit_denominator(10**7) * fps).__round__())  # noqa: E731
    bars, beats, eighths = [], [], []
    for k in range(k0, k1 + 1):
        g = a.d0 + k * a.bar
        m = att.get(k)
        t_orig = m if (m is not None and abs(m - g) <= 0.030) else g
        t = round(t_orig - a.start, 4)
        bars.append({"bar": k, "t": t, "frame": fr(t), "src": "attack" if t_orig != g else "grid",
                     "phrase_start": (k - k0) % a.phrase == 0})
        for j in range(a.beats_per_bar):
            tb = round(t + j * a.bar / a.beats_per_bar, 4)
            beats.append({"bar": k, "beat": j + 1, "t": tb, "frame": fr(tb)})
        for j in range(2 * a.beats_per_bar):
            te = round(t + j * a.bar / (2 * a.beats_per_bar), 4)
            eighths.append({"bar": k, "e": j + 1, "t": te, "frame": fr(te)})
    out = {"fps": a.fps, "bar_s": a.bar, "d0_orig": a.d0, "section_start_orig": a.start, "beats_per_bar": a.beats_per_bar,
           "bars": bars, "beats": beats, "eighths": eighths}
    save_json(jd / "music" / "grid.json", out)
    print(json.dumps({"bars": len(bars), "first": bars[0], "last": bars[-1]}))


if __name__ == "__main__":
    main()
