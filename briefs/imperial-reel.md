# Job: Imperial journey reel (4K master, 4K keepsake, rotated Instagram Reel)

Run this as a montage job following `config/montage/SPEC.md`, with the overrides below. Where this brief conflicts with the spec or `CLAUDE.md`, this brief wins, for this job only.

## Autonomy: run end to end, without stopping

- **Don't stop for my approval at any point,** not even for the story or shot selection. There's no checkpoint and no `review`.
- **Decide for yourself** whenever something is ambiguous. Log every decision as one line in `decisions.md` in the job folder, then carry on. I'll review the result and request changes afterwards.
- **When something fails, degrade instead of blocking.** Fall back to the simpler option and log it, then keep going.
- **Only these hard blockers may stop the job:**
  - the bridge can't reach Resolve;
  - `E:\Imperial_Reel` isn't in the bridge's allowed roots;
  - the project's timeline frame rate is wrong and can't be fixed;
  - a needed install falls outside the spec's pre-approved venvs;
  - the core render fails twice.

  If one happens, stop with the exact error and the single action you need from me.

## Inputs and drive rules

**Footage:** `E:\Imperial_Reel\footage` (include subfolders).
- 4K, horizontal, **23.976 fps (24000/1001)**. I've verified the frame rate.
- Check the exact resolution (UHD 3840×2160 or DCI 4096×2160), codec, bit depth, chroma subsampling, and whether it's log.

**Music:** `E:\Imperial_Reel\music\Free_Classical_Music_For_Videos_A_Better_Future_by_Miguel_Johnson.mp3`

**Voiceover:** `E:\Imperial_Reel\voice_over\Voice_261031_170936_1.m4a`
- The line is: "I guess they were right, it does end on a random Tuesday, yeah."
- It's already trimmed, so use the whole file and don't cut its start or end.

