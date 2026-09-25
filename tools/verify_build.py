"""Stage D: verify a built Resolve timeline against its plan, from a readback file.

Save the MCP readback of `timeline probe_timeline_structure` (with the target timeline
made current and confirmed by name) to resolve/readback_vN.json, plus the timeline's
start frame from `timeline get_current`. Then:

  python tools/verify_build.py <job> [--version N] [--start-frame 108000]

Checks: V1 and A1 item counts == segment count; every item's source_start/source_end
(exclusive) matches the plan exactly; record positions (minus the timeline's real start
frame) match; total duration matches. Detects a uniform 1.001 drift (wrong fps model:
delete and rebuild; never nudge frames). Writes resolve/build_vN.json. Exit 1 on failure.
"""
from __future__ import annotations

import argparse
import sys

from _common import job_dir, latest_version, load_job, load_json, save_job, save_json


def items_on(readback: dict, ttype: str, idx: int) -> list[dict]:
    """probe_timeline_structure shape: {tracks: {video: {track_count, tracks: [{track_index, items}]}}}."""
    data = readback.get("result", readback)
    for t in data["tracks"].get(ttype, {}).get("tracks", []):
        if int(t["track_index"]) == idx:
            return sorted(t["items"], key=lambda it: it["start"])
    return []


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--version", type=int)
    ap.add_argument("--start-frame", type=int, help="timeline start frame (from timeline get_current)")
    a = ap.parse_args()

    jd = job_dir(a.job)
    rd = jd / "resolve"
    v = a.version or latest_version(rd, "plan", ".json")
    plan = load_json(rd / f"plan_v{v}.json")
    rb = load_json(rd / f"readback_v{v}.json")
    exp = plan["expect"]
    v1, a1 = items_on(rb, "video", 1), items_on(rb, "audio", 1)
    start = a.start_frame if a.start_frame is not None else (v1[0]["start"] if v1 else 0)

    problems = []
    if len(v1) != exp["segments"]:
        problems.append(f"V1 has {len(v1)} items, expected {exp['segments']}")
    if len(a1) != exp["segments"]:
        problems.append(f"A1 has {len(a1)} items, expected {exp['segments']}")
    ratios = []
    rows = []
    for k, (e, it) in enumerate(zip(exp["items"], v1), 1):
        got = (it.get("source_start"), it.get("source_end"), it["start"] - start)
        want = (e["source_start"], e["source_end"], e["rec_offset"])
        ok = got == want
        rows.append({"seg": f"S{k}", "want": want, "got": got, "ok": ok})
        if not ok:
            problems.append(f"S{k}: want src {want[0]}-{want[1]} rec+{want[2]}, got {got[0]}-{got[1]} rec+{got[2]}")
        wd, gd = e["source_end"] - e["source_start"], it["end"] - it["start"]
        if wd:
            ratios.append(gd / wd)
    total = (v1[-1]["end"] - start) if v1 else 0
    if total != exp["total_frames"]:
        problems.append(f"total {total} frames, expected {exp['total_frames']}")
    drift = None
    if ratios and all(abs(r - 1.001) < 0.0006 or abs(r - 1 / 1.001) < 0.0006 for r in ratios):
        drift = sum(ratios) / len(ratios)
        problems.insert(0, f"uniform {drift:.4f} duration drift: fps model is wrong. Delete this timeline and "
                           "rebuild at the right rate; never nudge frames.")

    ok = not problems
    result = {"version": v, "timeline_name": plan["timeline_name"], "ok": ok, "start_frame": start,
              "v1_items": len(v1), "a1_items": len(a1), "expected_segments": exp["segments"],
              "total_frames": total, "expected_total_frames": exp["total_frames"], "drift": drift,
              "problems": problems, "items": rows}
    save_json(rd / f"build_v{v}.json", result)
    if ok:
        job = load_job(jd)
        tls = job["resolve"].setdefault("timelines", [])
        if plan["timeline_name"] not in tls:
            tls.append(plan["timeline_name"])
        job["stage"] = "built"
        save_job(jd, job)
        print(f"VERIFIED '{plan['timeline_name']}': {len(v1)} V1 / {len(a1)} A1 items, {total} frames, all source ranges exact")
    else:
        print(f"FAILED '{plan['timeline_name']}':")
        for p in problems[:30]:
            print("  " + p)
        sys.exit(1)


if __name__ == "__main__":
    main()
