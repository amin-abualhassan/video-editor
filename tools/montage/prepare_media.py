"""M6: prepare every piece of media the plan needs, and write media paths + frames into the plan.

- V1 shots and grid cells -> working files in media/ (cached by source + range + params):
  CFR at the project fps, HDR (HLG/PQ) tone-mapped to SDR Rec.709 with zscale, rotation baked,
  slow motion for 50/60/120 fps sources by conforming (setpts, every frame kept; never
  interpolated), tracked 9:16 crop baked for moving subjects (smoothed saliency path),
  H.264 crf 14, short GOP, no audio, 1 s handles each side. src_in/src_out = working-file frames.
- text events -> transparent ProRes 4444 via text_render.py (presets in config/montage/text-styles/)
- flashes and grain -> generated clips; SFX/ambience -> trimmed copies; peaks measured and
  clip volumes planned (music peaks ~ -6 dBFS; SFX 6-12 dB under; ambience/natural ~ -20..-28).
- grade LUT (33^3 .cube): Lab-statistics transfer toward the reference, or a neutral-warm look;
  before/after check sheet -> qa/lut_check_vN.jpg.
Degrades (and logs) instead of blocking for enhancements (tracked reframe -> static crop, etc.).

Usage:
  python tools/montage/prepare_media.py <job> [--version N]
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import (HF, audio_chain, decide, ensure_venv, ffmpeg, free_gb, run, job_path, latest, load_job, load_json, params_hash,  # noqa: E402
                     parse_rate, save_job, save_json)

HANDLE = 1.0
STAB: dict = {}          # job option stabilize=vidstab -> {"mode": "vidstab", ...}
GRADE_MATCH: dict = {}   # shot id -> (r, g, b) gains that pull each shot toward the group median
TONEMAP = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"


def probe_v(p: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,nb_frames,r_frame_rate:stream_side_data=rotation:format=duration",
                        "-of", "json", p], capture_output=True, text=True)
    return json.loads(r.stdout)


def count_frames(p: str) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                        "stream=nb_read_packets", "-of", "csv=p=0", p], capture_output=True, text=True)
    return int(r.stdout.strip().split(",")[0])


def peak_db(p: str) -> float:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", p, "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
    for ln in r.stderr.splitlines():
        if "max_volume" in ln:
            return float(ln.split("max_volume:")[1].split("dB")[0])
    return 0.0


def track_path(src: str, t0: float, t1: float, hdr: bool, W: int, H: int) -> list[tuple[float, float]]:
    """Smoothed subject x-centre (0..1) keypoints over [t0, t1] from spectral-residual saliency."""
    import numpy as np
    from catalog import decode, saliency_centroid
    import cv2
    tmp = Path(src)
    frames, _ = decode(str(tmp), hdr, long_side=320, fps=4)
    fps_a = 4
    a, b = int(t0 * fps_a), max(int(t0 * fps_a) + 2, int(t1 * fps_a) + 1)
    seg = frames[a:b]
    xs = [saliency_centroid(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY))[0] for f in seg]
    if not xs:
        return [(0.0, 0.5), (t1 - t0, 0.5)]
    xs = np.array(xs)
    k = np.ones(5) / 5
    sm = np.convolve(np.pad(xs, 2, mode="edge"), k, mode="valid")
    pts = [(i / fps_a, float(x)) for i, x in enumerate(sm)]
    step = max(1, len(pts) // 12)
    return pts[::step] + ([pts[-1]] if (len(pts) - 1) % step else [])


def piecewise(pts: list[tuple[float, float]], scale: float, off: float) -> str:
    """ffmpeg expression for a piecewise-linear x(t) (t = output seconds)."""
    expr = f"{pts[-1][1] * scale + off:.2f}"
    for (ta, xa), (tb, xb) in reversed(list(zip(pts, pts[1:]))):
        seg = f"({xa * scale + off:.2f}+({(xb - xa) * scale:.2f})*(t-{ta:.3f})/{max(1e-3, tb - ta):.3f})"
        expr = f"if(lt(t,{tb:.3f}),{seg},{expr})"
    return expr


def photo_file(jd: Path, it: dict, F: int, W: int, H: int) -> dict:
    """Photo -> CFR clip: EXIF-rotated, cover-cropped at the subject, slow push-in (1.00 -> 1.06), 1 s handles."""
    from PIL import Image, ImageOps
    s = it["source"]
    L = it["rec_out"] - it["rec_in"]
    n = L + 2 * F
    cx = float((it.get("reframe") or {}).get("cx", 0.5))
    key = params_hash(s["file"], n, F, W, H, round(cx, 3), "kb1")
    out = jd / "media" / f"{it['id']}_{key}.mp4"
    if not out.exists():
        im = ImageOps.exif_transpose(Image.open(s["file"])).convert("RGB")
        sw, sh = im.size
        scale = max(2 * W / sw, 2 * H / sh)
        im = im.resize((max(2 * W, round(sw * scale)), max(2 * H, round(sh * scale))), Image.LANCZOS)
        x0 = int(min(max(0, cx * im.width - W), im.width - 2 * W))
        y0 = (im.height - 2 * H) // 2
        png = jd / "media" / f"_{it['id']}_{key}.png"
        im.crop((x0, y0, x0 + 2 * W, y0 + 2 * H)).save(png)
        zp = (f"zoompan=z='1+0.06*on/{n}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':d={n}:s={W}x{H}:fps={F},format=yuv420p")
        ffmpeg("-i", str(png), "-vf", zp, "-frames:v", str(n), "-c:v", "libx264", "-preset", "medium", "-crf", "14",
               "-g", str(max(1, F // 2)), "-bf", "0", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", str(out))
        png.unlink(missing_ok=True)
    nb = count_frames(str(out))
    return {"media": out.as_posix(), "src_in": F, "src_out": F + L, "media_frames": nb, "baked_reframe": True,
            "media_w": W, "media_h": H, "degraded": None}


def cutout_file(jd: Path, it: dict, host: dict, F: int, W: int, H: int) -> dict:
    """Subject matte of the host V1 range (hyperframes remove-background, local) -> ProRes 4444 with alpha."""
    L = it["rec_out"] - it["rec_in"]
    a = host["src_in"] + (it["rec_in"] - host["rec_in"])
    key = params_hash(host["media"], a, L, "rb1")
    out = jd / "graphics" / f"cutout_{it['id']}_{key}.mov"
    if not out.exists():
        seg = jd / "media" / f"_seg_{it['id']}_{key}.mp4"
        ffmpeg("-i", host["media"], "-vf", f"trim=start_frame={a}:end_frame={a + L},setpts=PTS-STARTPTS", "-an",
               "-c:v", "libx264", "-crf", "10", "-g", "1", str(seg))
        last = None
        for attempt in (1, 2):
            r = subprocess.run(HF + ["remove-background", str(seg), "-o", str(out), "--device", "cuda" if attempt == 1 else "cpu"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", shell=(__import__("os").name == "nt"))
            if r.returncode == 0 and out.exists():
                break
            last = (r.stderr or r.stdout)[-300:]
        seg.unlink(missing_ok=True)
        if not out.exists():
            raise RuntimeError(f"remove-background failed twice: {last}")
    nb = count_frames(str(out))
    pf = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(out)],
                        capture_output=True, text=True).stdout.strip()
    if nb < L or not pf.startswith(("yuva", "rgba", "argb", "bgra", "gbrap")):
        raise RuntimeError(f"cutout check failed: {nb}/{L} frames, pix_fmt {pf}")
    return {"media": out.as_posix(), "src_in": 0, "src_out": L}


def working_path(jd: Path, it: dict, F: int, W: int, H: int):
    """(out path, source probe, a, b, hs) of a V1 item's working file; the path encodes every render parameter."""
    s = it["source"]
    src = s["file"]
    info = probe_v(src)
    fdur = float(info["format"]["duration"])
    speed = float(s.get("speed", 1.0))
    t_in, t_out = float(s["t_in"]), float(s["t_out"])
    hs = HANDLE * speed if (speed < 1 and (s.get("fps") or 0) > 45) else HANDLE
    a, b = t_in - min(hs, t_in), t_out + min(hs, max(0.0, fdur - t_out - 0.05))
    tracked = (it.get("reframe") or {}).get("mode") == "tracked"
    key = params_hash(src, round(a, 3), round(b, 3), speed, F, bool(s.get("hdr")), tracked, W, H, 4, STAB, GRADE_MATCH.get(it.get("parent") or it.get("shot")))
    return jd / "media" / f"{it['id']}_{key}.mp4"


