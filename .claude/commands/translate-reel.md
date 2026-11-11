---
description: Translate a reel (voice + on-screen text) into English (or another language), end to end -> output/<name>_EN.mp4
argument-hint: <url> [target-language, default English]
---
Translate the reel at `$ARGUMENTS` (first word = URL, optional second word = target language; default English) with the
pipeline in `tools/translate/` (read `tools/translate/README.md` first). Run end to end without stopping; log every
decision as one line in `<job>/work/decisions.md`. Hard blockers only: video can't be downloaded; ElevenLabs key
rejected or out of credits; an install outside `~/.cache/video-editor/` venvs. On a blocker, stop with the exact error
and the one action needed.

Job folder: `C:/Users/Vector/Videos/DavinciResolve/videoTranslation/<reel-id>/` (the `.env` with `elevenlabs=sk_...`
lives in `videoTranslation/`; scripts read it, never print it). Pass `--job <folder>` to every stage.

1. `python tools/translate/run.py fetch --url <url> --job <folder>` then `run.py analyze --job <folder>`.
2. Look at `work/contact/sheet_*.jpg`; read `work/asr_src/words.json` via a script (lines, not dumps) and
   `work/ocr_tracks.txt`. Fill gaps the VAD missed by transcribing the vocal stem (`transcribe.py --audio`).
3. Write `work/script_en.json` (segments: id, start, end_de, de, en with `{g}`/`{b}` accent marks, optional `tts`
   pronunciation text, `caption:false` where the original shows no captions). Natural spoken target language,
   ~2.5–3 words/s, each line fits before the next segment starts; rephrase rather than cram.
4. Write `work/inventory.json` (one event per on-screen text: t0/t1, ink box, pad, font anton|it|serif, align,
   German, target-language HTML, glow, keepout/clip/track for boxes and sliding rows). Leave logos, Arabic/other
   scripts, numbers, URLs and photographed products untouched. Check masks with a frame contact sheet.
5. `run.py voice mix track clean overlay --job <folder>`: fix any TTS overflow by rephrasing first (speed <= 1.12 only
   after), re-verify flagged clips, look at `work/overlay_snap` / final frames.
6. `run.py render qa docs --name <short-content-name> --job <folder>`; review every OCR flag and the contact
   sheets; fix and re-render (max 2 passes).
7. Report: output path, voice/model and characters spent (`work/tts/credits.json`), simplifications, `script_en.md`.
