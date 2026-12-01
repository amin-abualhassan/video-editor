# AI video-editing system: operating rules

Raw talking-head footage goes through three stages: (1) an approved edit, (2) a real DaVinci Resolve timeline, (3) HyperFrames overlays on the tracks above it. The user grades and exports.

**Core rule: never flatten the edit into a rendered file.** Every cut must be a real edit point in Resolve that the user can ripple, roll and slip.

This file is the source of truth. Keep it short and current: fix stale lines rather than appending new ones that contradict them.

## Machine (fixed; don't re-ask, don't "fix")
- Native Windows x86-64. The user works in PowerShell; the Bash tool is Git Bash. **Never use WSL.** Home: `C:/Users/Vector` (`/c/Users/Vector`). Use forward slashes and quote every path.
- `python` is 3.12 (not `python3`). Node 24 and npx, Git, and FFmpeg/ffprobe are installed. Venv interpreters live at `<venv>/Scripts/python.exe`.
- Set `PYTHONUTF8=1` in every script, wrapper and MCP env. Otherwise cp1252 crashes on characters like ✓ and →.
- GPU: RTX 5080 Laptop (Blackwell, sm_120), 16 GB, driver 591.44 (CUDA 13.1). Blackwell needs torch wheels built for CUDA 12.8 or later.
- Disk C: about 38 GB free (2026-11-01). Montage M1/M6 stop below 10 GB free. Check free space before large renders or intermediates. E: (`E:/Imperial_Reel`, removable exFAT) holds that job's proxies, intermediates and exports.
- **Resolve: free edition 21.0.4, pinned.** Never update it and never suggest updating (21.1 drops free-edition scripting). Studio-only features are unavailable: external scripting, noise reduction, voice isolation, most AI tools, output above UHD. Never plan around them.
- Resolve MCP: `C:/Users/Vector/davinci-resolve-mcp` (samuelgursky). It reaches Resolve only through the **in-app bridge**, which the user starts each session with Workspace ▸ Scripts ▸ resolve_bridge. Never re-clone it and never switch it to external scripting.

## Tools outrank this file
Before first use of a tool, read the real sources: the MCP `README.md`, `docs/install.md`, `docs/SKILL.md` and its live tool schema; the `/hyperframes` router skill, then `/hyperframes-cli`, `/talking-head-recut` and `/motion-graphics`; and `npx hyperframes@<pinned> <cmd> --help`. When a real name differs from the expected one, use the real name, tell the user in one line, and record it under "Verified tool facts" below.

## How to work
- **Just do it:** create folders, write scripts, and run read-only or project-local commands without asking. Then report.
- **Ask first before:** installing software (give the winget command), touching `raw/`, deleting anything outside a job's working files, changing Resolve preferences, or anything that could update Resolve.
- **There are only two decision points: the cut review (C) and the graphics plan (E).** In "full auto" mode, skip plan approval, self-review with snapshots within the given time box, and show the plan used at the end.
- Reports are terse: stage, result, key numbers, next step.
- **Failure rule:** if the same approach fails twice, stop. Report the exact error, a diagnosis, and at most two options.
- **Script-first:** anything done twice becomes a `tools/` script with `--help`. Prefer those scripts over ad-hoc code.
- **Context economy:** read `lines.tsv`, never `words.json`. Query large files with scripts; never `cat` them.
- **Long footage (over 20 min):** decide cuts in chapters of about 5 min with a small overlap, then merge.
- When you learn something non-obvious about the footage, machine or tools, record it here.

## Layout
`config/versions.json` (pins) · `config/editing-style.md` (cut preferences, grows from feedback) · `config/brand/` (frame.md/design.md, fonts, logo) · `tools/` · `projects/<job>/{job.json, raw/, probe.json, transcript/, edit/, resolve/, graphics/, outputs/}`. Git versions scripts, configs and cut lists. Media is gitignored.

## Pipeline
**A. Intake**
- **Copy (never move)** the clip to `projects/_incoming/<hash8>/raw/` and verify its SHA-256 into `raw.sha256`.
- Write `probe.json`: codec, profile, bit depth, chroma, resolution, rotation, r/avg frame rate, audio streams and duration.
- Flag VFR (r ≠ avg frame rate) and codecs that are risky in free Resolve on Windows (for example 10-bit 4:2:2 HEVC). *Offer* a CFR DNxHR or ProRes intermediate; never make one unasked.
- After transcription, rename the job to a short kebab-case content title. Never use the camera filename, a date or a stage name.