def working_file(jd: Path, it: dict, F: int, W: int, H: int) -> dict:
    s = it["source"]
    if s.get("photo"):
        return photo_file(jd, it, F, W, H)
    src = s["file"]
    info = probe_v(src)
    fdur = float(info["format"]["duration"])
    speed = float(s.get("speed", 1.0))
    t_in, t_out = float(s["t_in"]), float(s["t_out"])
    hs = HANDLE * speed if (speed < 1 and (s.get("fps") or 0) > 45) else HANDLE   # conformed slow-mo: 1 s of TIMELINE handle
    h_in = min(hs, t_in)
    h_out = min(hs, max(0.0, fdur - t_out - 0.05))
    a, b = t_in - h_in, t_out + h_out
    rf = it.get("reframe") or {"mode": "none"}
    tracked = rf.get("mode") == "tracked"
    key = params_hash(src, round(a, 3), round(b, 3), speed, F, bool(s.get("hdr")), tracked, W, H, 4, STAB, GRADE_MATCH.get(it.get("parent") or it.get("shot")))
    out = jd / "media" / f"{it['id']}_{key}.mp4"
    chain = []
    if s.get("hdr"):
        chain.append(TONEMAP)
    stab = STAB.get("mode") == "vidstab"
    if stab:
        chain.append("__VIDSTAB__")
    gm = GRADE_MATCH.get(it.get("parent") or it.get("shot"))
    if gm:
        chain.append(f"colorchannelmixer=rr={gm[0]:.4f}:gg={gm[1]:.4f}:bb={gm[2]:.4f}")
    if speed < 1 and (s.get("fps") or 0) > 45:
        chain.append(f"setpts=N/({F}*TB),fps={F}")   # conform 1:1 (no retime/blend); fps pins the stream to exactly F (else 119.88/5 = 23.976)
    else:
        if speed < 1:
            chain.append(f"setpts={1 / speed:.6f}*PTS")
        chain.append(f"fps={F}")
    st = info["streams"][0]
    rot = 0
    for sd in st.get("side_data_list", []) or []:
        rot = int(float(sd.get("rotation", 0)))
    sw, sh = (st["height"], st["width"]) if abs(rot) % 180 == 90 else (st["width"], st["height"])
    degraded = None
    if tracked:
        try:
            pts = track_path(src, a, b, bool(s.get("hdr")), W, H)
            if speed < 1:
                pts = [(t / speed, x) for t, x in pts]
            ch = sh
            cw = int(round(sh * W / H / 2) * 2)
            if cw > sw:
                cw, ch = sw - sw % 2, int(round(sw * H / W / 2) * 2)
            lim = sw - cw
            x_expr = f"max(0,min({lim},{piecewise(pts, sw, -cw / 2)}))"
            chain.append(f"crop={cw}:{ch}:'{x_expr}':(ih-{ch})/2,scale={W}:{H}:flags=lanczos")
        except Exception as e:  # noqa: BLE001
            degraded = f"tracked reframe failed ({str(e)[:80]}); static crop instead"
            tracked = False
    elif max(sw, sh) > 2 * max(W, H):
        chain.append(f"scale='if(gt(iw,ih),{2 * max(W, H)},-2)':'if(gt(iw,ih),-2,{2 * max(W, H)})':flags=lanczos")
    chain.append("format=yuv420p")
    if not out.exists() and stab:
        trf = out.with_suffix(".trf")
        run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{a:.4f}", "-t", f"{b - a:.4f}", "-i", src, "-vf",
             f"vidstabdetect=shakiness={STAB.get('shakiness', 6)}:accuracy=15:result={trf.name}", "-f", "null", "-"], cwd=str(out.parent))
        vt = (f"vidstabtransform=input={trf.name}:smoothing={STAB.get('smoothing', 30)}:optzoom=0:zoom={STAB.get('zoom', 7)}:"
              f"maxshift={STAB.get('maxshift', 60)}:maxangle={STAB.get('maxangle', 0.02)}:interpol=bicubic,unsharp=5:5:0.4:3:3:0.2")
        chain = [vt if c == "__VIDSTAB__" else c for c in chain]
        run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{a:.4f}", "-t", f"{b - a:.4f}", "-i", src, "-vf", ",".join(chain), "-an",
             "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-g", str(max(1, F // 2)), "-bf", "0",
             "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", out.name], cwd=str(out.parent))
    if not out.exists():
        chain = [c for c in chain if c != "__VIDSTAB__"]
        ffmpeg("-ss", f"{a:.4f}", "-t", f"{b - a:.4f}", "-i", src, "-vf", ",".join(chain), "-an",
               "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-g", str(max(1, F // 2)), "-bf", "0",
               "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", str(out))
    n = count_frames(str(out))
    src_in = round(h_in / speed * F)
    L = it["rec_out"] - it["rec_in"]
    if src_in + L > n:
        src_in = max(0, n - L)
    return {"media": out.as_posix(), "src_in": src_in, "src_out": src_in + L, "media_frames": n, "baked_reframe": tracked,
            "media_w": W if tracked else sw, "media_h": H if tracked else sh, "degraded": degraded}


def overlay_clip(jd: Path, kind: str, F: int, W: int, H: int, frames: int, rg: dict) -> str:
    """Generated full-frame alpha overlays (ProRes 4444): letterbox bars or a vignette."""
    d = frames / F
    if kind == "letterbox":
        asp = float(rg.get("aspect") or (0.8 if H > W else 2.39))   # portrait: 4:5 window; landscape: scope
        bh = max(0, int((H - W / asp) / 2))
        out = jd / "media" / f"letterbox_{W}x{H}_{bh}_{frames}f.mov"
        alpha = f"if(lt(Y\\,{bh})+gte(Y\\,{H - bh})\\,255\\,0)"
    else:
        s = float(rg.get("strength", 0.5))
        out = jd / "media" / f"vignette_{W}x{H}_{int(s * 100)}_{frames}f.mov"
        alpha = (f"255*min(1\\,{s:.2f}*pow(max(0\\,hypot((X-{W / 2})/{W / 2}\\,(Y-{H / 2})/{H / 2})-0.45)/0.75\\,1.6))")
    if not out.exists():
        ffmpeg("-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:r={F}:d={d:.4f}", "-vf",
               f"format=rgba,geq=r=0:g=0:b=0:a='{alpha}'", "-c:v", "prores_ks", "-profile:v", "4444",
               "-pix_fmt", "yuva444p10le", str(out))
    return out.as_posix()


def leak_clip(jd: Path, src: str, F: int, W: int, H: int, frames: int) -> str:
    out = jd / "media" / f"leak_{params_hash(src, frames, F, W, H)}.mp4"
    if not out.exists():
        ffmpeg("-stream_loop", "-1", "-i", src, "-t", f"{frames / F:.4f}", "-vf",
               f"fps={F},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},format=yuv420p", "-an",
               "-c:v", "libx264", "-crf", "14", "-g", str(max(1, F // 2)), str(out))
    return out.as_posix()


def premix(plan: dict, F: int, D: int, jd: Path) -> dict:
    """Offline mix of every planned audio item (gain, position, limiter) -> ebur128 integrated / true peak."""
    args, chains, k = [], [], 0
    for items in plan["audio"].values():
        for it in items:
            L = (it["rec_out"] - it["rec_in"]) / F
            ms = int(round(it["rec_in"] / F * 1000))
            args += ["-i", it["media"]]
            chains.append(f"[{k}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{L:.4f},asetpts=PTS-STARTPTS,"
                          f"{audio_chain(it)},aformat=sample_rates=48000,adelay={ms}|{ms}[a{k}]")
            k += 1
    fc = ";".join(chains) + ";" + "".join(f"[a{i}]" for i in range(k)) + f"amix=inputs={k}:normalize=0:duration=longest,atrim=0:{D / F:.4f},ebur128=peak=true"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *args, "-filter_complex", fc, "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    import re
    txt = r.stderr[r.stderr.rfind("Summary:"):]
    i = re.search(r"I:\s+(-?[\d.]+) LUFS", txt)
    tp = re.search(r"Peak:\s+(-?[\d.]+) dBFS", txt)
    return {"integrated": float(i.group(1)) if i else None, "true_peak": float(tp.group(1)) if tp else None}


def flash_clip(jd: Path, F: int, W: int, H: int, frames: int) -> str:
    out = jd / "media" / f"flash_{frames}f_{F}.mp4"
    if not out.exists():
        d = frames / F
        ffmpeg("-f", "lavfi", "-i", f"color=c=0xfff6e6:s={W // 4}x{H // 4}:r={F}:d={d:.4f}", "-vf",
               f"fade=t=in:st=0:d={2 / F:.4f},fade=t=out:st={2 / F:.4f}:d={(frames - 2) / F:.4f},format=yuv420p",
               "-c:v", "libx264", "-crf", "12", "-g", "1", str(out))
    return out.as_posix()


def grain_clip(jd: Path, F: int, W: int, H: int, frames: int, strength: float) -> str:
    out = jd / "media" / f"grain_{frames}f_{F}_{int(strength * 100)}.mp4"
    if not out.exists():
        d = frames / F
        ffmpeg("-f", "lavfi", "-i", f"color=c=0x808080:s={W // 2}x{H // 2}:r={F}:d={d:.4f}", "-vf",
               f"noise=alls={int(18 + 30 * strength)}:allf=t+u,gblur=sigma=0.6,format=yuv420p",
               "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-g", str(F), str(out))
    return out.as_posix()


def make_lut(jd: Path, v: int, style: dict, frames_bgr: list) -> str:
    import cv2
    import numpy as np
    N = 33
    g = np.linspace(0, 1, N, dtype=np.float32)
    b_, g_, r_ = np.meshgrid(g, g, g, indexing="ij")  # .cube order: r fastest
    rgb = np.stack([r_, g_, b_], axis=-1).reshape(-1, 3)
    ref_stats = jd / "reference" / "lab_stats.json"
    look = style["grade"].get("look", "neutral-warm")
    if ref_stats.exists() and frames_bgr:
        rs = load_json(ref_stats)
        lab_src = np.concatenate([cv2.cvtColor(f, cv2.COLOR_BGR2LAB).reshape(-1, 3) for f in frames_bgr]).astype(np.float32)
        mu_s, sd_s = lab_src.mean(0), lab_src.std(0) + 1e-3
        mu_r, sd_r = np.array(rs["mean"], np.float32), np.array(rs["std"], np.float32)
        lab = cv2.cvtColor((rgb[None, :, ::-1] * 255).astype(np.uint8), cv2.COLOR_BGR2LAB)[0].astype(np.float32)
        ratio = np.clip(sd_r / sd_s, 0.8, 1.15)
        tgt = (lab - mu_s) * ratio + mu_r
        strength = 0.5
        out_lab = lab + (tgt - lab) * strength
        out = cv2.cvtColor(np.clip(out_lab, 0, 255).astype(np.uint8)[None], cv2.COLOR_LAB2BGR)[0][:, ::-1].astype(np.float32) / 255
        desc = "Lab transfer toward the reference (strength 0.5, contrast ratio clamped 0.8-1.15)"
    else:
        w = float(style["grade"].get("warmth", 0.15))
        c = float(style["grade"].get("contrast", 0.1))
        sat = float(style["grade"].get("saturation", 0.0))
        k = 6.0
        sig = lambda x: (1 / (1 + np.exp(-k * (x - 0.5))) - 1 / (1 + np.exp(k / 2))) / (1 / (1 + np.exp(-k / 2)) - 1 / (1 + np.exp(k / 2)))  # noqa: E731
        y = (1 - c) * rgb + c * sig(rgb)
        L = (0.2126 * y[:, 0] + 0.7152 * y[:, 1] + 0.0722 * y[:, 2])[:, None]
        y = y + np.stack([0.05 * w * L[:, 0], 0.01 * w * L[:, 0], -0.05 * w * L[:, 0] + 0.02 * w * (1 - L[:, 0])], axis=1)
        y = L + (y - L) * (1 + sat)
        out = y
        desc = f"neutral-warm look (warmth {w}, contrast {c}, saturation {sat})"
        if look == "edinburgh":  # overcast old town: slate-cool shadows, warm sandstone highlights, a little muted and filmic
            L0 = L[:, 0]
            sh, hi = (1 - L0) ** 2, L0 ** 2
            y = (1 - c) * rgb + c * sig(rgb)
            y = 0.02 + 0.97 * y  # soft lifted blacks, highlights rolled a touch
            y = y + np.stack([-0.022 * sh + 0.020 * hi, -0.004 * sh + 0.008 * hi, 0.020 * sh - 0.018 * hi], axis=1)
            L1 = (0.2126 * y[:, 0] + 0.7152 * y[:, 1] + 0.0722 * y[:, 2])[:, None]
            out = L1 + (y - L1) * (1 + sat)
            desc = f"edinburgh look (contrast {c}, saturation {sat}, slate shadows / warm highlights, lifted blacks)"
    out = np.clip(out, 0, 1)
    p = jd / "media" / f"grade_v{v}.cube"
    with open(p, "w", encoding="ascii", newline="\n") as f:
        f.write(f"TITLE \"{jd.name} grade v{v}\"\nLUT_3D_SIZE {N}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n")
        for row in out:
            f.write(f"{row[0]:.6f} {row[1]:.6f} {row[2]:.6f}\n")
    return p.as_posix(), desc


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--version", type=int)
    a = ap.parse_args()
    ensure_venv()
    import numpy as np
    jd = job_path(a.job)
    job = load_job(jd)
    v = a.version or latest(jd / "plan", "montage", ".json")
    pp = jd / "plan" / f"montage_v{v}.json"
    plan = load_json(pp)
    F, W, H, D = int(parse_rate(plan["fps"])), plan["width"], plan["height"], plan["duration_frames"]
    style = load_json(jd / "reference" / "style.json")
    (jd / "media").mkdir(exist_ok=True)
    if job["options"].get("stabilize") == "vidstab":
        STAB.update({"mode": "vidstab", **(job["options"].get("stab_params") or {})})
    if job["options"].get("grade_match"):
        nums = {x["id"]: x for x in load_json(jd / "catalog" / "numbers.json")["shots"]}
        used = [it.get("parent") or it["shot"] for tk in plan["tracks"].values() for it in tk if "source" in it
                and (it.get("parent") or it.get("shot")) in nums]
        if used:
            import statistics
            mf = jd / "media" / "grade_median.json"  # pinned per job: a revision that swaps a few shots must not re-grade (and re-render) the rest
            if mf.exists():
                med = json.loads(mf.read_text(encoding="utf-8"))["median_rgb"]
            else:
                med = [statistics.median(nums[u]["mean_rgb"][c] for u in used) for c in range(3)]
                mf.write_text(json.dumps({"median_rgb": med}), encoding="utf-8")
            for u in set(used):
                m = nums[u]["mean_rgb"]
                GRADE_MATCH[u] = tuple(max(0.92, min(1.08, (med[c] / max(1.0, m[c])) ** 0.5)) for c in range(3))
            decide(jd, "M6", f"grade: per-shot colour match toward the group median (gains capped +-8%) on {len(set(used))} shots")
    todo = [it for tk in plan["tracks"].values() for it in tk if "source" in it
            and (it["source"].get("photo") or not working_path(jd, it, F, W, H).exists())]  # cached working files cost nothing
    est = sum((it["rec_out"] - it["rec_in"]) / F + 2 for it in todo) * 25e6 / 8 / 1e9
    if free_gb() - est < 10:
        print(f"DISK: ~{est:.1f} GB of working files would leave < 10 GB free")
        sys.exit(30)
    # video pieces (working files built in parallel)
    from concurrent.futures import ThreadPoolExecutor
    src_items = [it for items in plan["tracks"].values() for it in items if "source" in it]
    with ThreadPoolExecutor(max_workers=6) as ex:
        built = dict(zip([id(x) for x in src_items], ex.map(lambda x: working_file(jd, x, F, W, H), src_items)))
    for tk, items in plan["tracks"].items():
        for it in items:
            if "source" in it:
                it.update(built[id(it)])
                if it.get("degraded"):
                    plan["degraded"].append({"what": f"{it['id']} reframe", "why": it["degraded"]})
                    decide(jd, "M6", f"degraded {it['id']}: {it['degraded']}")
                rf = it.get("reframe") or {}
                if it.get("baked_reframe"):
                    it["transform"] = {**(it.get("transform") or {}), "ZoomX": it.get("zoom", 1.0), "ZoomY": it.get("zoom", 1.0)}
                elif rf.get("mode") in ("static", "tracked"):
                    z = rf.get("zoom") or 1.0
                    if rf.get("mode") == "tracked":  # degraded to static
                        sw, sh = it["media_w"], it["media_h"]
                        z = max(W / sw, H / sh) / min(W / sw, H / sh)
                        shown = sw * max(W / sw, H / sh)
                        rf["pan"] = max(-(shown - W) / 2, min((shown - W) / 2, (0.5 - rf.get("cx", 0.5)) * shown))
                    zz = z * it.get("zoom", 1.0)
                    it["transform"] = {**(it.get("transform") or {}), "ZoomX": round(zz, 4), "ZoomY": round(zz, 4),
                                       "Pan": round(rf.get("pan", 0) * it.get("zoom", 1.0), 1), "Tilt": 0.0}
                elif it.get("zoom", 1.0) != 1.0:
                    it["transform"] = {**(it.get("transform") or {}), "ZoomX": it["zoom"], "ZoomY": it["zoom"]}
            elif it["kind"] == "text":
                rg = it["regen"]
                dur = (it["rec_out"] - it["rec_in"]) / F
                out = jd / "graphics" / f"text_{it['text_id']}_v{v}.mov"
                over = {"y": rg.get("y", 42), **({"size": rg["size"]} if rg.get("size") else {})}
                if rg.get("times"):
                    over["times"] = json.dumps(rg["times"])
                r = subprocess.run([sys.executable, str(Path(__file__).with_name("text_render.py")), "--preset", rg["preset"],
                                    "--text", rg["text"], "--dur", f"{dur:.4f}", "--w", str(W), "--h", str(H), "--fps", str(F),
                                    "-o", str(out)] + sum((["--set", f"{k}={v_}"] for k, v_ in over.items()), []),
                                   capture_output=True, text=True)
                if r.returncode != 0 or not out.exists():
                    raise SystemExit(f"text render failed for {it['id']}: {r.stderr[-800:]}")
                n = count_frames(str(out))
                it.update({"media": out.as_posix(), "src_in": 0, "src_out": min(n, it["rec_out"] - it["rec_in"])})
                it["rec_out"] = it["rec_in"] + it["src_out"]
            elif it["kind"] == "cutout":
                host = next(x for x in plan["tracks"]["V1"] if x["id"] == it["host"])
                try:
                    it.update(cutout_file(jd, it, host, F, W, H))
                    if host.get("transform"):
                        it["transform"] = dict(host["transform"])   # same framing as the shot it cuts out
                except Exception as e:  # noqa: BLE001 - degrade: drop the cutout, the text stays (in front)
                    it["drop"] = True
                    plan["degraded"].append({"what": "text behind subject", "why": f"matte failed twice ({str(e)[:120]}); text in front"})
                    plan["markers"].append({"frame": it["rec_in"], "color": "Red", "name": "degraded", "note": "text behind subject -> in front"})
                    decide(jd, "M6", f"degraded {it['id']}: text behind subject -> text in front ({str(e)[:100]})")
            elif it["kind"] == "transition":
                pass  # rendered after all V1 working files exist (below)
            elif it["kind"] in ("letterbox", "vignette"):
                it.update({"media": overlay_clip(jd, it["kind"], F, W, H, it["rec_out"] - it["rec_in"], it["regen"]),
                           "src_in": 0, "src_out": it["rec_out"] - it["rec_in"]})
            elif it["kind"] == "leak":
                it.update({"media": leak_clip(jd, it["overlay_file"], F, W, H, it["rec_out"] - it["rec_in"]),
                           "src_in": 0, "src_out": it["rec_out"] - it["rec_in"]})
            elif it["kind"] == "flash":
                it.update({"media": flash_clip(jd, F, W, H, it["rec_out"] - it["rec_in"]), "src_in": 0,
                           "src_out": it["rec_out"] - it["rec_in"]})
            elif it["kind"] == "grain":
                it.update({"media": grain_clip(jd, F, W, H, it["rec_out"] - it["rec_in"], it["regen"]["strength"]),
                           "src_in": 0, "src_out": it["rec_out"] - it["rec_in"]})
    # transition inserts need both neighbours' working files (with handles) and final transforms
    import transitions as trn
    for tk, items in plan["tracks"].items():
        for it in items:
            if it.get("kind") != "transition":
                continue
            for attempt in (1, 2):
                try:
                    it.update(trn.render(jd, plan, it, F, W, H))
                    break
                except Exception as e:  # noqa: BLE001 - enhancement: degrade to the hard cut after two failures
                    if attempt == 2:
                        it["drop"] = True
                        kind = it["regen"]["kind"]
                        plan["degraded"].append({"what": f"{kind} transition {it['id']}", "why": f"{str(e)[:140]}; hard cut"})
                        plan["markers"].append({"frame": it["rec_in"], "color": "Red", "name": "degraded", "note": f"{kind} -> hard cut"})
                        decide(jd, "M6", f"degraded {it['id']} {kind}: {str(e)[:100]}; hard cut instead")
    for tk in list(plan["tracks"]):
        plan["tracks"][tk] = [x for x in plan["tracks"][tk] if not x.get("drop")]
        if not plan["tracks"][tk]:
            del plan["tracks"][tk]
    # audio
    sfx_dir = jd / "media" / "sfx"
    sfx_dir.mkdir(exist_ok=True)
    music_peak = None
    for items in plan["audio"].values():   # re-runs start from clean levels
        for it in items:
            for k in ("post_db", "master", "limit_db"):
                it.pop(k, None)
    for tk, items in plan["audio"].items():
        for it in items:
            if it["kind"] == "music":
                music_peak = peak_db(it["file"])
                it["peak_dbfs"] = music_peak
                it["volume_db"] = round(it.get("target_peak_dbfs", -6.0) - music_peak, 2)
                it["media"] = it["file"]
    for tk, items in plan["audio"].items():
        for it in items:
            if it["kind"] == "music":
                continue
            L = (it["rec_out"] - it["rec_in"]) / F
            off = float(it.get("src_offset_s", 0))
            out = sfx_dir / f"{it['id']}_{params_hash(it['file'], off, round(L, 4))}.wav"
            if not out.exists():
                ffmpeg("-ss", f"{off:.4f}", "-t", f"{L:.4f}", "-i", it["file"], "-af", f"apad=whole_dur={L:.4f}",
                       "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(out))
            pk = peak_db(str(out))
            target = -6.0 + float(it.get("rel_db", -9))
            it.update({"media": out.as_posix(), "peak_dbfs": pk, "volume_db": round(target - pk, 2)})
    # loudness: the music is mastered with loudnorm (-14.5 LUFS, TP -2 dBTP; true-peak aware); SFX/ambience sit
    # at their planned level relative to a -6 dBFS music peak; then the whole planned mix is rendered offline and
    # measured. True peak over -1.2: SFX down first (max 6 dB), then a final trim on everything.
    mpk = job["options"].get("music_peak_db")
    for it in plan["audio"].get("A1", []):
        if it["kind"] == "music" and mpk is not None:
            it["volume_db"] = round(float(mpk) - it["peak_dbfs"], 2)   # this job: music peaks at the requested level
            continue
        if it["kind"] == "music":
            ml = premix({"audio": {"A1": [{**it, "volume_db": 0.0}]}}, F, D, jd)
            plr = (ml["true_peak"] - ml["integrated"]) if ml["integrated"] is not None else 0
            it["master"] = {"I": -14.5, "TP": -2.0, "plr_db": round(plr, 1)}
            if plr > 12:  # very dynamic: pre-limit the peaks so loudnorm can reach the target
                it["master"]["pre_db"] = round(plr - 12, 1)
            it["volume_db"] = 0.0
    lo = premix(plan, F, D, jd)
    sfx_cut = glob = 0.0
    if mpk is not None:
        plan["premix_loudness"] = {"mode": f"music peaks {mpk} dBFS (job option)", "result": lo}
        decide(jd, "M6", f"audio: music peaks {mpk} dBFS as briefed (no loudness mastering); pre-mix {lo['integrated']} LUFS, TP {lo['true_peak']}")
        lo = None
    if lo is not None and lo["true_peak"] is not None and lo["true_peak"] > -1.2:
        sfx_cut = round(min(6.0, lo["true_peak"] + 1.5), 2)
        for items in plan["audio"].values():
            for it in items:
                if it["kind"] != "music":
                    it["volume_db"] = round(it["volume_db"] - sfx_cut, 2)
        lo = premix(plan, F, D, jd)
    if lo is not None and lo["integrated"] is not None and (lo["integrated"] > -13.0 or lo["true_peak"] > -1.2):
        glob = round(max(lo["integrated"] + 14.0, lo["true_peak"] + 1.2), 2)
        for items in plan["audio"].values():
            for it in items:
                it["post_db"] = round(-glob, 2)
        lo = premix(plan, F, D, jd)
    if lo is not None:
        plan["premix_loudness"] = {"sfx_cut_db": sfx_cut, "global_trim_db": -glob, "result": lo}
    if lo is not None:
      decide(jd, "M6", f"audio: music mastered to -14.5 LUFS / TP -2 (loudnorm); SFX -{sfx_cut} dB, trim -{glob} dB -> "
                     f"pre-mix {lo['integrated']} LUFS, TP {lo['true_peak']} dBTP")
    # LUT from V1 working-file frames
    import cv2
    samples = []
    for it in plan["tracks"]["V1"][:: max(1, len(plan["tracks"]["V1"]) // 6)]:
        cap = cv2.VideoCapture(it["media"])
        cap.set(cv2.CAP_PROP_POS_FRAMES, (it["src_in"] + it["src_out"]) // 2)
        ok, fr = cap.read()
        cap.release()
        if ok:
            samples.append(cv2.resize(fr, (int(270 * fr.shape[1] / fr.shape[0]), 270)))
    lut, desc = make_lut(jd, v, style, samples)
    plan["lut"] = lut
    decide(jd, "M6", f"grade LUT: {desc}")
    if samples:
        before = np.hstack(samples[:6])
        tmpb = jd / "qa" / "_lut_before.png"
        cv2.imwrite(str(tmpb), before)
        after_p = jd / "qa" / "_lut_after.png"
        ffmpeg("-i", str(tmpb), "-vf", f"lut3d=file='{Path(lut).as_posix().replace(':', chr(92) + ':')}'", str(after_p))
        after = cv2.imread(str(after_p))
        cv2.imwrite(str(jd / "qa" / f"lut_check_v{v}.jpg"), np.vstack([before, after]), [cv2.IMWRITE_JPEG_QUALITY, 85])
        tmpb.unlink(missing_ok=True)
        after_p.unlink(missing_ok=True)
    save_json(pp, plan)
    job["stage"] = "M6"
    save_job(jd, job)
    n = sum(1 for tk in plan["tracks"].values() for it in tk if it.get("media"))
    print(json.dumps({"version": v, "video_pieces": n, "audio_pieces": sum(len(x) for x in plan["audio"].values()),
                      "music_peak_dbfs": music_peak, "lut": lut, "lut_check": (jd / "qa" / f"lut_check_v{v}.jpg").as_posix()}))


if __name__ == "__main__":
    main()
