"""Analyse footage from its PROXIES (never the originals): camera motion, stable windows, numbers,
segments, embeddings and dense contact sheets for vision tagging.

  analyze <job> --proxies DIR [--seg 15] [--tiles 6]
      For every clip in footage.json, decode its proxy (480x270 gray at the full frame rate) and measure
      CAMERA motion between consecutive frames: Shi-Tomasi corners + pyramidal LK, then a RANSAC similarity
      fit (estimateAffinePartial2D), so people moving in frame are outliers and don't count. Falls back to
      phase correlation when there are too few corners (night). Per frame: dx, dy (px at 3840 width),
      rotation (deg), inlier ratio.
      Wobble = the high-frequency part of the motion (velocity minus its 1 s moving average). A frame is
      stable when wobble < --wob px/frame (at 3840) and the camera isn't moving fast. The clip's stable
      window starts after the opening settle (first time wobble stays low for >= 1 s) and ends at
      min(last stable frame, duration - 2 s). Mid-clip bumps are listed as unstable spans.
      Numbers per segment (from 960-px frames sampled every ~0.5 s): sharpness (Laplacian var),
      clipped highs/lows, luma percentiles (log check), mean colour; SigLIP embedding.
      Segments: the stable window split into <= --seg s pieces (whole clip for short clips).
      -> catalog/analysis.json, catalog/motion/<clip>.json, catalog/emb_<seg>.npy, catalog/sheets/*.jpg,
         catalog/tags_needed.json
  sheets <job>    rebuild the contact sheets only
  build <job>     merge catalog/tags.json into catalog/catalog.json (compact, for planning)
  search <job> "text" [-k 8]   SigLIP text -> segments

Capture time comes from the file's creation_time (Sony writes local time). No sidecar XML exists here.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, load_json, save_json  # noqa: E402

FPS = Fraction(24000, 1001)
AW, AH = 480, 270          # motion analysis size
SCALE = 3840 / AW          # px at analysis size -> px at 4K


def decode_gray(path: str, w: int = AW, h: int = AH, every: int = 1):
    import numpy as np
    vf = f"scale={w}:{h}:flags=area,format=gray"
    if every > 1:
        vf = f"select='not(mod(n\\,{every}))',{vf}"
    cmd = ["ffmpeg", "-v", "error", "-hwaccel", "cuda", "-i", path, "-vf", vf, "-fps_mode", "passthrough",
           "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (w * h)
    return np.frombuffer(raw[: n * w * h], np.uint8).reshape(n, h, w)


def decode_bgr_at(path: str, frames: list[int], w: int = 960, h: int = 540):
    """BGR frames at the given frame indices (one decode pass with select)."""
    import numpy as np
    if not frames:
        return np.zeros((0, h, w, 3), np.uint8)
    expr = "+".join(f"eq(n\\,{f})" for f in frames)
    cmd = ["ffmpeg", "-v", "error", "-hwaccel", "cuda", "-i", path, "-vf", f"select='{expr}',scale={w}:{h}:flags=area,format=bgr24",
           "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (w * h * 3)
    return np.frombuffer(raw[: n * w * h * 3], np.uint8).reshape(n, h, w, 3)


def decode_seg(path: str, a: int, b: int, step: int, w: int = 960, h: int = 540):
    """BGR frames a, a+step, ... < b (accurate input seek; proxies have a 12-frame GOP)."""
    import numpy as np
    ss = a * 1001 / 24000 - 0.002
    n_out = -(-(b - a) // step)          # output frames AFTER select (frames:v counts outputs)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, ss):.4f}", "-i", path, "-frames:v", str(n_out),
           "-vf", f"select='not(mod(n\\,{step}))',scale={w}:{h}:flags=area,format=bgr24", "-fps_mode", "passthrough",
           "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (w * h * 3)
    fr = np.frombuffer(raw[: n * w * h * 3], np.uint8).reshape(n, h, w, 3)
    return fr, [a + i * step for i in range(n)]


def camera_motion(grays):
    """Per-frame global camera motion (dx, dy px @4K, rot deg, inlier ratio, method) between frame i-1 and i."""
    import cv2
    import numpy as np
    out = [(0.0, 0.0, 0.0, 1.0, "first")]
    win = cv2.createHanningWindow((AW, AH), cv2.CV_32F)
    for a, b in zip(grays, grays[1:]):
        p0 = cv2.goodFeaturesToTrack(a, maxCorners=400, qualityLevel=0.01, minDistance=7, blockSize=7)
        res = None
        if p0 is not None and len(p0) >= 25:
            p1, st, _ = cv2.calcOpticalFlowPyrLK(a, b, p0, None, winSize=(21, 21), maxLevel=3,
                                                 criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
            ok = st.reshape(-1) == 1
            if ok.sum() >= 20:
                M, inl = cv2.estimateAffinePartial2D(p0[ok], p1[ok], method=cv2.RANSAC, ransacReprojThreshold=0.8,
                                                     maxIters=2000, confidence=0.99)
                if M is not None and inl is not None and inl.sum() >= 15:
                    rot = float(np.degrees(np.arctan2(M[1, 0], M[0, 0])))
                    res = (float(M[0, 2]) * SCALE, float(M[1, 2]) * SCALE, rot, float(inl.mean()), "lk")
        if res is None:
            (sx, sy), resp = cv2.phaseCorrelate(a.astype(np.float32), b.astype(np.float32), win)
            res = (float(sx) * SCALE, float(sy) * SCALE, 0.0, float(resp), "pc")
        out.append(res)
    return out


def stable_analysis(mot, n_frames: int, wob_thr: float, fps: float):
    """Wobble per frame and the clip's stable window (frame indices, end exclusive)."""
    import numpy as np
    v = np.array([[m[0], m[1]] for m in mot], np.float64)
    rot = np.array([m[2] for m in mot]) * (np.pi / 180) * 2200  # rotation -> px displacement near the frame edge @4K
    k = max(3, int(round(fps)))  # 1 s moving average = intended motion (pans)
    ker = np.ones(k) / k
    trend = np.stack([np.convolve(v[:, i], ker, mode="same") for i in range(2)], 1)
    hf = np.hypot(*(v - trend).T) + np.abs(rot - np.convolve(rot, ker, mode="same"))
    wob = np.convolve(hf, np.ones(5) / 5, mode="same")               # 5-frame smoothing
    speed = np.hypot(*trend.T)                                        # intended motion, px/frame @4K
    stable = (wob < wob_thr) & (speed < 12.0)
    # settle: first frame from which `stable` holds for >= 1 s
    need = int(round(fps))
    start = None
    run = 0
    for i in range(1, n_frames):
        run = run + 1 if stable[i] else 0
        if run >= need:
            start = i - need + 1
            break
    tail_cap = n_frames - int(round(2 * fps))
    if start is None or start >= tail_cap:
        return wob, speed, None, []
    last = max(i for i in range(start, n_frames) if stable[i]) + 1
    end = min(last, tail_cap)
    # unstable spans inside the window (>= 3 frames)
    spans, i = [], start
    while i < end:
        if not stable[i]:
            j = i
            while j < end and not stable[j]:
                j += 1
            if j - i >= 3:
                spans.append([i, j])
            i = j
        else:
            i += 1
    return wob, speed, (start, end), spans


