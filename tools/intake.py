"""Stage A: intake one clip.

Copies (never moves) the clip into projects/_incoming/<hash8>/raw/, verifies the
copy's SHA-256 against the original, writes raw/raw.sha256, probe.json and job.json,
and prints any problems (VFR, risky codecs, HDR, rotation).

If the same footage (by SHA-256) is already a job, reports that job and does nothing.

Usage:
  python tools/intake.py "C:/Users/Vector/Videos/clip.mov"
  python tools/intake.py --probe-only <job>     # re-write probe.json for an existing job
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sys
from fractions import Fraction

from _common import (INCOMING, all_jobs, ffprobe, free_bytes, gb, job_dir, load_job,
                     rate_str, raw_file, save_job, save_json, sha256_file)
from pathlib import Path


def bit_depth(v: dict) -> int | None:
    if v.get("bits_per_raw_sample"):
        try:
            return int(v["bits_per_raw_sample"])
        except ValueError:
            pass
    pf = v.get("pix_fmt", "")
    for d in (16, 14, 12, 10):
        if f"p{d}" in pf:
            return d
    return 8 if pf else None


def chroma(pix_fmt: str) -> str | None:
    for c in ("444", "422", "420", "411", "440"):
        if c in pix_fmt:
            return f"4:{c[1]}:{c[2]}"
    if pix_fmt.startswith(("gray", "rgb", "bgr", "gbr")):
        return "4:4:4" if not pix_fmt.startswith("gray") else "mono"
    return None


def rotation(v: dict) -> int:
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            return int(float(sd["rotation"]))
    r = (v.get("tags") or {}).get("rotate")
    return int(r) if r else 0


def summarise(probe: dict) -> dict:
    vs = [s for s in probe["streams"] if s.get("codec_type") == "video"
          and not (s.get("disposition") or {}).get("attached_pic")]
    auds = [s for s in probe["streams"] if s.get("codec_type") == "audio"]
    if not vs:
        raise SystemExit("no video stream found")
    v = vs[0]
    r = Fraction(v["r_frame_rate"]) if v.get("r_frame_rate", "0/0") != "0/0" else None
    a = Fraction(v["avg_frame_rate"]) if v.get("avg_frame_rate", "0/0") != "0/0" else None
    vfr = bool(r and a and r != a)
    s = {
        "container": probe["format"].get("format_name"),
        "duration_s": float(probe["format"].get("duration") or v.get("duration") or 0),
        "video": {
            "codec": v.get("codec_name"), "profile": v.get("profile"),
            "pix_fmt": v.get("pix_fmt"), "bit_depth": bit_depth(v), "chroma": chroma(v.get("pix_fmt", "")),
            "width": v.get("width"), "height": v.get("height"), "rotation": rotation(v),
            "r_frame_rate": v.get("r_frame_rate"), "avg_frame_rate": v.get("avg_frame_rate"),
            "r_fps": float(r) if r else None, "avg_fps": float(a) if a else None,
            "vfr": vfr, "nb_frames": v.get("nb_frames"),
            "color_transfer": v.get("color_transfer"), "color_primaries": v.get("color_primaries"),
            "color_space": v.get("color_space"),
        },
        "audio": [{"index": s_["index"], "codec": s_.get("codec_name"), "sample_rate": s_.get("sample_rate"),
                   "channels": s_.get("channels"), "layout": s_.get("channel_layout"),
                   "language": (s_.get("tags") or {}).get("language")} for s_ in auds],
    }
    return s


def flags(s: dict) -> list[dict]:
    v = s["video"]
    out = []
    if v["vfr"]:
        out.append({"flag": "vfr", "detail": f"r_frame_rate {v['r_frame_rate']} != avg_frame_rate {v['avg_frame_rate']} "
                    "(variable frame rate). Resolve conforms it to a flat rate; take fps from the clip's FPS property.",
                    "offer_intermediate": True})
    codec = (v["codec"] or "").lower()
    if codec in ("hevc", "h265") and v["chroma"] == "4:2:2":
        out.append({"flag": "risky_codec", "detail": f"HEVC {v['bit_depth']}-bit 4:2:2: free Resolve on Windows "
                    "may not decode it (offline/black clip).", "offer_intermediate": True})
    elif codec in ("av1",):
        out.append({"flag": "risky_codec", "detail": "AV1 decode in free Resolve is hardware-dependent.",
                    "offer_intermediate": True})
    elif codec in ("hevc", "h265", "h264") and (v["bit_depth"] or 8) > 8 and v["chroma"] == "4:2:2":
        out.append({"flag": "risky_codec", "detail": f"{codec} {v['bit_depth']}-bit 4:2:2 is slow/unsupported "
                    "in free Resolve.", "offer_intermediate": True})
    if (v.get("color_transfer") or "") in ("arib-std-b67", "smpte2084"):
        out.append({"flag": "hdr", "detail": f"HDR transfer {v['color_transfer']} (HLG/PQ). Needs colour management "
                    "or a conversion in Resolve.", "offer_intermediate": False})
    if v["rotation"]:
        out.append({"flag": "rotation", "detail": f"rotation metadata {v['rotation']} deg.", "offer_intermediate": False})
    if not s["audio"]:
        out.append({"flag": "no_audio", "detail": "no audio stream; transcription impossible.", "offer_intermediate": False})
    return out


def write_probe(jd: Path, job: dict) -> dict:
    probe = ffprobe(raw_file(jd, job))
    s = summarise(probe)
    s["flags"] = flags(s)
    save_json(jd / "probe.json", {"summary": s, "ffprobe": probe})
    return s


def report(jd: Path, s: dict) -> None:
    v = s["video"]
    print(f"job dir : {jd.as_posix()}")
    print(f"video   : {v['codec']} {v['profile'] or ''} {v['bit_depth']}-bit {v['chroma']} "
          f"{v['width']}x{v['height']} rot={v['rotation']} r={v['r_frame_rate']} avg={v['avg_frame_rate']}")
    print(f"audio   : " + (", ".join(f"{a['codec']} {a['sample_rate']}Hz {a['channels']}ch" for a in s["audio"]) or "none"))
    print(f"duration: {s['duration_s']:.2f} s")
    for f in s["flags"]:
        offer = "  -> offer CFR DNxHR/ProRes intermediate (ask first)" if f["offer_intermediate"] else ""
        print(f"FLAG {f['flag']}: {f['detail']}{offer}")
    if not s["flags"]:
        print("flags   : none")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip", help="path to the source clip, or a job ref with --probe-only")
    ap.add_argument("--probe-only", action="store_true", help="only re-probe an existing job")
    a = ap.parse_args()

    if a.probe_only:
        jd = job_dir(a.clip)
        report(jd, write_probe(jd, load_job(jd)))
        return

    src = Path(a.clip).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"not a file: {src}")
    size = src.stat().st_size
    need = size + 2_000_000_000
    if free_bytes(INCOMING) < need:
        raise SystemExit(f"not enough disk: need {gb(need)}, free {gb(free_bytes(INCOMING))}")

    print(f"hashing {src.name} ({gb(size)}) ...", flush=True)
    digest = sha256_file(src)
    for jd in all_jobs():
        j = load_job(jd)
        if j.get("raw_sha256") == digest:
            print(f"already ingested as job '{j['job']}' at {jd.as_posix()} (same SHA-256). Nothing done.")
            return

    jd = INCOMING / digest[:8]
    rawd = jd / "raw"
    rawd.mkdir(parents=True, exist_ok=True)
    dst = rawd / src.name
    if not dst.exists():
        print(f"copying -> {dst.as_posix()} ...", flush=True)
        shutil.copy2(src, dst)  # copy, never move
    got = sha256_file(dst)
    if got != digest:
        dst.unlink()
        raise SystemExit(f"SHA-256 mismatch after copy ({got} != {digest}); copy removed, original untouched.")
    (rawd / "raw.sha256").write_text(f"{digest} *{dst.name}\n", encoding="utf-8")

    job = {
        "job": f"_incoming/{digest[:8]}",
        "stage": "intake",
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "source_path": src.as_posix(),
        "raw_file": dst.name,
        "raw_sha256": digest,
        "fps_model": {"provisional": None, "resolve_clip_fps": None, "timeline_fps": None},
        "language": None,
        "versions": {},
        "decisions": [],
        "resolve": {"project": None, "clip_id": None, "timelines": []},
    }
    s = write_probe(jd, job)
    v = s["video"]
    job["fps_model"]["provisional"] = v["r_frame_rate"] if not v["vfr"] else rate_str(Fraction(round(v["avg_fps"] or 30)))
    job["flags"] = [f["flag"] for f in s["flags"]]
    save_job(jd, job)
    print(f"copy verified: sha256 {digest[:16]}...")
    report(jd, s)
    print(f"next: python tools/transcribe.py {job['job']}")


if __name__ == "__main__":
    main()
