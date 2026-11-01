"""Build a landscape master timeline in Resolve from plan/master_vN.json, read it back, save; render the mezzanine.

  build <job> [--version N]      V1 shots (video only, originals) via one create_timeline_from_clips; V2 caption overlay,
                                 A1 music and A2 VO (stereo tracks) via append_to_timeline at relative record frames;
                                 track names; markers (Blue chapters, Green caption, Red flagged/degraded); readback of every
                                 item (record in/out, source in/out, track) against the plan; save. -> resolve/build_vN.json
  render <job> [--version N] [--preset "Imperial — 4K mezzanine"]
                                 ProRes 422 HQ (or DNxHR HQX 10-bit if ProRes isn't offered) MOV, PCM 24-bit 48 kHz, at
                                 the timeline res/fps, into plan["exports_dir"] as <stem>_vN.mov (never overwrites).
                                 Saves the render settings as a render preset. -> resolve/render_vN.json

Plan schema (frames at the plan fps; src_out/rec_out exclusive):
  {"timeline": str, "fps": "24000/1001", "width": 3840, "height": 2160, "duration_frames": int,
   "v1": [{"n", "media": "C0522.MP4", "src_in", "src_out", "rec_in", "rec_out", "chapter", "cut", "why", "flag"?}],
   "v2": [{"media": "caption_v1.mov", "path", "src_in", "src_out", "rec_in", "rec_out"}],
   "a1": [{"media", "path", "src_in", "src_out", "rec_in", "rec_out"}], "a2": [...],
   "markers": [{"frame", "color", "name", "note"}], "track_names": {"video": {...}, "audio": {...}},
   "exports_dir": "E:/Imperial_Reel/exports", "mezzanine_stem": "imperial-reel_master_4k"}
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_mcp_venv, job_path, latest, load_json, save_json  # noqa: E402


def pool_ids(R) -> dict:
    root = R.call("media_pool", "get_root_folder").get("name") or "Master"
    subs = R.call("folder", "get_subfolders", {"path": root}).get("subfolders") or []
    out = {}
    for b in [root] + [f"{root}/{(s.get('name') if isinstance(s, dict) else s)}" for s in subs]:
        for c in R.call("folder", "get_clips", {"path": b}).get("clips") or []:
            out[c.get("name")] = c.get("id") or c.get("clip_id")
    return out


def ensure_imported(R, files_by_bin: dict[str, list[str]]) -> dict:
    ids = pool_ids(R)
    root = R.call("media_pool", "get_root_folder").get("name") or "Master"
    subs = [s.get("name") if isinstance(s, dict) else s for s in (R.call("folder", "get_subfolders", {"path": root}).get("subfolders") or [])]
    for b, files in files_by_bin.items():
        todo = [f for f in files if Path(f).name not in ids]
        if not todo:
            continue
        if b not in subs:
            R.call("media_pool", "add_subfolder", {"name": b})
        R.call("media_pool", "safe_import_media", {"paths": [str(Path(f)) for f in todo], "target_folder": f"{root}/{b}"})
    R.try_call("media_pool", "set_current_folder", {"path": root})
    return pool_ids(R)


def cmd_build(jd: Path, v: int, verify_only: bool = False) -> int:
    from rlib import R
    plan = load_json(jd / "plan" / f"master_v{v}.json")
    name = plan["timeline"]
    rep = {"timeline": name, "version": v, "log": []}
    tls = [t.get("name") if isinstance(t, dict) else t for t in R.call("timeline", "list").get("timelines", [])]
    if verify_only:
        return verify(jd, R, plan, v, rep)
    if name in tls:
        print(json.dumps({"error": f"timeline {name!r} already exists (never overwritten): bump the version/name"}))
        return 30
    ids = ensure_imported(R, {"Graphics": [it["path"] for it in plan.get("v2", [])],
                              "Audio": [it["path"] for it in plan.get("a1", []) + plan.get("a2", [])]})
    miss = [it["media"] for it in plan["v1"] + plan.get("v2", []) + plan.get("a1", []) + plan.get("a2", []) if it["media"] not in ids]
    if miss:
        print(json.dumps({"error": f"not in the media pool: {miss}"}))
        return 30
    R.call("media_pool", "create_timeline_from_clips", {"name": name, "if_exists": "fail", "clip_infos": [
        {"clip_id": ids[it["media"]], "start_frame": it["src_in"], "end_frame": it["src_out"], "record_frame": it["rec_in"],
         "track_index": 1, "media_type": 1} for it in plan["v1"]]})
    cur = R.use_timeline(name)
    start = int(cur["start_frame"])
    rep["start_frame"] = start
    rep["timeline_settings"] = {k: R.call("timeline", "get_setting", {"name": k}).get("settings")
                                for k in ("timelineFrameRate", "timelineResolutionWidth", "timelineResolutionHeight")}
    # tracks: V2, and stereo A1/A2
    while int(R.call("timeline", "get_track_count", {"track_type": "video"}).get("count", 1)) < 2:
        R.call("timeline", "add_track", {"track_type": "video"})
    while int(R.call("timeline", "get_track_count", {"track_type": "audio"}).get("count", 0)) < 2:
        R.call("timeline", "add_track", {"track_type": "audio", "options": {"audioType": "stereo"}})
    for idx in (1, 2):
        sub = R.call("timeline", "get_track_sub_type", {"track_type": "audio", "index": idx}).get("sub_type")
        rep[f"a{idx}_subtype_initial"] = sub
        if sub != "stereo":
            R.call("timeline", "add_track", {"track_type": "audio", "options": {"audioType": "stereo", "index": idx}})
            R.call("timeline", "delete_track", {"track_type": "audio", "index": idx + 1}, confirm=True)
            sub = R.call("timeline", "get_track_sub_type", {"track_type": "audio", "index": idx}).get("sub_type")
            rep["log"].append(f"A{idx} replaced with a stereo track -> {sub}")
    R.use_timeline(name)
    for tk, mt, ti in (("v2", 1, 2), ("a1", 2, 1), ("a2", 2, 2)):
        if plan.get(tk):
            R.call("media_pool", "append_to_timeline", {"clip_infos": [
                {"clip_id": ids[it["media"]], "start_frame": it["src_in"], "end_frame": it["src_out"], "record_frame": it["rec_in"],
                 "record_frame_mode": "relative", "track_index": ti, "media_type": mt} for it in plan[tk]]})
    R.use_timeline(name)
    for tt, names in (plan.get("track_names") or {}).items():
        for idx, nm in names.items():
            R.try_call("timeline", "set_track_name", {"track_type": tt, "index": int(idx), "name": nm})
    for m in plan.get("markers", []):
        R.try_call("timeline_markers", "add", {"frame": m["frame"], "color": m["color"], "name": m["name"], "note": m.get("note", ""),
                                               "duration": m.get("duration", 1)})
    return verify(jd, R, plan, v, rep)


def verify(jd: Path, R, plan: dict, v: int, rep: dict) -> int:
    name = plan["timeline"]
    cur = R.use_timeline(name)
    start = int(cur["start_frame"])
    rep.setdefault("start_frame", start)
    st = R.call("timeline", "probe_timeline_structure", {"track_types": ["video", "audio"]})
    (jd / "resolve").mkdir(exist_ok=True)
    save_json(jd / "resolve" / f"readback_v{v}.json", st)

    def items(tt, idx):
        for t in st["tracks"].get(tt, {}).get("tracks", []):
            if int(t["track_index"]) == idx:
                return sorted(t["items"], key=lambda i: i["start"])
        return []
    checks, bad = [], []
    for tk, tt, ti in (("v1", "video", 1), ("v2", "video", 2), ("a1", "audio", 1), ("a2", "audio", 2)):
        got = items(tt, ti)
        want = sorted(plan.get(tk, []), key=lambda x: x["rec_in"])
        ok_n = len(got) == len(want)
        checks.append({"track": tk, "want": len(want), "got": len(got), "ok": ok_n})
        if not ok_n:
            bad.append(f"{tk}: {len(got)} items, plan {len(want)}")
        for k, (w, g) in enumerate(zip(want, got)):
            # source in = GetLeftOffset (frames trimmed from the media head). GetSourceStartFrame (the probe's
            # source_start) rounds the absolute-timecode frame down on some clips (Sony 23.976 TC) and reads 1 low.
            lo = None
            if tt == "video":
                ok_lo, r_lo = R.try_call("timeline_item", "get_left_offset", {"track_type": tt, "track_index": ti, "item_index": k})
                lo = int(r_lo.get("offset")) if ok_lo and isinstance(r_lo, dict) and r_lo.get("offset") is not None else None
            s_in = lo if lo is not None else (g.get("source_start") or 0)
            s_out = s_in + (g["end"] - g["start"])
            d = {"rec_in": g["start"] - start - w["rec_in"], "rec_out": g["end"] - start - w["rec_out"],
                 "src_in": s_in - w["src_in"], "src_out": s_out - w["src_out"]}
            w["_readback"] = {"left_offset": lo, "source_start_frame": g.get("source_start"), "rec": [g["start"] - start, g["end"] - start]}
            if tt == "audio":   # audio source frames read back at their own rate; check record placement + length
                d = {"rec_in": d["rec_in"], "rec_out": d["rec_out"]}
            if any(abs(x) > 0 for x in d.values()):
                bad.append(f"{tk} #{w.get('n', '')} {w['media']}: {d}")
    rep["checks"] = checks
    rep["mismatches"] = bad
    rep["duration_frames"] = int(R.call("timeline", "get_current").get("end_frame", 0)) - start
    rep["markers"] = len(R.call("timeline_markers", "get_all").get("markers") or {})
    R.call("project_manager", "save")
    rep["saved"] = True
    save_json(jd / "resolve" / f"build_v{v}.json", rep)
    print(json.dumps({k: rep.get(k) for k in ("timeline", "start_frame", "checks", "mismatches", "duration_frames", "markers", "log",
                                              "timeline_settings")}, default=str))
    return 0 if not bad else 30


def cmd_render(jd: Path, v: int, preset: str) -> int:
    from rlib import R
    plan = load_json(jd / "plan" / f"master_v{v}.json")
    out_dir = Path(plan["exports_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = plan["mezzanine_stem"]
    n = v
    while (out_dir / f"{stem}_v{n}.mov").exists():
        n += 1
    custom = f"{stem}_v{n}"
    R.use_timeline(plan["timeline"])
    codecs = R.call("render", "get_codecs", {"format": "mov"}).get("codecs") or {}
    codec = "ProRes422HQ" if "ProRes422HQ" in codecs.values() else "DNxHRHQX_10"
    R.call("render", "set_format_and_codec", {"format": "mov", "codec": codec})
    settings = {"SelectAllFrames": True, "TargetDir": str(out_dir), "CustomName": custom,
                "FormatWidth": plan["width"], "FormatHeight": plan["height"], "FrameRate": 23.976,
                "ExportVideo": True, "ExportAudio": True, "AudioCodec": "lpcm", "AudioSampleRate": 48000, "AudioBitDepth": 24}
    ok, r = R.try_call("render", "set_settings", {"settings": settings})
    if not ok:
        settings.pop("AudioCodec")
        R.call("render", "set_settings", {"settings": settings})
    saved = R.try_call("render", "save_preset", {"name": preset})
    job_id = R.call("render", "prepare_render_job", {"target_dir": str(out_dir), "settings": settings, "format": "mov", "codec": codec,
                                                      "custom_name": custom, "require_temp_target": False}).get("job_id")
    R.call("render", "start", {"job_ids": [job_id]})
    t0 = time.time()
    while time.time() - t0 < 5400:
        time.sleep(5)
        if not R.call("render", "is_rendering").get("rendering"):
            break
    status = R.call("render", "get_job_status", {"job_id": job_id})
    ver = R.call("render", "verify_output", {"job_id": job_id, "expected_frames": plan["duration_frames"]})
    R.try_call("render", "delete_job", {"job_id": job_id})
    R.try_call("project_manager", "save")
    presets = R.call("render", "list_presets").get("presets") or []
    res = {"output": ver.get("output_path"), "exists": bool(ver.get("output_exists")), "codec": codec, "seconds": round(time.time() - t0, 1),
           "status": status, "warnings": ver.get("warnings"), "preset_saved": saved[0], "preset_listed": preset in presets,
           "settings": settings}
    save_json(jd / "resolve" / f"render_v{n}.json", {**res, "verify": ver})
    print(json.dumps({k: res[k] for k in ("output", "exists", "codec", "seconds", "warnings", "preset_saved", "preset_listed")}, default=str))
    return 0 if res["exists"] else 30


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("job")
    b.add_argument("--version", type=int)
    b.add_argument("--verify-only", action="store_true", help="read back an existing timeline against the plan")
    r = sub.add_parser("render")
    r.add_argument("job")
    r.add_argument("--version", type=int)
    r.add_argument("--preset", default="Imperial — 4K mezzanine")
    a = ap.parse_args()
    ensure_mcp_venv()
    jd = job_path(a.job)
    v = a.version or latest(jd / "plan", "master", ".json")
    sys.exit(cmd_build(jd, v, a.verify_only) if a.cmd == "build" else cmd_render(jd, v, a.preset))


if __name__ == "__main__":
    main()
