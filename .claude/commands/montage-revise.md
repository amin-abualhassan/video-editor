---
description: Revise a montage from notes -> montage_v(N+1).json, new Resolve timeline, new render (never overwrites vN)
argument-hint: <job> <notes, e.g. "slower in the verse, no grid, text bigger, use the castle shot to open">
---
Revise per `config/montage/SPEC.md` §7. Arguments: $ARGUMENTS (the first word is the job).

1. Read `plan/montage_vN.json` (the latest), `plan/treatment.md` and `decisions.md`. Copy the plan to `montage_v(N+1).json` and apply the notes there:
   - **Shots:** reorder, swap (use `catalog.py search` for "the castle shot") or retime V1 on the beat grid. Clear `media`, `src_in` and `src_out` on changed items.
   - **Pacing:** re-slot on beats (`music.json`), keeping every cut on a beat frame.
   - **Text:** edit `texts` and the matching V-track `regen` params.
   - **Effects:** add or remove grid, flash or grain items; keep `markers` in sync.
   - **Song section:** re-run M3 with `--opt section=a-b` (run_montage `new` options live in job.json) and draft a new plan.
2. `python tools/montage/plan.py validate <job>`, then `python tools/montage/run_montage.py run <job> --from M6`. Handle the exit codes as in /montage. Only changed media is regenerated (cached).
3. Turn each note into a general rule in `config/montage/preferences.md` ("fewer words on screen", "cut slower in verses"), with the date and job. Correct lines rather than stacking.
4. Report: new timeline name, new MP4 path, and what changed (one line per change).
