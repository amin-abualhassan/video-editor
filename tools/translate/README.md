# tools/translate — reel translation (voice + on-screen text)

Turns a downloaded reel into the same reel in another language: same footage, cuts, length, music and layout;
speech dubbed with an ElevenLabs stock voice; every on-screen text removed and re-set in the target language.
No Resolve. Entry point: `/translate-reel <url> [language=xx]`, `/translate-reel reuse language=xx [voice=auto|<id>]`
(another language for the reel already in the job folder), or `run.py` stages (see `python run.py --help`).

| script | does | venv |
|---|---|---|
| `fetch.py` | yt-dlp best quality -> `source/` (read-only, sha256), `work/probe.json` | tools-venv |
| `transcribe.py` | WhisperX large-v3 via `tools/_whisperx_worker.py` (auto language, explicit to alignment) | whisperx-venv |
| `separate.py` | Demucs htdemucs two-stem -> `stems/vocals.wav`, `stems/background.wav` | montage-venv |
| `ocr.py` | EasyOCR at N fps, every detection | montage-venv |
| `ocr_tracks.py` | group detections into tracks (text + place + time) | system |
| `eleven.py` | ElevenLabs REST: account / models / voices / Voice Library search + add; TTS with timestamps | system |
| `tts.py` | one clip per segment, request stitching, word timings, slot fit, cache, credit ledger | system |
| `verify_tts.py` | WhisperX re-transcription of each clip vs script | whisperx-venv |
| `assemble_voice.py` | clips on the timeline -> `voice_en.wav`, `words_en.json`; overlap check | system |
| `mix.py` | background at source level + voice matched to source voice loudness; ducking only where needed; -14 LUFS / -1 dBTP | montage-venv |
| `track.py` | per text event: peak frame, ink box, per-frame (dx, dy, match score, opacity) | montage-venv |
| `inpaint.py` | per-frame masks from tracks; LaMa, or a smooth push-pull fill where the surround is flat | montage-venv |
| `overlay.py` | HyperFrames composition (layout measured from the source, per-language fonts and fit check, animation from tracks, karaoke captions) -> ProRes 4444 MOV with alpha | montage-venv + npx hyperframes@pin |
| `render.py` | composite + H.264 High CRF 18 / AAC 192k, +faststart | system |
| `qa.py` | container, loudness, voice timing, OCR check per script (Latin/Cyrillic/Arabic: no source language, no stray English/Latin), readability coverage per event, contact sheets | montage-venv |
| `clean_check.py` | bright LaMa fragments inside removed-text areas of the clean plate | montage-venv |
| `scripts_md.py` | `source_script.md`, `script_en.md`, `script_<lang>.md` (German / English / target) | system |

Lessons (first job, Lichtverse "deutsches vs. arabisches Gehirn", 2026-11-11):
- Creator tier refuses `pcm_44100`; request `mp3_44100_192` and decode locally.
- `eleven_v4` is listed but documented for Text-to-Dialogue; stitching on TTS unconfirmed -> `eleven_multilingual_v2`.
- WhisperX VAD drops mixed-language read-outs (Arabic words + German glosses); transcribe gaps from the vocal stem.
- Full-track re-transcription of the dub skips sentences; verify each clip separately.
- Template-match score >= 0.5 is the gate for "this text is on screen"; without it a later text in the same place
  keeps an old event "visible" (and its mask can erase other graphics).
- Smooth push-pull fill only when the surround is truly uniform (std < 1.2); near glows it extrapolates blobs.
- HyperFrames snapshots with `--against <source>` give render|reference pairs; never use `--describe` (cloud).
- Chrome baseline at line-height 1: Anton 0.92 x size, EB Garamond 0.86 x size.
- Full inpaint runs chunked (300 frames, resumable, waits while free RAM < 4 GB). Never run it next to the
  HyperFrames render: together they exhausted RAM and the run was killed.
- Seeking ffmpeg for a chunk needs `-fps_mode passthrough`, or the first frame is duplicated and the whole chunk
  is one frame late. The 6-frame overlap seam check (source hash + result diff) caught it.
- Text on a solid box (table rows, bordered labels): `fill: "flat"` repaints row by row from the box tone left and
  right of the gloss. LaMa copies nearby arrows into the box; a 2-D fill drags the border glow inward.
- Keep separator dots (`kataba · Buch`) outside gloss masks: measure the dot columns before setting boxes.
- PNG-sequence renders park every frame on disk (~43 GB for 172 s at 1080x1920); MOV streams at `--workers 1`.
- The filter graph drops colour primaries/transfer; `setparams` at the end of the graph keeps bt709 tags.

