"""Build the 4K keepsake and the rotated Instagram Reel from a Resolve mezzanine (ffmpeg only).

  python tools/montage/make_deliverables.py E:/Imperial_Reel/exports/imperial-reel_master_4k_v2.mov
         [--intro-frames 47] [--out-dir DIR] [--work DIR] [--only keepsake|reel] [--qa]

Inputs/outputs (version N is taken from the mezzanine name ..._vN.mov; existing outputs are never overwritten):
  imperial-reel_4k_vN.mp4    HEVC Main10 (hevc_nvenc, ~70 Mbps VBR), hvc1 tag, bt709 tags, AAC 320k 48 kHz, +faststart
  imperial-reel_reel_vN.mp4  1080x1920 at the mezzanine fps: mezzanine -> 1920x1080 (lanczos) -> transpose=1 (90 deg
                             clockwise: the picture's top sits on the right edge; the viewer turns the phone left to watch).
                             Its first --intro-frames frames are replaced by the intro: a blurred, darkened, portrait-
                             filling version of the opening shot with an original phone icon turning 90 deg counter-
                             clockwise and "Turn your phone"; then the sharp opening shot rotates 90 deg clockwise and
                             scales into place, landing exactly on the rotated master on the intro's last frame.
                             H.264 High ~18 Mbps (libx264), bt709 tags, AAC 320k 48 kHz (the mezzanine audio, re-encoded
                             only), +faststart.
Intro length default comes from projects/imperial-reel/plan/deliverables.json ("intro_frames") when present.
--qa: print orientation/landing/duration checks after encoding (also in tools/montage/qa_master.py).
Needs numpy, opencv and Pillow: re-runs itself in the montage venv when they're missing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
MONTAGE_PY = Path.home() / ".cache" / "video-editor" / "montage-venv" / "Scripts" / "python.exe"
FONT = ROOT / "library" / "fonts" / "Inter-Variable.ttf"
JOB_CFG = ROOT / "projects" / "imperial-reel" / "plan" / "deliverables.json"
os.environ.setdefault("PYTHONUTF8", "1")

try:
    import cv2  # noqa: F401
    import numpy as np  # noqa: F401
    from PIL import Image, ImageDraw, ImageFont  # noqa: F401
except ImportError:
    if MONTAGE_PY.exists() and Path(sys.executable).resolve() != MONTAGE_PY.resolve():
        sys.exit(subprocess.call([str(MONTAGE_PY), str(Path(__file__).resolve()), *sys.argv[1:]]))
    raise

W4, H4 = 3840, 2160
PW, PH = 1080, 1920          # portrait canvas
LW, LH = 1920, 1080          # downscaled landscape
SAFE = {"top": 0.14, "bottom": 0.25, "right": 0.12}   # Instagram portrait UI (fractions of the canvas)


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=index,codec_type,codec_name,profile,width,height,r_frame_rate,pix_fmt,sample_rate,channels,"
                        "codec_tag_string,color_primaries,color_transfer,color_space,nb_frames:format=duration,bit_rate",
                        "-of", "json", str(path)], capture_output=True, text=True)
    return json.loads(r.stdout or "{}")


def frames_of(path: Path) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                        "stream=nb_read_packets", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return int(next((t for t in r.stdout.split() if t.isdigit()), "0"))


def run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"ffmpeg failed: {' '.join(cmd[:6])} ...\n{r.stderr[-2000:]}")


def ease(t: float) -> float:  # cubic in-out, 0..1
    t = min(1.0, max(0.0, t))
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def font(size: int, weight: int = 600):
    f = ImageFont.truetype(str(FONT), size)
    try:
        f.set_variation_by_axes([weight])
    except Exception:  # noqa: BLE001
        pass
    return f


def read_landscape(mezz: Path, n: int):
    """First n mezzanine frames at 1920x1080 RGB (lanczos, bt709) - the same scaling as the Reel's main path."""
    vf = "scale=1920:1080:flags=lanczos+accurate_rnd+full_chroma_int:in_color_matrix=bt709:in_range=tv,format=rgb24"
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mezz), "-frames:v", str(n), "-vf", vf, "-f", "rawvideo", "-"],
                       capture_output=True)
    a = np.frombuffer(r.stdout, np.uint8)
    k = len(a) // (LW * LH * 3)
    if k < n:
        raise SystemExit(f"could only read {k}/{n} intro frames from {mezz}")
    return a[: n * LW * LH * 3].reshape(n, LH, LW, 3)


