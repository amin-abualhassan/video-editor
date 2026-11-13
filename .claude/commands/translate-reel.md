---
description: Translate a reel (voice + on-screen text) into another language, end to end -> output/<name>_<LANG>.mp4
argument-hint: <url>|reuse [language=en|ar|ru|fr|es|...] [voice=auto|<library voice id>] [model=auto|<model id>] [dialect/style notes]
---
Translate the reel given in `$ARGUMENTS` with the pipeline in `tools/translate/` (read `tools/translate/README.md` first).

Arguments:
- First word: a reel URL, or `reuse` = another language for the reel already in the job folder (reuses the source,
  transcript, clean plate, tracks, stems and inventory: no re-download, re-transcription or re-inpainting).
- `language=<code>` (default `en`). `voice=auto` (default for non-English: best native adult male narrator in the
  Voice Library with no credit multiplier, added to the account) or a voice id (library ids are added when missing;
  English default George `JBFqnCBsd6RMkjVDRZzb`). `model=auto` (default for non-English: shoot-out on the first two
  lines, WhisperX round trip, lowest CER; ties -> stitching accepted, then quality rank v4 > v3 > multilingual_v2 > turbo_v2_5). Anything else = dialect
  or style notes for the translation. Positional `[language] [voice-id]` after the URL still work.

Run end to end without stopping; log every decision as one line in `<job>/work/decisions.md`. Hard blockers only:
the video can't be downloaded; the ElevenLabs key is rejected or out of credits; a language would cost more than
10,000 credits; free disk on C: would drop below 15 GB; an install outside `~/.cache/video-editor/` venvs. On a
blocker, stop with the exact error and the one action needed. One heavy process at a time (inpaint, overlay render,
OCR); wait while free RAM < 4 GB; check free disk before each overlay render (~2.5 GB each).

Job folder: `C:/Users/Vector/Videos/DavinciResolve/videoTranslation/` (the `.env` with `elevenlabs=sk_...` lives
there; scripts read it, never print it). Pass `--job <folder>` to every stage and `--lang <code>` to language stages.

New reel (URL):
1. `python tools/translate/run.py fetch --url <url> --job <folder>` then `run.py analyze --job <folder>`.
2. Look at `work/contact/sheet_*.jpg`; read `work/asr_src/words.json` via a script (lines, not dumps) and
   `work/ocr_tracks.txt`. Fill gaps the VAD missed by transcribing the vocal stem (`transcribe.py --audio`).
   Write `work/inventory.json` (one event per on-screen text: t0/t1, ink box, pad, font anton|it|serif, align,
   German, English HTML, glow, keepout/clip/track; `fill: "flat"` for text on solid boxes). Leave logos, scripts the
   viewer can read, numbers, URLs and photographed products untouched. Check masks on a frame contact sheet, then
   `run.py track clean --job <folder>` (chunked, resumable; never alongside a render).
3. English script `work/script_en.json` (`en`), then `run.py voice mix overlay render qa docs --name <short-name>`.

Another language (`reuse`, or after step 2):
4. Check the job's state first (outputs, `work/*/qa/qa.json`) and report it. Translate from the source transcript
   (cross-check `work/script_en.md`), natural spoken language, the source's register (Sie -> вы/vous/usted), names
   transliterated by convention, brands kept. Write `work/<lang>/script.json` (`tx`, `{g}`/`{b}` accents at token
   start, `tts` when the spoken form differs: letter names, stress marks, the URL) and `work/<lang>/inventory.json`
   (the English inventory + `tx` per event, `sources_html`; RTL: `ar_anchor`/`ar_scale`/`ar_dy`). Keep the generator
   script for the texts in the scratchpad, not in the repo.
5. Fonts: the role fonts must cover the script (`overlay.LANG_FONTS` swaps per language; Russian: Sofia Sans Extra
   Condensed 900 for Anton). Check fit before any credits: `overlay.py --only-build --variant <lang>` warns when a
   text needs more than 10 % shrink -> reword, rebalance lines, or (one-word labels in empty background, checked on
   the clean plate) a per-event `maxw`. Snapshot (`--snapshot t1,t2,...`) and look at the composite on the clean plate.
6. `run.py pick --lang <code> --voice auto --model auto` (or the ids given) -> `work/<lang>/choice.json`.
7. `run.py voice mix --lang <code>`: rephrase overflowing lines first (v4 pauses long at colons: use commas in short
   glosses), atempo <= 1.12 only for leftovers; retry clips with missing/extra/mispronounced words up to 2 times
   (dialect spellings, digits, letter names and unstressed-vowel spellings in the round trip are fine).
8. `run.py overlay render qa docs --lang <code> --name <same-name>`; review every OCR flag, the readability coverage
   and the contact sheets (`work/<lang>/qa/`); fix and re-render (max 2 passes). Then delete `work/<lang>/overlay.mov`.
9. Report: output path, voice (name + id), model, credits (`work/<lang>/tts/credits.json` + model test), font swaps,
   simplifications, `work/script_<lang>.md`.
