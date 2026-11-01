# Montage preferences

Rules learned from the user's feedback. Apply them to every montage. When feedback arrives, add or correct a rule here (the pattern, not the instance), with the date and the job it came from. Correct lines instead of stacking contradictions.

## Rules
- **Cut on the music's real attacks, never on a fitted grid or a loudness heuristic** (2026-11-01, imperial-reel; the user rejected two versions). Use `tools/montage/onset_cuts.py`: onset-envelope peak prominence, attack refined at 48 kHz, frame = floor(attack × fps). Every clearly attacked downbeat gets a cut. In a pickup + downbeat pair, cut on the stronger attack. Hold over a downbeat only when it has no clear attack. Run `onset_cuts.py --audit` before building: 0 cuts off an attack, and every uncut clear attack explained.
- **Cut on the felt pulse, densely** (2026-11-01, imperial-reel; the user rejected one-cut-per-bar as "a lot of misses" and "underusing the footage"). Find the beat with a beat tracker (beat_this inter-beat intervals and phases), not from accented onsets alone. Legato music can have a clear quarter-note pulse with no sharp attack on beats 2–4. Default to a cut every 2 beats, 1-beat cuts on the loudest bars, and a cut on every strong syncopated note (pickups) as short inserts. Fill the extra slots with more clips, including handheld clips over the short windows that pass the wobble rule, and different moments of long takes (never adjacent, never the same static frame twice).

