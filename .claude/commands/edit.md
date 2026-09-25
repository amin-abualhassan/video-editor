---
description: Stages A–C for one clip — intake, transcribe, choose the cut — then stop at the cut review
argument-hint: <path to clip>
---
Run stages A–C of CLAUDE.md for: $ARGUMENTS

1. **Intake:** `python tools/intake.py "<path>"`. Report the flags. For VFR or a risky codec, *offer* a CFR intermediate; never make one unasked. If the tool says the footage is already a job, continue with that job.
2. **Transcribe:** `python tools/transcribe.py <job>`.
   - Exit 3 means a possible language switch. Tell the user, then rerun with `--regions`.
   - A non-English main language gets a one-line notice.
3. **Name the job** from the content: `python tools/rename_job.py <job> <kebab-title>`.
4. **Read context:** `config/editing-style.md` and `transcript/lines.tsv`, never words.json.
   - Over 20 min: work in ~5 min chapters with a small overlap, then merge.
   - Use `python tools/words.py <job> L12` when a cut must land mid-line.
5. **Decide:** write `edit/decisions_v1.json` with keep, reasons, judgment, air_after and keep_pauses (see `python tools/build_cuts.py --help`). Tag every removal:
   - filler
   - restart
   - take 1/2
   - ramble

   Flag an earlier-but-cleaner take as a judgment call.
6. **Build:** `python tools/build_cuts.py <job>` (it runs refine_cuts).
7. **Stop.** Show only the printed summary: stats, numbered judgment calls, and removals over 3 s. Link `edit/cuts_v1.md`. Wait for notes.

When the cut is approved, go to stage D (Build in Resolve) per CLAUDE.md.