Second language (Arabic, Jordanian, same job; `--variant ar` / `run.py --lang ar`):
- A variant reuses the clean plate, tracks and stems; its files live in `work/<lang>/`, output `<name>_<LANG>.mp4`.
- Library voice: `GET /v1/shared-voices?search=<voice_id>` gives `public_owner_id`, labels, `rate` and verified
  languages (Evan: american/en, but verified ar-levantine on turbo v2.5). Add with `POST /v1/voices/add/{owner}/{id}`.
- Model shoot-out on the first two lines (WhisperX ar round trip, CER): eleven_v4 0.000, v3 0.016, multilingual_v2
  0.033, turbo_v2_5 0.097. v4 accepts previous/next_text + language_code; v3 refused stitching on one line.
- v4 Arabic is slower than German timing and its `speed` setting barely changes the result -> rephrase, then atempo
  (`--tempo-fallback`); v4 pauses long at colons, so short glosses use a comma. Changing a line re-keys its stitched
  neighbours; `--reuse-unchanged` keeps their audio (no extra credits).
- WhisperX Arabic writes dialect in MSA spelling (لسا/لسه، وهاد/وهذا، تالتاً/ثالثا، digits): judge real word errors,
  not spelling. Accent marks must start a token (`{b}والفعل`, not `و{b}الفعل`) or they show in captions.
- Arabic text: Cairo (one variable font, 200-1000), dir=rtl, no letter-spacing (it breaks joins), fit-to-width in the
  browser (`.in` span) because Arabic shaping only exists there; Chrome baseline 1.08 x size at line-height 1.
  Latin names inside Arabic: `<bdi>`; long Latin references get their own LTR line.
- A shorter target text exposes clean-plate areas the English covered: check LaMa fills under every target layout
  (the iqd/aqd dot copies and the VERRAET umlaut halo were found this way and fixed for both languages).

Russian and French (same job, 2026-11-13; `run.py pick ... --lang ru|fr`, one line: `/translate-reel reuse language=xx`):
- `eleven.py library --lang xx` ranks the Voice Library for native adult male narrators with no credit multiplier
  (`include_custom_rates=false`, `rate` 1); `run.py pick --voice auto --model auto` adds the voice and runs the
  two-line model shoot-out -> `work/<lang>/choice.json`. RU: Georgy (MYw0upsxdtxs1n97djly), FR: Jérémy
  (f37Tyb9RuhPPJKa60pUr). All four models round-tripped both languages perfectly (CER 0); v3 refused stitching; ties
  go to the quality rank v4 > v3 > multilingual_v2 > turbo_v2_5 (a duration tie-break once picked turbo by 0.16 s).
- Fonts: Anton has no Cyrillic -> `overlay.LANG_FONTS["ru"]` = Sofia Sans Extra Condensed 900 (closest weight and
  width of the free Cyrillic condensed grotesques; 1.311x size = Anton's cap height, baseline 0.80). EB Garamond
  covers Cyrillic and French. Neither has U+202F: French narrow no-break spaces render as U+2009 inside a no-wrap span.
- Fit check before spending credits: `overlay.py --only-build --variant xx` (builds without captions when the voice
  doesn't exist yet) warns past 10 % shrink. Cyrillic caps run ~1.45x the German width: reword first; one-word labels
  in empty background get a per-event `maxw` (checked on the clean plate); table glosses are bounded by the row
  number (библиотека -> читальня, bibliothèque -> biblio on screen; the voice keeps the full word).
- Georgy on v4 speaks ~4.6 syllables/s: estimate each line from its syllable count before the first pass. Short
  transliteration lines are slow (about 1 s per Arabic word), stress marks slow v4 further; seeds barely change
  duration; v4 pauses long at colons (comma in glosses) and after a sentence-initial adjective ("Правое | видит").
- Whisper ru: unstressed endings (левое/левая, эта/это) and a swallowed onset ("По-арабски") are not TTS errors;
  on a German brand read out (the URL) it hallucinates subtitle credits: re-check that clip with `--language de`.
- Captions (ru/fr): a standalone dash joins the previous word, and a phrase never ends on a preposition/particle
  (`overlay.GLUE`). Russian on-screen text: no-break space before dashes, hyphenated words never break.
- TTS text drops U+202F ("dire :" is sent as "dire:"), so caption tokens and spoken words still pair up 1:1.
