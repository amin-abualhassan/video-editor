"""Render one kinetic-text event as a transparent ProRes 4444 overlay with HyperFrames.

Builds a small HyperFrames project from config/montage/text-styles/ (template.html +
textfx.js + local gsap + the chosen font), sets canvas size/fps, renders with --variables,
verifies alpha/duration/fps with ffprobe. Cached by parameters: an identical event is
never rendered twice.

Usage:
  python tools/montage/text_render.py --preset word-pop --text "Hello world" --dur 2 \
      --w 1080 --h 1920 --fps 30 -o out.mov [--set y=30 --set accent=#ff0 ...] [--snapshot]
  python tools/montage/text_render.py --selftest     # render + snapshot all presets
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import CACHE, HF, LIBRARY, MCONFIG, params_hash, rate_str, parse_rate  # noqa: E402

STY = MCONFIG / "text-styles"
BUILD = CACHE / "text-build"


def hf(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, NO_COLOR="1", PYTHONUTF8="1", HYPERFRAMES_SKIP_SKILLS="1")
    return subprocess.run(HF + args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, shell=(os.name == "nt"))


def build_project(preset: str, w: int, h: int, fps: str, over: dict) -> tuple[Path, dict]:
    defaults = json.loads((STY / "presets.json").read_text(encoding="utf-8"))[preset]
    v = {**defaults, **over, "preset": preset}
    scale = w / 1080
    v["size"] = round(float(v.get("size", 100)) * scale, 1)
    font = v.pop("font")
    key = params_hash(preset, w, h, fps, v, font, (STY / "textfx.js").stat().st_mtime, (STY / "template.html").stat().st_mtime)
    d = BUILD / key
    if not (d / "index.html").exists():
        (d / "fonts").mkdir(parents=True, exist_ok=True)
        html = (STY / "template.html").read_text(encoding="utf-8")
        fr = parse_rate(fps)
        fps_attr = str(fr.numerator) if fr.denominator == 1 else rate_str(fr)
        html = html.replace("__W__", str(w)).replace("__H__", str(h)).replace("__FPS__", fps_attr).replace("__DUR__", f"{float(v['dur']):g}")
        html = html.replace('data-preset="word-pop"', f'data-preset="{preset}"')
        (d / "index.html").write_text(html, encoding="utf-8")
        shutil.copy2(STY / "textfx.js", d / "textfx.js")
        shutil.copy2(LIBRARY / "js" / "gsap.min.js", d / "gsap.min.js")
        shutil.copy2(LIBRARY / "fonts" / font, d / "fonts" / "Display.ttf")
    return d, v


def render(preset: str, text: str, dur: float, w: int, h: int, fps: str, out: Path, over: dict,
           snapshot: bool = False) -> dict:
    over = {**over, "text": text, "dur": dur}
    d, v = build_project(preset, w, h, fps, over)
    varfile = d / "vars.json"
    varfile.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    stamp = out.with_suffix(".params.json")
    want = {"preset": preset, "w": w, "h": h, "fps": fps, "vars": v}
    if out.exists() and stamp.exists() and json.loads(stamp.read_text(encoding="utf-8")) == want:
        return {"out": str(out), "cached": True}
    r = hf(["render", ".", "--format", "mov", "--fps", fps, "--variables-file", str(varfile), "-o", str(out), "--quiet"], d)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"hyperframes render failed: {(r.stderr or r.stdout)[-1500:]}")
    pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                         "stream=pix_fmt,width,height,r_frame_rate,nb_frames", "-of", "json", str(out)],
                        capture_output=True, text=True)
    st = json.loads(pr.stdout)["streams"][0]
    ok = st["pix_fmt"].startswith("yuva") and st["width"] == w and st["height"] == h and parse_rate(st["r_frame_rate"]) == parse_rate(fps)
    if not ok:
        raise RuntimeError(f"overlay check failed: {st}")
    stamp.write_text(json.dumps(want, ensure_ascii=False), encoding="utf-8")
    res = {"out": str(out), "cached": False, "probe": st}
    if snapshot:
        png = out.with_suffix(".png")
        t = min(dur * 0.6, max(0.5, dur - 0.4))
        # composite on grey so alpha edges are visible
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x4a5a6a:s={w // 2}x{h // 2}",
                        "-ss", f"{t:.2f}", "-i", str(out), "-filter_complex", "[1:v]scale=iw/2:-1[o];[0:v][o]overlay=format=auto",
                        "-frames:v", "1", str(png)], capture_output=True)
        res["snapshot"] = str(png)
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preset")
    ap.add_argument("--text")
    ap.add_argument("--dur", type=float, default=2.0)
    ap.add_argument("--w", type=int, default=1080)
    ap.add_argument("--h", type=int, default=1920)
    ap.add_argument("--fps", default="30")
    ap.add_argument("-o", "--output")
    ap.add_argument("--set", action="append", default=[], help="key=value override (repeatable)")
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    over = {}
    for kv in a.set:
        k, v = kv.split("=", 1)
        over[k] = v
    if a.selftest:
        outd = STY / "_test"
        presets = [k for k in json.loads((STY / "presets.json").read_text(encoding="utf-8")) if not k.startswith("_")]
        sample = {"word-pop": "Three days in Edinburgh", "slam": "Let's go", "stagger": "Golden hour on the Royal Mile",
                  "typewriter": "Day 2: Arthur's Seat", "outline-fill": "Edinburgh", "word-color": "Every close has a story"}
        for p in presets:
            r = render(p, sample[p], 2.0, a.w, a.h, a.fps, outd / f"{p}.mov", {}, snapshot=True)
            print(f"{p}: {r['out']} {'(cached)' if r['cached'] else ''} snapshot={r.get('snapshot')}")
        return
    if not (a.preset and a.text and a.output):
        raise SystemExit("--preset, --text and -o are required")
    print(json.dumps(render(a.preset, a.text, a.dur, a.w, a.h, a.fps, Path(a.output).resolve(), over, a.snapshot)))


if __name__ == "__main__":
    main()
