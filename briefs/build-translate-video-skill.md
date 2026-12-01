# Job: Turn the reel-translation pipeline into a standalone Claude Code skill

Package what you built in `tools/translate/` (and what you learned in `work/decisions.md` and `CLAUDE.md`) into a **self-contained, portable skill** called `translate-video`. It must work from any folder and any fresh session, with no DaVinci Resolve and no dependence on this repo, this chat or any earlier session.

**Inputs:**
- a video file or link;
- a target language;
- a `.env` containing `elevenlabs=sk_...`.

**Output:** the same video, fully translated into the target language: voice, all on-screen text, and any captions.

Build it, verify it cheaply (§7), then stop and report. Run without stopping, except for the blockers in §7.

**Budget:** this job only *builds* the skill. Don't translate anything into any new language, don't generate any speech, and keep your own token use lean:
- copy and refactor the existing scripts rather than rewriting them;
- keep the docs concise.

---

## 1. Where it lives

**Source of truth:** a new git repo at `C:\Users\Vector\skills\translate-video\`.
- Push it to a **private** GitHub repo with `gh`, if it's authenticated. If not, tell me the one command to run.
- Never commit secrets, media, models or venvs.

**Install for this laptop:** a directory junction `%USERPROFILE%\.claude\skills\translate-video` → the repo folder (`mklink /J`). Edits in the repo then take effect immediately.

**Portable copy:** also produce `dist\translate-video.zip`, containing the skill folder with SKILL.md at its root, so I can upload it to claude.ai as an account skill.

**Leave the old code alone.** `tools/translate/` stays where it is. Copy and refactor; don't move.

## 2. Skill layout

```
translate-video/
  SKILL.md              # < 300 lines: when to use, inputs, the workflow, decision points, rules
  README.md             # for me: install, update, upload to claude.ai, troubleshooting
  reference/
    pipeline.md         # stage-by-stage details, file formats, thresholds
    languages.md        # per-language rules (see §4)
    voices.md           # ElevenLabs voice/model selection, costs, verification
    gotchas.md          # Windows + GPU + memory lessons from decisions.md / CLAUDE.md
  scripts/
    setup.py            # idempotent environment setup + self-check
    run.py              # orchestrator: stages, state.json, resume, guards
    ingest.py  transcribe.py  text_inventory.py  tts.py  mix.py
    inpaint.py  render_text/ (HyperFrames templates)  composite.py  qa.py
  requirements/         # pinned requirement files per venv
  tests/
    selftest.py         # for future use; not run in this job (it would spend credits)
