# Montage mode: full spec

Instagram music montages (`/montage`, `/montage-revise`, `/montage-status`). The talking-head pipeline and its rules in CLAUDE.md are unchanged. **For montage jobs only, the rules here win wherever the two conflict.**

## 1. What the user wants

**Inputs:** a footage folder, plus any mix of:
- a music file;
- a reference video (usually an Instagram export of an edit they like);
- a text brief;
- content: a hook line, a quote, captions, a voiceover or a script.

**Deliverables**, produced without checking in:
1. an **editable Resolve timeline** of the montage, with real clips on real tracks;
2. a **finished Instagram-ready MP4**, rendered from that timeline;
3. a **cover image** and a **caption file**.

**Defaults:**
- an Instagram Reel, 9:16 at 1080×1920;
- 15–30 s long, cut from the best part of the song;
- the reference's style, if one was given.

**The only reasons to stop and ask:**
- There's no music, `library/music/` is empty, and the user didn't ask for a no-music or natural-sound edit.
- Something needs an install outside the venvs (winget or anything system-wide), a paid service, or an upload of the user's footage.
- The core path is broken: Resolve is unreachable (e.g. the bridge is down), import fails, or the render fails twice.

For everything else, decide and do it. Log each decision as one line in the job's `decisions.md`, then move on. The `review` option adds one stop after the treatment (M5).

## 2. Montage rules that override the talking-head rules

- **Autonomy.** No decision points by default.
- **Final export is part of the job.** Render the MP4 from the Resolve timeline. The Resolve timeline stays the editable master.
  - Every pre-rendered piece (inserts, overlays) sits on its own track above the untouched source clips.
  - Every pre-rendered piece is listed in the plan, so it can be regenerated.
- **Degrade, don't block.** If an enhancement fails twice, use a simpler version, log it in `decisions.md`, and continue. Enhancements include text behind the subject, auto-reframe, grid animation and fancy transitions. Simpler versions: a hard cut, text in front of the subject, a static grid.
  - The "stop after two failures" rule applies only to the core path: probe → catalog → plan → build → render.
- **Pre-approved installs.** Create venvs under `~/.cache/video-editor/` and pip/npm-install into them or into this project without asking. Still ask before winget or anything system-wide.
- **Privacy.** Everything runs locally. Never upload footage, audio, voice or face to any cloud service or API without asking. That includes HyperFrames/HeyGen cloud rendering and generation.
- **Source footage is read-only.** Never write into the footage folder.

## 3. Resolve and bridge constraints

**Free Resolve 21.0.4.**
- Studio-only features: Magic Mask, Smart Reframe, Speed Warp, Film Look Creator, voice isolation, and many Resolve FX.
- Don't rely on any Resolve FX; build effects outside Resolve.

**Bridge sandbox.**
- The bridge imports only from under `C:/Users/Vector` and writes output only under `C:/Users/Vector/Movies`.
- Footage stored elsewhere is analysed in place, read-only.
- Everything that goes into Resolve is created as a working file in the job folder.

**Choose the path by capability.**
- Use the API when it supports a feature.
- Use a generated FCPXML/OTIO import when that keeps features the API lacks (dissolves, keyframed moves).
- Use pre-rendered overlays or inserts only when neither does.
- The verified capability table is in CLAUDE.md ▸ Verified tool facts ▸ Montage probe.

**Playback frame rate.**
- If the API can't set it, don't block: renders use the timeline rate. Add a one-line reminder to the delivery report.
- If `config/resolve-templates/<fps>-vertical.drp` exists, import it for new jobs; it already has the playback rate set.

## 4. Inputs, and what to do with each

