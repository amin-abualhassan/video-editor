---
description: Stage E up to plan approval — timeline transcript, beat plan, frame checks
argument-hint: <job> [full auto <time box>]
---
Graphics pass per CLAUDE.md stage E. Arguments: $ARGUMENTS

1. Before first use, read `/hyperframes`, then `/hyperframes-cli`, `/talking-head-recut` and `/motion-graphics`. Always invoke `npx -y hyperframes@<pinned from config/versions.json>`.
2. `python tools/timeline_lines.py <job>`. This uses the cut version whose timeline was built and verified (job.json `resolve.timelines`).
3. Brand: if `config/brand/` has no frame.md/design.md, ask the user **once** for fonts, colours and a logo, or propose a frame.md via `/hyperframes-creative`.
4. Write `graphics/plan_vN.md` with the table id | tl in/out | line | type | content | why.
   - Allowed types: lower-third, kinetic keyword, stat callout, list build, pull-quote, title card.
   - Default density is about one graphic per 20–30 s. Most lines get nothing.
5. For each beat, `python tools/grab_frame.py <job> --tl <t>`, then **look at the frame**. Record a safe placement per beat (clear of the face and any on-screen text).
6. **Stop** and show the plan table, unless the arguments say "full auto". In that case continue through build, self-review (lint/check/snapshot, look at the stills), render, verify and place in Resolve within the time box, then show the plan used.

After approval:
- Build one composition per beat at the timeline's resolution and **exact** fps.
- Render with `--format mov` to `graphics/renders/<beat>_vN.mov`, then ffprobe for `yuva*`, duration and fps.
- Import into bin `Graphics vN` and place on V2 at the record frame (V3+ only for overlaps).
- Check alpha mode, update `graphics/manifest.json`, read back, and save.
