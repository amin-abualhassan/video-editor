# Job: Translate an Instagram reel into English (voice + on-screen text)

This is a standalone job. Use this folder's `CLAUDE.md` for machine facts and the existing environments:
- the WhisperX env (CUDA on the RTX 5080);
- the montage env (Demucs, OpenCV);
- pinned HyperFrames.

**DaVinci Resolve isn't needed.** Build the whole result with scripts and ffmpeg.

## Goal

Take **https://www.instagram.com/reels/DfiJttQICH4/** and produce the same reel, with the same footage, cuts, length, music and layout, but fully in English:
- **Speech:** all of it dubbed into natural English with an ElevenLabs **male** voice.
- **On-screen text:** all of it replaced with English, in the same place, style and timing.

The result must be ready to send to my family as-is. I won't edit it.

## Autonomy

- **Run end to end without stopping.** Make your own decisions and log each one as a line in `work/decisions.md`.
- **Only these hard blockers may stop the job:**
  - you can't get the video file;
  - the ElevenLabs key is rejected, or the account is out of credits;
  - a needed install falls outside the pre-approved venvs.

  If one happens, stop with the exact error and the single action you need from me.

## Folders and secrets

- **Job folder:** `C:\Users\Vector\Videos\DavinciResolve\videoTranslation\`. Create `source\`, `work\` and `output\` inside it.
- **API key:** it's in that folder's `.env` as `elevenlabs=sk_...`. The variable name is lowercase `elevenlabs`, not `ELEVENLABS_API_KEY`.
  - Read it inside scripts only.
  - Never print, log, echo or copy it, and never put it on a command line.
  - Never commit it, and make sure no repo can pick up that `.env`.
- **Scripts:** put them in `tools/translate/` in this repo, parameterised by URL, target language and voice, so they can be reused.

## 1. Get the video

1. **Download it** with yt-dlp, installed into `~/.cache/video-editor/tools-venv`, at the best available quality, into `source\`. Never modify the downloaded original.
2. **If Instagram requires a login:** retry with `--cookies-from-browser firefox`, but only if Firefox is installed. Don't try Chrome; its cookies can't be read on Windows.
3. **If it still fails,** that's a blocker. Ask me to save the reel into `source\`.
4. **Probe it:** resolution, fps, duration and audio streams.

## 2. Understand the reel

**Structure.** Make a contact sheet at about 2 fps and describe:
- who speaks, and whether they're on camera or a voiceover;
- the music and sound effects;
- every on-screen text event.

**Speech.**
- Transcribe it with the WhisperX env: large-v3, CUDA, word timestamps. The language is probably German, but detect it rather than assume. Then pass it explicitly to alignment.
- Correct obvious transcription errors using context and the on-screen text.
- Note the number of speakers and their gender.

**On-screen text inventory.**
- OCR frames at about 4 fps with EasyOCR, using the source language plus English, in the montage env. Confirm the results by looking at the frames.
- For every text event, record:
  - the text itself;
  - its start and end frame;
  - its bounding box;
  - its style: font look and weight, size, colour, outline or shadow, background box (colour, opacity, corner radius), alignment;
  - its animation: pop-in, word-by-word, typewriter, and so on;
  - whether it's burned-in captions of the speech.
- Leave non-text graphics, emojis, logos and the creator's watermark exactly as they are.

**Write `work/source_script.md`:** the timed transcript plus the text inventory.

## 3. Translate

- **Natural spoken English,** the way a native speaker would say it, not word for word.
  - Keep the meaning, tone, humour and names.
  - Translate religious and cultural expressions into natural English equivalents. Keep a widely known term only if English would lose the meaning.
- **Speech lines must fit their timing.** Each English line should take about as long to say as its original segment, at roughly 2.5–3 words per second. Rephrase shorter rather than cram.
- **Short lines are fine.** English usually comes out shorter than German. If a line runs well short of its slot, keep a natural pace and let the pause sit at the end. Never slow the voice down to fill time.
- **On-screen text must fit its original box.** Shorten it if needed.
- **Write `work/script_en.md`:** original and English side by side, with timings.

## 4. Voice (ElevenLabs)

**Choose the model and voice.**
- Using the key, check the current API: `GET /v1/models` and `GET /v1/voices`, plus the docs.
- **Model:** the best-quality English-capable model the account allows. `eleven_multilingual_v2` is the default; only use a newer one if it's available and clearly better.
- **Voice:** a **stock male voice** that suits the speaker's age and tone. **Don't clone the original speaker's voice.**
- If there's more than one speaker, give each a distinct stock voice that matches their gender.
- Log the model and voices you chose.

**Generate the speech.**
- Make one clip per speech segment.
- Use request stitching (`previous_text` / `next_text`) so the delivery stays consistent from line to line.
- Use the with-timestamps endpoint to get English word timings. You'll need them for synced captions.

**Fit each clip to its slot.**
- It starts where the original segment starts.
- If it runs into the next line, rephrase it first. Only then speed it up, by **≤ 1.12×**, using the voice's `speed` setting if the API supports it, otherwise ffmpeg `atempo`.
- Lines never overlap, and the last one ends before the video does.

**Verify.**
- Re-transcribe every generated clip with WhisperX and compare it to the English script.
- Regenerate any clip with missing, extra or mispronounced words, up to 2 retries.
- The whole reel should use no more than a few thousand characters of credit.

## 5. Audio mix

**Remove the original voice.** Split the original audio with Demucs (htdemucs, GPU) and keep everything except the voice: music, sound effects, ambience.

**Mix:**
- The English voice sits on top of the original background, at the background's original level.
- Lower the background 3–6 dB under the voice only where clarity needs it.

**Level:** −14 LUFS integrated, true peak ≤ −1 dBTP, 48 kHz.

## 6. On-screen text

**Remove each original text event** using the lightest method that looks clean:
1. **On a solid or flat box:** repaint the box with its own colour and shape, then set the English on it.
2. **Over footage:** inpaint a mask around the text, dilated a few pixels.
   - Use LaMa frame by frame (e.g. `simple-lama-inpainting`, GPU) for static or slow shots.
   - If LaMa flickers or smears on moving shots, use ProPainter.
3. **If neither looks clean:** cover the area with a tasteful box or band that suits the reel's style, and set the English on it.

**Recreate the English text** with HyperFrames, rendered as transparent overlays at the source resolution and exact fps. Match the original's:
- **position**, centred on the original bounding box;
- **font**: find a close free font and save it in `library/fonts/`;
- **size, colour, outline/shadow and background box**;
- **animation and timing**.

Match the original's alignment, and keep line breaks similar. Where an English word is much longer or shorter than the original, rebalance the lines so the block keeps roughly the same shape.

**Burned-in speech captions:** recreate them in English, in the same style, synced to the English voice's word timings.

## 7. Render, QA, deliver

**Render.** Composite with ffmpeg: the cleaned video, plus the text overlays, plus the new audio.
- **File:** `output\<short-content-name>_EN.mp4`.
- **Match the source:** same resolution, fps and length.
- **Encoding:**
  - H.264 High at CRF 18, `yuv420p`, bt709 tags, `+faststart`;
  - AAC at 192 kbps or more.

**QA:**
- **Text:**
  - **No German text left anywhere.** German and English share an alphabet, so script detection won't work. Instead, OCR the output every 0.25 s and compare every detected line against your English text inventory. Fix anything that isn't in the inventory, including leftover fragments at the edges of inpainted areas. Pay particular attention to lines a language detector flags as German, or that contain ä, ö, ü or ß.
  - **Every English text event** is readable for its full duration, sits inside the frame, and doesn't cover faces.
- **Voice:**
  - no overlaps, no clipped words;
  - it ends before the video ends;
  - loudness and true peak are within spec.
- **Video:**
  - duration and fps equal the source;
  - inpainted areas show no visible smears or flicker.
- **Visual check:** look at a contact sheet of the final and fix anything that's off, up to 2 passes.

**Make it reusable.** Save the pipeline as `tools/translate/` with a slash command, `/translate-reel <url> [language]`, so next time it's one line.

**Report (short):**
- the output path;
- the voice and model used, and the characters spent;
- any simplifications, e.g. which text got a cover box instead of inpainting;
- the path to `script_en.md`.

Commit the tools. Never commit media or the `.env`.
