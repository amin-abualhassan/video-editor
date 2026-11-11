"""Step 5a: split the source audio with Demucs htdemucs (GPU) into vocals / no_vocals (music+sfx+ambience).

Usage: python tools/translate/separate.py [--job <folder>] [--model htdemucs]
Writes work/stems/vocals.wav and work/stems/background.wav (44.1 kHz stereo float).
"""
from __future__ import annotations

import argparse
import shutil

from tcommon import MONTAGE_PY, ensure, job_paths, run, source_video


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", default=None)
    ap.add_argument("--model", default="htdemucs")
    a = ap.parse_args()
    ensure(MONTAGE_PY)
    job = job_paths(a.job)
    wav = job["work"] / "audio_src.wav"
    if not wav.exists():
        run(["ffmpeg", "-v", "error", "-y", "-i", source_video(job), "-map", "0:a:0", "-ac", "2", "-ar", "44100",
             "-c:a", "pcm_s16le", wav], check=True)
    st = job["work"] / "stems"
    tmp = st / "_demucs"
    import torch
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    r = run([MONTAGE_PY, "-m", "demucs", "-n", a.model, "--two-stems", "vocals", "-d", dev, "--float32",
             "-o", tmp, wav])
    if r.returncode != 0:
        raise SystemExit("demucs failed")
    d = tmp / a.model / wav.stem
    shutil.move(str(d / "vocals.wav"), str(st / "vocals.wav"))
    shutil.move(str(d / "no_vocals.wav"), str(st / "background.wav"))
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"stems -> {st.as_posix()} ({dev})")


if __name__ == "__main__":
    main()