- **Footage folder:** any mix of phone and camera clips, photos, orientations, frame rates, HDR and SDR, including subfolders. Photos are usable static with punch-ins, or with a pre-rendered slow pan/zoom.
- **Music:** mp3, wav, m4a, aac or flac, or a video to take the audio from.
- **No music given:** pick from `library/music/` by mood and tempo, and log why. If that's empty and no-music wasn't asked for, stop and ask.
- **Reference video:** analyse its style (M4) and apply it to the user's footage. Never copy its footage or text. Use its music only if the user says so.
- **Brief:** mood, story, place, pace, "less text", and so on.
- **Content:**
  - A hook line, quote or captions become on-screen text.
  - A voiceover file: transcribe it with the WhisperX env, place it, duck the music under it, and caption it.
  - A script with no audio: on-screen text only. No AI voice unless a fully local TTS exists and the user asked for voice.
- **Options:**
  - `format=reel|feed|square|landscape` (reel is 9:16 1080×1920; feed is 4:5 1080×1350; square is 1080×1080; landscape is 1920×1080)
  - `length=`, `section=` (a song time range), `fps=`
  - `text=none|minimal|lyrics|full`, `order=story|vibe`
  - `variants=N`, `review`, `ig-sound`

## 5. Pipeline overview

Every stage writes its output to a file, so a job can resume from any stage.

**Job folder:** `projects/<job>/`, kebab-case, named after the content (e.g. `edinburgh-3-days`).

```
job.json         inputs, options, stage, versions, fps/resolution model, Resolve names
decisions.md     one line per autonomous decision
reference/       contact sheets, style.json, style.md
music/           section.wav, music.json, stems/, lyrics.txt, lyrics.json
selects.json     chosen shots + source ranges
plan/            treatment.md, montage_vN.json  (the multi-track plan: single source of truth)
media/           working files for selected ranges, reframes, rendered inserts, SFX used
graphics/        HyperFrames compositions + transparent renders
resolve/         build_vN.json (readback logs)
qa/              contact sheets, sync report, loudness report
outputs/         <job>_vN.mp4, <job>_vN_nomusic.mp4, cover_vN.jpg, caption.txt
```

**Shared catalog cache:** `~/.cache/video-editor/catalog/`, keyed by content hash, reused across jobs.

**Stages:**
- M1 Ingest & probe
- M2 Catalog
- M3 Music
- M4 Reference → style
- M5 Treatment + plan
- M6 Prepare media
- M7 Build in Resolve
- M8 Render, QA, fix
- M9 Deliver

## 6. Stage details

### M1 Ingest & probe
- **ffprobe every file** (recursively) for:
  - duration, resolution, rotation, orientation;
  - fps, comparing r_frame_rate with avg_frame_rate (they differ → VFR);
  - codec, bit depth, chroma;
  - transfer: HLG `arib-std-b67` or PQ `smpte2084` means HDR;
  - audio streams, creation time, GPS (the QuickTime location tag).
- **Fast content hash:** size + a hash of the first and last few MB.
- **Project fps:** the rate most of the footage shares (24/25/30). High-frame-rate clips (50/60/120) are slow-motion candidates, never the reason to pick 60. Log the choice.
- **Disk guard:** estimate the working files; stop if they would leave less than 10 GB free on C:.

### M2 Catalog (cached)
- **Shot detection** inside long clips (PySceneDetect).
- **OpenCV numbers** on downscaled frames:
  - sharpness (Laplacian variance) and exposure (clipped highlights and shadows);
  - camera motion from optical flow: static, pan, tilt, push, walk or shake, plus direction and a shake score;
  - mean colour and brightness.
- **Vision tags,** from a contact sheet of about 6 frames per shot (~256 px tiles, many shots per sheet). For each shot:
  - subject; place (GPS or an obvious landmark);
  - shot size, time of day, light/weather, mood, dominant colours;
  - hero score (1–5) and the best in/out window;
  - flags: `opener`, `closer`, `grid-friendly`, `behind-subject-friendly`, `motion-left/right/up/down`, `people/faces`.
- **Embeddings:** SigLIP/CLIP image embeddings per shot, for text search ("water", "night lights") and lyric matching.
- **Efficiency:**
  - Vision-tagging runs in the `clip-cataloguer` subagent, which returns compact JSON only.
  - Never look at frames of an already-catalogued clip again.
  - For big folders, filter on the numbers (blurry, shaky, very dark, very short) before vision tagging.