def local_time(ct: str | None):
    if not ct:
        return None
    t = dt.datetime.fromisoformat(ct.replace("Z", "+00:00")).replace(tzinfo=None)  # Sony: local time stored as Z
    return {"iso": t.isoformat(timespec="seconds"), "date": t.date().isoformat(), "weekday": t.strftime("%A"),
            "time": t.strftime("%H:%M:%S")}


def seg_numbers(bgr):
    import cv2
    import numpy as np
    g = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in bgr])
    sharp = float(np.median([cv2.Laplacian(x, cv2.CV_64F).var() for x in g]))
    # tenengrad on the centre third: focus where the subject usually is
    c = g[:, g.shape[1] // 3: 2 * g.shape[1] // 3, g.shape[2] // 3: 2 * g.shape[2] // 3]
    ten = float(np.median([np.mean(cv2.Sobel(x, cv2.CV_64F, 1, 0) ** 2 + cv2.Sobel(x, cv2.CV_64F, 0, 1) ** 2) for x in c]))
    p = np.percentile(g, [1, 5, 50, 95, 99]).round(1).tolist()
    mean_bgr = bgr.reshape(-1, 3).mean(0)
    sat = float(cv2.cvtColor(bgr[len(bgr) // 2], cv2.COLOR_BGR2HSV)[..., 1].mean())
    return {"sharp": round(sharp, 1), "ten": round(ten, 1), "luma_p": p, "clip_hi": round(float((g > 250).mean()), 4),
            "clip_lo": round(float((g < 8).mean()), 4), "bright": round(float(g.mean() / 255), 3), "sat": round(sat, 1),
            "mean_rgb": [int(mean_bgr[2]), int(mean_bgr[1]), int(mean_bgr[0])]}


def cmd_analyze(jd: Path, proxies: Path, seg_s: float, tiles: int, wob_thr: float, only: str = "", reseg: bool = False) -> None:
    import numpy as np
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from catalog import Embedder
    emb = Embedder()
    foot = load_json(jd / "footage.json")
    cdir = jd / "catalog"
    (cdir / "motion").mkdir(parents=True, exist_ok=True)
    (cdir / "thumbs").mkdir(parents=True, exist_ok=True)
    fps = float(FPS)
    prev = load_json(cdir / "analysis.json") if (cdir / "analysis.json").exists() else {"clips": {}}
    clips = prev["clips"]
    for rec in foot["files"]:
        name = Path(rec["name"]).stem
        if only and name not in only.split(","):
            continue
        if name in clips and clips[name].get("wob_thr") == wob_thr and not reseg:
            continue
        px = proxies / f"{name}.mov"
        import cv2
        if reseg and name in clips and (cdir / "motion" / f"{name}.json").exists():
            mj = load_json(cdir / "motion" / f"{name}.json")
            mot = list(zip(mj["dx"], mj["dy"], mj["rot"], [1.0] * len(mj["dx"]), mj["method"]))
            n = len(mot)
            grays = None
        else:
            grays = decode_gray(str(px))
            n = len(grays)
            mot = camera_motion(grays)
        wob, speed, win, spans = stable_analysis(mot, n, wob_thr, fps)
        save_json(cdir / "motion" / f"{name}.json", {"wob": [round(float(x), 2) for x in wob],
                                                    "speed": [round(float(x), 2) for x in speed],
                                                    "dx": [round(m[0], 2) for m in mot], "dy": [round(m[1], 2) for m in mot],
                                                    "rot": [round(m[2], 4) for m in mot], "method": [m[4] for m in mot]})
        # scene cuts (should be none in single tripod takes): big luma-histogram jumps
        import cv2
        if grays is not None:
            h = [cv2.calcHist([g], [0], None, [32], [0, 256]).ravel() / g.size for g in grays]
            cuts = [i for i in range(1, n) if 0.5 * np.abs(h[i] - h[i - 1]).sum() > 0.45]
        else:
            cuts = clips[name].get("cuts", [])
        # segments over the stable window (or the whole clip, flagged, if none)
        lo, hi = win if win else (0, n)
        nseg = max(1, int(np.ceil((hi - lo) / fps / seg_s)))
        bounds = [int(round(lo + (hi - lo) * k / nseg)) for k in range(nseg + 1)]
        segs = []
        for k in range(nseg):
            a, b = bounds[k], bounds[k + 1]
            step = max(1, min(int(round(fps / 2)), (b - a) // tiles))
            bgr, samp = decode_seg(str(px), a, b, step)
            if len(bgr) == 0:
                raise RuntimeError(f"{name}: no frames decoded for segment {k} ({a}-{b})")
            nums = seg_numbers(bgr)
            th_idx = [int(round(i)) for i in np.linspace(0, len(bgr) - 1, tiles)]
            th_frames = [samp[i] for i in th_idx]
            np.save(cdir / "thumbs" / f"{name}_{k}.npy", np.stack([cv2.resize(bgr[i], (256, 144), interpolation=cv2.INTER_AREA) for i in th_idx]))
            e = emb.images([bgr[i] for i in th_idx[1:-1:2] or th_idx])
            np.save(cdir / "thumbs" / f"{name}_{k}_emb.npy", e)
            w_seg = np.array(wob[a:b])
            segs.append({"id": f"{name}_{k}", "k": k, "f0": a, "f1": b, "t0": round(a / fps, 3), "t1": round(b / fps, 3),
                         "dur": round((b - a) / fps, 2), "thumb_frames": th_frames, "wob_max": round(float(w_seg.max()), 2),
                         "wob_p90": round(float(np.percentile(w_seg, 90)), 2), "pan_speed": round(float(np.median(speed[a:b])), 2),
                         "in_stable": bool(win), **nums})
        ct = local_time(rec.get("creation_time"))
        clips[name] = {"name": name, "file": rec["path"], "proxy": px.as_posix(), "frames": n, "dur": round(n / fps, 3),
                       "created": ct, "start_tc": None, "wob_thr": wob_thr,
                       "stable": {"f0": win[0], "f1": win[1], "t0": round(win[0] / fps, 2), "t1": round(win[1] / fps, 2),
                                  "dur": round((win[1] - win[0]) / fps, 2)} if win else None,
                       "settle_s": round(win[0] / fps, 2) if win else None, "unstable_spans": spans,
                       "lk_share": round(sum(1 for m in mot if m[4] == "lk") / max(1, n), 3),
                       "wob_head_max": round(float(np.max(wob[: int(fps * 3)])), 1), "cuts": cuts, "segments": segs}
        save_json(cdir / "analysis.json", {"fps": "24000/1001", "wob_thr_px_per_frame_4k": wob_thr, "clips": clips})
        st = clips[name]["stable"]
        print(f"{name}: {n}f settle {clips[name]['settle_s']}s stable {st['t0'] if st else '-'}-{st['t1'] if st else '-'}s "
              f"spans {len(spans)} segs {len(segs)} lk {clips[name]['lk_share']} cuts {len(cuts)}", flush=True)
    make_sheets(jd)


def make_sheets(jd: Path, per_sheet: int = 12) -> list[str]:
    import cv2
    import numpy as np
    cdir = jd / "catalog"
    an = load_json(cdir / "analysis.json")
    out = cdir / "sheets"
    out.mkdir(exist_ok=True)
    for f in out.glob("*.jpg"):
        f.unlink()
    rows_meta = []
    for name in sorted(an["clips"]):
        c = an["clips"][name]
        for s in c["segments"]:
            rows_meta.append((c, s))
    paths = []
    for si in range(0, len(rows_meta), per_sheet):
        rows = []
        for c, s in rows_meta[si: si + per_sheet]:
            th = np.load(cdir / "thumbs" / f"{s['id']}.npy")
            lab = np.full((144, 150, 3), 24, np.uint8)
            cv2.putText(lab, s["id"], (5, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            cv2.putText(lab, f"{s['t0']:.0f}-{s['t1']:.0f}s /{c['dur']:.0f}", (5, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (210, 210, 210), 1)
            cv2.putText(lab, (c["created"] or {}).get("time", "")[:5], (5, 78), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (210, 210, 210), 1)
            if not s["in_stable"]:
                cv2.putText(lab, "UNSTABLE", (5, 106), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (60, 60, 255), 2)
            tiles = []
            for t in th:
                t = t.copy()
                tiles.append(np.hstack([t, np.zeros((144, 3, 3), np.uint8)]))
            rows.append(np.hstack([lab] + tiles))
        W = max(r.shape[1] for r in rows)
        rows = [np.hstack([r, np.zeros((r.shape[0], W - r.shape[1], 3), np.uint8)]) for r in rows]
        sheet = np.vstack([np.vstack([r, np.zeros((3, W, 3), np.uint8)]) for r in rows])
        p = out / f"sheet_{si // per_sheet + 1:02d}.jpg"
        cv2.imwrite(str(p), sheet, [cv2.IMWRITE_JPEG_QUALITY, 84])
        paths.append(p.as_posix())
    save_json(cdir / "tags_needed.json", {"segments": [s["id"] for _, s in rows_meta], "sheets": paths,
                                          "write_to": (cdir / "tags.json").as_posix()})
    print(json.dumps({"segments": len(rows_meta), "sheets": len(paths)}))
    return paths


def cmd_build(jd: Path) -> None:
    cdir = jd / "catalog"
    an = load_json(cdir / "analysis.json")
    tags = load_json(cdir / "tags.json") if (cdir / "tags.json").exists() else {}
    out = []
    for name in sorted(an["clips"]):
        c = an["clips"][name]
        for s in c["segments"]:
            out.append({"id": s["id"], "clip": name, "created": (c["created"] or {}).get("time"), "t0": s["t0"], "t1": s["t1"],
                        "dur": s["dur"], "in_stable": s["in_stable"], "wob_p90": s["wob_p90"], "pan": s["pan_speed"],
                        "sharp": s["sharp"], "ten": s["ten"], "bright": s["bright"], "clip_hi": s["clip_hi"],
                        "tags": tags.get(s["id"])})
    save_json(cdir / "catalog.json", {"segments": out})
    print(json.dumps({"segments": len(out), "tagged": sum(1 for s in out if s["tags"])}))


def cmd_search(jd: Path, text: str, k: int) -> None:
    import numpy as np
    from catalog import Embedder
    cdir = jd / "catalog"
    an = load_json(cdir / "analysis.json")
    ids, V = [], []
    for c in an["clips"].values():
        for s in c["segments"]:
            ids.append(s["id"])
            V.append(np.load(cdir / "thumbs" / f"{s['id']}_emb.npy"))
    q = Embedder().text(text)
    sims = np.stack(V) @ q
    for i in np.argsort(-sims)[:k]:
        print(f"{ids[i]}  {sims[i]:.3f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_ = sub.add_parser("analyze")
    a_.add_argument("job")
    a_.add_argument("--proxies", required=True)
    a_.add_argument("--seg", type=float, default=15.0)
    a_.add_argument("--tiles", type=int, default=6)
    a_.add_argument("--wob", type=float, default=0.8, help="wobble threshold, px/frame at 3840 width")
    a_.add_argument("--only", default="", help="comma list of clip names (calibration)")
    a_.add_argument("--reseg", action="store_true", help="recompute segments/numbers/thumbs from the saved motion data")
    sub.add_parser("sheets").add_argument("job")
    sub.add_parser("build").add_argument("job")
    s_ = sub.add_parser("search")
    s_.add_argument("job")
    s_.add_argument("text")
    s_.add_argument("-k", type=int, default=8)
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    if a.cmd == "analyze":
        cmd_analyze(jd, Path(a.proxies), a.seg, a.tiles, a.wob, a.only, a.reseg)
    elif a.cmd == "sheets":
        make_sheets(jd)
    elif a.cmd == "build":
        cmd_build(jd)
    elif a.cmd == "search":
        cmd_search(jd, a.text, a.k)


if __name__ == "__main__":
    main()
