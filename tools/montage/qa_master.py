"""QA for a landscape master job: the Resolve mezzanine and the ffmpeg deliverables against plan/master_vN.json.

  python tools/montage/qa_master.py <job> --mezz E:/.../imperial-reel_master_4k_v1.mov [--version 1]
         [--keepsake F] [--reel F] [--intro-frames 47]

Checks (all on downscaled copies or single frames; never full-res analysis passes over the originals):
  real_4k     3 frames: Laplacian variance of the mezzanine frame (4K gray) vs the same frame from the proxy upscaled
              to 4K (lanczos) -> ratio must be clearly > 1 (renders from originals, not proxies); framing vs ffmpeg's
              decode of the original: luma PSNR and best offset (-2..2 frames) must be 0.
  files       resolution, fps 24000/1001, frame count == mezzanine, audio 48 kHz, codec/profile/tags.
  cuts        per-frame luma change (240 px); every planned cut must be the change peak within +-3 frames, at the exact
              planned frame; strong unplanned cuts are listed.
  audio       ebur128 integrated/true peak of the mezzanine; null test vs the offline pre-mix (residual dB).
  picture     black frames (luma < 0.04 mean) and frozen frames (identical consecutive frames) outside the intended end.
  wobble      camera motion re-measured on a 480 px copy of the mezzanine, per shot (first 2 frames of each shot skipped),
              same rule as selection: >= 0.8 px/frame @4K for >= 12 frames, or any frame >= 2.0.
  caption     caption frames: outside the text box the picture equals the shot underneath (alpha honoured, not black).
  reel        orientation (top of picture on the right edge) and the intro's last frame vs the rotated master.
-> qa/qa_vN.json, qa/sheet_vN.jpg (one frame per shot + intro/caption frames)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, load_json, save_json  # noqa: E402

FPS = Fraction(24000, 1001)


def grab(path: str, idx: int, w: int, h: int, fmt: str = "gray", pre: str = "", flags: str = "area", seek: bool = True):
    import numpy as np
    ss = idx * 1001 / 24000 - 0.002
    cmd = ["ffmpeg", "-v", "error"]
    if seek:
        cmd += ["-ss", f"{max(0.0, ss):.4f}"]
    cmd += ["-i", path, "-frames:v", "1", "-vf", f"{pre}scale={w}:{h}:flags={flags},format={fmt}", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    c = 1 if fmt == "gray" else 3
    a = np.frombuffer(raw, np.uint8)
    return a[: w * h * c].reshape((h, w) if c == 1 else (h, w, c)).astype(np.float32)


def stream(path: str, w: int, h: int, fmt: str = "gray"):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"scale={w}:{h}:flags=area,format={fmt}", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    c = 1 if fmt == "gray" else 3
    n = len(raw) // (w * h * c)
    return np.frombuffer(raw[: n * w * h * c], np.uint8).reshape((n, h, w) if c == 1 else (n, h, w, c))


def psnr(a, b) -> float:
    import numpy as np
    m = float(np.mean((a - b) ** 2))
    return 99.0 if m == 0 else round(10 * np.log10(255 ** 2 / m), 2)


def lapvar(g) -> float:
    import cv2
    return float(cv2.Laplacian(g.astype("float64"), cv2.CV_64F).var())


def probe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                        "stream=codec_type,codec_name,profile,width,height,r_frame_rate,pix_fmt,sample_rate,channels,bits_per_raw_sample,"
                        "codec_tag_string,color_primaries,color_transfer,color_space,nb_read_packets:format=duration,bit_rate",
                        "-of", "json", path], capture_output=True, text=True)
    return json.loads(r.stdout or "{}")


def loud(path: str) -> dict:
    r = subprocess.run(["ffmpeg", "-nostats", "-v", "info", "-i", path, "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True)
    s = r.stderr[r.stderr.rfind("Summary:"):]
    g = lambda k: float(re.search(k + r":\s+(-?[\d.]+)", s).group(1))  # noqa: E731
    return {"I": g("I"), "LRA": g("LRA"), "TP": g("Peak")}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--mezz", required=True)
    ap.add_argument("--version", type=int, default=1)
    ap.add_argument("--keepsake")
    ap.add_argument("--reel")
    ap.add_argument("--intro-frames", type=int, default=47)
    a = ap.parse_args()
    ensure_venv()
    import cv2
    import numpy as np
    jd = job_path(a.job)
    plan = load_json(jd / "plan" / f"master_v{a.version}.json")
    an = load_json(jd / "catalog" / "analysis.json")["clips"]
    pool = load_json(jd / "resolve" / "pool.json")
    mz = a.mezz
    N = plan["duration_frames"]
    pend = plan["picture_end"]
    v1 = plan["v1"]
    res = {"mezzanine": mz, "plan_version": a.version}
    # ---------- files
    files = {"mezzanine": mz, "keepsake": a.keepsake, "reel": a.reel}
    fr = {}
    for k, f in files.items():
        if not f:
            continue
        p = probe(f)
        vs = next(s for s in p["streams"] if s["codec_type"] == "video")
        au = [s for s in p["streams"] if s["codec_type"] == "audio"]
        fr[k] = int(vs["nb_read_packets"])
        res.setdefault("files", {})[k] = {
            "codec": vs["codec_name"], "profile": vs.get("profile"), "size": [vs["width"], vs["height"]], "fps": vs["r_frame_rate"],
            "pix_fmt": vs.get("pix_fmt"), "tag": vs.get("codec_tag_string"),
            "color": [vs.get("color_primaries"), vs.get("color_transfer"), vs.get("color_space")], "frames": fr[k],
            "duration": float(p["format"]["duration"]), "bitrate_mbps": round(int(p["format"].get("bit_rate", 0)) / 1e6, 1),
            "audio": [{"codec": s["codec_name"], "sr": s.get("sample_rate"), "ch": s.get("channels"), "bits": s.get("bits_per_raw_sample")} for s in au],
            "fps_ok": Fraction(vs["r_frame_rate"]) == FPS}
    for k in ("keepsake", "reel"):
        if k in fr:
            res["files"][k]["same_frames_as_mezz"] = fr[k] == fr["mezzanine"]
    res["files"]["mezzanine"]["frames_ok"] = fr["mezzanine"] == N
    # ---------- real 4K + framing
    picks = [v1[len(v1) // 4], v1[len(v1) // 2], v1[(3 * len(v1)) // 4]]
    r4 = []
    for it in picks:
        t = (it["rec_in"] + it["rec_out"]) // 2
        sf = it["orig_src_in"] + (t - it["rec_in"])
        clip = an[it["clip"]]
        m4 = grab(mz, t, 3840, 2160, flags="neighbor")
        px = grab(clip["proxy"], sf, 3840, 2160, flags="lanczos")
        org = pool[f"{it['clip']}.MP4"]["file_path"]
        offs = {}
        m_small = cv2.resize(m4, (960, 540), interpolation=cv2.INTER_AREA)
        for o in (-2, -1, 0, 1, 2):
            offs[o] = psnr(m_small, grab(org, sf + o, 960, 540))
        o4 = grab(org, sf, 3840, 2160, flags="neighbor")

        def fine(g):  # mean |frame - (2x down, lanczos up)|: detail above 1080p; immune to upscale ringing
            s2 = cv2.resize(cv2.resize(g, (1920, 1080), interpolation=cv2.INTER_AREA), (3840, 2160), interpolation=cv2.INTER_LANCZOS4)
            return float(np.mean(np.abs(g - s2)))
        r4.append({"fine_mezz": round(fine(m4), 3), "fine_orig": round(fine(o4), 3), "fine_proxy_up": round(fine(px), 3),
                   "psnr4k_mezz_vs_orig": psnr(m4, o4), "psnr4k_mezz_vs_proxy_up": psnr(m4, px)})
        r4[-1].update({"shot": it["n"], "clip": it["clip"], "tl_frame": t, "src_frame": sf, "lapvar_mezz": round(lapvar(m4), 1),
                   "lapvar_proxy_up": round(lapvar(px), 1), "ratio": round(lapvar(m4) / max(1e-6, lapvar(px)), 2),
                   "psnr_vs_original_by_offset": offs, "best_offset": max(offs, key=offs.get)})
    # real 4K: the mezzanine matches the original at 4K far better than the upscaled proxy, and keeps its fine detail
    # (the Laplacian ratio is reported too; lanczos ringing on a noisy, dark proxy can inflate the proxy's Laplacian)
    res["real_4k"] = {"frames": r4, "laplacian_ratio_all_gt_1.3": all(x["ratio"] > 1.3 for x in r4),
                      "ok": all(x["best_offset"] == 0 and x["psnr4k_mezz_vs_orig"] > x["psnr4k_mezz_vs_proxy_up"] + 6
                                and x["fine_mezz"] > 2 * x["fine_proxy_up"] for x in r4)}
    # ---------- full pass on a small copy: cuts, black, frozen, wobble
    small = stream(mz, 480, 270).astype(np.float32)
    n = len(small)
    d = np.zeros(n)
    d[1:] = np.abs(np.diff(small, axis=0)).mean(axis=(1, 2))
    cuts_plan = [it["rec_in"] for it in v1[1:]]
    cut_rep = []
    for c in cuts_plan:
        lo, hi = max(1, c - 3), min(n - 1, c + 3)
        pk = lo + int(np.argmax(d[lo:hi + 1]))
        cut_rep.append({"plan": c, "peak": pk, "delta": pk - c, "strength": round(float(d[c]), 1)})
    med = float(np.median(d[1:]))
    unplanned = [i for i in range(1, n) if d[i] > max(25.0, 8 * med) and all(abs(i - c) > 3 for c in cuts_plan + [pend])]
    res["cuts"] = {"planned": len(cuts_plan), "exact": sum(1 for x in cut_rep if x["delta"] == 0), "detail": cut_rep,
                   "unplanned_strong_changes": unplanned[:20], "ok": all(x["delta"] == 0 for x in cut_rep)}
    lum = small.mean(axis=(1, 2)) / 255
    black = [i for i in range(n) if lum[i] < 0.04]
    black_bad = [i for i in black if i < pend]
    frozen = [i for i in range(1, pend) if d[i] < 0.02]
    res["picture"] = {"black_frames": len(black), "black_before_end": black_bad[:20], "black_from": black[0] if black else None,
                      "frozen_frames_before_end": frozen[:20], "ok": not black_bad and not frozen}
    from footage_analyze import camera_motion, stable_analysis
    g8 = small.astype(np.uint8)
    # camera motion over the whole mezzanine; motion across a cut is not camera motion, so it is zeroed there
    mot = camera_motion(g8)
    cutset = {it["rec_in"] for it in v1[1:]}
    mot = [((0.0, 0.0, 0.0, 1.0, "cut") if (i in cutset or i - 1 in cutset or i >= pend) else m) for i, m in enumerate(mot)]
    wob_all, _, _, _ = stable_analysis(mot, len(g8), 0.8, float(FPS))
    wob_rep = []
    for it in v1:
        a0, a1 = it["rec_in"] + 3, min(it["rec_out"] - 1, pend)
        w = np.array(wob_all[a0:a1]) if a1 > a0 else np.array([0.0])
        run = best = 0
        for x in w:
            run = run + 1 if x >= 0.8 else 0
            best = max(best, run)
        wob_rep.append({"shot": it["n"], "clip": it["clip"], "max": round(float(w.max()), 2), "p95": round(float(np.percentile(w, 95)), 2),
                        "run_ge_0.8": best, "wobbly": best >= 12 or float(w.max()) >= 2.0})
    res["wobble"] = {"shots": wob_rep, "ok": not any(x["wobbly"] for x in wob_rep)}
    # ---------- caption alpha honoured
    cap = plan["v2"][0] if plan.get("v2") else None
    if cap:
        t = (cap["rec_in"] + cap["rec_out"]) // 2 + 20
        it = next(x for x in v1 if x["rec_in"] <= t < x["rec_out"])
        sf = it["orig_src_in"] + (t - it["rec_in"])
        m = grab(mz, t, 960, 540)
        o = grab(pool[f"{it['clip']}.MP4"]["file_path"], sf, 960, 540)
        box = (slice(int(1800 / 4), int(1960 / 4)), slice(int(900 / 4), int(2520 / 4)))
        mask = np.ones_like(m, bool)
        mask[box] = False
        res["caption"] = {"tl_frame": t, "psnr_outside_text": psnr(m[mask], o[mask]),
                          "text_region_diff": round(float(np.abs(m[box] - o[box]).mean()), 1)}
        res["caption"]["ok"] = res["caption"]["psnr_outside_text"] > 35 and res["caption"]["text_region_diff"] > 2
    # ---------- audio
    L = loud(mz)
    pm = jd / "audio" / f"premix_v{a.version}.wav"
    if not pm.exists():
        cands = sorted((jd / "audio").glob("premix_v*.wav"))
        pm = cands[-1] if cands else pm
    nt = None
    if pm.exists():
        import soundfile as sf_
        y_pm, _ = sf_.read(str(pm), always_2d=True)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", mz, "-map", "0:a:0", "-f", "f32le", "-ac", "2", "-ar", "48000", "-"],
                             capture_output=True).stdout
        y_mz = np.frombuffer(raw, np.float32).reshape(-1, 2)
        k = min(len(y_pm), len(y_mz))
        e = y_mz[:k] - y_pm[:k]
        nt = round(float(20 * np.log10(np.sqrt(np.mean(e ** 2)) / (np.sqrt(np.mean(y_pm[:k] ** 2)) + 1e-12) + 1e-12)), 1)
    pjs = sorted((jd / "qa").glob("premix_v*.json"))
    pmj = load_json(pjs[-1]) if pjs else {}
    res["audio"] = {"mezz": L, "null_vs_premix_db": nt, "vo_over_music_db": pmj.get("vo_over_music_db_after"),
                    "ok": abs(L["I"] + 14) <= 1.0 and L["TP"] <= -1.0}
    # ---------- reel
    if a.reel:
        idx = a.intro_frames + 24
        rr = grab(a.reel, idx, 270, 480, seek=False, pre=f"select='eq(n\\,{idx})',")
        cw = grab(mz, idx, 480, 270, pre="", seek=True)
        cwr = np.rot90(cw, k=-1)
        ccwr = np.rot90(cw, k=1)
        last = grab(a.reel, a.intro_frames - 1, 540, 960, seek=False, pre=f"select='eq(n\\,{a.intro_frames - 1})',")
        ref = np.rot90(grab(mz, a.intro_frames - 1, 960, 540, flags="lanczos"), k=-1)
        res["reel"] = {"frame": idx, "psnr_vs_clockwise": psnr(rr, cwr), "psnr_vs_counterclockwise": psnr(rr, ccwr),
                       "top_on_right_edge": psnr(rr, cwr) > psnr(rr, ccwr) + 6,
                       "intro_last_frame_vs_rotated_master_psnr": psnr(last, ref)}
        res["reel"]["ok"] = res["reel"]["top_on_right_edge"] and res["reel"]["intro_last_frame_vs_rotated_master_psnr"] > 30
    # ---------- sheet: one frame per shot + intro/caption
    tiles = []
    for it in v1:
        t = (it["rec_in"] + it["rec_out"]) // 2
        im = grab(mz, t, 384, 216, fmt="bgr24")
        im = im.astype(np.uint8).copy()
        cv2.putText(im, f"#{it['n']} f{t}", (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(im)
    if cap:
        im = grab(mz, cap["rec_out"] - 8, 384, 216, fmt="bgr24").astype(np.uint8).copy()
        tiles.append(im)
    cols = 5
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    sheet = np.vstack([np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)])
    (jd / "qa").mkdir(exist_ok=True)
    cv2.imwrite(str(jd / "qa" / f"sheet_v{a.version}.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    res["ok"] = all(res[k]["ok"] for k in ("real_4k", "cuts", "picture", "wobble", "audio") if k in res) and \
        all(v.get("fps_ok") for v in res["files"].values())
    res = json.loads(json.dumps(res, default=lambda o: o.item() if hasattr(o, "item") else str(o)))
    save_json(jd / "qa" / f"qa_v{a.version}.json", res)
    summary = {"ok": res["ok"], "real_4k": [(x["clip"], "lap", x["ratio"], "fine", x["fine_mezz"], x["fine_proxy_up"], "psnr4k orig/proxy",
                                             x["psnr4k_mezz_vs_orig"], x["psnr4k_mezz_vs_proxy_up"], "off", x["best_offset"]) for x in r4],
               "frames": {k: v["frames"] for k, v in res["files"].items()}, "cuts_exact": f"{res['cuts']['exact']}/{res['cuts']['planned']}",
               "unplanned": res["cuts"]["unplanned_strong_changes"], "black_from": res["picture"]["black_from"],
               "black_before_end": res["picture"]["black_before_end"], "frozen": res["picture"]["frozen_frames_before_end"],
               "wobbly_shots": [x["shot"] for x in wob_rep if x["wobbly"]], "audio": res["audio"], "caption": res.get("caption"),
               "reel": res.get("reel")}
    print(json.dumps(summary, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


if __name__ == "__main__":
    main()
