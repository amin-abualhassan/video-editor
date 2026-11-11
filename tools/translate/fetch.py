"""Step 1: download a reel with yt-dlp (best quality) into <job>/source/ and probe it.

The original is never modified: it is hashed (source/<id>.sha256) and marked read-only.
Login fallback: --cookies-from-browser firefox, only if Firefox is installed (Chrome cookies
can't be read on Windows). Exit 2 = can't get the video (blocker: save the reel into source/).

Usage:
  python tools/translate/fetch.py <url> [--job <folder>]
Writes: work/probe.json  {file, sha256, width, height, fps, nb_frames, duration_s, video{}, audio[]}
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
from fractions import Fraction
from pathlib import Path

from tcommon import TOOLS_PY, decide, ffprobe, job_paths, run, save_json, source_video

YTDLP = TOOLS_PY.parent / "yt-dlp.exe"


def firefox_installed() -> bool:
    cands = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Mozilla Firefox" / "firefox.exe",
             Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Mozilla Firefox" / "firefox.exe"]
    return any(c.exists() for c in cands) or (Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox" / "Profiles").exists()


def download(url: str, job: dict) -> Path:
    if not YTDLP.exists():
        r = run([TOOLS_PY, "-m", "pip", "install", "-q", "yt-dlp"])
    base = [YTDLP, "--no-progress", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "--write-info-json",
            "--no-mtime", "-P", job["source"], "-o", "%(id)s.%(ext)s", url]
    r = run(base)
    if r.returncode != 0:
        if firefox_installed():
            decide(job, "yt-dlp failed without login; retrying with --cookies-from-browser firefox")
            r = run(base[:1] + ["--cookies-from-browser", "firefox"] + base[1:])
        else:
            decide(job, "yt-dlp failed and Firefox is not installed; no cookie retry (Chrome cookies unreadable on Windows)")
    if r.returncode != 0:
        raise SystemExit(2)
    return source_video(job)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    return h.hexdigest()


def probe(job: dict, src: Path) -> dict:
    d = ffprobe(src)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    aud = [s for s in d["streams"] if s["codec_type"] == "audio"]
    r, avg = Fraction(v["r_frame_rate"]), Fraction(v["avg_frame_rate"])
    rot = int((v.get("tags") or {}).get("rotate", 0) or 0)
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    p = {"file": src.as_posix(), "sha256": sha256(src), "width": v["width"], "height": v["height"], "rotation": rot,
         "fps": f"{r.numerator}/{r.denominator}", "avg_fps": f"{avg.numerator}/{avg.denominator}", "vfr": r != avg,
         "nb_frames": int(v.get("nb_frames") or 0), "duration_s": float(d["format"]["duration"]),
         "video": {k: v.get(k) for k in ("codec_name", "profile", "pix_fmt", "color_space", "color_transfer",
                                         "color_primaries", "bit_rate", "duration")},
         "audio": [{k: a.get(k) for k in ("index", "codec_name", "profile", "sample_rate", "channels", "bit_rate",
                                          "duration")} for a in aud]}
    return p


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url")
    ap.add_argument("--job", default=None)
    a = ap.parse_args()
    job = job_paths(a.job)
    try:
        src = source_video(job)
        print(f"already downloaded: {src.name}")
    except SystemExit:
        src = download(a.url, job)
    p = probe(job, src)
    shf = src.with_suffix(".sha256")
    if not shf.exists():
        shf.write_text(f"{p['sha256']} *{src.name}\n", encoding="utf-8")
    os.chmod(src, stat.S_IREAD)
    p["url"] = a.url
    save_json(job["work"] / "probe.json", p)
    print(f"{src.name}: {p['width']}x{p['height']} @ {p['fps']} ({'VFR' if p['vfr'] else 'CFR'}), "
          f"{p['nb_frames']} frames, {p['duration_s']:.3f}s, audio {[(x['codec_name'], x['sample_rate'], x['channels']) for x in p['audio']]}")


if __name__ == "__main__":
    main()
