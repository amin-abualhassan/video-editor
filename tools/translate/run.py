"""Reel translation pipeline runner. Mechanical stages only; the two judgement stages (writing
work/script_en.json and work/inventory.json) are done by Claude between `analyze` and `voice`.

Stages (run in this order; each is re-runnable and cached where it matters):
  fetch    <url>      download (yt-dlp, tools-venv) + probe                      -> source/, work/probe.json
  analyze             source ASR (WhisperX large-v3, language auto-detected), Demucs stems, contact sheets,
                      EasyOCR at 4 fps + OCR tracks                               -> work/asr_src, stems, contact, ocr_*
  --- Claude: write the target script + inventory (English: work/script_en.json, work/inventory.json; other
      languages: work/<lang>/script.json with `tx`, work/<lang>/inventory.json with `tx`), see /translate-reel ---
  voice               ElevenLabs TTS per segment (+speed fallback), verify with WhisperX, assemble voice track
  mix                 Demucs background + voice, -14 LUFS / -1 dBTP master        -> work/mix_en.wav
  track               per-event motion/opacity tracks from the source             -> work/tracks.json
  clean               mask + LaMa / smooth fill every text event                  -> work/clean.mp4
  overlay             refine opacity vs clean plate, build + render HyperFrames overlay (PNG sequence)
  render   --name N   composite + encode                                          -> output/N_EN.mp4
  qa       --name N   container/loudness/voice checks, OCR no-German check, contact sheets
  docs                work/source_script.md + work/script_en.md

Language variants: --lang en (default) keeps the English layout in work/; any other code (e.g. --lang ar) writes
work/<lang>/... and output/<name>_<LANG>.mp4, sharing the clean plate, tracks and stems. Right-to-left scripts
(ar) render with Cairo, dir=rtl, edge blocks right-aligned. --voice/--model pick the ElevenLabs voice and model;
non-English variants send language_code and fit residual overflow with atempo (<= 1.12x).

Usage:
  python tools/translate/run.py fetch --url https://www.instagram.com/reels/XXXX/ [--job <folder>]
  python tools/translate/run.py analyze [--job <folder>] [--language de]
  python tools/translate/run.py voice mix track clean overlay render qa docs --name my-reel [--voice <id>] [--model <id>]
"""
from __future__ import annotations

import argparse
import sys

from tcommon import HERE, MONTAGE_PY, job_paths, run, source_video

PY = sys.executable


def step(args: list) -> None:
    r = run([PY, *[str(x) for x in args]], cwd=HERE)
    if r.returncode != 0:
        raise SystemExit(f"stage failed: {' '.join(str(x) for x in args)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stages", nargs="+")
    ap.add_argument("--url")
    ap.add_argument("--job", default=None)
    ap.add_argument("--language", default=None, help="source language code (default: auto-detect)")
    ap.add_argument("--voice", default="JBFqnCBsd6RMkjVDRZzb")
    ap.add_argument("--model", default="eleven_multilingual_v2")
    ap.add_argument("--name", default=None, help="short content name for output/<name>_<LANG>.mp4")
    ap.add_argument("--lang", default="en", help="target language code (en default; e.g. ar)")
    ap.add_argument("--no-language-code", action="store_true", help="don't send language_code (eleven_multilingual_v2)")
    a = ap.parse_args()
    job = job_paths(a.job)
    jb = ["--job", str(job["job"])]
    var = [] if a.lang == "en" else ["--variant", a.lang]
    for s in a.stages:
        print(f"=== {s} ===", flush=True)
        if s == "fetch":
            step(["fetch.py", a.url, *jb])
        elif s == "analyze":
            step(["transcribe.py", "--source", *jb, *(["--language", a.language] if a.language else [])])
            step(["separate.py", *jb])
            c = job["work"] / "contact"
            c.mkdir(exist_ok=True)
            run(["ffmpeg", "-v", "error", "-y", "-i", source_video(job), "-vf",
                 "fps=2,scale=180:320,drawtext=text='%{eif\\:t\\:d}.%{eif\\:mod(t*10\\,10)\\:d}':x=4:y=4:fontsize=22:"
                 "fontcolor=yellow:box=1:boxcolor=black@0.6,tile=8x4", "-q:v", "3", c / "sheet_%02d.jpg"], check=True)
            langs = f"{a.language or 'de'},en"
            step(["ocr.py", "--video", source_video(job), "--out", job["work"] / "ocr_src.json", "--fps", "4", "--langs", langs])
            step(["ocr_tracks.py", "--ocr", job["work"] / "ocr_src.json", "--out", job["work"] / "ocr_tracks.json",
                  "--band", "1330:1440"])
        elif s == "voice":
            if a.lang == "en":
                step(["tts.py", *jb, "--voice", a.voice, "--model", a.model, "--auto-speed"])
            else:
                lc = [] if a.no_language_code else ["--language-code", a.lang]
                step(["tts.py", *jb, *var, "--voice", a.voice, "--model", a.model, *lc, "--tempo-fallback",
                      "--reuse-unchanged"])
            step(["verify_tts.py", *jb, *var])
            step(["assemble_voice.py", *jb, *var])
        elif s == "mix":
            step(["mix.py", *jb, *var])
        elif s == "track":
            step(["track.py", *jb])
        elif s == "clean":
            step(["inpaint.py", *jb])
        elif s == "overlay":
            if not (job["work"] / "tracks_clean.json").exists():
                step(["track.py", *jb, "--clean", job["work"] / "clean.mp4"])
            step(["overlay.py", *jb, *var, "--render"])
        elif s == "render":
            step(["render.py", *jb, *var, "--name", a.name])
        elif s == "qa":
            step(["qa.py", *jb, *var, "--video", job["output"] / f"{a.name}_{a.lang.upper()}.mp4"])
        elif s == "docs":
            step(["scripts_md.py", *jb, *var])
        else:
            raise SystemExit(f"unknown stage {s}")


if __name__ == "__main__":
    main()
