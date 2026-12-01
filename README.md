# video-editor: Claude Code edits video inside DaVinci Resolve

Claude Code edits video inside DaVinci Resolve (free edition) through an MCP server. The result is a real, editable
Resolve timeline, not a flattened render: every cut is an edit point you can ripple, roll and slip. This repo holds the
operating rules (`CLAUDE.md`), the slash commands and sub-agent (`.claude/`), 70 Python tools (`tools/`), the configs,
and the plans and QA reports of real jobs (`projects/`). Footage, music and renders are never committed.

## Modes

- **Talking-head recut** (`/edit`, `/recut`, `/graphics`): intake and probe, a WhisperX word-level transcript, a cut
  chosen from transcript lines, boundaries moved to the quietest 10 ms with frame-accurate handles, a new Resolve
  timeline built and read back clip by clip, then HyperFrames overlays (lower thirds, callouts, title cards) placed
  above it. Two human checkpoints: the cut review and the graphics plan.
- **Music montage** (`/montage`, `/montage-revise`, `/montage-status`): a footage folder and a track (optionally a
  reference video or a brief) become beat and onset analysis, a shot catalogue written by a vision sub-agent from
  contact sheets, a shot plan cut on the beat, stabilisation and slow motion where needed, transitions and text, a
  Resolve timeline, and an MP4 with cover and caption. Every revision is a new version, audited for cut timing,
  stabilisation and transitions.
- **Reel translation** (`/translate-reel`): dub a reel with ElevenLabs and replace its on-screen text in another
  language. It was later extracted into a portable Claude Code plugin,
  [translate-video](https://github.com/amin-abualhassan/translate-video).

## How Claude is set up to work

- `CLAUDE.md` is the source of truth: machine facts, the pipeline stages, and hard rules learned in practice, such as
  never calling the MCP's `apply_cuts`, targeting timelines by name, reading back every write, taking the frame rate
  from Resolve rather than ffprobe, and using exact fractions for frame maths.
- **Script-first:** anything done twice becomes a `tools/` script with `--help`, and Claude calls the scripts instead of
  writing ad-hoc code.
- **Briefs** (`briefs/`) run whole jobs autonomously: every judgement call is logged to the job's `decisions.md`,
  failures degrade to a simpler option instead of blocking, and only named hard blockers may stop a job.
- `/doctor` checks the environment and pings the Resolve bridge; `/status` and `/montage-status` give one line per job.

## Example

`projects/imperial-reel/`: a 77-second 4K reel of 52 shots in which every cut lands on the beat (the final cut audit
counts 0 off-beat cuts), built over five plan and QA versions.

## Requirements

- Windows, Python 3.12, Node 24 and FFmpeg; an NVIDIA GPU is recommended (built on an RTX 5080 laptop).
- DaVinci Resolve 21.0.4, free edition, with the open-source
  [davinci-resolve-mcp](https://github.com/samuelgursky/davinci-resolve-mcp) server and its in-app bridge (see
  `.mcp.json`).
- HyperFrames and its Claude Code skills for graphics. The talking-head graphics skill is adapted from the open-source
  vtake-skills project. Both are installed separately and aren't part of this repo.
