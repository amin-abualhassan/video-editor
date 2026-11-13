"""Reel translation pipeline runner. Mechanical stages only; the two judgement stages (writing
work/script_en.json and work/inventory.json) are done by Claude between `analyze` and `voice`.

Stages (run in this order; each is re-runnable and cached where it matters):
  fetch    <url>      download (yt-dlp, tools-venv) + probe                      -> source/, work/probe.json
  analyze             source ASR (WhisperX large-v3, language auto-detected), Demucs stems, contact sheets,
                      EasyOCR at 4 fps + OCR tracks                               -> work/asr_src, stems, contact, ocr_*
  --- Claude: write the target script + inventory (English: work/script_en.json, work/inventory.json; other
      languages: work/<lang>/script.json with `tx`, work/<lang>/inventory.json with `tx`), see /translate-reel ---
  pick                (non-English) --voice auto|<library id>, --model auto: Voice Library pick + model shoot-out
                      on the first two lines (WhisperX CER)                       -> work/<lang>/choice.json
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
  # another language for a reel that is already done (reuses clean plate, tracks, stems):
  python tools/translate/run.py pick voice mix overlay render qa docs --lang es --voice auto --model auto --name my-reel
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


GEORGE = "JBFqnCBsd6RMkjVDRZzb"
# TTS models tried in the shoot-out, in quality rank (tie-break order). Low-latency turbo/flash/conversational builds
# of the same families are left out, except turbo_v2_5 (the only 2.5-generation model; ranked last)
SHOOTOUT = ["eleven_v4", "eleven_v3", "eleven_multilingual_v2", "eleven_turbo_v2_5"]
NO_LANGUAGE_CODE = {"eleven_multilingual_v2"}


def pick(job: dict, lang: str, voice: str | None, model: str | None) -> dict:
    """Voice + model for a language variant -> work/<lang>/choice.json.
    voice: 'auto' = best-ranked native male narrator in the Voice Library (no credit multiplier), added to the
    account; a library voice id is added when missing; else used as is. model: 'auto' = voice the first two
    script lines with each shoot-out model that supports the language, WhisperX round trip, lowest CER wins
    (ties: request stitching accepted, then quality rank = SHOOTOUT order, newest flagship first)."""
    from eleven import add_library_voice, call, library_search, native_voice_score
    from tcommon import decide, load_json, save_json, variant_paths
    vp = variant_paths(job, lang)
    cp = vp["dir"] / "choice.json"
    ch = load_json(cp) if cp.exists() else {}
    mine = {v["voice_id"]: v for v in call(job, "GET", "/v1/voices").get("voices", [])}
    if voice in (None, "auto"):
        cands = sorted(library_search(job, language=lang, gender="male"), key=lambda v: -native_voice_score(v, lang))
        cands = [v for v in cands if native_voice_score(v, lang) > 0]
        if cands:
            v = cands[0]
            add_library_voice(job, v["voice_id"])
            ch.update(voice=v["voice_id"], voice_name=v["name"])
            decide(job, f"[{lang.upper()}] voice auto: {v['name']} ({v['voice_id']}; {v.get('language')}/{v.get('accent')}, "
                        f"{v.get('age')}, {v.get('use_case')}, rate {v.get('rate')}); runners-up: "
                        + ", ".join(f"{x['name']} ({x['voice_id']})" for x in cands[1:4]))
        else:
            ch.update(voice=GEORGE, voice_name="George (stock, multilingual model)")
            decide(job, f"[{lang.upper()}] no usable native library voice -> fallback George {GEORGE}")
    else:
        if voice not in mine:
            rec = add_library_voice(job, voice)
            ch.update(voice=voice, voice_name=rec["name"])
        else:
            ch.update(voice=voice, voice_name=mine[voice]["name"])
    if model in (None, "auto"):
        sup = {m["model_id"] for m in call(job, "GET", "/v1/models")
               if m.get("can_do_text_to_speech") and lang in [x.get("language_id") for x in m.get("languages", [])]}
        cands = [m for m in SHOOTOUT if m in sup]
        ids = [s["id"] for s in load_json(vp["script"])["segments"][:2]]
        res = {}
        for m in cands:
            d = vp["dir"] / "modeltest" / m
            lc = [] if m in NO_LANGUAGE_CODE else ["--language-code", lang]
            step(["tts.py", "--job", job["job"], "--variant", lang, "--only", ",".join(ids), "--out-dir", d,
                  "--voice", ch["voice"], "--model", m, *lc])
            step(["verify_tts.py", "--job", job["job"], "--variant", lang, "--dir", d, "--language", lang])
            ver = load_json(d / "verify.json")
            man = load_json(d / "manifest.json")["clips"]
            res[m] = {"cer": round(sum(ver[i]["cer"] for i in ids) / len(ids), 3),
                      "stitched": all(c.get("stitched", True) for c in man), "dur": round(sum(c["dur"] for c in man), 2)}
        best = min(res, key=lambda m: (res[m]["cer"], not res[m]["stitched"], SHOOTOUT.index(m)))
        ch.update(model=best, language_code=None if best in NO_LANGUAGE_CODE else lang, shootout=res)
        decide(job, f"[{lang.upper()}] model auto ({','.join(ids)}, WhisperX round trip): "
                    + "; ".join(f"{m} CER {r['cer']} stitched={r['stitched']} {r['dur']}s" for m, r in res.items())
                    + f" -> {best}")
    elif model:
        ch.update(model=model, language_code=None if model in NO_LANGUAGE_CODE else lang)
    save_json(cp, ch)
    return ch


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stages", nargs="+")
    ap.add_argument("--url")
    ap.add_argument("--job", default=None)
    ap.add_argument("--language", default=None, help="source language code (default: auto-detect)")
    ap.add_argument("--voice", default=None, help="voice id, library voice id, or 'auto' (default: George for en, "
                                                  "work/<lang>/choice.json or auto otherwise)")
    ap.add_argument("--model", default=None, help="model id or 'auto' (default: eleven_multilingual_v2 for en, "
                                                  "work/<lang>/choice.json or auto otherwise)")
    ap.add_argument("--name", default=None, help="short content name for output/<name>_<LANG>.mp4")
    ap.add_argument("--lang", default="en", help="target language code (en default; e.g. ar, ru, fr, es)")
    ap.add_argument("--no-language-code", action="store_true", help="don't send language_code (eleven_multilingual_v2)")
    a = ap.parse_args()
    job = job_paths(a.job)
    jb = ["--job", str(job["job"])]
    var = [] if a.lang == "en" else ["--variant", a.lang]
    if a.lang == "en":
        a.voice = a.voice or GEORGE
        a.model = a.model or "eleven_multilingual_v2"
    for s in a.stages:
        print(f"=== {s} ===", flush=True)
        if s == "pick":
            ch = pick(job, a.lang, a.voice, a.model)
            print(f"voice {ch.get('voice_name')} ({ch.get('voice')}), model {ch.get('model')}")
            continue
        if s == "voice" and a.lang != "en":
            from tcommon import load_json, variant_paths
            cp = variant_paths(job, a.lang)["dir"] / "choice.json"
            ch = load_json(cp) if cp.exists() else {}
            if (a.voice in (None, "auto") or a.model in (None, "auto")) and not (ch.get("voice") and ch.get("model")):
                ch = pick(job, a.lang, a.voice, a.model)  # nothing picked yet (pick stage not run)
            a.voice = ch.get("voice") if a.voice in (None, "auto") else a.voice
            a.model = ch.get("model") if a.model in (None, "auto") else a.model
            a.no_language_code = a.no_language_code or a.model in NO_LANGUAGE_CODE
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
