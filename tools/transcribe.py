"""Stage B: transcribe a job with WhisperX (large-v3 + word alignment, no diarization).

- Cached by the raw file's SHA-256 in ~/.cache/video-editor/transcripts/<sha256>/, so the
  same footage is never transcribed twice, even under another filename or job.
- Language is auto-detected on the first minute, and 30 s windows are sampled through the
  video to catch switches. A non-English main language or any switch is printed as NOTICE
  (exit code 3 on a switch unless --regions is given).
- CUDA float16 first; any CUDA failure (load or mid-run) falls back to CPU int8 automatically.
- Writes transcript/words.json, transcript/lines.tsv, transcript/energy_10ms.f32 + energy.json.

Usage:
  python tools/transcribe.py <job>
  python tools/transcribe.py <job> --language de
  python tools/transcribe.py <job> --regions "0-312:en,312-:es"   # explicit per-region languages
  python tools/transcribe.py <job> --force                         # ignore cache
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from _common import (TRANSCRIPT_CACHE, WHISPERX_PY, WHISPERX_VENV, job_dir, load_job, load_json,
                     raw_file, save_job, save_json)
from make_lines import build_lines, write_lines

CACHE_FILES = ("words.json", "energy_10ms.f32", "energy.json")


def worker_env() -> dict:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    # cuBLAS / cuDNN wheels (nvidia-*-cu12), if installed, must be on PATH for CTranslate2
    site = WHISPERX_VENV / "Lib" / "site-packages" / "nvidia"
    extra = [str(p) for p in site.glob("*/bin")] if site.exists() else []
    torch_lib = WHISPERX_VENV / "Lib" / "site-packages" / "torch" / "lib"
    if torch_lib.exists():
        extra.append(str(torch_lib))
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    return env


def cache_key(sha: str, a) -> str:
    tag = a.model
    if a.language:
        tag += f"-{a.language}"
    if a.regions:
        tag += "-r" + a.regions.replace(":", "").replace(",", "_").replace("-", "")
    return f"{sha}/{tag}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--language", help="force a language code (skips auto-detect for transcription/alignment)")
    ap.add_argument("--regions", help="explicit per-region languages, e.g. '0-312:en,312-:es'")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--vad", default="pyannote", choices=["pyannote", "silero"])
    ap.add_argument("--force", action="store_true", help="re-run even if cached")
    ap.add_argument("--pause", type=float, default=0.30, help="line split pause in seconds (default 0.30)")
    a = ap.parse_args()

    jd = job_dir(a.job)
    job = load_job(jd)
    src = raw_file(jd, job)
    cdir = TRANSCRIPT_CACHE / cache_key(job["raw_sha256"], a)
    tdir = jd / "transcript"
    tdir.mkdir(exist_ok=True)

    cached = all((cdir / f).exists() for f in CACHE_FILES)
    if cached and not a.force:
        print(f"cache hit: {cdir.as_posix()}")
    else:
        if not WHISPERX_PY.exists():
            raise SystemExit(f"WhisperX venv missing: {WHISPERX_PY}")
        cdir.mkdir(parents=True, exist_ok=True)
        cmd = [str(WHISPERX_PY), str(Path(__file__).with_name("_whisperx_worker.py")),
               "--audio", str(src), "--out", str(cdir), "--model", a.model,
               "--device", a.device, "--vad", a.vad]
        if a.language:
            cmd += ["--language", a.language]
        if a.regions:
            cmd += ["--regions", a.regions]
        r = subprocess.run(cmd, env=worker_env())
        if r.returncode != 0 or not (cdir / "words.json").exists():
            raise SystemExit(f"worker failed (exit {r.returncode})")

    for f in CACHE_FILES:
        shutil.copy2(cdir / f, tdir / f)
    data = load_json(tdir / "words.json")
    meta = data["meta"]
    lines = build_lines(data["words"], pause=a.pause)
    write_lines(tdir / "lines.tsv", lines)

    probe = meta["language_probe"]
    job["language"] = meta["language"]
    job["stage"] = "transcribed" if job["stage"] in ("intake", "transcribed") else job["stage"]
    job["versions"].update({"whisperx": meta.get("whisperx"), "torch": meta.get("torch"),
                            "transcript_cache": cdir.as_posix()})
    save_job(jd, job)

    print(f"language: {meta['language']} (first minute: "
          + ", ".join(f"{w['lang']} {w['p']:.2f}" for w in probe["first_minute"]) + ")")
    print(f"device  : {meta['device']}/{meta['compute_type']}" + (f"  [FALLBACK: {meta['fallback']}]" if meta.get("fallback") else ""))
    print(f"words   : {len(data['words'])}   lines: {len(lines)}   duration: {meta['duration_s']:.1f} s")
    exit_code = 0
    if meta["language"] not in ("en", "mixed"):
        print(f"NOTICE: main language is '{meta['language']}', not English. Transcription and alignment used it explicitly.")
    if probe["switches"] and not a.regions:
        print("NOTICE: possible language switch in windows: "
              + ", ".join(f"{w['t']}s={w['lang']}({w['p']:.2f})" for w in probe["switches"])
              + ". Re-run with --regions to transcribe/align each part in its own language.")
        exit_code = 3
    print(f"next: read {(tdir / 'lines.tsv').as_posix()}")
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
