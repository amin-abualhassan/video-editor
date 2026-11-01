"""Stabilised 4K DNxHR HQX 10-bit intermediate of one source range (ffmpeg vidstab, two pass), then re-measure wobble.

  python tools/montage/stab_intermediate.py <job> --clip C0587 --from 10.0 --to 14.9 --out E:/Imperial_Reel/_work/intermediates
         [--zoom 7] [--smoothing 12] [--shakiness 6] [--check-from 11.0 --check-to 13.92]

The intermediate matches the source exactly in fps (24000/1001), frame size, colour tags (primaries/transfer/matrix/range
read from the source) and start timecode (source start TC + the range's first frame), with no audio (V1 is video only).
The range is chosen by the caller to exclude the stop-reach spike at the clip end (vidstab smoothing would smear it in).
Wobble is re-measured with footage_analyze.camera_motion (480 px gray, RANSAC similarity, px/frame @4K) on the source
range and on the result -> <out>/<clip>_stab_<a>-<b>.json. Exit 1 if the result's p95 wobble is still >= 0.8.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, load_json, save_json  # noqa: E402

FPS = Fraction(24000, 1001)


def tc_add(tc: str, frames: int, base: int = 24) -> str:
    h, m, s, f = [int(x) for x in tc.replace(";", ":").split(":")]
    tot = ((h * 60 + m) * 60 + s) * base + f + frames
    f = tot % base
    tot //= base
    return f"{tot // 3600:02d}:{tot // 60 % 60:02d}:{tot % 60:02d}:{f:02d}"


def gray(path: str, ss: float | None = None, n: int | None = None):
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"]
    if ss is not None:
        cmd += ["-ss", f"{ss:.4f}"]
    cmd += ["-i", path]
    if n:
        cmd += ["-frames:v", str(n)]
    cmd += ["-vf", "scale=480:270:flags=area,format=gray", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    k = len(raw) // (480 * 270)
    return np.frombuffer(raw[: k * 480 * 270], np.uint8).reshape(k, 270, 480)


def wob_stats(grays, fps: float, lo: int, hi: int) -> dict:
    import numpy as np
    from footage_analyze import camera_motion, stable_analysis
    mot = camera_motion(grays)
    wob, speed, _, _ = stable_analysis(mot, len(grays), 0.8, fps)
    w = np.array(wob[lo:hi])
    return {"max": round(float(w.max()), 2), "p95": round(float(np.percentile(w, 95)), 2), "median": round(float(np.median(w)), 2)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--clip", required=True)
    ap.add_argument("--from", dest="t0", type=float, required=True)
    ap.add_argument("--to", dest="t1", type=float, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--zoom", type=float, default=7)
    ap.add_argument("--smoothing", type=int, default=12)
    ap.add_argument("--shakiness", type=int, default=6)
    ap.add_argument("--tripod", action="store_true", help="vidstab tripod mode: lock to the first frame (static subjects)")
    ap.add_argument("--check-from", type=float)
    ap.add_argument("--check-to", type=float)
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    pool = load_json(jd / "resolve" / "pool.json")
    rec = pool[f"{a.clip}.MP4"]
    src = rec["file_path"]
    fa = int(round(Fraction(str(a.t0)) * FPS))
    fb = int(round(Fraction(str(a.t1)) * FPS))
    n = fb - fa
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{a.clip}_stab_{fa}-{fb}.mov"
    trf = out_dir / f"{a.clip}_{fa}-{fb}.trf"
    pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=color_primaries,color_transfer,color_space,color_range", "-of", "json", src],
                                   capture_output=True, text=True).stdout)["streams"][0]
    ss = fa * 1001 / 24000 - 0.002
    tc = tc_add(rec["start_tc"], fa)
    # pass 1 (run in out_dir: the trf path must not contain a drive colon for the filter parser)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.4f}", "-i", src, "-frames:v", str(n), "-an",
                        "-vf", f"vidstabdetect=shakiness={a.shakiness}:accuracy=15:result={trf.name}" + (":tripod=1" if a.tripod else ""), "-f", "null", "-"],
                       cwd=str(out_dir), capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(r.stderr[-1500:])
    vt = (f"vidstabtransform=input={trf.name}:smoothing={a.smoothing}:optzoom=0:zoom={a.zoom}:maxshift=60:maxangle=0.02:"
          f"interpol=bicubic:crop=black" + (":tripod=1" if a.tripod else "") + ",format=yuv422p10le")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.4f}", "-i", src, "-frames:v", str(n), "-an",
                        "-vf", vt, "-c:v", "dnxhd", "-profile:v", "dnxhr_hqx", "-pix_fmt", "yuv422p10le",
                        "-r", "24000/1001", "-timecode", tc,
                        "-color_primaries", pr.get("color_primaries", "bt709"), "-color_trc", pr.get("color_transfer", "bt709"),
                        "-colorspace", pr.get("color_space", "bt709"), "-color_range", pr.get("color_range", "tv"),
                        str(out)], cwd=str(out_dir), capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(r.stderr[-1500:])
    cnt = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_packets,r_frame_rate,width,height,pix_fmt,profile:stream_tags=timecode", "-of", "json",
                          str(out)], capture_output=True, text=True)
    st = json.loads(cnt.stdout)["streams"][0]
    # re-measure: source range (from the proxy) vs result, over the shot range if given
    c0 = int(round(Fraction(str(a.check_from)) * FPS)) - fa if a.check_from is not None else 0
    c1 = int(round(Fraction(str(a.check_to)) * FPS)) - fa if a.check_to is not None else n
    an = load_json(jd / "catalog" / "analysis.json")["clips"][a.clip]
    g_src = gray(an["proxy"], ss, n)
    g_out = gray(str(out))
    res = {"clip": a.clip, "src": src, "range_frames": [fa, fb], "range_s": [a.t0, a.t1], "out": out.as_posix(),
           "start_tc": tc, "src_start_tc": rec["start_tc"], "probe": st, "frames_ok": int(st.get("nb_read_packets", 0)) == n,
           "params": {"zoom": a.zoom, "smoothing": a.smoothing, "shakiness": a.shakiness, "maxshift": 60, "maxangle": 0.02,
                      "tripod": a.tripod},
           "check_range_rel": [c0, c1], "wob_source": wob_stats(g_src, float(FPS), c0, c1),
           "wob_result": wob_stats(g_out, float(FPS), c0, c1)}
    res["ok"] = res["frames_ok"] and res["wob_result"]["p95"] < 0.8
    save_json(out_dir / f"{a.clip}_stab_{fa}-{fb}.json", res)
    trf.unlink(missing_ok=True)
    print(json.dumps({k: res[k] for k in ("out", "start_tc", "frames_ok", "wob_source", "wob_result", "ok")}))
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
