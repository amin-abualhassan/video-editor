"""OCR a video at N fps with EasyOCR (GPU) and write every detection.

Used twice: inventory of the source's on-screen text (step 2) and the no-German QA of the output (step 7).

Usage:
  python tools/translate/ocr.py --video <file> --out <json> [--fps 4] [--langs de,en] [--start 0 --end 0]
Writes {video, fps, langs, frames:[{t, frame, dets:[{box:[x0,y0,x1,y1], quad, text, conf}]}]}
Frame index = round(t * video_fps). Runs in the montage venv.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from fractions import Fraction
from pathlib import Path

from tcommon import MONTAGE_PY, ensure, ffprobe, save_json


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--langs", default="de,en")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float, default=0.0)
    ap.add_argument("--min-conf", type=float, default=0.05)
    a = ap.parse_args()
    ensure(MONTAGE_PY)
    import numpy as np
    import easyocr

    pr = ffprobe(a.video)
    v = next(s for s in pr["streams"] if s["codec_type"] == "video")
    W, H = v["width"], v["height"]
    vfps = Fraction(v["r_frame_rate"])
    reader = easyocr.Reader(a.langs.split(","), gpu=True, verbose=False)
    vf = f"fps={a.fps}"
    cmd = ["ffmpeg", "-v", "error", "-ss", str(a.start)] + (["-to", str(a.end)] if a.end else []) + \
          ["-i", a.video, "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    frames, k, t0 = [], 0, time.time()
    n = W * H * 3
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        img = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        t = a.start + k / a.fps
        res = reader.readtext(img, paragraph=False, text_threshold=0.6, low_text=0.35, width_ths=0.5,
                              mag_ratio=1.0)
        dets = []
        for quad, text, conf in res:
            if conf < a.min_conf or not text.strip():
                continue
            xs = [q[0] for q in quad]; ys = [q[1] for q in quad]
            dets.append({"box": [int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))], "text": text,
                         "conf": round(float(conf), 3)})
        frames.append({"t": round(t, 3), "frame": int(round(t * vfps)), "dets": dets})
        k += 1
        if k % 50 == 0:
            print(f"{k} frames, {time.time() - t0:.0f}s", flush=True)
    p.wait()
    save_json(a.out, {"video": str(a.video), "fps": a.fps, "langs": a.langs, "W": W, "H": H,
                      "video_fps": f"{vfps.numerator}/{vfps.denominator}", "frames": frames})
    print(f"wrote {a.out}: {len(frames)} frames, {sum(len(f['dets']) for f in frames)} detections")


if __name__ == "__main__":
    main()
