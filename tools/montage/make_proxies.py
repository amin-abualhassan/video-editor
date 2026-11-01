"""Make 1920x1080 H.264 (NVENC) proxies of every source clip and verify them.

Each proxy is full length with the source's exact frame count, fps, start timecode and audio
channel count: short GOP (12, no B-frames) for scrubbing, bt709 tags, PCM audio, .mov. Decodes
with -hwaccel cuda + scale_cuda (lanczos); falls back to CPU decode + swscale lanczos per clip.
Writes <out>/proxies.json with the verification per clip. Existing verified proxies are kept.

Usage:
  python tools/montage/make_proxies.py <job> --out E:/Imperial_Reel/_work/proxies [--only C0522,C0524] [--jobs 2]
  python tools/montage/make_proxies.py <job> --out DIR --verify-only
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import job_path, load_json, save_json  # noqa: E402

os.environ.setdefault("PYTHONUTF8", "1")


def probe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                        "stream=index,codec_type,width,height,r_frame_rate,nb_read_packets,channels:stream_tags=timecode"
                        ":format_tags=timecode", "-of", "json", path], capture_output=True, text=True)
    d = json.loads(r.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    a = [s for s in d.get("streams", []) if s.get("codec_type") == "audio"]
    tc = None
    for s in d.get("streams", []):
        tc = tc or (s.get("tags") or {}).get("timecode")
    tc = tc or (d.get("format", {}).get("tags") or {}).get("timecode")
    return {"w": v.get("width"), "h": v.get("height"), "fps": v.get("r_frame_rate"),
            "frames": int(v.get("nb_read_packets") or 0), "audio_ch": [s.get("channels") for s in a], "tc": tc}


def encode(src: str, dst: Path, tc: str | None, cuda: bool) -> subprocess.CompletedProcess:
    venc = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-profile:v", "high", "-rc", "vbr", "-cq", "21",
            "-b:v", "14M", "-maxrate", "24M", "-bufsize", "28M", "-g", "12", "-bf", "0",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    if cuda:
        pre = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
        vf = "scale_cuda=1920:1080:interp_algo=lanczos"
    else:
        pre = []
        vf = "scale=1920:1080:flags=lanczos,format=yuv420p"
    cmd = ["ffmpeg", "-v", "error", "-y", *pre, "-i", src, "-map", "0:v:0", "-map", "0:a?", "-vf", vf,
           "-fps_mode", "passthrough", *venc, "-c:a", "pcm_s16le", "-map_metadata", "-1"]
    if tc:
        cmd += ["-timecode", tc]
    cmd += [str(dst)]
    return subprocess.run(cmd, capture_output=True, text=True)


def verify(src_info: dict, dst: Path) -> dict:
    p = probe(str(dst))
    ok = (p["w"], p["h"]) == (1920, 1080) and p["fps"] == src_info["fps"] and p["frames"] == src_info["frames"] \
        and p["tc"] == src_info["tc"] and p["audio_ch"] == src_info["audio_ch"]
    return {"ok": ok, "proxy": p}


def one(rec: dict, out: Path, verify_only: bool) -> dict:
    src = rec["path"]
    dst = out / (Path(src).stem + ".mov")
    si = probe(src)
    res = {"name": rec["name"], "src": src, "proxy_path": dst.as_posix(), "src_info": si}
    if dst.exists():
        v = verify(si, dst)
        if v["ok"] or verify_only:
            return {**res, **v, "path_used": "existing"}
    if verify_only:
        return {**res, "ok": False, "error": "missing"}
    used = "cuda"
    r = encode(src, dst, si["tc"], True)
    if r.returncode != 0:
        used = "cpu"
        r = encode(src, dst, si["tc"], False)
    if r.returncode != 0:
        return {**res, "ok": False, "error": r.stderr[-600:], "path_used": used}
    return {**res, **verify(si, dst), "path_used": used}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args()
    jd = job_path(a.job)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    recs = [r for r in load_json(jd / "footage.json")["files"] if r["kind"] == "video"]
    if a.only:
        want = {x.strip().upper().removesuffix(".MP4") for x in a.only.split(",")}
        recs = [r for r in recs if Path(r["name"]).stem.upper() in want]
    man_p = out / "proxies.json"
    man = load_json(man_p) if man_p.exists() else {}
    with ThreadPoolExecutor(a.jobs) as ex:
        for res in ex.map(lambda r: one(r, out, a.verify_only), recs):
            man[res["name"]] = res
            print(f"{res['name']}: {'OK' if res.get('ok') else 'FAIL'} {res.get('path_used', '')} "
                  f"frames {res['src_info']['frames']}->{res.get('proxy', {}).get('frames')} tc {res['src_info']['tc']}"
                  + (f" ERR {res.get('error', '')[:200]}" if not res.get("ok") else ""), flush=True)
            save_json(man_p, man)
    bad = [k for k, v in man.items() if not v.get("ok")]
    print(json.dumps({"proxies": len(man), "ok": len(man) - len(bad), "bad": bad}))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