**B. Transcribe** (`tools/transcribe.py`)
- WhisperX `large-v3` with word alignment and no diarization. Cache by content hash.
- Auto-detect the language on the first minute. If it isn't English, or it switches mid-video, tell the user and pass explicit codes to both transcription and alignment.
- Outputs:
  - `words.json`
  - `lines.tsv` (`line_id start end text`, split at pauses ≥ 300 ms and at sentence ends, keeping word indices)
  - an energy envelope (16 kHz mono, 10 ms hops)
- Run CUDA first; fall back to CPU int8 automatically, at load or mid-run.

**C. Cut** (decision point 1)
- Choose line and word IDs from `lines.tsv`, following `config/editing-style.md`. Then `tools/build_cuts.py` converts them to times and `tools/refine_cuts.py` fixes the boundaries.
- Refinement rules:
  - Move each in-point to the quietest 10 ms point in [start − 150 ms, start + 20 ms].
  - Move each out-point to the quietest 10 ms point in [end − 20 ms, end + 250 ms].
  - Add handles of at least 2 frames of pre-roll and 3 frames of tail, never running into removed speech.
  - Round in-points down and out-points up to whole frames.
  - Merge segments separated by less than about 8 frames. Minimum segment length is 0.5 s.
- `cuts_vN.json`: per segment, the id, source in/out in seconds and frames, the text, and adjacent removals with reason tags.
- `cuts_vN.md`: stats, the script as it will play with removals struck through and tagged (`[filler] [restart] [take 1/2] [dead air 2.4 s] [ramble]`), and numbered judgment calls.
- In chat, show only the stats, the judgment calls, and removals longer than about 3 s.
- When the user overrides a call, write the *pattern* into `editing-style.md`.

**D. Build in Resolve**
- Create one Resolve project per job, named after the job, and import the raw.
- **Take the fps from the clip's `FPS` property, not ffprobe.** VFR iPhone footage reads as 29.97 in ffprobe but 30 in Resolve.
- Set the timeline fps if the API allows. Then ask the user to set **Timeline and Playback** fps in Master Settings, and wait for "done". A mismatch sounds like chopped audio.
- Use exact `Fraction` arithmetic; never floats.
- Build the timeline with one `create_timeline_from_clips` call, named `<job> — cut vN`. Never overwrite an existing version.
  - `clip_infos` entries are `{clip_id, start_frame, end_frame, record_frame}`, in source frames.
  - `end_frame` is **exclusive**.
  - `record_frame` is timeline-relative: subtract the actual start frame from readback; don't hardcode 01:00:00:00.
- Read back and check: V1/A1 item count = segment count, every source in/out matches exactly, and the total duration matches. Write the results to `build_vN.json`.
  - A uniform 1.001 drift means the fps model is wrong. Delete and rebuild; never nudge frames.
- Add a marker at every judgment-call cut, with its number in the note.
- **Save the project immediately.** An unsaved project can raise a modal dialog.

**MCP discipline**
- **Never call `apply_cuts`** (it deletes whole items and still reports success).
- Use silence-ripple plan/execute only when the user asks for it.
- Target timelines **by name**, never "current timeline".
- **Read back every write.**

**E. Graphics** (decision point 2)
- Write `timeline_lines.tsv` (the transcript in timeline time).
- `plan_vN.md` has columns id | tl in/out | line | type (lower-third, kinetic keyword, stat callout, list build, pull-quote, title card) | content | why. Default to about one graphic per 20–30 s.
- Grab each beat's frame with ffmpeg and **look at it**. Place graphics clear of the face and any on-screen text.
- Brand: before the first graphics pass, ask the user once for fonts, colours and a logo, or propose a `frame.md`. Every graphic reads from `config/brand/`.
- Make one composition per beat at the timeline's resolution and **exact** fps.
- Before rendering, run `lint` and `check`, look at `snapshot` stills, and fix overflow, contrast and clipping.
- Render each beat as a transparent overlay to `renders/<beat>_vN.mov`, then ffprobe it for alpha, duration and fps. Re-render only the beats that changed, as new versions.
- Place in Resolve:
  - Import into bin `Graphics vN` and place on **V2** at the record frame (V3 and up only where overlays overlap).
  - Confirm alpha mode. If the API can't read it, the user eyeballs the first overlay once; record the answer here.
  - Update `manifest.json`, read back, and save.

