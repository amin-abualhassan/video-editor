"""Synthesise a starter SFX kit into library/sfx/generated/ (48 kHz stereo WAV, peak -1 dBFS).

Kinds: whoosh (band-passed noise, sweeping centre, swell envelope), riser (noise + rising
tone), impact (low sine thump + noise burst), tick, glitch, and wind (ambience bed).
Deterministic (fixed seeds). Skips files that already exist unless --force.

Usage:
  python tools/montage/sfx_kit.py [--force]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import LIBRARY, ensure_venv  # noqa: E402

SR = 48000


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    ensure_venv()
    import numpy as np
    import soundfile as sf
    from scipy import signal

    out = LIBRARY / "sfx" / "generated"
    out.mkdir(parents=True, exist_ok=True)

    def t(d):
        return np.arange(int(d * SR)) / SR

    def norm(x, peak_db=-1.0):
        x = x / (np.max(np.abs(x)) + 1e-9)
        return x * 10 ** (peak_db / 20)

    def stereo(x, width=0.3, seed=0):
        rng = np.random.default_rng(seed)
        d = int(0.004 * SR)
        r = np.concatenate([np.zeros(d), x[:-d]]) * (1 - width) + x * width
        return np.stack([x, r * (0.98 + 0.02 * rng.random())], axis=1)

    def sweep_bp(noise, f0, f1, q=2.0, blocks=64):
        n = len(noise)
        y = np.zeros(n)
        edges = np.linspace(0, n, blocks + 1).astype(int)
        zi = None
        for k in range(blocks):
            fc = f0 * (f1 / f0) ** (k / (blocks - 1))
            lo, hi = fc / (1 + 1 / q), min(fc * (1 + 1 / q), SR / 2 - 100)
            b, a_ = signal.butter(2, [lo, hi], btype="band", fs=SR)
            if zi is None:
                zi = signal.lfilter_zi(b, a_) * 0
            y[edges[k]:edges[k + 1]], zi = signal.lfilter(b, a_, noise[edges[k]:edges[k + 1]], zi=zi)
        return y

    def whoosh(d, f0, f1, seed):
        rng = np.random.default_rng(seed)
        x = sweep_bp(rng.standard_normal(int(d * SR)), f0, f1)
        tt = t(d)
        env = np.sin(np.pi * np.clip(tt / d, 0, 1)) ** 2.2
        return stereo(norm(x * env), seed=seed)

    def riser(d, seed):
        rng = np.random.default_rng(seed)
        tt = t(d)
        noise = sweep_bp(rng.standard_normal(len(tt)), 300, 8000, q=1.5)
        f = 120 * (8 ** (tt / d))
        tone = np.sin(2 * np.pi * np.cumsum(f) / SR) * 0.5 + np.sin(4 * np.pi * np.cumsum(f) / SR) * 0.2
        env = (tt / d) ** 2.5
        return stereo(norm((noise * 0.8 + tone) * env), seed=seed)

    def impact(d, f, seed):
        rng = np.random.default_rng(seed)
        tt = t(d)
        pitch = f * (1 + 1.5 * np.exp(-tt * 30))
        thump = np.sin(2 * np.pi * np.cumsum(pitch) / SR) * np.exp(-tt * 6)
        b, a_ = signal.butter(2, 3000, fs=SR)
        burst = signal.lfilter(b, a_, rng.standard_normal(len(tt))) * np.exp(-tt * 25) * 0.6
        return stereo(norm(np.tanh(1.6 * (thump + burst))), width=0.1, seed=seed)

    def tick(seed):
        rng = np.random.default_rng(seed)
        tt = t(0.06)
        x = rng.standard_normal(len(tt)) * np.exp(-tt * 180) + np.sin(2 * np.pi * 2400 * tt) * np.exp(-tt * 120)
        return stereo(norm(x), width=0.0, seed=seed)

    def glitch(seed):
        rng = np.random.default_rng(seed)
        parts = []
        for _ in range(7):
            d = rng.uniform(0.012, 0.05)
            tt = t(d)
            kind = rng.integers(3)
            if kind == 0:
                seg = np.sign(np.sin(2 * np.pi * rng.uniform(200, 3000) * tt))
            elif kind == 1:
                seg = rng.standard_normal(len(tt))
            else:
                seg = np.round(np.sin(2 * np.pi * rng.uniform(80, 600) * tt) * 3) / 3
            parts += [seg * rng.uniform(0.4, 1.0), np.zeros(int(rng.uniform(0, 0.02) * SR))]
        return stereo(norm(np.concatenate(parts)), width=0.2, seed=seed)

    def wind(d, seed):
        rng = np.random.default_rng(seed)
        n = int(d * SR)
        b, a_ = signal.butter(2, [150, 900], btype="band", fs=SR)
        x = signal.lfilter(b, a_, rng.standard_normal(n))
        lfo = 0.6 + 0.4 * np.sin(2 * np.pi * 0.13 * t(d)) * np.sin(2 * np.pi * 0.05 * t(d) + 1)
        fade = np.minimum(1, np.minimum(t(d) / 1.5, (d - t(d)) / 1.5))
        return stereo(norm(x * lfo * fade, -3), width=0.6, seed=seed)

    kit = {
        "whoosh-fast-1": lambda: whoosh(0.45, 400, 6000, 1),
        "whoosh-fast-2": lambda: whoosh(0.35, 6000, 500, 2),
        "whoosh-long-1": lambda: whoosh(0.9, 250, 5000, 3),
        "riser-2s": lambda: riser(2.0, 4),
        "riser-4s": lambda: riser(4.0, 5),
        "impact-low-1": lambda: impact(1.2, 48, 6),
        "impact-low-2": lambda: impact(0.9, 60, 7),
        "tick-1": lambda: tick(8),
        "glitch-1": lambda: glitch(9),
        "glitch-2": lambda: glitch(10),
        "wind-bed-30s": lambda: wind(30.0, 11),
    }
    made = 0
    for name, fn in kit.items():
        p = out / f"{name}.wav"
        if p.exists() and not a.force:
            continue
        sf.write(p, fn(), SR, subtype="PCM_16")
        made += 1
    print(f"{made} generated, {len(kit)} in kit -> {out.as_posix()}")


if __name__ == "__main__":
    main()
