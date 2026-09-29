"""M3: analyse the music and cut the Instagram section.

Beats/downbeats: beat_this (GPU) -> fallback librosa. Structure: energy per beat, accents
(strong onsets), sections and the drop (largest energy rise at a downbeat), plus the
HyperFrames music-to-video analyzer's audiomap (energy phases, key moments, phrases).
Section: options.section "a-b" (seconds), else the build into the drop / the strongest part,
starting on a downbeat, a whole number of phrases (4 bars) long, 15-30 s (or options.length).
Options for a hand-analysed track (all seconds in the ORIGINAL song):
  section_exact: true    use options.section as given (no snap; for quiet passages without detected downbeats)
  fade_out_s: X          fade the section's last X seconds
  grid_beat_s + grid_downbeat_s [+ grid_subdiv]   constant tempo grid (beat length, one bar-1 downbeat); replaces beats,
                         downbeats and drum_grid (beat_this / drum-fit can lock onto the wrong grid)
  phrases: "1:intro,4:verse,12:build,20:drop"   section labels by bar (bar 1 = first grid downbeat in the
                         section); the "drop" bar becomes music.drop
Writes music/full.wav, music/section.wav (<=20 ms edge fades; a longer fade-out only if the
ending does not resolve), music/music.json (all times relative to the section start).
With no music input: picks from library/music/ by tempo/energy vs the brief, or exits 20.

Usage:
  python tools/montage/music_analyze.py <job>
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import (AUDIO_EXT, CACHE, LIBRARY, VIDEO_EXT, decide, ensure_venv, fast_hash, ffmpeg, job_path,  # noqa: E402
                     load_job, load_json, save_job, save_json)

MCACHE = CACHE / "music"
ANALYZER = Path.home() / ".claude" / "skills" / "music-to-video" / "scripts" / "analyze-beatgrid.py"
SR = 48000


def decode_full(src: Path) -> tuple[Path, str]:
    h = fast_hash(src)
    d = MCACHE / h
    d.mkdir(parents=True, exist_ok=True)
    wav = d / "full.wav"
    if not wav.exists():
        ffmpeg("-i", str(src), "-vn", "-ac", "2", "-ar", str(SR), "-c:a", "pcm_s16le", str(wav))
    return wav, h


def beats_for(wav: Path, h: str) -> dict:
    p = MCACHE / h / "beats.json"
    if p.exists():
        return load_json(p)
    res = None
    try:
        import torch
        from beat_this.inference import File2Beats
        f2b = File2Beats(checkpoint_path="final0", device="cuda" if torch.cuda.is_available() else "cpu", dbn=False)
        b, db = f2b(str(wav))
        res = {"engine": "beat_this", "beats": [float(x) for x in b], "downbeats": [float(x) for x in db]}
    except Exception as e:  # noqa: BLE001
        print(f"beat_this failed ({type(e).__name__}: {str(e)[:120]}); falling back to librosa")
    if not res or len(res["beats"]) < 8:
        import librosa
        import numpy as np
        y, sr = librosa.load(str(wav), sr=22050, mono=True)
        _, bt = librosa.beat.beat_track(y=y, sr=sr, units="time")
        bt = [float(x) for x in bt]
        # downbeat phase: the beat phase (mod 4) with the most low-frequency energy
        S = np.abs(librosa.stft(y, n_fft=2048, hop_length=512))
        low = S[:12].sum(axis=0)
        fr = librosa.time_to_frames(bt, sr=sr, hop_length=512)
        best = max(range(4), key=lambda ph: float(np.mean([low[f] for f in fr[ph::4] if f < len(low)] or [0])))
        res = {"engine": "librosa", "beats": bt, "downbeats": bt[best::4]}
    save_json(p, res)
    return res


def audiomap_for(wav: Path, h: str, py: str) -> dict | None:
    p = MCACHE / h / "audiomap.json"
    if not p.exists() and ANALYZER.exists():
        r = subprocess.run([py, str(ANALYZER), str(wav), "-o", str(p)], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"hyperframes analyzer failed: {r.stderr[-300:]}")
    return load_json(p) if p.exists() else None


def analyse(wav: Path, h: str) -> dict:
    import librosa
    import numpy as np
    bt = beats_for(wav, h)
    y, sr = librosa.load(str(wav), sr=22050, mono=True)
    dur = len(y) / sr
    # snap each beat to the attack (steepest rise of a 1.5 ms RMS envelope) within +-35 ms;
    # beat_this reports on a 20 ms grid and onset-strength peaks lag the transient.
    hop = 32
    env = librosa.feature.rms(y=y, frame_length=256, hop_length=hop, center=True)[0]
    denv = np.diff(env, prepend=env[0])
    thr = float(np.percentile(np.abs(denv), 90))

    def snap(t: float) -> float:
        a = max(0, int((t - 0.035) * sr / hop))
        b = min(len(denv), int((t + 0.035) * sr / hop))
        if b <= a:
            return t
        i = a + int(np.argmax(denv[a:b]))
        if denv[i] < thr:
            return t
        # attack start: walk back to where the rise begins
        while i > a and denv[i - 1] > 0.25 * denv[i]:
            i -= 1
        return float(i * hop / sr)

    beats = [round(snap(b), 4) for b in bt["beats"] if b < dur - 0.05]
    dset = {round(d, 3) for d in bt["downbeats"]}
    downs = [bb for b0, bb in zip([b for b in bt["beats"] if b < dur - 0.05], beats)
             if round(b0, 3) in dset and bb < dur - 0.5]
    ib = np.diff(beats)
    if len(beats) > 4:  # robust tempo: slope of beat time vs index, after dropping outlier gaps
        k = np.arange(len(beats))
        slope = float(np.polyfit(k, beats, 1)[0])
        tempo = 60 / slope
    else:
        tempo = float(60 / np.median(ib)) if len(ib) else 0.0
    # energy per beat (RMS dB) and per bar
    def rms_db(a, b):
        seg = y[int(a * sr): max(int(a * sr) + 1, int(b * sr))]
        if seg.size == 0:
            return -90.0
        return float(20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9))
    edges = beats + [min(dur, beats[-1] + float(np.median(ib)))] if beats else [0, dur]
    e_beat = [rms_db(a, b) for a, b in zip(edges, edges[1:])]
    bar_edges = downs + [min(dur, downs[-1] + 4 * float(np.median(ib)))] if downs else []
    e_bar = [rms_db(a, b) for a, b in zip(bar_edges, bar_edges[1:])]
    # accents: strong onsets (top 12% of onset strength peaks)
    oenv = librosa.onset.onset_strength(y=y, sr=sr)
    pk = librosa.util.peak_pick(oenv, pre_max=6, post_max=6, pre_avg=12, post_avg=12, delta=0.2, wait=8)
    thr = np.percentile(oenv[pk], 88) if len(pk) else 0
    acc = [{"t": round(float(librosa.frames_to_time(i, sr=sr)), 3), "s": round(float(oenv[i] / (oenv.max() + 1e-9)), 3)}
           for i in pk if oenv[i] >= thr]
    # drop: downbeat with the largest rise (2 bars after vs 2 bars before), after-energy in the top third
    drop = None
    if len(e_bar) >= 5:
        hi = np.percentile(e_bar, 66)
        best = 0.0
        for i in range(2, len(e_bar) - 1):
            rise = np.mean(e_bar[i:i + 2]) - np.mean(e_bar[i - 2:i])
            if rise > best and np.mean(e_bar[i:i + 2]) >= hi:
                best, drop = rise, (downs[i], float(rise))
    # sections: split bars where smoothed bar energy changes by > 3 dB, label by energy tercile
    sections = []
    if e_bar:
        lo_t, hi_t = np.percentile(e_bar, 33), np.percentile(e_bar, 66)
        start = 0
        for i in range(1, len(e_bar) + 1):
            if i == len(e_bar) or abs(e_bar[i] - np.mean(e_bar[start:i])) > 3.0 or (drop and abs(downs[i] - drop[0]) < 0.05):
                m = float(np.mean(e_bar[start:i]))
                lab = "high" if m >= hi_t else "low" if m <= lo_t else "mid"
                sections.append({"t0": downs[start], "t1": bar_edges[i], "bars": i - start, "energy": round(m, 1), "level": lab})
                start = i
        for k, s in enumerate(sections):
            nxt = sections[k + 1]["level"] if k + 1 < len(sections) else None
            s["label"] = ("intro" if k == 0 and s["level"] != "high" else
                          "drop" if drop and abs(s["t0"] - drop[0]) < 0.05 else
                          "build" if nxt == "high" and s["level"] != "high" else
                          "chorus" if s["level"] == "high" else "outro" if k == len(sections) - 1 and s["level"] == "low" else "verse")
    return {"engine": bt["engine"], "duration": round(dur, 3), "tempo": round(tempo, 2), "beats": beats, "downbeats": downs,
            "energy_beat": [round(e, 1) for e in e_beat], "energy_bar": [round(e, 1) for e in e_bar], "accents": acc,
            "drop": round(drop[0], 3) if drop else None, "drop_rise_db": round(drop[1], 1) if drop else None, "sections": sections}


def drum_transcribe(wav: Path, stem_dir: Path) -> dict:
    """Kicks / snares / hats of a (section) wav from its Demucs drum stem, at their attack times, plus the tempo grid
    fitted to the kick+snare onsets (period of the grid unit and phase). beat_this can lock onto the wrong grid on
    half-time / trap drums; the drum grid is ground truth for cutting.
    Returns {kicks, snares, hats: [{t, s}], grid: {unit, phase, beat, bar, bpm, residual_ms}}."""
    import subprocess
    import numpy as np
    import soundfile as sf
    from scipy import signal
    import hashlib
    stem_dir = Path(stem_dir) / hashlib.sha1(Path(wav).read_bytes()).hexdigest()[:10]  # keyed by content: a new section never reuses old stems
    drums = stem_dir / "htdemucs" / Path(wav).stem / "drums.wav"
    if not drums.exists():
        subprocess.run([sys.executable, "-m", "demucs.separate", "-n", "htdemucs", "-o", str(stem_dir), str(wav)],
                       capture_output=True, check=True)
    y, sr = sf.read(str(drums))
    y = y.mean(axis=1) if y.ndim > 1 else y

    def band(lo, hi):
        bb, aa = signal.butter(4, [lo, hi] if lo else hi, btype="band" if lo else "low", fs=sr)
        return signal.filtfilt(bb, aa, y)

    def hits(x, rel, min_gap):
        hop = int(sr * 0.002)
        dt = hop / sr  # the real hop (1.9955 ms at 44.1 kHz): using 0.002 made every time 0.23% late
        e = np.sqrt(np.convolve(x ** 2, np.ones(hop * 3) / (hop * 3), mode="same"))[::hop]   # 2 ms RMS envelope
        d = np.diff(e, prepend=e[0])
        d[d < 0] = 0
        pk, _ = signal.find_peaks(d, height=rel * np.percentile(d, 99.5), distance=max(1, int(min_gap / dt)))
        out = []
        for q in pk:  # attack start: walk back while the rise continues
            i = q
            while i > 0 and d[i - 1] > 0.2 * d[q]:
                i -= 1
            out.append((i * dt, float(e[min(len(e) - 1, q + 5)])))
        mx = max((v for _, v in out), default=1.0) or 1.0
        return [{"t": round(t, 4), "s": round(v / mx, 3)} for t, v in out]

    K = hits(band(None, 120), 0.3, 0.09)
    S = hits(band(150, 2500), 0.35, 0.09)
    Hh = hits(y - band(None, 6000), 0.3, 0.05)
    acc = np.array(sorted([h["t"] for h in K + S if h["s"] >= 0.25]))
    grid = None
    if len(acc) >= 6:  # fit unit (0.1-0.3 s, i.e. an 8th/16th) and phase that put the accents on grid points
        best = None
        for unit in np.arange(0.10, 0.30, 0.0005):
            ph = np.angle(np.mean(np.exp(2j * np.pi * acc / unit))) / (2 * np.pi) * unit
            r = ((acc - ph) / unit) - np.round((acc - ph) / unit)
            err = float(np.mean(np.abs(r)) * unit)
            score = err / unit  # relative error (prefers the coarsest grid that still fits)
            if best is None or score < best[0] - 1e-4:
                best = (score, unit, ph % unit, err)
        _, unit, ph, err = best
        # musical beat: the grid multiple nearest 0.35-0.5 s (70-170 BPM counting convention)
        mult = min((1, 2, 3, 4, 6, 8), key=lambda m_: abs(unit * m_ - 0.43))
        beat = unit * mult
        grid = {"unit": round(float(unit), 5), "phase": round(float(ph), 4), "beat": round(float(beat), 5),
                "bar": round(float(beat * 4), 4), "bpm": round(60 / beat, 2), "residual_ms": round(err * 1000, 1)}
    return {"kicks": K, "snares": S, "hats": Hh, "grid": grid}


def choose_section(an: dict, opts: dict) -> dict:
    import numpy as np
    downs, dur = an["downbeats"], an["duration"]
    bar = float(np.median(np.diff(downs))) if len(downs) > 1 else 2.0
    if opts.get("section"):
        a, b = [float(x) for x in str(opts["section"]).split("-")]
        if opts.get("section_exact"):
            return {"start": a, "end": min(b, dur), "bars": round((min(b, dur) - a) / bar), "why": "user section (exact)", "natural_end": False}
        s0 = min(downs, key=lambda d: abs(d - a))
        s1 = min(downs + [dur], key=lambda d: abs(d - b))
        return {"start": s0, "end": s1, "bars": round((s1 - s0) / bar), "why": "user section (snapped to downbeats)"}
    if opts.get("length"):
        lens = [max(2, round(float(opts["length"]) / bar))]
    else:
        lens = [n for n in range(4, 65, 4) if 15 <= n * bar <= 30] or [n for n in range(2, 65, 2) if 12 <= n * bar <= 32] or [8]
    target = float(opts.get("length") or 21)
    e_bar = an["energy_bar"]
    best, pick = -1e9, None
    for n in lens:
        for i, s in enumerate(downs):
            e = s + n * bar
            if e > dur + 0.05:
                break
            sc = -abs(n * bar - target) / 6
            seg = e_bar[i:i + n]
            sc += (np.mean(seg) - np.mean(e_bar)) / 3 if seg else 0
            if an["drop"] is not None and s <= an["drop"] < e:
                pos = (an["drop"] - s) / (e - s)
                sc += 3 if 0.2 <= pos <= 0.55 else 1
            sc += 1 if i % 4 == 0 else 0
            ends_natural = abs(e - dur) < 0.2 or any(abs(e - x["t0"]) < 0.05 for x in an["sections"])
            sc += 0.5 if ends_natural else 0
            if sc > best:
                best, pick = sc, {"start": s, "end": min(e, dur), "bars": n, "natural_end": ends_natural}
    why = f"{pick['bars']} bars from {pick['start']:.2f}s"
    if an["drop"] is not None and pick["start"] <= an["drop"] < pick["end"]:
        why += f", drop at {an['drop'] - pick['start']:.2f}s into the section (build into drop)"
    else:
        why += ", highest-energy phrase"
    pick["why"] = why
    return pick


def pick_library(jd: Path, job: dict) -> Path | None:
    files = [p for p in (LIBRARY / "music").rglob("*") if p.suffix.lower() in AUDIO_EXT | VIDEO_EXT]
    if not files:
        return None
    brief = (job["inputs"].get("brief") or "").lower()
    want_fast = any(w in brief for w in ("energetic", "fast", "hype", "party", "upbeat", "action"))
    want_slow = any(w in brief for w in ("calm", "slow", "chill", "dreamy", "romantic", "soft"))
    scored = []
    for p in files:
        wav, h = decode_full(p)
        an = analyse(wav, h)
        s = 0.0
        if want_fast:
            s += (an["tempo"] - 100) / 20
        if want_slow:
            s -= (an["tempo"] - 100) / 20
        s += 1 if an["drop"] else 0
        scored.append((s, p, an["tempo"]))
    s, p, t = max(scored)
    decide(jd, "M3", f"music from library: {p.name} ({t:.0f} BPM) of {len(files)}; brief tempo match")
    return p


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    job = load_job(jd)
    opts = job["options"]
    src = job["inputs"].get("music")
    if str(opts.get("music", "")).lower() in ("none", "natural"):
        decide(jd, "M3", "no music (user option): natural-sound edit, cuts on a 120 BPM grid")
        save_json(jd / "music" / "music.json", {"none": True, "tempo": 120.0})
        return
    if not src:
        p = pick_library(jd, job)
        if not p:
            print("NEED_USER: no music given and library/music/ is empty")
            sys.exit(20)
        src = str(p)
        job["inputs"]["music"] = src
    wav, h = decode_full(Path(src))
    an = analyse(wav, h)
    am = audiomap_for(wav, h, sys.executable)
    sec = choose_section(an, opts)
    s0, s1 = sec["start"], sec["end"]
    md = jd / "music"
    md.mkdir(exist_ok=True)
    fade_out = float(opts["fade_out_s"]) if opts.get("fade_out_s") else 0.02 if sec.get("natural_end", True) else 1.0
    ffmpeg("-ss", f"{s0:.4f}", "-to", f"{s1:.4f}", "-i", str(wav), "-af",
           f"afade=t=in:d=0.02,afade=t=out:st={max(0, s1 - s0 - fade_out):.4f}:d={fade_out}",
           "-c:a", "pcm_s16le", "-ar", str(SR), str(md / "section.wav"))
    rel = lambda ts: [round(t - s0, 4) for t in ts if s0 - 1e-3 <= t < s1 - 1e-3]  # noqa: E731
    i0 = next((i for i, b in enumerate(an["beats"]) if b >= s0 - 1e-3), 0)
    out = {
        "source": src, "engine": an["engine"], "tempo": an["tempo"], "beat_interval": round(60 / an["tempo"], 4) if an["tempo"] else None,
        "track_duration": an["duration"],
        "section": {"start": round(s0, 4), "end": round(s1, 4), "duration": round(s1 - s0, 4), "bars": sec["bars"],
                    "why": sec["why"], "fade_out": fade_out},
        "beats": rel(an["beats"]), "downbeats": rel(an["downbeats"]),
        "energy_beat": an["energy_beat"][i0: i0 + len(rel(an["beats"]))],
        "accents": [{"t": round(x["t"] - s0, 3), "s": x["s"]} for x in an["accents"] if s0 <= x["t"] < s1],
        "drop": round(an["drop"] - s0, 4) if an["drop"] is not None and s0 <= an["drop"] < s1 else None,
        "sections": [{**x, "t0": round(max(x["t0"], s0) - s0, 3), "t1": round(min(x["t1"], s1) - s0, 3)}
                     for x in an["sections"] if x["t1"] > s0 and x["t0"] < s1],
        "full_sections": an["sections"], "full_drop": an["drop"],
        "audiomap": ({"key_moments": am.get("key_moments"), "energy_phases": am.get("energy_phases") or am.get("phases"),
                      "bpm": am.get("bpm") or (am.get("tempo") or {}).get("bpm")} if am else None),
    }
    dt = drum_transcribe(md / "section.wav", md / "stems4")
    out.update({"kicks": dt["kicks"], "snares": dt["snares"], "hats": dt["hats"], "drum_grid": dt["grid"]})
    out["drums"] = sorted([{**h, "kind": "kick"} for h in dt["kicks"]] + [{**h, "kind": "snare"} for h in dt["snares"]], key=lambda h: h["t"])
    g = dt["grid"]
    if g and g["residual_ms"] < 25:  # drums define the grid: rebuild beats from it when beat_this disagrees
        d = out["section"]["duration"]
        grid_beats = [round(g["phase"] + k * g["beat"], 4) for k in range(-2, int(d / g["beat"]) + 3)]
        grid_beats = [b for b in grid_beats if 0 <= b < d]
        tb = out["tempo"]
        ratio = g["bpm"] / tb if tb else 0
        if not any(abs(ratio - r) < 0.03 for r in (0.5, 1.0, 2.0)):
            decide(jd, "M3", f"beat_this tempo {tb:.1f} BPM does not match the drum grid {g['bpm']:.1f} BPM "
                             f"(fit residual {g['residual_ms']} ms): beats rebuilt from the drums")
            out["beat_this_beats"] = out["beats"]
            out["beats"], out["tempo"] = grid_beats, g["bpm"]
    if opts.get("grid_beat_s") and opts.get("grid_downbeat_s") is not None:  # hand-verified constant grid wins
        B, D0 = float(opts["grid_beat_s"]), float(opts["grid_downbeat_s"])
        d = out["section"]["duration"]
        k0 = int(-((D0 - s0) // B))  # first beat index at/after the section start
        bts = [round(D0 + k * B - s0, 4) for k in range(k0 - 1, k0 + int(d / B) + 2)]
        out["beat_this_beats"] = out.get("beat_this_beats") or out["beats"]
        out["beats"] = [b for b in bts if -1e-3 <= b < d]
        out["downbeats"] = [b for b, k in zip(bts, range(k0 - 1, k0 + int(d / B) + 2)) if k % 4 == 0 and -1e-3 <= b < d]
        out["tempo"] = round(60 / B, 3)
        sub = int(opts.get("grid_subdiv", 2))  # grid points per beat (3 for a triplet/12-8 pulse)
        out["drum_grid"] = {"unit": round(B / sub, 5), "phase": round((D0 - s0) % (B / sub), 4), "beat": B, "bar": round(4 * B, 4),
                            "bpm": out["tempo"], "residual_ms": 0.0, "source": "options grid"}
        decide(jd, "M3", f"tempo grid from options: {out['tempo']} BPM, bar-1 downbeat at {D0}s (beat_this/drum fit overridden)")
    if opts.get("phrases") and out.get("downbeats"):
        dn, d = out["downbeats"], out["section"]["duration"]
        marks = sorted((int(x.split(":")[0]), x.split(":")[1]) for x in str(opts["phrases"]).split(","))
        out["sections"] = [{"t0": dn[b - 1] if b > 1 else 0.0, "t1": (dn[marks[i + 1][0] - 1] if i + 1 < len(marks) else d),
                            "bars": (marks[i + 1][0] if i + 1 < len(marks) else len(dn) + 1) - b, "label": lab, "level":
                            "high" if lab in ("drop", "chorus") else "mid" if lab == "build" else "low"}
                           for i, (b, lab) in enumerate(marks) if b - 1 < len(dn)]
        drop = next((x["t0"] for x in out["sections"] if x["label"] == "drop"), None)
        if drop is not None:
            out["drop"] = drop
    save_json(md / "music.json", out)
    decide(jd, "M3", f"song section {s0:.2f}-{s1:.2f}s of {Path(src).name} ({sec['why']}), tempo {an['tempo']:.1f} BPM via {an['engine']}")
    job["stage"] = "M3"
    save_job(jd, job)
    print(json.dumps({"tempo": out["tempo"], "engine": out["engine"], "section": out["section"], "drop": out["drop"],
                      "beats": len(out["beats"]), "sections": [(s["label"], s["t0"], s["t1"]) for s in out["sections"]]}))


if __name__ == "__main__":
    main()