**Drive rules:**
- The footage stays on E:. `E:\Imperial_Reel` has been added to the bridge's allowed media and output roots. Confirm that first; if it isn't, that's a hard blocker.
- **Originals are read-only.** Never modify, move, rename or delete anything in `footage\`, `music\` or `voice_over\`.
- **Where you may write:**
  - `E:\Imperial_Reel\_work\`: proxies, intermediates, analysis copies.
  - `E:\Imperial_Reel\exports\`: renders and deliverables.
  - The job folder `projects/imperial-reel/` on C:, for small files only: plans, scripts, overlays, the VO as a 48 kHz WAV, a copy of the music.
- **C: is nearly full.** Put anything large on E:. Before generating proxies, intermediates or renders, check free space on both drives. Never leave C: below 15 GB free or E: below 20 GB free. If space runs short, use the smaller fallback (§1), log it, and continue.

**Resolve project:** "Imperial Reel". It's empty, and I've already set:
- **Resolution and frame rate:** 3840×2160 UHD, with timeline and playback frame rates at 23.976.
- **Working folders:** proxy and cache files go to `E:\Imperial_Reel\_work`.

Confirm these by readback before building.
- If a setting differs, fix it through the API and log the fix.
- A wrong timeline frame rate that can't be fixed is a hard blocker.
- If you can't set playback frame rate or working folders, carry on and list them in the report.

## What this is

A short music reel about our journey at Imperial. It must tell an implicit story, not just fill beats with footage.

Keep it simple and clean:
- **Hard cuts only.** No transitions, flashes, whips, speed ramps, SFX, kinetic text or effects.
- **No creative grade.** If the footage is log, convert it properly to Rec.709 for that camera profile; Resolve's bundled camera LUTs are fine. Otherwise leave the colour as shot, and just flag any shot that clearly doesn't match its neighbours.
- **Only two graphics:** the rotate-your-phone intro and a subtle caption for the voiceover.

## 1. Media setup: edit in 4K, play back smoothly

**1. Import the originals.**
- Import all footage into a bin named `Footage`. These are references; Resolve doesn't copy files.
- Copy the music and VO into the job folder, convert the VO to a 48 kHz WAV, and import both into a bin named `Audio`.

**2. Check that Resolve can decode the originals.**
- Make a throwaway timeline with 2 s of one clip, render it to `_work\test\`, and compare its frames with ffmpeg's decode of the same source frames.
- Delete the test timeline and render afterwards.
- **If Resolve can't decode them,** don't build from the originals. (Free Resolve on Windows can't handle some formats, for example 10-bit 4:2:2 H.265.) Instead, after shot selection:
  - Create 4K DNxHR HQX 10-bit intermediates of the selected ranges plus 1 s handles, in `_work\intermediates\`.
  - Match the exact fps, start timecode and colour tags.
  - Import those and build from them.
  - Tell me in the report.

**3. Make proxies.** Free Resolve decodes H.264/H.265 on the CPU, so 4K won't play smoothly without proxies.
- **Spec:** one 1920×1080 proxy per source clip, in `_work\proxies\`:
  - full length, with an identical frame count, fps (24000/1001), start timecode and audio channels to the original;
  - H.264 via NVENC with a short GOP (about 12 frames), tagged bt709;
  - decode with `-hwaccel cuda` where it works.
- **Link and verify.** Link each proxy to its media-pool item with the MCP's proxy-link function, then confirm by readback.
- **If E: can't hold proxies for everything:**
  - make proxies only for the clips used in the edit, once shots are selected;
  - for cataloguing, use 960-px-wide analysis copies instead.

**4. Proxies are for viewing and analysis only.**
- All analysis runs on proxies or smaller copies, never on 4K originals.
- Renders always come from the originals or the intermediates.

## 2. Understand the footage first (the most important step)

**Catalog every clip** (spec M2), sampling densely enough to actually know what happens in each one:
- Use scene detection, plus a frame every ~5–10 s for long clips.
- For each clip or segment, write down:
  - who, what and where (campus, lecture, lab, library, friends, events, outdoors, night…);
  - the mood;
  - anything that marks a milestone (first days, deadlines, exams, presentations, celebrations, last days).
- If a clip's own audio has speech that would explain what's happening, you may skim it with the WhisperX env on fast settings. Clip audio is never used in the edit.

**Capture time:**
- Read the creation time from the file metadata, and from camera sidecar XML files if there are any. Fall back to the filename counters.
- Record the date, weekday and time for every clip.

**Tripod wobble:** I touched the camera to start each recording, so it wobbles at first and settles over time. It usually wobbles again in the last 1–2 s, when I reached to stop it.
- Measure *camera* motion separately from subject motion, so people moving in the frame don't count: compute the global motion between consecutive frames (feature tracking + RANSAC, or phase correlation on the background).
- Mark each clip's stable window, and use only those windows: skip the settling period at the start and the last ~2 s.
- If a must-have moment is only slightly wobbly:
  - Prefer Resolve's own stabiliser on that timeline item, if the API can do it.
  - Otherwise, use ffmpeg vidstab to make a 4K DNxHR HQX intermediate of just that range, in `_work\`.
  - Otherwise, choose another moment.

**Also reject:**
- soft focus or bad exposure;
- people caught mid-blink or mid-word looking awkward;
- anyone reaching toward the camera.

## 3. Story before cutting

**Write `plan/story.md`:** the arc in 4–6 short chapters, built mainly in capture order. For example: arrival, the work, the people, the milestones, the last days.
- Chronological order is preferred but not a hard rule. Move a shot if it clearly helps the story or the rhythm, and log why.

**Be selective:**
- Use roughly the best 10–20% of the material. Fewer strong shots beat many average ones.
- No near-duplicates and no repeated shots.

**Opening:** the first shot (it also plays under the intro) should establish Imperial and our world, and work as a hook.

**Ending:** the final shot or shots carry the voiceover.
- Pick a quiet, reflective shot that feels like an ending: leaving, an empty room, walking away, evening light.
- If the capture dates show that a real last day was a Tuesday, end on footage from that day and mention it in the report.

## 4. Music and cutting

**Analyse** beats, downbeats, phrases and sections (spec M3).
- Convert all times to frames with exact rational arithmetic at 24000/1001. Never use 24.

**Where cuts fall:**
- Every cut is a hard cut on a beat.
- Chapter changes land on downbeats or phrase starts.

**Shot length follows the music:**
- Longer in calm passages, often 1–2 bars.
- Shorter where it builds.

**Within a shot:** cut as a movement starts or completes, never mid-gesture.

**Length:** whatever the music and footage support, roughly 45–90 s.
- Use a section of the piece with a real beginning, build and resolution.
- Never end the music abruptly.

## 5. Voiceover at the end

**Cleanup:** high-pass at ~80 Hz, gentle noise reduction and light compression, plus de-essing only if needed. The aim is clear but natural, sitting well above the music.

**Placement:** the VO should land in open space, as the music resolves or decays.
- Duck the music 10–12 dB under it if needed.
- Hold the last shot about 1 s after "yeah", then cut to black (or end on the shot, if it loops back well).

**Caption:** add a subtle caption of the line with minimal styling, timed to the words.
- Render it as a transparent overlay at 3840×2160 and exactly 24000/1001 fps.
- Placement rules are in §6.

## 6. Timeline and deliverables

### Master timeline: the single source for every export

Name it `Imperial Reel — master 4K`.
- **Format:** 3840×2160 at 23.976, built from the originals (or intermediates).
- **Tracks:**

| Track | Content |
|---|---|
| V1 | Shots |
| V2 | VO caption |
| A1 | Music |
| A2 | VO |

- **Intro span:** the timeline starts with the opening shot running for the length of the intro (~1.5–2.5 s, ending on a beat). Every export then shares the same music timing.

**Caption placement** (it must survive Instagram's UI after rotation). When the phone is turned left:
- Instagram's buttons end up along the **top** of the picture,
- the caption/username block along the **right**,
- and the header along the **left**.

So keep the caption out of the top ~12%, the right ~25% and the left ~14% of the frame. The bottom, centred slightly left, is safe.

### Three exports, all into `E:\Imperial_Reel\exports\` (versioned `_vN`, never overwritten)

1. **Mezzanine:** rendered by Resolve from the master timeline.
   - File: `imperial-reel_master_4k_vN.mov`, 3840×2160 at 23.976.
   - Codec: ProRes 422 HQ, or DNxHR HQX if ProRes isn't offered. Audio as PCM 24-bit, 48 kHz.
   - Save these render settings as a Resolve render preset named `Imperial — 4K mezzanine`, if the API allows, so I can re-render after my own tweaks.
2. **4K keepsake:** made with ffmpeg from the mezzanine. This is my high-quality horizontal copy.
   - File: `imperial-reel_4k_vN.mp4`.
   - Video: HEVC Main10 via `hevc_nvenc` at high quality (~60–80 Mbps), with the `hvc1` tag and bt709 tags.
   - Audio: AAC at 320 kbps, 48 kHz. Use `+faststart`.
3. **Instagram Reel:** made with ffmpeg from the mezzanine.
   - File: `imperial-reel_reel_vN.mp4`, 1080×1920 at 23.976.
   - Video: H.264 High at ~16–20 Mbps, bt709 tags. Audio: AAC at 320 kbps, 48 kHz. Use `+faststart`.
   - **Picture:**
     1. Downscale the mezzanine to 1920×1080 (lanczos).
     2. Rotate it **90° clockwise** (`transpose=1`), so the top of the picture sits against the right edge of the portrait frame. A viewer turns their phone **90° counter-clockwise (to the left)** to watch it full-screen and upright.
     3. The intro replaces the first frames.
   - **Audio:** the mezzanine's audio, unchanged apart from encoding.

**Script.** Build both ffmpeg deliverables with `tools/montage/make_deliverables.py <mezzanine.mov>`. I'll re-run it after re-rendering the mezzanine with my own tweaks.

**Caption in both exports.** The keepsake and the Reel both include the VO caption, because they share the mezzanine. It's on its own track (V2), so I can disable it before a re-render if I want a clean version.

### Intro animation (Reel only)

- **Format:** built at 1080×1920 from the mezzanine's opening frames, ending exactly on a beat.
- **Readable in portrait** (the viewer hasn't turned the phone yet):
  - a simple, original phone icon turning 90° counter-clockwise, plus a short line such as "Turn your phone" ↺;
  - over a darkened, blurred version of the opening shot.
- **The move:** the opening shot then rotates 90° and scales into its final rotated position, landing seamlessly on the matching frame of the rotated master.
- **Portrait safe zones:** keep the prompt out of Instagram's portrait UI areas (top ~14%, bottom ~25%, right ~12%).

## 7. Self-review (no stop)

After the catalog, story and shot selection, write these files, then continue straight to the build without waiting for me:
- `plan/story.md` (the arc);
- `plan/storyboard.jpg`: a contact sheet of every chosen shot in order, each labelled with its number, capture date and beat time.

Review the storyboard yourself, critically, as an editor would, before building. Check that:
- the story reads clearly;
- the opener is a genuine hook;
- the ending fits the voiceover;
- there are no near-duplicates;
- there's no wobble at the shot edges.

Fix whatever fails, then build.

## 8. Build, render, QA, deliver

### Build
- Build the master timeline (spec M7) with real clips and hard cuts.
- The readback must match the plan. Save the project.

### Render
- Render the mezzanine.
- Run `make_deliverables.py`.

### QA (spec M8, plus the checks below)
- **Real 4K:** the mezzanine is true 4K rendered from the originals, not from the proxies.
  - On 3 frames, its detail (Laplacian variance) must be clearly above that of the same frame taken from the proxy and upscaled to 4K.
  - Its framing must match ffmpeg's decode of the original.
- **Files:** all three outputs have the right resolution, 24000/1001 fps, and the same duration as the mezzanine.
- **Cuts:** every cut is on its planned beat frame.
- **Audio:**
  - Loudness is about −14 LUFS, with true peak ≤ −1 dBTP.
  - The VO is clearly intelligible over the music.
- **Picture:**
  - No black or frozen frames, except the intended ending.
  - No wobbly segments. Re-measure camera motion on a downscaled copy of the mezzanine to confirm.
- **Reel:**
  - On a test frame of the Reel, the top of the picture is on the **right** edge.
  - The intro's last frame matches the rotated frame it lands on.

### Deliver
- **Short report:**
  - the timeline name and the three export paths;
  - length and number of shots;
  - the story, one line per chapter;
  - anything simplified or flagged, including whether intermediates were needed;
  - the full Windows paths of `storyboard.jpg` and `decisions.md`, so I can review your choices;
  - the update loop after my tweaks:
    1. Render with the preset to a new `_vN`.
    2. Run `make_deliverables.py` on it.
- **`caption.txt`:** a short caption, a few hashtags, and the music credit: "Music: A Better Future — Miguel Johnson".
- **Git:** commit any tool changes.