**F. Finish** is the user's (grade and export).
- The MCP can group clips and apply a LUT.
- It **cannot** add Color-page nodes or effects (glow, halation, grain). Give manual steps instead.
- Export an SRT from `timeline_lines.tsv` on request.

## Montage mode (`/montage`, `/montage-revise`, `/montage-status`)
Full spec: `config/montage/SPEC.md`. Read it before any montage job. **For montage jobs only, it overrides the talking-head rules.**
- **Autonomous.** Decide, log one line per decision in `projects/<job>/decisions.md`, and keep going.
  - Stop only for: no music (and `library/music/` empty, with no no-music edit asked for); a system-wide install, paid service or upload; or a broken core path (Resolve unreachable, import fails, render fails twice).
  - The `review` option adds one stop, after the treatment (M5).
- **Deliver:** an editable Resolve timeline `<job> — montage vN`, plus an MP4 rendered from it, `cover_vN.jpg` and `caption.txt`. The timeline stays the master. Every pre-rendered piece sits on its own upper track and is listed in the plan.
- **Degrade, don't block.** If an enhancement fails twice, use the simpler version (hard cut, text in front, static grid) and log it. The two-failure stop applies only to the core path: probe → catalog → plan → build → render.
- **Pre-approved:** venvs under `~/.cache/video-editor/` and pip/npm installs into them or this project. Still ask before winget or anything system-wide.
- **Everything local.** No cloud or API use with the user's footage, audio, voice or face (includes HyperFrames/HeyGen cloud). The footage folder is read-only.
- **Plan:** `plan/montage_vN.json` is the single source of truth. Validate it with `tools/montage/plan.py`. The orchestrator is `tools/montage/run_montage.py` (it resumes from `job.json`).
- **Preferences:** `config/montage/preferences.md`. Apply them every time, and add feedback as rules.
- Env: `~/.cache/video-editor/montage-venv` (Python 3.11, torch cu128). Catalog cache: `~/.cache/video-editor/catalog/`.
- Efficiency: decide from compact JSON summaries; look at each clip once, ever, in small tiles. Vision tagging runs in the `clip-cataloguer` agent.
- **What's built:**
  - Via the API: hard cuts on beats, punch-ins (splits), stutters, 2×2 grids, slow-mo from HFR, reframes (static Zoom/Pan or a baked tracked crop), and photos (Ken Burns clips).
  - As overlays: text (6 presets), text behind the subject (matted cutout track), flashes, light leaks (`library/overlays/`), grain, letterbox and vignette.
  - A LUT per V1 item (and on transition inserts), and baked audio levels.
- **Transitions** (`tools/montage/transitions.py`; style `transitions.types`, `hard_cut_share`, `frames`):
  - **Real cross dissolves:** V1 is built from a generated FCPXML (`resolve/v1_vN.fcpxml`, imported with `importSourceClips: true`). The build verifies every V1 clip's File Path, and falls back to the API with hard cuts if any is wrong.
    - That import makes A1 mono, so the build swaps in a stereo A1 (`delete_track` needs the MCP confirm token: `R.call(..., confirm=True)`).
    - The imported timeline starts at frame 0.
    - A dissolve's neighbours read back `source_end` extended by up to the dissolve length; `source_start` stays exact.
  - **Pre-rendered inserts** on a transition lane just above V1, with the hard cut kept on V1 underneath. Each is centred on the cut and listed in the plan with its regen params:
    - xfade blends: fade, fadeblack, fadewhite, smoothleft/right, zoomin, hblur;
    - whip: 5+5 frames translated in the catalog motion direction, with `dblur`;
    - zoom: scale-up with a zoom blur;
    - ramp: a 50/60/120 fps source only, by variable-speed frame selection (1× to 0.5×), covering the whole V1 item. Its edges keep hard cuts.
  - Each insert starts on A's exact frame and ends on B's, using the working files' 1 s handles. Not enough handle means a hard cut, logged.
  - ffmpeg's `zoomin` pixelates for about a frame at its peak; prefer `zoom`.
  - Verify with `transitions.py test <job>` (insert frames, boundaries, contact sheet) and `--render` (the final render aligns at offset 0 with each insert; dissolve blend check).

