"""Check every stabilised V1 shot of a montage plan (vidstab working files).

For each V1 item: residual jitter (high-frequency frame-to-frame translation from phase
correlation on 320 px greyscale frames) of the raw source range vs the stabilised working
file, the crop zoom used (must be <= 12%), and a verdict. A shot is flagged when the
stabilised jitter is not clearly below the raw jitter or stays high. Writes
qa/stab_vN.json and a contact sheet qa/stab_vN.jpg (first/middle/last frame per shot).

Usage:
  python tools/montage/stab_check.py <job> [--version N]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, latest, load_job, load_json, save_json  # noqa: E402

JITTER_MAX = 1.2   # px (at 320 px width) of high-pass frame-to-frame motion after stabilising


def gray_frames(cmd: list[str], w: int = 320, h: int = 180):
    import numpy as np
    raw = subprocess.run(cmd + ["-vf", f"scale={w}:{h},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (w * h)
    return np.frombuffer(raw[: n * w * h], np.uint8).reshape(n, h, w).astype(np.float32)


def jitter(fr) -> float:
    import cv2
    import numpy as np
    if len(fr) < 4:
        return 0.0
    win = cv2.createHanningWindow(fr.shape[1:][::-1], cv2.CV_32F)
    d = np.array([cv2.phaseCorrelate(a, b, win)[0] for a, b in zip(fr, fr[1:])])
    path = np.cumsum(d, axis=0)
    k = 7
    smooth = np.stack([np.convolve(np.pad(path[:, i], k // 2, mode="edge"), np.ones(k) / k, mode="valid") for i in range(2)], 1)
    return float(np.sqrt(np.mean(np.sum((path - smooth) ** 2, axis=1))))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--version", type=int)
    a = ap.parse_args()
    ensure_venv()
    import cv2
    import numpy as np
    jd = job_path(a.job)
    job = load_job(jd)
    v = a.version or latest(jd / "plan", "montage", ".json")
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    zoom = float((job["options"].get("stab_params") or {}).get("zoom", 7))
    rows, tiles = [], []
    for it in plan["tracks"]["V1"]:
        s = it["source"]
        raw = gray_frames(["ffmpeg", "-v", "error", "-ss", f"{s['t_in']:.4f}", "-t", f"{s['t_out'] - s['t_in']:.4f}", "-i", s["file"]])
        wf = gray_frames(["ffmpeg", "-v", "error", "-ss", f"{it['src_in'] / 24:.4f}", "-t", f"{(it['src_out'] - it['src_in']) / 24:.4f}",
                          "-i", it["media"]])
        jr, js = jitter(raw), jitter(wf)
        ok = zoom <= 12 and (js <= JITTER_MAX or js < 0.6 * jr)
        rows.append({"id": it["id"], "shot": it["shot"], "jitter_raw": round(jr, 2), "jitter_stab": round(js, 2),
                     "improvement": round(jr / js, 2) if js > 0 else None, "zoom_pct": zoom, "ok": ok})
        # sheet row: first / middle / last stabilised frame (colour, small)
        col = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{it['src_in'] / 24:.4f}", "-t", f"{(it['src_out'] - it['src_in']) / 24:.4f}",
                              "-i", it["media"], "-vf", "scale=256:144,format=bgr24", "-f", "rawvideo", "-"], capture_output=True).stdout
        n = len(col) // (256 * 144 * 3)
        fr = np.frombuffer(col[: n * 256 * 144 * 3], np.uint8).reshape(n, 144, 256, 3)
        pick = [fr[0], fr[n // 2], fr[-1]] if n else [np.zeros((144, 256, 3), np.uint8)] * 3
        lab = np.zeros((144, 150, 3), np.uint8)
        for k, txt in enumerate([it["id"], it["shot"], f"raw {jr:.2f}", f"stab {js:.2f}", "OK" if ok else "CHECK"]):
            cv2.putText(lab, txt, (6, 22 + 26 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255) if k < 4 else ((0, 255, 0) if ok else (0, 0, 255)), 1)
        tiles.append(np.hstack([lab] + [p.copy() for p in pick]))
    if tiles:
        cv2.imwrite(str(jd / "qa" / f"stab_v{v}.jpg"), np.vstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 82])
    res = {"version": v, "zoom_pct": zoom, "shots": rows, "flagged": [r["id"] for r in rows if not r["ok"]]}
    save_json(jd / "qa" / f"stab_v{v}.json", res)
    for r in rows:
        print(json.dumps(r))
    print(json.dumps({"flagged": res["flagged"], "sheet": (jd / "qa" / f"stab_v{v}.jpg").as_posix()}))


if __name__ == "__main__":
    main()
