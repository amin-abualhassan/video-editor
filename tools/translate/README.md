# tools/translate — reel translation (voice + on-screen text)

Turns a downloaded reel into the same reel in another language: same footage, cuts, length, music and layout;
speech dubbed with an ElevenLabs stock voice; every on-screen text removed and re-set in the target language.
No Resolve. Entry point: `/translate-reel <url> [language]` or `run.py` stages (see `python run.py --help`).

| script | does | venv |
|---|---|---|
| `fetch.py` | yt-dlp best quality -> `source/` (read-only, sha256), `work/probe.json` | tools-venv |
| `transcribe.py` | WhisperX large-v3 via `tools/_whisperx_worker.py` (auto language, explicit to alignment) | whisperx-venv |
| `separate.py` | Demucs htdemucs two-stem -> `stems/vocals.wav`, `stems/background.wav` | montage-venv |
| `ocr.py` | EasyOCR at N fps, every detection | montage-venv |
| `ocr_tracks.py` | group detections into tracks (text + place + time) | system |
| `eleven.py` | ElevenLabs REST: account / models / voices; TTS with timestamps | system |
| `tts.py` | one clip per segment, request stitching, word timings, slot fit, cache, credit ledger | system |
| `verify_tts.py` | WhisperX re-transcription of each clip vs script | whisperx-venv |
| `assemble_voice.py` | clips on the timeline -> `voice_en.wav`, `words_en.json`; overlap check | system |
| `mix.py` | background at source level + voice matched to source voice loudness; ducking only where needed; -14 LUFS / -1 dBTP | montage-venv |
| `track.py` | per text event: peak frame, ink box, per-frame (dx, dy, match score, opacity) | montage-venv |
| `inpaint.py` | per-frame masks from tracks; LaMa, or a smooth push-pull fill where the surround is flat | montage-venv |
| `overlay.py` | HyperFrames composition (layout measured from the source, animation from tracks, karaoke captions) -> PNG sequence | montage-venv + npx hyperframes@pin |
| `render.py` | composite + H.264 High CRF 18 / AAC 192k, +faststart | system |
| `qa.py` | container, loudness, voice timing, OCR no-source-language check, contact sheets | montage-venv |
| `scripts_md.py` | `source_script.md`, `script_en.md` | system |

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