- **Beat sync, learned on edinburgh-cannonball** (2026-09-28): `beat_this` can lock onto the wrong grid on trap/half-time drums (81.7 BPM reported; the drums were 140.85).
  - `music_analyze` separates the Demucs drum stem, detects kick, snare and hat attacks, and fits the grid to the kicks and snares (`drum_grid`, residual in ms). When `beat_this` disagrees, the drum grid wins and the beats are rebuilt from it.
  - Style `cuts.mode: "drums"` picks cuts **globally (DP), never greedily**. A greedy cutter locked onto the off-beat 16th and skipped the loudest snares.
    - Candidates: kicks and snares weigh 1+s; hats (with `use_hats`) 0.3+0.7s; grid points 0.2. Each cut costs `cut_cost` (0.25), so the grid is used only to fill gaps.
    - Spacing is `drum_min_s`/`drum_max_s` per section. `drum_max_s` must be ≥ 3 grid units (≈0.64 s here), or the path can't change phase.
  - Fast pacing: `use_hats` + `subshots`, which splits long takes into moments with a `parent`.
    - "Story" order windows over the next 5 **fresh takes**. `take_gap` penalises reusing a take within N shots, and `subshots_per_take` caps moments per take. Without these, sub-shots ping-pong A-B-A.
  - Audit every cut: within 1 frame of a real kick/snare/hat, or of the grid only in drumless stretches. Check the contact sheet for repeated takes.
- **Music analysis, learned on edinburgh-outro (M83 "Outro", 2026-09-29):**
  - Fixed: `drum_transcribe` timed hits with a 2 ms hop but the real hop is 88/44100 s, so every hit was **0.23% late** (~60 ms at 27 s, ~120 ms at 53 s). Cannonball v1–v4 carry that drift. The Demucs stem cache is now keyed by audio content; before, a changed section silently reused old stems.
  - On slow, orchestral or live-drum tracks, `beat_this` and the drum fit can both be wrong (Outro: 75.2 and 145 reported; true 72.63 BPM on a triplet pulse of 0.2754 s). Verify by hand:
    - a windowed tempo/phase fit on the onset envelope;
    - chroma change per beat phase (gives the downbeat);
    - drum-stem attack envelopes at 10 ms (librosa onset peaks sit ~50 ms late).
    - Then pin the result with options `grid_beat_s`, `grid_downbeat_s` and `grid_subdiv`, plus `phrases: "1:intro,4:verse,…,20:drop"`, `section_exact` and `fade_out_s`.
  - M4 rewrites `reference/style.json` whenever there's no reference, so write a hand style *after* M4 (or mark M4 done).
  - Revisions: the grade-match median is pinned per job (`media/grade_median.json`), so swapping a few shots re-renders only those shots. The disk guard counts only missing working files.
