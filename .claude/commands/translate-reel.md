---
description: Translate a reel (voice + on-screen text) into another language, end to end -> output/<name>_<LANG>.mp4
argument-hint: <url> [language=en|ar|...] [voice-id] [dialect, e.g. "Jordanian"]
---
Translate the reel at `$ARGUMENTS` with the pipeline in `tools/translate/` (read `tools/translate/README.md` first).
Words: 1 = URL; 2 = target language code (default `en`); 3 = ElevenLabs voice id (default George
`JBFqnCBsd6RMkjVDRZzb` for English); the rest = dialect/style notes for the translation. Run end to end without
stopping; log every decision as one line in `<job>/work/decisions.md`. Hard blockers only: the video can't be
downloaded; the ElevenLabs key is rejected or out of credits; an install outside `~/.cache/video-editor/` venvs.
On a blocker, stop with the exact error and the one action needed.

Job folder: `C:/Users/Vector/Videos/DavinciResolve/videoTranslation/<reel-id>/` (the `.env` with `elevenlabs=sk_...`
lives in `videoTranslation/`; scripts read it, never print it). Pass `--job <folder>` to every stage, and
`--lang <code>` (plus `--voice`, `--model`) to the language stages. A second language for an already-translated reel
reuses its clean plate, tracks and stems: start at step 3.

1. `python tools/translate/run.py fetch --url <url> --job <folder>` then `run.py analyze --job <folder>`.
2. Look at `work/contact/sheet_*.jpg`; read `work/asr_src/words.json` via a script (lines, not dumps) and
   `work/ocr_tracks.txt`. Fill gaps the VAD missed by transcribing the vocal stem (`transcribe.py --audio`).
   Write `work/inventory.json` (one event per on-screen text: t0/t1, ink box, pad, font anton|it|serif, align,
   German, English HTML, glow, keepout/clip/track; `fill: "flat"` for text on solid boxes). Leave logos, scripts the
   viewer can read, numbers, URLs and photographed products untouched. Check masks on a frame contact sheet, then
   `run.py track clean --job <folder>` (chunked, resumable; never alongside a render).
3. Voice for a library voice not in the account: find its `public_owner_id` via `GET /v1/shared-voices?search=<id>`,
   read accent/gender/verified languages and `rate`, add it with `POST /v1/voices/add/{owner}/{voice}`.
   Model: best Arabic/target-capable model on the account; if several qualify, voice the first two lines with each
   (`tts.py --only s00,s01 --out-dir work/<lang>/modeltest/<model>`), round-trip with `verify_tts.py --dir`, keep the
   lowest CER.
4. Write the script: English -> `work/script_en.json` (`en`); other languages -> `work/<lang>/script.json` (`tx`),
   translated from the source (cross-check the English), natural spoken dialect, `{g}`/`{b}` accents, tashkeel only
   where needed. On-screen: `work/<lang>/inventory.json` = the English inventory with `tx` per event (+ `ar_anchor`
   right edges for blocks that sat against an edge, `ar_scale`/`ar_dy` nudges, `sources_html`).
5. `run.py voice mix overlay --lang <code> --voice <id> --model <model> --job <folder>`: rephrase overflowing lines
   first; only then <= 1.12x (API speed, or atempo where the model ignores it); retry clips with missing/extra/
   mispronounced words up to 2 times (dialect spellings in the round trip are fine).
6. `run.py render qa docs --lang <code> --name <short-content-name> --job <folder>`; review every OCR flag and the
   contact sheets (`work/<lang>/qa/` or `work/qa/`); fix and re-render (max 2 passes).
7. Report: output path, voice/model, credits (`work/<lang>/tts/credits.json`), simplifications, `script_<lang>.md`.
