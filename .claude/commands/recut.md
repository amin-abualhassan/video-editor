---
description: Apply cut-review notes, write cuts vN+1, and build a NEW Resolve timeline
argument-hint: <job> <feedback, e.g. "restore R4, R9; cut L12; tighter overall">
---
Recut per CLAUDE.md. Arguments: $ARGUMENTS (the first word is the job).

1. Load the latest `edit/decisions_vN.json` and `cuts_vN.md`. Apply the notes into a new `decisions_v(N+1).json`; never edit vN.
   - "restore R4" means keep the words of removal R4.
   - "cut L12" means drop line 12.
   - "tighter" means be stricter on rambles and repeats. Use `--max-pause` 0.45 unless told otherwise.
2. `python tools/build_cuts.py <job>`. Show only the summary: stats, judgment calls, removals over 3 s.
3. **Learn.** For every override, write the *pattern* (not the instance) into `config/editing-style.md` under "Learned from feedback", with the date and job. Correct lines rather than stacking contradictions.
4. If the notes approve the cut, or the user asked to build, do stage D.
   - Create a **new** timeline `<job> — cut v(N+1)`; never overwrite or modify an older version.
   - Follow the plan → create → readback → verify → markers → save sequence from CLAUDE.md.