- **MCP auto-versioning:** every destructive op (e.g. the build's A1 `delete_track`) duplicates the current timeline as `<name>_archived_vNN` in an `Archive` bin. There's no preference to turn it off; tell the user and offer cleanup.
- **Bridge stalls:** after the footage card was re-inserted, Resolve went unresponsive in bursts ("bridge enabled but not answering", `stale_handle`); retrying after ~30 s worked. `media_pool delete_clips` on ~46 clips hung twice, so don't batch-delete pool clips through the bridge.
- **Media-pool source jobs:** `inputs.files` (paths analysed in place, read-only), `resolve.project` (the open project), options `bin_prefix` (new "Montage — …" bins), `timeline_name`, `markers: "red"`, `music_peak_db`.
- **Slow motion from 120 fps:** `slowmo_all` conforms 1:1 with `setpts=N/(F*TB),fps=F`. Without the fps pin the file is 23.976 (119.88/5), and Resolve reads 1 s as frame 23.
  - Handles are 1 s of *timeline* time.
  - Pool clips can also be conformed with `SetClipProperty("FPS", "24")` (readback: frames unchanged, duration ×5).
- **Stabilisation:** the MCP's `Stabilize()` takes no parameters and gives no readback, so use `stabilize: "vidstab"` working files (two-pass, zoom 7%, maxshift 60, maxangle 0.02) and check them with `tools/montage/stab_check.py`.

## Resolve MCP troubleshooting (walk once, don't loop)
1. Resolve is closed, or no project is open.
2. The bridge wasn't started this session.
3. **A modal dialog is open in Resolve** (it blocks the whole API).
4. A stale `fuscript.exe` is holding the bridge port.
5. The registration or its env is wrong (the server env needs `DAVINCI_RESOLVE_BRIDGE=1` and `PYTHONUTF8=1`).

## Verified tool facts
- MCP repo at v4.8.20 (commit 6337d8c) plus one upstream fix, b6500f9 (#326, bridge honours the roots). It's committed as `4aeca2a` on the local branch **`local/bridge-roots-fix`**, which must stay checked out because the installer deploys the working tree. Switching back to `main` without updating, then re-running the installer, would deploy the unpatched bridge. v4.16.0+ already contains the fix. `tests/test_resolve_bridge.py` has 11 failures on Windows that predate the patch (macOS/POSIX installer tests, a port-conflict test, and "no bridge" while one is live). Its venv is `davinci-resolve-mcp/venv/` (**not** `.venv`): Python 3.12.10, mcp 1.30.0.
- Bridge config: `~/.config/davinci-resolve-mcp/bridge.json` with host 127.0.0.1 and port 49632.
  - Configured roots: media `C:/Users/Vector` + `E:/Imperial_Reel`; output `C:/Users/Vector/Movies` + `E:/Imperial_Reel`. The user authorised E:/Imperial_Reel (removable exFAT) on 2026-10-31. Never add another root, and never use media outside these roots, without asking.
  - Change roots this way (the installer has no roots flag): edit the canonical file, then re-run `scripts/install_resolve_bridge.py` (no flags; never `--rotate-token`). It keeps the roots and copies the file to both `.davinci_mcp_runtime/bridge.json` copies (`%APPDATA%/…/Support/Fusion/` and `%ProgramData%/…/Fusion/`). The launcher reads the runtime copy first.
  - Unpatched v4.8.20 dropped both lists in `load_config`, so the live policy was always `C:/Users/Vector`; b6500f9 fixes that. The roots gate only the bridge's own named ops (`list_media` masks paths outside them). The MCP goes through the generic `call` op, which has no path checks: `media_storage get_subfolders E:/Imperial_Reel` worked even before the fix. Staying inside the roots is our rule, not something the bridge enforces.
  - Check: `tools/bridge_health.py --expect-root E:/Imperial_Reel` (read-only) compares live `health.policy` with all three copies. A bridge restart, or its `--reload`, re-reads the config; the MCP server never reads the roots.
- The bridge runs as `fuscript.exe`, a child of `Resolve.exe`. Its host probe reports free 21.0.4.5.
- Registration: project `.mcp.json` names the server `davinci-resolve` (venv python + `src/server.py`, compound mode with 37 tools). Its env is the installer's four vars (`RESOLVE_SCRIPT_API`, `RESOLVE_SCRIPT_LIB`, `PYTHONPATH`, `PYTHONHOME`) plus `DAVINCI_RESOLVE_BRIDGE=1` (forces the bridge only, no silent fallback) and `PYTHONUTF8=1`. Nothing is registered at user scope.
- MCP tools are `mcp__davinci-resolve__<tool>(action, params)`. Smoke test: `resolve_control get_version` and `project_manager get_current`. `get_version` returns a long `unavailable_on_this_build` list.
  - Absent on 21.0.4: `TimelineItem.GetType/GetSpeed/SetSpeed/Get|SetFades/AddTransition`, `Timeline.AutoAlignClips/NormalizeAudioLevel`, and `MediaPool.CreateMulticamClip`. Don't offer them.
  - `is_studio` is 21.1+ only. Read the edition from `~/.config/davinci-resolve-mcp/host-model-probe.json` (`"edition": "free"`).
  - Before any project load or close, check `resolve_control runtime_mode`: with a UI, an unsaved outgoing project raises a modal.
- **Stage D, real API** (from MCP source and api_truth):
  - Timeline build: `media_pool create_timeline_from_clips {name, clip_infos, if_exists:"fail"}`.
    - Each clip_info **requires `track_index: 1`** (the brief omitted it).
    - `end_frame` is EXCLUSIVE (confirmed in api_truth).
    - `record_frame` is relative by default (`record_frame_mode:"relative"`).
    - `tools/resolve_plan.py` writes the params.
  - Most `timeline`/`timeline_markers` actions act on the **current** timeline. So: `timeline set_current {name}`, then `timeline get_current` to confirm the name (it also returns `start_frame`), then act, then confirm again.
  - Readback: `timeline probe_timeline_structure {track_types:["video","audio"]}` returns `tracks.{video|audio}.tracks[].{track_index, items[]}`.
    - Item `start`/`end` are absolute record frames (they include the start-TC offset).
    - `source_start`/`source_end` are file-relative, with `source_end` exclusive, at `source_fps`.
    - Save it to `resolve/readback_vN.json`, then run `tools/verify_build.py`.
  - Markers: `timeline_markers add {frame (relative to timeline start), color, name, note, duration}`.
  - Clip fps: `media_pool_item get_clip_property {clip_id, key:"FPS"}`. Project fps: `project_settings set_setting timelineFrameRate` (before any timeline exists).
  - `timeline delete_clips` doesn't delete linked audio, and can return false on the first try.
- **Montage probe** (free 21.0.4.5, 2026-09-25; `tools/montage/probe_resolve.py` writes `config/montage/capabilities.json`):
  - **Works via the API:**
    - project resolution and `timelineFrameRate` (set before the first timeline);
    - `create_timeline_from_clips`;
    - `media_pool append_to_timeline` with `{track_index, media_type, record_frame, record_frame_mode:"relative"}`: exact track and frame;
    - `timeline_item set_transform/set_crop/set_composite` (Zoom/Pan/Tilt/Crop/Opacity/CompositeMode ints: Normal 0, Add 1, Screen 5, Overlay 6, SoftLight 8), all read back exactly;
    - `media_pool_item set_clip_property FPS` (conform 60 fps to 30);
    - markers (frames relative to the timeline start);
    - LUT per item: `lut install` + `project_settings refresh_luts` + `graph set_lut {source:"item", track_type, track_index, item_index, node_index:1}`. The default graph source is the timeline graph, which would also grade graphics;
    - render: `render set_format_and_codec mp4/H264` + `prepare_render_job {…, require_temp_target:false}` + `start` + poll `is_rendering` + `verify_output`;
    - `.drp` export and import; project delete.
  - **Not available via the API:**
    - transitions and fades (21.1+);
    - keyframes (`AddKeyframe` absent);
    - audio clip volume (`SetProperty("Volume")` returns False). Bake audio levels into the files;
    - playback frame rate (`timelinePlaybackFrameRate` refused). Remind the user, or use a template `.drp`;
    - render `VideoQuality` as a bitrate number (refused).
  - **FCPXML 1.9 import** (`media_pool import_timeline`) keeps cross dissolves, keyframed scale and opacity; speed (`timeMap`) is unreliable; clip markers don't become timeline markers. **OTIO import** keeps only dissolves.
  - **Renders:** every `VideoQuality` form is refused (number, "Best", 100), so the default H.264 comes out at about 45 Mbps on grain-heavy 1080×1920. `qa.py conform` re-encodes anything over 30 Mbps to about 22 Mbps with the audio copied.
  - **Audio tracks:** `timeline set_track_enable` on an audio track returns True, but the render still includes that track. The no-music MP4 is therefore the Resolve video (stream copy) plus an offline mix (`deliver.py nomusic`).
  - **Resolve's MP4 has an extra data stream:** map `0:v:0` and `0:a?`, never `-map 0`.
  - **Montage audio:** levels are baked into WAVs (`mcommon.audio_chain`): music mastered with loudnorm to −14.5 LUFS / TP −2, with a pre-limit if its peak-to-loudness ratio is over 12 dB. M6 pre-mixes the plan offline and trims SFX, then everything, until the pre-mix hits −14 ±1 LUFS with TP ≤ −1.2. Resolve's render matches the pre-mix exactly (verified −14.7 / −1.2).
- **HyperFrames features for montage** (checked 2026-09-25):
  - **Fully local:**
    - `remove-background` (u2net_human_seg, CUDA; people only; `.mov`/`.webm` with alpha). The first use downloads about 168 MB of weights.
    - The `music-to-video` beat analyzer (`scripts/analyze-beatgrid.py`, librosa; runs in the montage venv). It reads half-tempo on simple loops, so it's used for energy phases and key moments only; beats come from `beat_this`.
    - The bundled `media-use` SFX (19 Pixabay-licensed files, copied to `library/sfx/hyperframes/`).
    - The `media-use` LUT looks' offline `params` fallback.
    - `embedded-captions` (local, but it burns captions into the video, which breaks "source stays untouched". Use its matte step, `remove-background`, directly).
  - **Cloud; never use without asking:** `media-use resolve` for bgm/sfx/image/icon/voice (HeyGen login), CDN LUT downloads, `cloud`/`lambda`/`cloudrun` rendering, and `publish`.
  - Install `music-to-video` and `embedded-captions` with `skills update <name>`; its manifest fetch can time out, so retry once.
- **Media swap without touching the timeline** (verified 2026-10-12, denoise of 2 clips):
  - `media_pool_item replace_clip {clip_id, path}` keeps every timeline item, grade/LUT, transition and clip property. Only File Path, Clip Directory and the file dates change.
  - It isn't on the MCP destructive list, so there's no `_archived` copy.
  - Clip property `Usage` counts uses across all timelines, including `_archived` copies.
  - `tools/resolve_snapshot.py snapshot|diff` gives a read-only before/after proof. `timeline_item get_property` with an empty key returns nothing, so read named keys or `get_transform/crop/composite/retime`.
  - `project_settings export_frame_as_still {path}` exports the graded viewer frame (uncompressed PNG; move the playhead with `timeline_markers set_current_timecode`).
- **Readback of source frames (verified 2026-11-01, Sony XAVC 23.976 with start TC):** `GetSourceStartFrame` (the probe's `source_start`) reads 1 frame low on some clips. It rounds the absolute-timecode frame down, while `GetLeftOffset` and `GetSourceStartTime` are exact. Verify V1 source-ins with `timeline_item get_left_offset` (`tools/montage/build_master.py` does). Never "fix" the plan for it.
- **Beat cuts on legato or classical tracks** (imperial-reel, 2026-11-01): a fitted bar grid can be right while nothing below the bar is accented, and a loudness-jump detector misses attacks that do not raise the level. Cut on onset-envelope peaks refined to the attack (`tools/montage/onset_cuts.py`, with `--audit`). Demucs stems plus a per-stem fold of the onset envelope over the bar (`tools/montage/beat_map.py`) show which positions are accented. The user rejected grid cuts (1–2 frames late, off-beat thirds) and loudness-jump cuts (off-attack, missed downbeats).
- `import_media` returns only a count. `safe_import_media` returns clips `{id, name, file_path}`.
  - New projects default to mismatched-resolution `scaleToFit`, so a landscape clip in 9:16 needs Zoom = cover/fit plus Pan (computed in `plan.py reframe`).
  - `project_manager delete` returns False for a project that doesn't exist.
- `install.py --clients manual --dry-run` prints configs only. MCP self-update checks are set to `never` (`logs/update-check.json`).
- uv 0.12.18 is at `C:/Users/Vector/AppData/Local/Microsoft/WinGet/Packages/astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe/uv.exe`. Sessions started before the install don't have it on PATH, so call it by the full path if `uv` is missing.
- HyperFrames is pinned to **0.8.69** (`config/versions.json`). Always invoke `npx -y hyperframes@0.8.69 …`. Set `NO_COLOR=1` and strip ANSI when parsing output.
  - `skills update` installs only the 10 core skills. Workflow skills install on demand: `skills update talking-head-recut motion-graphics` (both installed, in `~/.claude/skills`). Its GitHub manifest fetch can time out transiently; retry once.
  - Transparent overlay: `render . --format mov` gives ProRes 4444 `yuva444p12le` (verified; no PNG fallback needed). `--fps` accepts rationals like `30000/1001`. The default is the root's `data-fps`, else 30.
  - A 3 s 1080p overlay renders in about 15 s, plus about 30 s of npx/Chrome startup. It uses system Chrome with the hardware GPU.
  - `lint` warns `nested_structure_needs_subcomposition` on a monolithic root with nested divs. This is a Studio-layout warning only; the render is fine.
  - The alpha self-test is `tools/selftest/alpha-lower-third/`.
  - `doctor` shows ✗ for whisper-cpp, Kokoro, MusicGen and Docker. All optional; ignore.

## Reel translation (`/translate-reel`, `tools/translate/`)
- Standalone of Resolve: download → transcribe → translate → ElevenLabs dub → Demucs mix → text removal (LaMa) → HyperFrames overlay → ffmpeg. Details and lessons in `tools/translate/README.md`.
- Portable successor (2026-11-13): the skill `translate-video` (repo `C:/Users/Vector/skills/translate-video`, junction `~/.claude/skills/translate-video`). It works from any folder and reuses these venvs via `~/.cache/translate-video/envs.json`. The german-vs-arabic-brain job is imported (links) at `C:/Users/Vector/Videos/DavinciResolve/german-vs-arabic-brain_translation`, so new languages for it reuse the clean plate. `tools/translate/` stays as is.
- ElevenLabs key: `C:/Users/Vector/Videos/DavinciResolve/videoTranslation/.env` as `elevenlabs=…`, read only inside `tcommon.elevenlabs_key()`. Never print it.
- Account (2026-11-11): Creator tier. `pcm_44100` is refused, so use `mp3_44100_192`. Default model is `eleven_multilingual_v2`; stock male narrator is George (`JBFqnCBsd6RMkjVDRZzb`).
- Arabic (Jordanian), 2026-11-11: the library voice Evan (`TWutjvRaJqAX89preB4e`, verified ar-levantine) is now in the account. Use `eleven_v4` with `language_code=ar`; it won the WhisperX round-trip test. Its `speed` setting is ineffective, so fit lines with atempo. Set Arabic text in Cairo.
- Russian and French, 2026-11-13: library voices Georgy (`MYw0upsxdtxs1n97djly`, ru) and Jérémy (`f37Tyb9RuhPPJKa60pUr`, fr) are in the account. Russian replaces Anton with Sofia Sans Extra Condensed 900 (`overlay.LANG_FONTS`); EB Garamond covers both. Another language is one line: `/translate-reel reuse language=xx` (`run.py pick` = Voice Library pick + model shoot-out).
- Uploading the reel's *script text* to ElevenLabs is the authorised cloud step. Everything else stays local, and `hyperframes snapshot` always takes `--describe false`.

## Gotchas
- `catalog.json` must carry `file`, `src_w` and `src_h`. Without the source size, landscape shots aren't reframed and come out letterboxed. Visual QA of the first self-test caught this.
- An ffmpeg `apad` without `whole_dur` never ends a stream, and the mux hangs.
- Import media only from the configured bridge roots (`C:/Users/Vector`, `E:/Imperial_Reel`); the MCP's `call` path doesn't enforce it. Montage working files live in `projects/<job>/media/`.
- **Montage QA:** scene detection can't see a stutter (same shot) or a cut under a flash overlay. `qa.py` verifies those by readback and ignores detected cuts on overlay edges.
- **Photos:** ffprobe ignores EXIF orientation. `probe_footage`, `catalog` and `prepare_media` read photos with PIL `exif_transpose`. In M6 each photo becomes a pre-rendered Ken Burns clip (cover crop at `subject_x`, zoom 1.00 to 1.06).
- **Text behind the subject:** hyperframes `remove-background` works (verified). The first run took ~8 min (weights + runtime download); warm, it takes ~20 s per 1.5 s of footage.
- Custom agents in `.claude/agents/` are registered at session start. In the session that creates one, use a general-purpose agent with the same instructions.
