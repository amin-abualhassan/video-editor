---
description: Instagram music montage, end to end and autonomous (footage folder [+ music] [+ reference] [+ brief/options]) -> editable Resolve timeline + MP4 + cover + caption
argument-hint: <footage folder> [music file] [reference video] [brief text] [format=reel|feed|square|landscape length= section= fps= text=none|minimal|lyrics|full order=story|vibe variants=N review ig-sound]
---
Montage job. Follow `config/montage/SPEC.md`; its rules override the talking-head rules for this job. Apply `config/montage/preferences.md`. Arguments: $ARGUMENTS

1. **Parse the arguments.**
   - A folder is the footage.
   - An audio file (or a video named as the music) is the music.
   - A video named or described as a reference is the reference.
   - `key=value` words are options.
   - Everything else is the brief. `hook=...`, `caption=...` and `quote=...` are content, as is a text or voiceover file.
   - Pick a kebab-case job name from the content (place or event), never a filename or date.
2. **Create the job:** `python tools/montage/run_montage.py new <name> --footage "<dir>" [--music F] [--reference F] [--brief "..."] [--content "..."] --opt k=v ...`
3. **Loop:** `python tools/montage/run_montage.py run <name>`. Handle each exit code, then run it again:
   - **10**, vision tags. Run the `clip-cataloguer` agent (subagent_type `clip-cataloguer`; if it isn't registered, use general-purpose with model sonnet and tell it to follow `.claude/agents/clip-cataloguer.md`) on `projects/<name>`.
   - **11**, reference style. Look at `reference/sheets/*.jpg` once. Write `reference/style.json` (start from `style_draft.json`, set `source: "reference"`) and `style.md` (5–10 lines).
   - **12**, plan review.
     - Read `plan/treatment.md` and the shot list.
     - Improve `plan/montage_vN.json` where your judgment beats the draft: text wording and placement, lyric/shot matches (`catalog.py search`), and the opener and closer.
     - Validate, and log every change in `decisions.md`.
     - With `review`, show the treatment and the shot list and **stop**.
   - **13**, visual QA.
     - Look at `qa/sheet_vN_*.jpg` once. Check text legibility and safe areas, text over faces, repeats and jump cuts, colour jumps, and cut-off heads.
     - To fix something: copy the plan to v(N+1), edit it, then run with `--from M6`. At most 2 fix passes; after that, deliver anyway and list what's imperfect.
   - **14**, caption. Write `outputs/caption.txt` from `caption_draft.txt`: 1–3 lines in the user's voice, 5–10 hashtags, `Location:`, `Music:`, and the song start time if there's a `_nomusic` file.
   - **20**, user needed (no music, an install, an upload, or the bridge is down). Ask once, in one line.
   - **30**, core failure. Report the exact error, a diagnosis, and at most two options.
4. **variants=N:** after v1 is delivered, make each extra take with `python tools/montage/plan.py draft <name> --version K [--order story|vibe] [--pace 2]`, then `run <name> --from M6`. Each take gets its own timeline and MP4, and they share the catalog and working-file cache. For a different song section, create a sibling job with `--opt section=a-b`. Report how the takes differ, one line each.
5. **Finish:** show `outputs/report_vN.md` (short): paths, song section, length / cuts / average shot, simplifications, Resolve project and timeline, and the playback-fps reminder if needed.

Never upload footage or audio, and never use HyperFrames/HeyGen cloud features. Never write into the footage folder.