### M3 Music
- **Decode** to a 48 kHz wav.
- **Beats and downbeats:** `beat_this` on the GPU, or librosa as the fallback. Output tempo, beat grid, downbeats and bars.
- **Structure:**
  - accents (strong onsets and hits);
  - energy (RMS per beat);
  - sections (intro, verse, build, chorus, drop, outro) from novelty/self-similarity.
- **The Instagram cut:**
  - Default section: the hook/chorus, or the strongest build into the drop.
  - Start on a downbeat; end on a phrase or downbeat that resolves.
  - Pre-cut `section.wav` with ffmpeg, with ≤20 ms fades at the edit points. Add a longer fade-out only if the ending isn't natural.
  - Record the section's start time in the original track.
- **Lyrics** (only with vocals and when text is wanted):
  1. Separate the vocals with Demucs.
  2. Take the words from `lyrics.txt` if provided (preferred); otherwise transcribe the vocal stem with WhisperX.
  3. Align word timings, then snap each word to the nearest vocal onset within ±60 ms.
  4. Spot-check words against the onsets. Drop any word whose timing looks wrong rather than show it late.
  - Lyrics stay in local files only; never paste them into chat.

### M4 Reference → style
- **Cuts:** scene-detect them; derive the shot-length distribution per music section, and how cuts align with the music (on beat, on downbeat, off-beat; frames early or late).
- **Visual style,** from contact sheets at about 4 fps:
  - text: per word or phrase; font category and weight; colours, size, position; animation (pop, slam, stagger, typewriter); whether it sits behind the subject;
  - layouts: grids, splits, cut-outs;
  - transitions: share of hard cuts; flashes, light leaks, whips, zooms, dissolves;
  - effects: grain, glow, vignette, letterbox, speed ramps;
  - grade: palette, warmth, contrast, saturation;
  - SFX density: whooshes per transition, risers, impacts;
  - hook (first 1.5 s) and ending (loop, logo, fade).
- **Screen recording of an editing app:** crop to the viewer and analyse only that. Use the visible timeline only as a hint about layering and SFX density.
- **Outputs:** `style.json` (machine parameters) and `style.md` (5–10 lines).
- **Without a reference:** derive the style from the brief and the music (genre, energy), recorded the same way.

### M5 Treatment + montage plan
- **`treatment.md`** (short): concept, format, length, fps, song section, arc (hook → build → peak → resolve/loop), text approach, effects budget, grade, SFX approach.
- **`montage_vN.json`** is the single source of truth: V1 shots (clip, source in/out in frames, reframe); upper video tracks (grids, inserts, overlays, flashes, grain); audio tracks (music, SFX, natural sound, VO); text events; effects; LUT.
  - Validate it with `tools/montage/plan.py` before anything else runs.
- **Timing:**
  - Cut on beats.
  - Dense sections (drop, chorus): 1 beat per shot, with an occasional half-beat stutter.
  - Verses: 2–4 beats per shot. Intro and outro: longer.
  - Cut on the beat frame. Cutting 1 frame early on hard hits is a style parameter.
- **Shot selection:**
  - Open on the strongest hero shot with movement.
  - No repeats (except a deliberate stutter), and no jump cuts (same subject and framing back to back).
  - Alternate shot sizes, match motion direction across cuts, and keep brightness continuous.
  - Lyrics: where the catalog has a match, put that shot under the word.
  - End on a shot that loops cleanly back into the opener.
- **Order:**
  - `story`: roughly chronological by creation time (the default for travel footage).
  - `vibe`: shots matched to the music's energy.
- **Effects budget,** scaled to the style:
  - grids at 1–2 moments;
  - text behind the subject at most 1–2 hero moments;
  - flashes or light leaks on section changes;
  - punch-ins on accents.
  - When unsure, fewer.
- **`review`:** stop here; show the treatment and a one-line-per-shot list.

