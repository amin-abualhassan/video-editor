"""Step 7a: composite clean video + transparent English overlay (ProRes 4444 MOV) + English mix -> deliverable MP4.

H.264 High, CRF 18, yuv420p, bt709 tags, +faststart; AAC 192 kb/s 48 kHz. Same resolution, fps and frame count
as the source. Compositing runs in RGB with explicit bt709 matrices both ways.

Usage: python tools/translate/render.py [--job <folder>] --name <short-content-name> [--crf 18]
Writes output/<name>_EN.mp4.
"""
from __future__ import annotations

import argparse
from fractions import Fraction

from tcommon import job_paths, load_json, run, variant_paths


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", default=None)
    ap.add_argument("--name", required=True)
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--preset", default="slow")
    ap.add_argument("--variant", default=None, help="language variant (e.g. ar) -> output/<name>_AR.mp4")
    a = ap.parse_args()
    job = job_paths(a.job)
    W = job["work"]
    probe = load_json(W / "probe.json")
    fr = Fraction(probe["fps"])
    n = probe["nb_frames"]
    dur = n / fr
    vp = variant_paths(job, a.variant)
    ov = vp["overlay"]
    if not ov.exists():
        raise SystemExit(f"missing {ov} (run overlay.py --render)")
    out = job["output"] / f"{a.name}_{vp['tag']}.mp4"
    fc = ("[0:v]scale=in_color_matrix=bt709:in_range=tv,format=rgba[bg];"
          "[1:v]scale=in_color_matrix=bt709:in_range=tv,format=rgba[ov];[bg][ov]overlay=format=rgb:shortest=1,"
          "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
          "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv[v]")  # tags survive the graph
    run(["ffmpeg", "-v", "error", "-stats", "-y",
         "-i", W / "clean.mp4",
         "-i", ov,
         "-i", vp["mix"],
         "-filter_complex", fc, "-map", "[v]", "-map", "2:a",
         "-frames:v", str(n), "-t", f"{float(dur):.4f}",
         "-c:v", "libx264", "-profile:v", "high", "-preset", a.preset, "-crf", str(a.crf), "-pix_fmt", "yuv420p",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
         "-r", f"{fr.numerator}/{fr.denominator}",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
         "-movflags", "+faststart", out], check=True)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
