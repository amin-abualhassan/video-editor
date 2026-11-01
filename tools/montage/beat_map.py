"""Beat map of a music section: meter test per stem, beat_this beats, per-position salience, and plots to inspect.

  python tools/montage/beat_map.py <job> --bar 2.92627 --t0 0.010 [--stems music/stems/htdemucs/section]
         [--cuts plan/master_v2.json] [--bars-per-panel 4]

  --bar   bar length (s); --t0 section time of the first bar's downbeat (bar 1 of the map)
Outputs (music/):
  beatmap.json       per stem: fold profile (48 bins/bar) + accent per eighth position; beat_this beats/downbeats
                     (section time); per eighth-grid point: time, frame, salience z-scores per stem, combined score
  beatmap_NN.png     per panel of N bars: onset envelopes (mix, drums, bass, other, low band) with the bar/quarter/eighth
                     grid, beat_this beats (triangles) and the current cuts (red), for visual inspection
Salience of a grid point = max of the stem's onset envelope within +-30 ms, as a z-score against the envelope's
running median/MAD over the surrounding 2 s (so quiet passages count too).
"""
from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, load_json, save_json  # noqa: E402

SR = 22050
HOP = 128
FPS = Fraction(24000, 1001)


def env_of(y):
    import librosa
    import numpy as np
    e = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP, lag=1, max_size=3)
    return e / (np.percentile(e, 99) + 1e-9)


