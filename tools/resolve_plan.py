"""Stage D: build the Resolve payload for cut vN (and check the fps model first).

Reads edit/cuts_vN.json and writes resolve/plan_vN.json containing:
  - timeline_name "<job> — cut vN"
  - params for ONE media_pool create_timeline_from_clips call:
      clip_infos [{clip_id, start_frame, end_frame (EXCLUSIVE), record_frame (relative), track_index: 1}]
  - markers (judgment calls) as timeline-relative frames
  - expectations for verify_build.py

--clip-fps is the imported clip's FPS property as Resolve reports it. If it differs from the
fps the cuts were refined at, the cuts are re-refined at the Resolve rate first (same
decisions, same version number), because frames must be SOURCE frames at the clip's rate.

Usage:
  python tools/resolve_plan.py <job> --clip-id <media pool id> --clip-fps 30 [--version N]
  python tools/resolve_plan.py <job> --print-params     # print the MCP params JSON of the latest plan
"""
from __future__ import annotations

import argparse
import json

from _common import job_dir, latest_version, load_job, load_json, parse_rate, rate_str, save_job, save_json
import refine_cuts

MARKER_COLOR = "Yellow"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--clip-id")
    ap.add_argument("--clip-fps", help="Resolve clip FPS property, e.g. 30 or 29.97")
    ap.add_argument("--version", type=int)
    ap.add_argument("--print-params", action="store_true")
    a = ap.parse_args()

    jd = job_dir(a.job)
    job = load_job(jd)
    v = a.version or latest_version(jd / "edit", "cuts", ".json")
    rd = jd / "resolve"
    if a.print_params:
        print(json.dumps(load_json(rd / f"plan_v{v}.json")["mcp_params"], ensure_ascii=False))
        return
    if not (a.clip_id and a.clip_fps):
        raise SystemExit("--clip-id and --clip-fps are required")

    clip_fps = parse_rate(a.clip_fps)
    job["fps_model"]["resolve_clip_fps"] = rate_str(clip_fps)
    job["resolve"]["clip_id"] = a.clip_id
    save_job(jd, job)

    cuts = load_json(jd / "edit" / f"cuts_v{v}.json")
    if parse_rate(cuts["fps"]) != clip_fps:
        print(f"fps model: cuts were at {cuts['fps']}, Resolve clip is {rate_str(clip_fps)}; re-refining v{v}")
        cuts = refine_cuts.run(jd, v, clip_fps)

    name = f"{job['job']} — cut v{v}"
    infos = [{"clip_id": a.clip_id, "start_frame": s["src_in_f"], "end_frame": s["src_out_f"],
              "record_frame": s["rec_in_f"], "track_index": 1} for s in cuts["segments"]]
    markers = [{"frame": j["rec_f"], "color": MARKER_COLOR, "name": f"JC {j['n']}",
                "note": f"{j['n']}. {j['note']}", "duration": 1} for j in cuts["judgment"]]
    plan = {
        "version": v, "timeline_name": name, "fps": rate_str(clip_fps),
        "mcp_params": {"name": name, "clip_infos": infos, "if_exists": "fail"},
        "markers": markers,
        "expect": {"segments": len(infos), "total_frames": cuts["total_frames"],
                   "items": [{"source_start": i["start_frame"], "source_end": i["end_frame"],
                              "rec_offset": i["record_frame"]} for i in infos]},
    }
    save_json(rd / f"plan_v{v}.json", plan)
    print(f"plan v{v}: '{name}', {len(infos)} segments, {cuts['total_frames']} frames at {rate_str(clip_fps)}, "
          f"{len(markers)} markers -> {(rd / f'plan_v{v}.json').as_posix()}")


if __name__ == "__main__":
    main()