### M6 Prepare media
- **Working files.** For each selected range plus 1 s handles on each side, write a file in `media/`:
  - CFR at the project fps;
  - SDR Rec.709 (tone-map HLG/PQ with zscale);
  - rotation baked in;
  - high-quality H.264 (crf ≈ 14, short GOP), or DNxHR if Resolve struggles.
  - Use originals directly only if they're under `C:/Users/Vector`, SDR, CFR and play smoothly.
- **Slow motion** from 50/60/120 fps: conform the clip's FPS in Resolve if the API allows it; otherwise make a conformed working file. Never use frame interpolation.
- **Reframing to 9:16:**
  - Static subject: a static crop via Zoom/Position in Resolve.
  - Moving subject: a tracked, smoothed crop baked into the working file (saliency/face/person tracking with OpenCV).
  - Keep faces and the key subject inside the safe area.
- **Text:**
  - HyperFrames compositions at the exact timeline resolution and fps, rendered as short transparent overlays (one per phrase or moment).
  - Presets live in `config/montage/text-styles/`: word pop, slam, stagger, typewriter, outline → fill, per-word colour. Set their parameters per job.
  - Fonts go in `library/fonts/` so renders are deterministic.
- **Text behind the subject:**
  1. First check whether HyperFrames' local features can do it.
  2. Otherwise:
     - matte the subject over the exact source range (RVM for people; BiRefNet or SAM 2 for other subjects);
     - render the text;
     - multiply text alpha by (1 − matte) with ffmpeg.
  3. Record the source range in the plan.
- **Grids and splits:**
  - Static: stacked tracks with per-item Zoom/Position, cells starting on successive beats.
  - Animated: a pre-rendered HyperFrames insert on an upper track, above the untouched source clips.
- **Transitions:**
  - Cross dissolves are real Resolve transitions: V1 comes from a generated FCPXML import (verified in the probe).
  - Every other transition is a pre-rendered insert on a transition track above V1, with the hard cut kept on V1 underneath. Each insert covers N frames centred on the cut, at timeline resolution and fps, and is listed in the plan:
    - blends: ffmpeg xfade (fade, fadeblack, fadewhite, smoothleft/right, zoomin, hblur) between the two working files;
    - whip pans: the last and first 4–6 frames of each shot, translated in the catalog's motion direction, with `dblur`;
    - zoom transitions: A scales up with a zoom blur into B.
  - Speed ramps come only from 50/60/120 fps sources, by variable-speed frame selection into a CFR insert, never interpolated. Normal-fps clips keep constant speed, logged.
  - Flashes, light leaks and film burns are overlay clips (`library/overlays/` or generated) with Screen or Add composite.
- **Punch-ins:** split the shot at the accent and give the second part a higher Zoom. No keyframes needed.
- **Film look:**
  - grain as a full-length Overlay or Soft Light overlay;
  - letterbox as an overlay;
  - skip glow and halation unless they can be done as overlays.
- **Grade:**
  - One LUT on all V1 clips.
  - With a reference: a gentle 33³ `.cube` moving the footage's mean colour and contrast toward the reference (Lab statistics transfer on sampled frames). Subtle, with saturation limited.
  - Without one: use `library/luts/`, or a built-in look (`grade.look`): `neutral-warm` (default), or `edinburgh` (overcast stone city: slate-cool shadows, warm sandstone highlights, lifted blacks, saturation −12%).
  - Put the LUT where Resolve can load it, and check it on stills first.
- **SFX:**
  - Sources, in order: `library/sfx/`; the HyperFrames catalog only if it needs no cloud access or API key; otherwise synthesise a kit into `library/sfx/generated/` (whoosh, riser, impact, tick/glitch).
  - Placement: whooshes centred on transitions, a riser into the drop, impacts on big accents, a subtle wind/ambience bed.
  - Match the reference's SFX density.

### M7 Build in Resolve
- **Project and timeline:**
  - One project per job, imported from the template `.drp` if one exists.
  - Timeline `<job> — montage vN`, at the target resolution and fps.
  - Never overwrite an earlier version.