def zscore_local(e, win_s=2.0):
    import numpy as np
    from scipy.ndimage import median_filter
    w = int(win_s * SR / HOP) | 1
    med = median_filter(e, size=w, mode="nearest")
    mad = median_filter(np.abs(e - med), size=w, mode="nearest") + 1e-3
    return (e - med) / mad


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--bar", type=float, required=True)
    ap.add_argument("--t0", type=float, required=True)
    ap.add_argument("--stems", default="music/stems/htdemucs/section")
    ap.add_argument("--cuts")
    ap.add_argument("--bars-per-panel", type=int, default=4)
    ap.add_argument("--first-bar", type=int, default=16, help="bar number of the downbeat at --t0 (labels only)")
    a = ap.parse_args()
    ensure_venv()
    import librosa
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    jd = job_path(a.job)
    mix, _ = librosa.load(str(jd / "music" / "section.wav"), sr=SR, mono=True)
    sd = jd / a.stems
    stems = {"mix": mix}
    for s in ("drums", "bass", "other", "vocals"):
        p = sd / f"{s}.wav"
        if p.exists():
            stems[s] = librosa.load(str(p), sr=SR, mono=True)[0]
    # low band of the mix (< 180 Hz)
    S = np.abs(librosa.stft(mix, n_fft=2048, hop_length=HOP))
    fq = librosa.fft_frequencies(sr=SR, n_fft=2048)
    lf = np.log1p(100 * S[fq < 180])
    low = np.maximum(0, np.diff(lf, axis=1, prepend=lf[:, :1])).sum(0)
    envs = {k: env_of(v) for k, v in stems.items()}
    envs["low"] = low / (np.percentile(low, 99) + 1e-9)
    n = min(len(e) for e in envs.values())
    envs = {k: v[:n] for k, v in envs.items()}
    t = np.arange(n) * HOP / SR
    dur = len(mix) / SR
    levels = {k: round(float(20 * np.log10(np.sqrt(np.mean(v ** 2)) + 1e-9)), 1) for k, v in stems.items()}
    # beat_this on the section
    bt = {}
    try:
        import torch
        from beat_this.inference import File2Beats
        for dbn in (False, True):
            try:
                f2b = File2Beats(checkpoint_path="final0", device="cuda" if torch.cuda.is_available() else "cpu", dbn=dbn)
                b, d = f2b(str(jd / "music" / "section.wav"))
                bt["dbn" if dbn else "raw"] = {"beats": [round(float(x), 3) for x in b], "downbeats": [round(float(x), 3) for x in d]}
            except Exception as e:  # noqa: BLE001
                bt["dbn" if dbn else "raw"] = {"error": str(e)[:200]}
    except Exception as e:  # noqa: BLE001
        bt["error"] = str(e)[:200]
    # fold profiles (48 bins per bar), per stem, accent at eighth positions vs the bin median
    P, T0 = a.bar, a.t0
    folds, eighth_acc = {}, {}
    m = (t >= T0) & (t < dur - 8)
    for k, e in envs.items():
        pos = (((t[m] - T0) % P) / P * 48).astype(int) % 48
        prof = np.bincount(pos, weights=e[m], minlength=48) / np.maximum(np.bincount(pos, minlength=48), 1)
        folds[k] = [round(float(x), 3) for x in prof / (np.median(prof) + 1e-9)]
        eighth_acc[k] = [round(float(max(prof[(6 * j - 1) % 48], prof[6 * j], prof[(6 * j + 1) % 48]) / (np.median(prof) + 1e-9)), 2)
                         for j in range(8)]
    # per eighth-grid point salience
    zs = {k: zscore_local(e) for k, e in envs.items()}
    w = int(0.030 * SR / HOP)
    pts = []
    k8 = 0
    while T0 + k8 * P / 8 < dur - 0.05:
        tp = T0 + k8 * P / 8
        i = int(round(tp * SR / HOP))
        row = {"k": k8, "bar": a.first_bar + k8 // 8, "e8": k8 % 8 + 1, "t": round(tp, 4),
               "frame": int(round(Fraction(str(round(tp, 4))) * FPS))}
        for k, z in zs.items():
            seg = z[max(0, i - w): i + w + 1]
            row[k] = round(float(seg.max()), 2) if len(seg) else 0.0
        pts.append(row)
        k8 += 1
    # combined score: best stem z, emphasising rhythmic stems
    for r in pts:
        r["score"] = round(max(r.get("mix", 0), r.get("drums", 0), r.get("bass", 0), r.get("low", 0), 0.8 * r.get("other", 0)), 2)
    out = {"bar_s": P, "t0": T0, "levels_db": levels, "beat_this": bt, "fold48": folds, "eighth_accent": eighth_acc, "grid8": pts}
    save_json(jd / "music" / "beatmap.json", out)
    # plots
    cuts = []
    if a.cuts:
        pl = load_json(jd / a.cuts)
        cuts = [it["rec_in"] / float(FPS) for it in pl["v1"][1:]]
    bpp = a.bars_per_panel
    nb = int((dur - T0) / P) + 1
    for pi, b0 in enumerate(range(0, nb, bpp)):
        ta, tb = T0 + b0 * P - 0.15, T0 + (b0 + bpp) * P + 0.05
        sel = (t >= ta) & (t <= tb)
        if not sel.any():
            continue
        keys = [k for k in ("mix", "drums", "bass", "other", "low") if k in envs]
        fig, axs = plt.subplots(len(keys), 1, figsize=(22, 2.0 * len(keys)), sharex=True)
        for ax, k in zip(axs, keys):
            ax.plot(t[sel], envs[k][sel], lw=0.7, color="black")
            ax.set_ylabel(k, rotation=0, labelpad=25)
            ax.set_ylim(0, max(1.0, float(envs[k][sel].max()) * 1.05))
            for j in range(bpp * 8 + 1):
                x = T0 + b0 * P + j * P / 8
                if x > tb:
                    break
                ax.axvline(x, color="tab:blue" if j % 8 == 0 else ("tab:green" if j % 2 == 0 else "0.8"),
                           lw=1.6 if j % 8 == 0 else (0.9 if j % 2 == 0 else 0.5), ls="-" if j % 2 == 0 else ":")
            for c in cuts:
                if ta <= c <= tb:
                    ax.axvline(c, color="red", lw=1.4)
            if "raw" in bt and "beats" in bt["raw"]:
                bb = [x for x in bt["raw"]["beats"] if ta <= x <= tb]
                ax.plot(bb, [ax.get_ylim()[1] * 0.92] * len(bb), "v", color="tab:orange", ms=5)
        axs[0].set_title(f"bars {a.first_bar + b0}-{a.first_bar + b0 + bpp - 1}  (blue = downbeat, green = quarter, grey = eighth, "
                         f"red = current cut, orange = beat_this)")
        axs[-1].set_xlabel("section time (s)")
        fig.tight_layout()
        fig.savefig(str(jd / "music" / f"beatmap_{pi + 1:02d}.png"), dpi=60)
        plt.close(fig)
    print(json.dumps({"levels_db": levels, "eighth_accent": eighth_acc,
                      "beat_this": {k: (len(v.get("beats", [])), len(v.get("downbeats", []))) if isinstance(v, dict) else v for k, v in bt.items()}}))


if __name__ == "__main__":
    main()
