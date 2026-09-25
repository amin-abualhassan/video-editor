"""Generate the montage self-test inputs in projects/_selftest/inputs/.

footage/: 12 short synthetic clips with distinct colours and motion: 10 portrait
          (1080x1920) + 2 landscape (1920x1080); one is 60 fps and one is HDR-tagged
          (HLG, 10-bit). Each has a creation_time so `order=story` has something to sort.
music/selftest_120bpm.wav: 30 s at 120 BPM, a kick on every beat, snare on 2 and 4, and a
          clear drop at 16 s (hats + bass + louder kit; riser 12-16 s).

Usage:
  python tools/montage/make_selftest.py [--force] [--extended]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import PROJECTS, ensure_venv, ffmpeg  # noqa: E402

IN = PROJECTS / "_selftest" / "inputs"

# name, w, h, fps, dur, source filter (lavfi, uses W/H/R/D), extra
CLIPS = [
    ("c01_red_pan_left", 1080, 1920, 30, 5, "gradients=s={W}x{H}:r={R}:d={D}:c0=0xff2020:c1=0x400000:x0=0:y0=0:x1={W}:y1={H}:speed=0.02,hue=h=t*8", "scroll_x=-240"),
    ("c02_orange_push", 1080, 1920, 30, 5, "testsrc2=s={W}x{H}:r={R}:d={D},colorchannelmixer=rr=1:gg=0.6:bb=0.2", "zoom"),
    ("c03_yellow_tilt_up", 1080, 1920, 30, 6, "cellauto=s={W}x{H}:r={R}:rule=110:p=0.5,colorize=hue=55:saturation=0.9:lightness=0.5", "scroll_y=-200"),
    ("c04_green_static", 1080, 1920, 30, 5, "mandelbrot=s={W}x{H}:r={R},hue=h=90", ""),
    ("c05_cyan_pan_right", 1080, 1920, 30, 5, "life=s={W}x{H}:r={R}:ratio=0.3:mold=10:life_color=0x20e0e0:death_color=0x002030", "scroll_x=240"),
    ("c06_blue_walk", 1080, 1920, 30, 6, "smptehdbars=s={W}x{H}:r={R},hue=h=200", "walk"),
    ("c07_purple_60fps", 1080, 1920, 60, 4, "testsrc=s={W}x{H}:r={R},colorchannelmixer=rr=0.6:gg=0.2:bb=0.9", "scroll_x=300"),
    ("c08_magenta_hdr", 1080, 1920, 30, 5, "gradients=s={W}x{H}:r={R}:d={D}:c0=0xff00c0:c1=0x200040:speed=0.03", "hdr"),
    ("c09_white_night", 1080, 1920, 30, 5, "life=s={W}x{H}:r={R}:ratio=0.05:mold=0:life_color=0xfff4c0:death_color=0x050510", ""),
    ("c10_teal_tilt_down", 1080, 1920, 30, 5, "rgbtestsrc=s={W}x{H}:r={R},hue=h=150,boxblur=4", "scroll_y=200"),
    ("c11_land_gold_pan", 1920, 1080, 30, 6, "gradients=s={W}x{H}:r={R}:d={D}:c0=0xffb000:c1=0x302000:speed=0.02", "scroll_x=-200"),
    ("c12_land_grey_static", 1920, 1080, 30, 5, "testsrc2=s={W}x{H}:r={R},hue=s=0.15", "subject"),
]


def clip_filter(w, h, fps, dur, src, extra):
    base = src.format(W=w * 2 if extra.startswith("scroll") or extra == "walk" else w,
                      H=h * 2 if extra.startswith("scroll") or extra == "walk" else h, R=fps, D=dur)
    if extra.startswith("scroll_x"):
        v = int(extra.split("=")[1])
        x = f"(iw-{w})/2+{v}*(t-{dur}/2)"
        return f"{base},crop={w}:{h}:{x}:(ih-{h})/2"
    if extra.startswith("scroll_y"):
        v = int(extra.split("=")[1])
        return f"{base},crop={w}:{h}:(iw-{w})/2:(ih-{h})/2+{v}*(t-{dur}/2)"
    if extra == "walk":
        return f"{base},crop={w}:{h}:(iw-{w})/2+120*sin(t*2.2)+60*t:(ih-{h})/2+40*sin(t*9)"
    if extra == "zoom":
        return f"{base},scale=w='iw*(1+0.05*t)':h=-2:eval=frame,crop={w}:{h}"
    if extra == "subject":
        return f"{base},drawbox=x={int(w * 0.62)}:y={int(h * 0.3)}:w={int(w * 0.14)}:h={int(h * 0.45)}:color=0xff3060@1:t=fill"
    return base


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--extended", action="store_true", help="also photos (EXIF-rotated) + a vocal track with lyrics.txt")
    a = ap.parse_args()
    ensure_venv()
    import numpy as np
    import soundfile as sf

    fd = IN / "footage"
    md = IN / "music"
    fd.mkdir(parents=True, exist_ok=True)
    md.mkdir(parents=True, exist_ok=True)
    for k, (name, w, h, fps, dur, src, extra) in enumerate(CLIPS):
        out = fd / f"{name}.mp4"
        if out.exists() and not a.force:
            continue
        vf = clip_filter(w, h, fps, dur, src, extra)
        ts = f"2026-09-{10 + k // 4:02d}T{9 + k:02d}:15:00Z"
        tone = f"sine=f={200 + 40 * k}:d={dur}:sample_rate=48000"
        args = ["-f", "lavfi", "-i", f"{vf.split(',')[0]}", "-f", "lavfi", "-i", tone]
        post = ",".join(vf.split(",")[1:])
        venc = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "20"]
        if extra == "hdr":
            post = (post + "," if post else "") + "format=yuv420p10le,setparams=color_trc=arib-std-b67:color_primaries=bt2020:colorspace=bt2020nc:range=tv"
            venc = ["-c:v", "libx264", "-profile:v", "high10", "-pix_fmt", "yuv420p10le", "-preset", "fast", "-crf", "20",
                    "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc"]
        ffmpeg(*args, *(["-vf", post] if post else []), "-t", str(dur), *venc, "-r", str(fps), "-c:a", "aac", "-b:a", "96k",
               "-metadata", f"creation_time={ts}", "-shortest", str(out))
    # music
    mp = md / "selftest_120bpm.wav"
    if not mp.exists() or a.force:
        sr, bpm, dur, drop = 48000, 120, 30.0, 16.0
        n = int(sr * dur)
        t = np.arange(n) / sr
        y = np.zeros(n)
        beat = 60 / bpm
        rng = np.random.default_rng(7)

        def add(start, sig, gain):
            i = int(start * sr)
            j = min(n, i + len(sig))
            y[i:j] += sig[: j - i] * gain

        kt = np.arange(int(0.35 * sr)) / sr
        kick = np.sin(2 * np.pi * (50 + 90 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 9)
        st = np.arange(int(0.25 * sr)) / sr
        snare = (rng.standard_normal(len(st)) * 0.7 + np.sin(2 * np.pi * 190 * st) * 0.5) * np.exp(-st * 16)
        ht = np.arange(int(0.05 * sr)) / sr
        hat = rng.standard_normal(len(ht)) * np.exp(-ht * 90)
        hat = np.diff(hat, prepend=0)
        for b in range(int(dur / beat)):
            tb = b * beat
            post = tb >= drop
            add(tb, kick, 1.0 if post else 0.55)
            if b % 4 in (1, 3):
                add(tb, snare, 0.7 if post else 0.3)
            if post:
                add(tb + beat / 2, hat, 0.35)
                add(tb, hat, 0.25)
        # bass after the drop (root notes per bar), pad before
        for bar in range(int(dur / (4 * beat))):
            t0 = bar * 4 * beat
            f = [55, 55, 65.4, 49][bar % 4]
            seg = np.arange(int(4 * beat * sr)) / sr
            if t0 >= drop:
                add(t0, np.sin(2 * np.pi * f * seg) * (0.6 + 0.4 * np.exp(-seg * 2)), 0.45)
            else:
                add(t0, np.sin(2 * np.pi * f * 4 * seg) * 0.5 * np.sin(np.pi * seg / (4 * beat)), 0.12)
        # riser 12 -> 16 s
        rt = np.arange(int(4 * sr)) / sr
        riser = rng.standard_normal(len(rt)) * (rt / 4) ** 2 * 0.25 + np.sin(2 * np.pi * np.cumsum(200 * 4 ** (rt / 4)) / sr) * (rt / 4) ** 2 * 0.2
        add(12.0, riser, 1.0)
        y = y / np.max(np.abs(y)) * 0.89
        sf.write(mp, np.stack([y, y], axis=1), sr, subtype="PCM_16")
    if a.extended:
        extended(fd, md, mp, np, sf)
    print(f"self-test inputs in {IN.as_posix()}: {len(list(fd.glob('*.mp4')))} clips, "
          f"{len(list(fd.glob('*.jpg')))} photos, music {mp.name}")


def extended(fd, md, mp, np, sf) -> None:
    """Photos (one with EXIF rotation 6 = 90 deg) + a vocal version of the track (Windows TTS) + lyrics.txt."""
    import subprocess
    from PIL import Image, ImageDraw
    p1, p2 = fd / "p01_photo_portrait_exifrot.jpg", fd / "p02_photo_landscape.jpg"
    if not p1.exists():
        # stored landscape 4032x3024 + EXIF Orientation=6 -> displays portrait 3024x4032
        im = Image.new("RGB", (4032, 3024), (30, 60, 110))
        d = ImageDraw.Draw(im)
        for k in range(12):
            d.ellipse((300 + 280 * k, 700 + 60 * k, 900 + 280 * k, 1300 + 60 * k), fill=(240 - 15 * k, 180, 60 + 15 * k))
        d.rectangle((0, 0, 400, 3024), fill=(250, 250, 250))  # white band on the stored left = the top after rotation
        ex = Image.Exif()
        ex[0x0112] = 6
        im.save(p1, quality=92, exif=ex)
    if not p2.exists():
        im = Image.new("RGB", (4000, 2250), (20, 20, 20))
        d = ImageDraw.Draw(im)
        for k in range(40):
            d.rectangle((k * 100, 2250 - 40 * k, k * 100 + 90, 2250), fill=(60 + 4 * k, 200 - 3 * k, 120))
        d.ellipse((2500, 400, 3100, 1000), fill=(255, 230, 120))
        im.save(p2, quality=92)
    vm = md / "selftest_120bpm_vocal.wav"
    lt = md / "lyrics.txt"
    if not vm.exists():
        tts = md / "_tts.wav"
        text = "Every close has a story. Meet me on the Royal Mile, tonight."
        ps = (f"Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.Rate = 1; $s.SetOutputToWaveFile('{tts}'); $s.Speak('{text}'); $s.Dispose()")
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True)
        y, sr = sf.read(mp)
        v, vsr = sf.read(tts)
        if v.ndim > 1:
            v = v.mean(axis=1)
        import numpy as _np
        v = _np.interp(_np.arange(int(len(v) * sr / vsr)) * vsr / sr, _np.arange(len(v)), v)
        v = v / (_np.max(_np.abs(v)) + 1e-9) * 0.8
        start = int(17.0 * sr)
        out = y.copy()
        seg = v[: len(out) - start]
        out[start:start + len(seg), 0] += seg
        out[start:start + len(seg), 1] += seg
        out = out / _np.max(_np.abs(out)) * 0.89
        sf.write(vm, out, sr, subtype="PCM_16")
        tts.unlink()
        lt.write_text("Every close has a story.\nMeet me on the Royal Mile, tonight.\n", encoding="utf-8")


if __name__ == "__main__":
    main()