def prompt_layer(phone_angle: float, alpha: float):
    """RGBA prompt: original phone outline (rotating CCW) + arc arrow + 'Turn your phone'. Inside the portrait safe area."""
    S = 2  # supersample
    lay = Image.new("RGBA", (PW * S, PH * S), (0, 0, 0, 0))
    cx, cy = int(0.44 * PW) * S, int(0.43 * PH) * S          # centre of the safe area (x 0..88%, y 14..75%)
    # phone icon on its own layer, then rotate
    pw_, ph_ = 150 * S, 270 * S
    ic = Image.new("RGBA", (ph_ + 40 * S, ph_ + 40 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(ic)
    ox, oy = (ic.width - pw_) // 2, (ic.height - ph_) // 2
    d.rounded_rectangle([ox, oy, ox + pw_, oy + ph_], radius=26 * S, outline=(255, 255, 255, 255), width=9 * S,
                        fill=(255, 255, 255, 34))
    d.rounded_rectangle([ox + pw_ // 2 - 22 * S, oy + 16 * S, ox + pw_ // 2 + 22 * S, oy + 24 * S], radius=4 * S,
                        fill=(255, 255, 255, 230))
    ic = ic.rotate(phone_angle, resample=Image.BICUBIC, expand=False)
    lay.alpha_composite(ic, (cx - ic.width // 2, cy - ic.height // 2))
    # counter-clockwise arc arrow around the icon
    d = ImageDraw.Draw(lay)
    R = 205 * S
    box = [cx - R, cy - R, cx + R, cy + R]
    d.arc(box, start=200, end=320, fill=(255, 255, 255, 235), width=8 * S)
    import math
    a = math.radians(200)                        # arrow head at the arc's start, pointing counter-clockwise
    hx, hy = cx + R * math.cos(a), cy + R * math.sin(a)
    tx, ty = math.sin(a), -math.cos(a)           # tangent pointing toward decreasing angle (CCW on screen)
    nx, ny = math.cos(a), math.sin(a)
    L, Wd = 34 * S, 22 * S
    d.polygon([(hx + tx * L, hy + ty * L), (hx + nx * Wd, hy + ny * Wd), (hx - nx * Wd, hy - ny * Wd)], fill=(255, 255, 255, 235))
    # text
    f = font(62 * S, 600)
    txt = "Turn your phone"
    tb = d.textbbox((0, 0), txt, font=f)
    tw = tb[2] - tb[0]
    d.text((cx - tw // 2, cy + R + 60 * S), txt, font=f, fill=(255, 255, 255, 245))
    lay = lay.resize((PW, PH), Image.LANCZOS)
    arr = np.asarray(lay).astype(np.float32)
    arr[..., 3] *= alpha
    return arr


def build_intro(mezz: Path, n: int, out: Path) -> dict:
    fr = read_landscape(mezz, n)
    # timing (frame indices); scales with n so a different intro length keeps the proportions
    f_in = max(3, round(n * 0.12))           # prompt fade-in
    rot0, rot1 = round(n * 0.08), round(n * 0.40)   # phone turns CCW
    p_out0, p_out1 = round(n * 0.47), round(n * 0.58)  # prompt fades out (gone before the picture)
    s_in0, s_in1 = round(n * 0.57), round(n * 0.64)    # sharp picture fades in (upright, fit width)
    m0, m1 = round(n * 0.60), n - 1                    # rotate CW + scale into place; exact at the last frame
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{PW}x{PH}", "-framerate", "24000/1001",
           "-i", "-", "-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0", str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    s0 = PW / LW                                    # upright landscape fitted to the portrait width
    for i in range(n):
        img = fr[i]
        # background: cover-fit, blurred, darkened
        bg = cv2.resize(img, (round(LW * PH / LH), PH), interpolation=cv2.INTER_AREA)
        x0 = (bg.shape[1] - PW) // 2
        bg = bg[:, x0:x0 + PW]
        bg = cv2.GaussianBlur(cv2.resize(bg, (PW // 4, PH // 4), interpolation=cv2.INTER_AREA), (0, 0), 7)
        bg = cv2.resize(bg, (PW, PH), interpolation=cv2.INTER_LINEAR).astype(np.float32) * 0.42
        canvas = bg
        # sharp picture
        if i >= s_in0:
            if i == n - 1:
                pic = np.rot90(img, k=-1).astype(np.float32)        # exactly transpose=1 (90 deg clockwise)
                canvas = pic
            else:
                k = ease((i - m0) / max(1, m1 - m0)) if i >= m0 else 0.0
                ang = -90.0 * k                                       # cv2: negative = clockwise on screen
                sc = s0 + (1.0 - s0) * k
                M = cv2.getRotationMatrix2D(((LW - 1) / 2, (LH - 1) / 2), ang, sc)
                M[0, 2] += (PW - 1) / 2 - (LW - 1) / 2
                M[1, 2] += (PH - 1) / 2 - (LH - 1) / 2
                warped = cv2.warpAffine(img, M, (PW, PH), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT)
                mask = cv2.warpAffine(np.full((LH, LW), 255, np.uint8), M, (PW, PH), flags=cv2.INTER_LINEAR)
                a = (mask.astype(np.float32) / 255.0)[..., None] * min(1.0, (i - s_in0 + 1) / max(1, s_in1 - s_in0))
                canvas = canvas * (1 - a) + warped.astype(np.float32) * a
        # prompt
        if i < p_out1:
            al = min(1.0, (i + 1) / f_in) * (1.0 - min(1.0, max(0.0, (i - p_out0) / max(1, p_out1 - p_out0))))
            ang = 90.0 * ease((i - rot0) / max(1, rot1 - rot0))          # PIL: positive = counter-clockwise
            lay = prompt_layer(ang, al)
            a = lay[..., 3:4] / 255.0
            canvas = canvas * (1 - a) + lay[..., :3] * a
        p.stdin.write(np.clip(canvas + 0.5, 0, 255).astype(np.uint8).tobytes())
    p.stdin.close()
    p.wait()
    if p.returncode:
        raise SystemExit("intro encode failed")
    return {"frames": n, "prompt_fade_in": [0, f_in], "phone_turn": [rot0, rot1], "prompt_out": [p_out0, p_out1],
            "picture_in": [s_in0, s_in1], "rotate_scale": [m0, m1]}


def version_of(mezz: Path) -> int:
    m = re.search(r"_v(\d+)\.mov$", mezz.name, re.I)
    if not m:
        raise SystemExit("mezzanine name must end in _vN.mov (e.g. imperial-reel_master_4k_v2.mov)")
    return int(m.group(1))


def keepsake(mezz: Path, out: Path) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-i", str(mezz), "-map", "0:v:0", "-map", "0:a:0",
         "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=p010le,setparams=field_mode=prog:range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
         "-c:v", "hevc_nvenc", "-profile:v", "main10", "-preset", "p7", "-tune", "hq", "-rc", "vbr",
         "-b:v", "70M", "-maxrate", "90M", "-bufsize", "140M", "-spatial-aq", "1", "-temporal-aq", "1", "-bf", "3",
         "-g", "48", "-tag:v", "hvc1",
         "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
         "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", str(out)])


def reel(mezz: Path, out: Path, n_intro: int, work: Path, v: int) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    intro = work / f"reel_intro_v{v}.mkv"
    info = build_intro(mezz, n_intro, intro)
    fc = (f"[1:v]scale=1920:1080:flags=lanczos+accurate_rnd+full_chroma_int,transpose=1,"
          f"trim=start_frame={n_intro},setpts=PTS-STARTPTS,format=yuv420p[m];"
          f"[0:v]scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd,format=yuv420p,setpts=PTS-STARTPTS[i];"
          f"[i][m]concat=n=2:v=1:a=0,setsar=1,setparams=field_mode=prog:range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709[v]")
    run(["ffmpeg", "-v", "error", "-y", "-i", str(intro), "-i", str(mezz), "-filter_complex", fc,
         "-map", "[v]", "-map", "1:a:0", "-r", "24000/1001",
         "-c:v", "libx264", "-preset", "slow", "-profile:v", "high", "-pix_fmt", "yuv420p",
         "-b:v", "18M", "-maxrate", "20M", "-bufsize", "36M", "-g", "48",
         "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
         "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", str(out)])
    return info


def qa(mezz: Path, ks: Path | None, rl: Path | None, n_intro: int, work: Path) -> dict:
    res = {}
    fm = frames_of(mezz)
    res["mezzanine"] = {"frames": fm, "probe": probe(mezz)}
    for name, f in (("keepsake", ks), ("reel", rl)):
        if f and f.exists():
            res[name] = {"frames": frames_of(f), "probe": probe(f), "same_frames": frames_of(f) == fm}
    if rl and rl.exists():
        # orientation: the reel frame at the intro end should be the mezzanine frame rotated clockwise
        def grab(path, idx, vf):
            r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select='eq(n\\,{idx})',{vf},format=gray",
                                "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True)
            return np.frombuffer(r.stdout, np.uint8)

        def psnr(a, b):
            mse = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
            return 99.0 if mse == 0 else round(10 * np.log10(255 ** 2 / mse), 2)
        idx = min(fm - 1, n_intro + 24)
        r_reel = grab(rl, idx, "scale=270:480")
        cw = grab(mezz, idx, "scale=480:270,transpose=1")
        ccw = grab(mezz, idx, "scale=480:270,transpose=2")
        res["orientation"] = {"frame": idx, "psnr_vs_clockwise": psnr(r_reel, cw), "psnr_vs_counterclockwise": psnr(r_reel, ccw),
                              "top_on_right_edge": psnr(r_reel, cw) > psnr(r_reel, ccw) + 6}
        last = grab(rl, n_intro - 1, "scale=540:960")
        ref = grab(mezz, n_intro - 1, "scale=1920:1080:flags=lanczos,transpose=1,scale=540:960")
        nxt = grab(rl, n_intro, "scale=540:960")
        res["intro_landing"] = {"last_intro_frame": n_intro - 1, "psnr_vs_rotated_master": psnr(last, ref),
                                "psnr_last_intro_vs_next_frame": psnr(last, nxt)}
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mezzanine")
    ap.add_argument("--intro-frames", type=int)
    ap.add_argument("--out-dir")
    ap.add_argument("--work", default="E:/Imperial_Reel/_work/deliverables")
    ap.add_argument("--only", choices=["keepsake", "reel"])
    ap.add_argument("--qa", action="store_true")
    a = ap.parse_args()
    mezz = Path(a.mezzanine)
    if not mezz.exists():
        raise SystemExit(f"not found: {mezz}")
    v = version_of(mezz)
    cfg = json.loads(JOB_CFG.read_text(encoding="utf-8")) if JOB_CFG.exists() else {}
    n_intro = a.intro_frames or int(cfg.get("intro_frames", 47))
    out_dir = Path(a.out_dir) if a.out_dir else mezz.parent
    pr = probe(mezz)
    vs = next(s for s in pr["streams"] if s["codec_type"] == "video")
    if (vs["width"], vs["height"]) != (W4, H4) or Fraction(vs["r_frame_rate"]) != Fraction(24000, 1001):
        raise SystemExit(f"mezzanine must be 3840x2160 at 24000/1001, got {vs['width']}x{vs['height']} {vs['r_frame_rate']}")
    ks = out_dir / f"imperial-reel_4k_v{v}.mp4"
    rl = out_dir / f"imperial-reel_reel_v{v}.mp4"
    done = {}
    for name, f in (("keepsake", ks), ("reel", rl)):
        if a.only and a.only != name:
            continue
        if f.exists():
            print(f"exists, not overwritten: {f}  (render a new _vN mezzanine instead)")
            continue
        if name == "keepsake":
            keepsake(mezz, f)
        else:
            done["intro"] = reel(mezz, f, n_intro, Path(a.work), v)
        done[name] = str(f)
        print(f"wrote {f}")
    if a.qa:
        print(json.dumps(qa(mezz, ks, rl, n_intro, Path(a.work)), indent=1, default=str)[:6000])
    else:
        print(json.dumps(done, default=str))


if __name__ == "__main__":
    main()
