"""M1: ingest & probe a footage folder (read-only), choose the project fps, guard disk.

Walks the folder recursively and ffprobes every video/photo: duration, resolution,
rotation, display orientation, r/avg fps (VFR), codec, bit depth, chroma, HDR transfer,
audio, creation time, GPS. Writes projects/<job>/footage.json. The project fps is the
family (24/25/30) most footage shares by duration; 50/60/120 fps clips are slow-motion
candidates, never the reason to pick 60. Logs the choice in decisions.md.

Usage:
  python tools/montage/probe_footage.py <job>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import (PHOTO_EXT, VIDEO_EXT, decide, ensure_venv, fast_hash, ffprobe, free_gb, job_path, load_job,  # noqa: E402
                     save_job, save_json)

HDR_TRC = {"arib-std-b67": "HLG", "smpte2084": "PQ"}


def fam(fps: float) -> int | None:
    for base in (24, 25, 30):
        for mult in (1, 2, 4, 5):
            if abs(fps - base * mult) < 0.6 or abs(fps - base * mult / 1.001) < 0.1:
                return base
    return None


def gps(tags: dict) -> str | None:
    for k, v in tags.items():
        if "location" in k.lower() and re.match(r"^[+-]\d", str(v)):
            return str(v)
    return None


def probe_one(p: Path) -> dict:
    info = ffprobe(p)
    fmt = info.get("format", {})
    tags = {**(fmt.get("tags") or {})}
    vs = [s for s in info["streams"] if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    aus = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    kind = "photo" if p.suffix.lower() in PHOTO_EXT else "video"
    rec = {"path": p.as_posix(), "name": p.name, "kind": kind, "size": p.stat().st_size}
    if not vs:
        rec["error"] = "no video stream"
        return rec
    v = vs[0]
    tags.update(v.get("tags") or {})
    rot = 0
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if not rot and (v.get("tags") or {}).get("rotate"):
        rot = int(v["tags"]["rotate"])
    w, h = int(v.get("width", 0)), int(v.get("height", 0))
    if kind == "photo":  # ffprobe does not report EXIF orientation for stills
        try:
            from PIL import Image
            with Image.open(p) as im:
                o = (im.getexif() or {}).get(0x0112, 1)
            rot = {3: 180, 6: -90, 8: 90}.get(o, 0)
        except Exception:  # noqa: BLE001
            pass
    dw, dh = (h, w) if abs(rot) % 180 == 90 else (w, h)
    r = Fraction(v.get("r_frame_rate", "0/1")) if v.get("r_frame_rate", "0/0") != "0/0" else Fraction(0)
    a = Fraction(v.get("avg_frame_rate", "0/1")) if v.get("avg_frame_rate", "0/0") != "0/0" else Fraction(0)
    pf = v.get("pix_fmt", "")
    depth = int(v["bits_per_raw_sample"]) if str(v.get("bits_per_raw_sample", "")).isdigit() else (10 if "10" in pf else 12 if "12" in pf else 8)
    chroma = "4:4:4" if "444" in pf else "4:2:2" if "422" in pf else "4:2:0" if "420" in pf else pf
    trc = v.get("color_transfer")
    dur = float(fmt.get("duration") or v.get("duration") or 0) if kind == "video" else 0.0
    fps = float(a or r) if kind == "video" else 0.0
    rec.update({
        "duration": round(dur, 3), "width": w, "height": h, "rotation": rot, "disp_w": dw, "disp_h": dh,
        "orientation": "portrait" if dh > dw else "landscape" if dw > dh else "square",
        "r_fps": v.get("r_frame_rate"), "avg_fps": v.get("avg_frame_rate"), "fps": round(fps, 3),
        "vfr": bool(kind == "video" and r and a and abs(float(r) - float(a)) > 0.01),
        "codec": v.get("codec_name"), "profile": v.get("profile"), "pix_fmt": pf, "bit_depth": depth, "chroma": chroma,
        "transfer": trc, "primaries": v.get("color_primaries"), "hdr": HDR_TRC.get(trc),
        "audio": [{"codec": s.get("codec_name"), "sr": s.get("sample_rate"), "ch": s.get("channels")} for s in aus],
        "creation_time": tags.get("creation_time") or tags.get("com.apple.quicktime.creationdate") or
                         __import__("datetime").datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
        "gps": gps(tags),
        "hfr": kind == "video" and fps > 45,
    })
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    job = load_job(jd)
    root = Path(job["inputs"]["footage"])
    if job["inputs"].get("files"):  # explicit list (e.g. the open Resolve project's media pool), analysed in place
        files = sorted(Path(f) for f in job["inputs"]["files"] if Path(f).suffix.lower() in VIDEO_EXT | PHOTO_EXT)
    else:
        files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXT | PHOTO_EXT)
    if not files:
        raise SystemExit(f"no footage found in {root}")
    recs = []
    for p in files:
        rec = probe_one(p)
        rec["id"] = fast_hash(p)
        recs.append(rec)
    vids = [r for r in recs if r["kind"] == "video" and "error" not in r]
    if job["options"].get("fps"):
        fps = str(job["options"]["fps"])
        decide(jd, "M1", f"project fps {fps} (user option)")
    else:
        weight: dict[int, float] = {}
        for r in vids:
            f = fam(r["fps"])
            if f and not r["hfr"]:
                weight[f] = weight.get(f, 0) + r["duration"]
        if not weight:
            for r in vids:
                f = fam(r["fps"])
                if f:
                    weight[f] = weight.get(f, 0) + r["duration"]
        fps = str(max(weight, key=weight.get) if weight else 30)
        decide(jd, "M1", f"project fps {fps}: shared by {weight.get(int(fps), 0):.0f}s of footage "
                         f"(families {json.dumps({k: round(v) for k, v in weight.items()})}); HFR clips kept as slow-mo candidates")
    total = sum(r["duration"] for r in vids)
    est_gb = min(total, 120) * 25e6 / 8 / 1e9 * 1.5  # working files for selects + handles, generous
    free = free_gb()
    summary = {
        "files": len(recs), "videos": len(vids), "photos": sum(1 for r in recs if r["kind"] == "photo"),
        "total_video_s": round(total, 1),
        "portrait": sum(1 for r in recs if r.get("orientation") == "portrait"),
        "landscape": sum(1 for r in recs if r.get("orientation") == "landscape"),
        "hdr": [r["name"] for r in recs if r.get("hdr")], "vfr": [r["name"] for r in recs if r.get("vfr")],
        "hfr": [r["name"] for r in recs if r.get("hfr")], "errors": [r["name"] for r in recs if "error" in r],
        "outside_home": not str(root.resolve()).lower().startswith(str(Path.home()).lower()),
        "free_gb": round(free, 1), "est_working_gb": round(est_gb, 2),
    }
    save_json(jd / "footage.json", {"root": root.as_posix(), "summary": summary, "files": recs})
    job["fps"] = fps
    job["stage"] = "M1"
    save_job(jd, job)
    print(json.dumps(summary))
    if free - est_gb < 10:
        raise SystemExit(f"DISK: working files (~{est_gb:.1f} GB) would leave < 10 GB free on C: ({free:.1f} GB free)")


if __name__ == "__main__":
    main()