- **Bins:** `Footage`, `Graphics`, `Inserts`, `Music`, `SFX`.
- **Tracks:**
  - V1 is the shots, built with `create_timeline_from_clips`.
  - Upper video and audio tracks: place items at record frames, or import one FCPXML/OTIO if the probe showed it keeps more.
  - Set transforms, composite modes and opacity per item as planned.
- **Audio layout:**

  | Track | Content |
  |---|---|
  | A1 | music |
  | A2–A4 | SFX |
  | A5 | natural sound / VO |

- **Levels:**
  - music peaks around −6 dBFS;
  - SFX 6–12 dB under the music;
  - natural sound around −20 dBFS;
  - VO on top, with the music ducked about 10 dB under it.
  - Use MCP clip volume and fades if they're available; otherwise bake the levels into the audio files.
- **LUT:** on all V1 clips.
- **Markers:**

  | Colour | Marks |
  |---|---|
  | Blue | section changes |
  | Green | text events |
  | Red | anything degraded, with the reason |

- **Readback:** every item on every track must match the plan (track, record in/out, source in/out, transform, composite). Then save.

### M8 Render, QA, fix
- **Render** from Resolve into `outputs/`:
  - H.264 MP4 at the target resolution and timeline fps, about 20–25 Mbps at 1080×1920;
  - AAC, 48 kHz, ~320 kbps.
- **QA:**
  - **File:** resolution, fps, duration equal to the timeline duration, audio present.
  - **Loudness** (ebur128): integrated about −14 LUFS, true peak ≤ −1 dBTP.
    - Fix it by adjusting track levels and re-rendering.
    - If it's still more than 1 LU off after one retry, apply a single gain to the deliverable's audio only, copying the video stream.
  - **Black or frozen frames** at the head, the tail and around cuts.
  - **Sync:** scene-detect the render's cuts against the planned cut frames. Report the mean and max offset; max ≤ 1 frame.
  - **Visual:** look at a 4 fps contact sheet and check:
    - text legibility (contrast, size, time on screen);
    - safe areas (keep text and faces out of the top 14%, the bottom 25% and the right 12%);
    - text covering faces;
    - repeats and jump cuts;
    - colour jumps;
    - reframes that cut off heads.
- **Fix:** up to 2 fix passes. After that, deliver anyway and list what's still imperfect.

### M9 Deliver
- **Files:**
  - `outputs/<job>_vN.mp4`
  - `cover_vN.jpg`: 1080×1920, from the best hero frame, with title text if the style uses text. Keep the important part inside the centre 3:4 area (the profile-grid crop).
  - `caption.txt`: a caption in the user's voice, 5–10 hashtags, a location suggestion and a music credit.
- **No-music version** (the `ig-sound` option, or automatically for a commercial track):
  - also render `<job>_vN_nomusic.mp4` (SFX and natural sound only);
  - write the song section's start time into `caption.txt`.
- **Report (short):** paths; the song section used; length, number of cuts, average shot length; what was simplified and why; the Resolve project and timeline names; the playback-fps reminder if needed.

## 7. Revisions, variants and learning

- **`/montage-revise <job> <notes>`:**
  - Edit the plan into `montage_v(N+1).json`.
  - Regenerate only what changed; reuse cached working files and overlays.
  - Build a new timeline and a new render. Never overwrite vN.
- **`variants=N`:** N different takes (song section, order or pacing) sharing the catalog and working files. Render each; describe how they differ in one line each.
- **Learning:** turn feedback into rules in `config/montage/preferences.md`, and apply them to every future montage.

## 8. Efficiency (usage-limited plan)

- Scripts do the heavy lifting. Decide from compact summaries (catalog JSON, `music.json`, `style.json`), never from raw data.
- Images: small tiles, many per sheet; look at each clip once, ever. Look at full-resolution frames only to judge a specific problem.
- Cache everything by content hash and parameters: catalog, stems, lyrics, working files, overlays, text presets.
- Big folders (hundreds of clips): filter on the numbers and embeddings before any vision tagging.