```

SKILL.md should only point to `reference/` files; it should never duplicate them. Refer to scripts as `${CLAUDE_SKILL_DIR}/scripts/...`.

**Frontmatter:**

```yaml
---
name: translate-video
description: Translate a video (file or Instagram/YouTube/etc. link) fully into another language: dubbed voice via ElevenLabs, all on-screen text and captions replaced in place, same footage and timing. Use when asked to translate, dub or localise a video. Runs locally with ffmpeg, WhisperX, Demucs and HyperFrames; no video editor needed.
argument-hint: <video-file-or-url> <target-language> [env=<path to .env>] [voice=<voice_id|auto>] [out=<folder>]
allowed-tools: Bash(python ${CLAUDE_SKILL_DIR}/scripts/*) Bash(ffmpeg *) Bash(ffprobe *)
---
```

**Arguments:** parse `$ARGUMENTS`.
- Accept language names or ISO codes (`French`, `fr`, `Jordanian Arabic`, `ar-JO`).
- **Finding `.env`** if `env=` isn't given, in this order:
  1. next to the input video;
  2. the current folder;
  3. `%USERPROFILE%\.config\translate-video\.env`.
- **Key names:** accept both `elevenlabs=` and `ELEVENLABS_API_KEY=`.

## 3. Requirements the pipeline must meet

Base everything on the version that already works. These are requirements, not suggestions.

### Jobs and caching

- **Job folder:** `<out or next to input>/<content-name>_translation/`, holding `state.json`, `source/`, `work/`, `output/`, plus a `decisions.md` log.
- **The cache is keyed by the source's content hash.** A second language for the same video reuses:
  - the download;
  - the transcript;
  - the text inventory;
  - the background stem;
  - the cleaned (text-removed) video.

  Only the translation, voice, text overlays, composite and QA are redone per language.
- **Resumable:** every stage writes its outputs and updates `state.json`. `run.py` skips finished stages and continues after a crash or restart. Add a `resume` mode for this.

### Guards

- **Memory:** check free RAM before heavy steps, and pause if it's under 4 GB. Run only one heavy process at a time.
- **Video in chunks:** process video in chunks (inpainting in particular). Never hold a whole video in RAM.
- **Disk:** estimate the space needed and stop if less than 15 GB would remain.

### Stages

1. **Ingest:**
   - Use yt-dlp for links; if a login is needed, retry with Firefox cookies only. Never try Chrome cookies on Windows. Copy local files rather than reading them in place.
   - Probe the result.
2. **Transcribe:** WhisperX large-v3 with word timestamps; auto-detect the language, then align explicitly; count speakers and note each one's gender.
3. **Text inventory:**
   - OCR plus tracking finds every on-screen text event: text, frames, bounding box, style, animation, and whether it's a karaoke caption.
   - The model confirms it from contact sheets.
4. **Translate:** done by the model in-session, writing `work/script_<lang>.json`. A script then validates the timing and box-fit constraints and reports any overruns.
5. **Voice:** see `voices.md`. Verify every clip with a WhisperX round-trip.
6. **Mix:** Demucs removes the original voice and keeps music, sound effects and ambience. Level to −14 LUFS, true peak ≤ −1 dBTP.
7. **Text removal:**
   - Flat boxes are repainted; text over footage is inpainted with LaMa, falling back to ProPainter if LaMa flickers, then to a styled cover box.
   - Runs chunked and resumable.
8. **Text render:** HyperFrames overlays at the source resolution and exact fps, with fonts that cover the target script; karaoke captions follow the target voice's word timings.
9. **Composite:** same resolution, fps and frame count as the source; H.264 CRF 18, yuv420p, bt709, `+faststart`; AAC ≥ 192 kbps.
10. **QA:**
    - OCR leftover check: script-aware where the scripts differ, and an inventory comparison where they share one.
    - Loudness, overlaps, durations.
    - The model reviews contact sheets.
    - Up to 2 fix passes.
11. **Report:** output path, voice and model, credits used, simplifications, path to the script.

### Secrets

- Read the key only inside scripts.
- Never print, log or echo it, never pass it on a command line, never commit it.
- Mask it in error messages.

### Costs

- Estimate credits before generating any speech.
- The default cap is **10,000 credits per language**. Stop and ask if it would be exceeded.

## 4. `reference/languages.md` (generalise what you learned)

**Translation:**
- Write natural spoken language, not literal text.
- Translate from the **original** language. Cross-check against any existing translations of the same job.
- Match the source's register (du/Sie → tu/vous, ты/вы, …).
- Handle names consistently: conventional transliteration for non-Latin scripts; brands stay in their original script.

**Timing:**
- Speech has to fit its slot. Rephrase first, then speed up by no more than 1.12×.
- Never slow speech down to fill time; a short line just ends early.

**Fonts:** the font must cover the target script; swap to the closest free font if it doesn't, and log the swap. Covers Latin with diacritics, Cyrillic, Greek, Arabic, Hebrew, Devanagari and CJK.

**Right-to-left scripts** (Arabic, Hebrew, Persian, Urdu):
- `dir="rtl"`, rendered in HTML only, never ffmpeg drawtext.
- Mirror edge alignment, and keep the box position.
- Arabic: dialect choice; add tashkeel only where a word would otherwise be mispronounced.

**Language-specific typography:**
- French: a narrow non-breaking space before `! ? : ;` and « » quotes.
- German: „ “ quotes.
- Spanish: ¿ ¡ marks.
- CJK: no spaces, and line breaks that respect word boundaries (kinsoku rules for Japanese).

**Length:** many languages run longer than English. Shorten and rebalance lines before shrinking text, and never shrink by more than 10%.

## 5. `reference/voices.md`

**Voice:**
- `voice=` given: use that voice. Add it from the Voice Library through the API if needed (`POST /v1/voices/add/{public_user_id}/{voice_id}`).
- `voice=auto` (the default):
  1. Look for a native-speaker voice in the Voice Library for the target language, matching the source speaker's gender and age, in a narration or conversational style, available on the plan, and with **no credit multiplier**.
  2. Fall back to a stock voice on a multilingual model.
- With several speakers, give each one a distinct voice.
- Never clone the original speaker's voice.

**Model:** the best model on the account that supports the language. If more than one qualifies, voice the first two lines with each, then keep the model with the lower WhisperX error rate.

**Generation:** stitch the clips with `previous_text` / `next_text`, and use the with-timestamps endpoint.

**Logging:** record the voice name and ID, the model, and the credits used.

## 6. Setup and portability

**What `scripts/setup.py` does:**
- Checks ffmpeg/ffprobe, Python, uv, Node ≥ 22 and git. For anything missing, it prints the exact `winget` command and does **not** install it system-wide.
- Creates venvs under `%USERPROFILE%\.cache\translate-video\` from the pinned requirement files.
  - torch is the CUDA build matched to the GPU (cu128 or newer for RTX 50-series), verified with a real GPU operation; it falls back to CPU automatically.
- Pins HyperFrames; pre-downloads the models (WhisperX large-v3, alignment models on demand, LaMa, EasyOCR, Demucs); runs a quick self-check.

**Reuse what's already installed.** If the existing environments (`~/.cache/video-editor/whisperx-venv`, the montage venv) and the downloaded models already satisfy the pinned requirements, `setup.py` should reuse or link them instead of downloading everything again. It should only build new venvs on a machine that doesn't have them.

**Portability:**
- No hard-coded user paths. Derive everything from `%USERPROFILE%`, `${CLAUDE_SKILL_DIR}` and the job folder.
- Windows hygiene from `gotchas.md` applies throughout: `PYTHONUTF8=1`, `Scripts/python.exe`, quoted paths.

## 7. Verify cheaply, then report

These checks must not spend ElevenLabs credits or produce any new language. Don't call text-to-speech, and don't re-run transcription or inpainting.

**1. Static checks.**
- Every script passes `py_compile` and prints `--help`.
- SKILL.md frontmatter parses.
- `/translate-video` appears in a fresh session's skill list.

**2. Setup self-check.** Run `setup.py --check`. It confirms the envs, GPU, ffmpeg, HyperFrames and models are present, reusing what's installed and downloading nothing large.

**3. Key check.** Validate the key with a free, read-only API call (e.g. the user/subscription endpoint). No generation.

**4. Replay test (no API calls).**
- Import the existing English job into the skill's job format: write a `state.json` that marks the finished stages, linking the existing assets, not copying them.
- Then run `run.py resume`, so it redoes only the composite and QA.
- The result must match the existing `_EN.mp4`: same frame count and duration, and visually identical on a contact sheet.
- Delete the replay output afterwards.

**5. Dry run.** Run `run.py --dry-run` on the original reel file with a new language code (e.g. `es`), from a new folder outside this repo.
- It must stop before any paid or heavy step.
- It prints the parsed arguments, the `.env` it found (path only, never the key), the cache hits, the planned stages and the credit estimate.
- It creates no outputs.

**Hard blockers** (stop with the error and the single action you need from me):
- the key is rejected;
- an install falls outside the venvs;
- `gh` isn't authenticated (the push only; finish everything else first).

**Report:**
- the repo path and GitHub URL;
- the install method;
- the zip path;
- the verification results (credits spent should be 0);
- how to update the skill later;
- how to upload the zip to claude.ai.
