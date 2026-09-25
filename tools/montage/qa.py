"""M8: automatic QA of a rendered montage.

  check <job> [--version N] [--file F]   file (res/fps/frames/audio), loudness (ebur128: integrated,
                                         true peak), black/frozen frames near head/tail/cuts, cut sync
                                         (scene-detected render cuts vs planned V1 cut frames: mean/max
                                         offset, must be <= 1 frame), contact sheet at 4 fps for the
                                         visual review -> qa/report_vN.json, qa/sheet_vN_*.jpg.
                                         Prints the loudness correction (dB) if it is needed.
  conform <job> [--version N] [--file F]   if the render's video bitrate is > 30 Mbps (Resolve refuses quality
                                         settings on free 21.0.4), re-encode video to ~22 Mbps H.264 (audio copied).
  gain <job> --db X [--version N] [--file F]   last-resort loudness fix: one gain on the deliverable's
                                         audio only (video stream copied untouched).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, latest, load_job, load_json, parse_rate, save_json  # noqa: E402

TARGET_LUFS, TP_MAX = -14.0, -1.0


def loudness(p: str) -> dict:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", p, "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    txt = r.stderr[r.stderr.rfind("Summary:"):]
    i = re.search(r"I:\s+(-?[\d.]+) LUFS", txt)
    tp = re.search(r"Peak:\s+(-?[\d.]+) dBFS", txt)
    lra = re.search(r"LRA:\s+(-?[\d.]+) LU", txt)
    return {"integrated": float(i.group(1)) if i else None, "true_peak": float(tp.group(1)) if tp else None,
            "lra": float(lra.group(1)) if lra else None}


def detect(p: str, flt: str, key: str) -> list[tuple[float, float]]:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", p, "-vf", flt, "-an", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = []
    if key == "black":
        for m in re.finditer(r"black_start:([\d.]+) black_end:([\d.]+)", r.stderr):
            out.append((float(m.group(1)), float(m.group(2))))
    else:
        st = None
        for ln in r.stderr.splitlines():
            if "freeze_start" in ln:
                st = float(ln.split("freeze_start:")[1].split()[0])
            elif "freeze_end" in ln and st is not None:
                out.append((st, float(ln.split("freeze_end:")[1].split()[0])))
                st = None
    return out


def cmd_check(jd: Path, v: int, file: str | None) -> int:
    import numpy as np
    import cv2
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    F = parse_rate(plan["fps"])
    D = plan["duration_frames"]
    p = file or str(jd / "outputs" / f"{job['job']}_v{v}.mp4")
    if not Path(p).exists():
        print(json.dumps({"ok": False, "why": f"render missing: {p}"}))
        return 30
    pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                                    "stream=codec_type,codec_name,width,height,r_frame_rate,nb_read_packets,sample_rate,bit_rate:format=duration,bit_rate",
                                    "-of", "json", p], capture_output=True, text=True).stdout)
    vs = next(s for s in pr["streams"] if s["codec_type"] == "video")
    au = [s for s in pr["streams"] if s["codec_type"] == "audio"]
    frames = int(vs.get("nb_read_packets", 0))
    fileck = {"width": vs["width"], "height": vs["height"], "fps": vs["r_frame_rate"], "frames": frames, "expected_frames": D,
              "audio": bool(au), "audio_sr": au[0].get("sample_rate") if au else None, "video_bitrate_mbps":
              round(int(vs.get("bit_rate") or pr["format"].get("bit_rate") or 0) / 1e6, 1), "codec": vs["codec_name"]}
    problems = []
    if (vs["width"], vs["height"]) != (plan["width"], plan["height"]):
        problems.append(f"resolution {vs['width']}x{vs['height']}")
    if parse_rate(vs["r_frame_rate"]) != F:
        problems.append(f"fps {vs['r_frame_rate']} != {plan['fps']}")
    if abs(frames - D) > 1:
        problems.append(f"{frames} frames, timeline has {D}")
    if not au:
        problems.append("no audio stream")
    loud = loudness(p)
    fix_db = 0.0
    if loud["integrated"] is not None:
        need = TARGET_LUFS - loud["integrated"]
        fix_db = round(min(need, TP_MAX - loud["true_peak"]) if need > 0 else need, 2)
        if abs(loud["integrated"] - TARGET_LUFS) > 1.0 or loud["true_peak"] > TP_MAX:
            problems.append(f"loudness {loud['integrated']} LUFS / TP {loud['true_peak']} dBTP (fix {fix_db:+.2f} dB)")
    blacks = detect(p, "blackdetect=d=0.08:pic_th=0.97", "black")
    freezes = detect(p, "freezedetect=n=-60dB:d=0.6", "freeze")
    dur = D / float(F)
    v1s = sorted(plan["tracks"]["V1"], key=lambda x: x["rec_in"])
    flashes = [(u["rec_in"], u["rec_out"]) for tk, its in plan["tracks"].items() if tk != "V1" for u in its
               if u.get("kind") == "flash" or (u.get("kind") == "transition" and u["regen"]["kind"] != "ramp")]
    flashes += [(d["rec_in"], d["rec_out"]) for d in plan.get("v1_transitions", [])]   # real dissolves
    under_flash = [it["rec_in"] for it in v1s[1:] if any(a <= it["rec_in"] < b for a, b in flashes)]
    # stutters (same shot) and cuts under a flash overlay are not visible to scene detection: verified by the build readback
    cuts_plan = [it["rec_in"] for it in v1s[1:] if not it.get("stutter_of") and it["rec_in"] not in under_flash]
    cat = {s["id"]: s for s in load_json(jd / "catalog.json")["shots"]} if (jd / "catalog.json").exists() else {}
    dark_spans = [(it["rec_in"] / float(F), it["rec_out"] / float(F)) for it in v1s if cat.get(it["shot"], {}).get("bright", 1) < 0.08]
    head_tail = [b for b in blacks if (b[0] < 0.2 or b[1] > dur - 0.2)
                 and not any(a - 0.1 <= b[0] and b[1] <= z + 0.1 for a, z in dark_spans)]
    if head_tail:
        problems.append(f"black frames at head/tail: {head_tail}")
    # sync: detected cuts in the render vs planned cut frames
    from scenedetect import ContentDetector, detect as sdetect
    sc = sdetect(p, ContentDetector(threshold=22.0, min_scene_len=3), show_progress=False)
    det_all = [s.get_frames() for s, _ in sc[1:]]
    overlay_edges = {f for tk, its in plan["tracks"].items() if tk != "V1" for u in its for f in (u["rec_in"], u["rec_out"])}
    v1_edges = {it["rec_in"] for it in v1s}
    det = [d for d in det_all if d in v1_edges or all(abs(d - e) > 1 for e in overlay_edges)]
    offs, missing = [], []
    for c in cuts_plan:
        near = [d - c for d in det if abs(d - c) <= 4]
        if near:
            offs.append(min(near, key=abs))
        else:
            missing.append(c)
    sync = {"planned_cuts": len(cuts_plan), "stutter_cuts_by_readback": sum(1 for it in v1s if it.get("stutter_of")),
            "flash_or_transition_cuts_by_readback": len(under_flash),
            "matched": len(offs), "missing": missing, "detected_total": len(det_all), "overlay_edges_ignored": len(det_all) - len(det),
            "mean_offset": round(float(np.mean(offs)), 2) if offs else None, "max_abs_offset": int(max(map(abs, offs))) if offs else None}
    if offs and max(map(abs, offs)) > 1:
        problems.append(f"cut sync max offset {max(map(abs, offs))} frames")
    if missing:
        problems.append(f"{len(missing)} planned cut(s) not detected in the render: {missing[:8]}")
    # contact sheet at 4 fps
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-vf", "fps=4,scale=135:240,format=bgr24", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    n = len(raw) // (135 * 240 * 3)
    fr = np.frombuffer(raw[: n * 135 * 240 * 3], np.uint8).reshape(n, 240, 135, 3).copy()
    sheets = []
    per_row, per_sheet = 16, 64
    for f in (jd / "qa").glob(f"sheet_v{v}_*.jpg"):
        f.unlink()
    for s0 in range(0, n, per_sheet):
        tiles = []
        for i in range(s0, min(n, s0 + per_sheet)):
            t = fr[i]
            cv2.putText(t, f"{i / 4:.2f}", (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1)
            tiles.append(t)
        while len(tiles) % per_row:
            tiles.append(np.zeros_like(fr[0]))
        sheet = np.vstack([np.hstack(tiles[r:r + per_row]) for r in range(0, len(tiles), per_row)])
        sp = jd / "qa" / f"sheet_v{v}_{s0 // per_sheet + 1}.jpg"
        cv2.imwrite(str(sp), sheet, [cv2.IMWRITE_JPEG_QUALITY, 80])
        sheets.append(sp.as_posix())
    rep = {"version": v, "file": p, "file_check": fileck, "loudness": loud, "loudness_fix_db": fix_db if abs(fix_db) > 0.05 else 0.0,
           "black": blacks, "dark_shots": dark_spans, "freeze": freezes, "sync": sync, "sheets": sheets, "problems": problems, "ok": not problems,
           "safe_area": "text y kept within 18-66% by the plan validator; check faces/text overlap on the sheets"}
    save_json(jd / "qa" / f"report_v{v}.json", rep)
    print(json.dumps({k: rep[k] for k in ("ok", "problems", "loudness", "loudness_fix_db", "sync", "file_check", "sheets")}))
    return 0 if rep["ok"] else 1


def vbitrate(p: Path) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=bit_rate", "-of", "json", str(p)],
                       capture_output=True, text=True)
    return int(json.loads(r.stdout)["streams"][0].get("bit_rate") or 0)


def cmd_conform(jd: Path, v: int, file: str | None) -> int:
    job = load_job(jd)
    p = Path(file or jd / "outputs" / f"{job['job']}_v{v}.mp4")
    br = vbitrate(p)
    if br <= 30e6:
        print(json.dumps({"conformed": False, "mbps": round(br / 1e6, 1)}))
        return 0
    tmp = p.with_name(p.stem + "_22m.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(p), "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset", "slow", "-b:v", "22M",
                    "-maxrate", "25M", "-bufsize", "44M", "-pix_fmt", "yuv420p", "-profile:v", "high", "-color_primaries", "bt709",
                    "-color_trc", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", "-c:a", "copy", str(tmp)], check=True)
    tmp.replace(p)
    print(json.dumps({"conformed": True, "from_mbps": round(br / 1e6, 1), "to_mbps": round(vbitrate(p) / 1e6, 1)}))
    return 0


def cmd_gain(jd: Path, v: int, db: float, file: str | None) -> int:
    job = load_job(jd)
    p = Path(file or jd / "outputs" / f"{job['job']}_v{v}.mp4")
    tmp = p.with_name(p.stem + "_gain.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(p), "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy", "-af", f"volume={db}dB",
                    "-c:a", "aac", "-b:a", "320k", "-ar", "48000", str(tmp)], check=True)
    tmp.replace(p)
    print(json.dumps({"ok": True, "gain_db": db, "file": p.as_posix(), "loudness": loudness(str(p))}))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("job")
    c.add_argument("--version", type=int)
    c.add_argument("--file")
    cf = sub.add_parser("conform")
    cf.add_argument("job")
    cf.add_argument("--version", type=int)
    cf.add_argument("--file")
    g = sub.add_parser("gain")
    g.add_argument("job")
    g.add_argument("--db", type=float, required=True)
    g.add_argument("--version", type=int)
    g.add_argument("--file")
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    v = a.version or latest(jd / "plan", "montage", ".json")
    if a.cmd == "check":
        sys.exit(cmd_check(jd, v, a.file))
    if a.cmd == "conform":
        sys.exit(cmd_conform(jd, v, a.file))
    sys.exit(cmd_gain(jd, v, a.db, a.file))


if __name__ == "__main__":
    main()
