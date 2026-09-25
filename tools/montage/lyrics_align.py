"""M3b: lyrics for on-screen text (only when the song has vocals and text=lyrics is wanted).

1. Demucs (htdemucs, two stems) separates the vocals of music/section.wav -> music/stems/ (cached).
   No vocals (quiet stem) -> lyrics.json {"vocals": false}.
2. Words: music/lyrics.txt (or a lyrics* content file) is preferred and force-aligned with WhisperX;
   otherwise the vocal stem is transcribed with WhisperX (language auto-detected).
3. Each word start is snapped to the nearest vocal onset within +-60 ms. Words with no onset within
   +-150 ms or a low alignment score are dropped (better missing than late).
4. Phrases: split at line breaks (lyrics.txt) or gaps > 0.45 s -> music/lyrics.json (section time).
Lyrics stay in local files; this prints counts only.

Usage:
  python tools/montage/lyrics_align.py <job> [--lang en]
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import CACHE, WHISPERX_PY, decide, ensure_venv, fast_hash, job_path, load_job, load_json, save_json  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--lang")
    a = ap.parse_args()
    ensure_venv()
    import librosa
    import numpy as np
    jd = job_path(a.job)
    job = load_job(jd)
    md = jd / "music"
    sec = md / "section.wav"
    h = fast_hash(sec)
    sd = CACHE / "stems" / h
    voc = sd / "htdemucs" / "section" / "vocals.wav"
    if not voc.exists():
        sd.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([sys.executable, "-m", "demucs.separate", "-n", "htdemucs", "--two-stems", "vocals", "-o", str(sd), str(sec)],
                           capture_output=True, text=True)
        if r.returncode != 0 or not voc.exists():
            raise SystemExit(f"demucs failed: {r.stderr[-500:]}")
    (md / "stems").mkdir(exist_ok=True)
    shutil.copy2(voc, md / "stems" / "vocals.wav")
    y, sr = librosa.load(str(voc), sr=22050, mono=True)
    ym, _ = librosa.load(str(sec), sr=22050, mono=True)
    rms_v = librosa.feature.rms(y=y)[0]
    active = rms_v > max(1e-4, 0.1 * float(np.percentile(rms_v, 95)))
    ratio = float(np.sqrt(np.mean(y ** 2)) / (np.sqrt(np.mean(ym ** 2)) + 1e-9))
    if ratio < 0.08 or active.mean() < 0.08:
        save_json(md / "lyrics.json", {"vocals": False, "vocal_ratio": round(ratio, 3)})
        decide(jd, "M3", f"no usable vocals (vocal/mix ratio {ratio:.2f}): no lyric text")
        print(json.dumps({"vocals": False}))
        return
    times = librosa.times_like(rms_v, sr=sr)
    v0, v1 = float(times[np.argmax(active)]), float(times[len(active) - 1 - np.argmax(active[::-1])])
    txt = md / "lyrics.txt"
    c = job["inputs"].get("content")
    if not txt.exists() and isinstance(c, dict) and Path(c.get("file", "")).stem.lower().startswith("lyrics"):
        shutil.copy2(c["file"], txt)
    lang = a.lang or "en"
    raw = md / "lyrics_raw.json"
    lines = None
    if txt.exists():
        lines = [ln.strip() for ln in txt.read_text(encoding="utf-8").splitlines() if ln.strip()]
        r = subprocess.run([str(WHISPERX_PY), str(Path(__file__).with_name("_align_worker.py")), "--audio", str(voc), "--text", str(txt),
                            "--lang", lang, "--start", f"{v0:.3f}", "--end", f"{v1:.3f}", "--out", str(raw)],
                           capture_output=True, text=True, env={**__import__("os").environ, "PYTHONUTF8": "1"})
        if r.returncode != 0:
            raise SystemExit(f"forced alignment failed: {r.stderr[-500:]}")
        words = load_json(raw)["words"]
        source = "lyrics.txt (forced alignment)"
    else:
        out = CACHE / "lyrics" / h
        out.mkdir(parents=True, exist_ok=True)
        if not (out / "words.json").exists():
            r = subprocess.run([str(WHISPERX_PY), str(Path(__file__).parent.parent / "_whisperx_worker.py"), "--audio", str(voc),
                                "--out", str(out), "--no-verbatim"] + (["--language", a.lang] if a.lang else []),
                               capture_output=True, text=True, env={**__import__("os").environ, "PYTHONUTF8": "1"})
            if r.returncode != 0:
                raise SystemExit(f"vocal transcription failed: {r.stderr[-500:]}")
        words = load_json(out / "words.json")["words"]
        source = "WhisperX transcription of the vocal stem"
    onsets = librosa.onset.onset_detect(y=y, sr=sr, units="time", backtrack=True, hop_length=128)
    kept, dropped = [], 0
    for w in words:
        s = w.get("s")
        if s is None or (w.get("p") is not None and w["p"] < 0.3):
            dropped += 1
            continue
        d = onsets - s
        i = int(np.argmin(np.abs(d))) if len(onsets) else None
        if i is None or abs(d[i]) > 0.15:
            dropped += 1
            continue
        t = float(onsets[i]) if abs(d[i]) <= 0.06 else float(s)
        kept.append({"w": w["w"], "t": round(t, 3), "e": round(float(w.get("e") or t + 0.3), 3)})
    phrases, cur = [], []
    for w in kept:
        if cur and w["t"] - cur[-1]["e"] > 0.45:
            phrases.append(cur)
            cur = []
        cur.append(w)
    if cur:
        phrases.append(cur)
    ph = [{"t0": p[0]["t"], "t1": p[-1]["e"], "text": " ".join(x["w"] for x in p), "words": p} for p in phrases]
    save_json(md / "lyrics.json", {"vocals": True, "source": source, "words": kept, "phrases": ph, "dropped": dropped})
    decide(jd, "M3", f"lyrics: {len(kept)} words in {len(ph)} phrases from {source}; {dropped} dropped (timing unsure)")
    print(json.dumps({"vocals": True, "words": len(kept), "phrases": len(ph), "dropped": dropped, "source": source}))


if __name__ == "__main__":
    main()
