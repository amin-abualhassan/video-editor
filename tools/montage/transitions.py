"""Pre-rendered transition inserts (M6) for the transition track above V1.

The hard cut stays on V1 underneath; each insert covers N frames centred on the cut
(rec [c - N//2, c - N//2 + N)) and is listed in the plan with its regen params. Inserts are
rendered at timeline resolution/fps from the two shots' working files (1 s handles), framed
exactly like Resolve frames them (scale-to-fit, then the item's Zoom/Pan/Tilt).

  blend  ffmpeg xfade (fade, fadeblack, fadewhite, smoothleft, smoothright, zoomin, hblur)
  whip   last k frames of A / first k frames of B, translated in the motion direction with
         a growing/shrinking directional blur (ffmpeg dblur)
  zoom   A scales up with a zoom blur into B, which settles from a zoom
  ramp   speed ramp from a 50/60/120 fps source by variable-speed frame selection into a CFR
         insert covering the whole V1 item (no interpolation)
Plain cross dissolves are NOT rendered here: they are real Resolve transitions via FCPXML import.

  python tools/montage/transitions.py test <job> [--version N]   frame counts, boundary continuity
                                                               vs the V1 frames, contact sheets
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, ffmpeg, job_path, latest, load_json, params_hash, parse_rate, save_json  # noqa: E402

BLENDS = ("fade", "fadeblack", "fadewhite", "smoothleft", "smoothright", "zoomin", "hblur")
TONEMAP = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"


def probe_wh(p: str) -> tuple[int, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", p],
                       capture_output=True, text=True)
    s = json.loads(r.stdout)["streams"][0]
    return int(s["width"]), int(s["height"])


def framing(mw: int, mh: int, W: int, H: int, tr: dict | None) -> str:
    """ffmpeg chain reproducing Resolve's scale-to-fit + Zoom/Pan/Tilt placement on a W x H canvas."""
    tr = tr or {}
    s = min(W / mw, H / mh) * float(tr.get("ZoomX", 1.0))
    sw, sh = max(2, round(mw * s / 2) * 2), max(2, round(mh * s / 2) * 2)
    x0 = (W - sw) / 2 + float(tr.get("Pan", 0.0))
    y0 = (H - sh) / 2 - float(tr.get("Tilt", 0.0))
    cx, cy = int(max(0, -x0)), int(max(0, -y0))
    cw = int(min(sw - cx, W - max(0, x0)))
    ch = int(min(sh - cy, H - max(0, y0)))
    px, py = int(max(0, round(x0))), int(max(0, round(y0)))
    return (f"scale={sw}:{sh}:flags=lanczos,crop={cw}:{ch}:{cx}:{cy},"
            f"pad={W}:{H}:{px}:{py}:black,setsar=1")


def seg_chain(it: dict, a: int, b: int, W: int, H: int, F: int) -> str:
    """Frames [a, b) of an item's working file, framed like the timeline."""
    mw, mh = probe_wh(it["media"])
    return (f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS,{framing(mw, mh, W, H, it.get('transform'))},"
            f"fps={F},format=yuv420p")


def encode_args(out: Path, F: int) -> list[str]:
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "12", "-g", str(max(1, F // 2)), "-bf", "0", "-pix_fmt", "yuv420p",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", str(out)]


def ranges(A: dict, B: dict, N: int) -> tuple[int, int, int]:
    h = N // 2
    a0 = A["src_out"] - h          # A continues into its tail handle for the second half
    b0 = B["src_in"] - h           # B starts inside its head handle
    if a0 + N > A["media_frames"] or b0 < 0:
        raise RuntimeError(f"not enough handle for a {N}-frame transition ({A['id']} -> {B['id']})")
    return h, a0, b0


def render_blend(A: dict, B: dict, kind: str, N: int, W: int, H: int, F: int, out: Path) -> None:
    h, a0, b0 = ranges(A, B, N)
    fc = (f"[0:v]{seg_chain(A, a0, a0 + N, W, H, F)},settb=AVTB[a];"
          f"[1:v]{seg_chain(B, b0, b0 + N, W, H, F)},settb=AVTB[b];"
          f"[a][b]xfade=transition={kind}:duration={(N - 1) / F:.6f}:offset=0,format=yuv420p[v]")
    ffmpeg("-i", A["media"], "-i", B["media"], "-filter_complex", fc, "-map", "[v]", "-frames:v", str(N), *encode_args(out, F))


def ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def render_whip(A: dict, B: dict, direction: str, N: int, W: int, H: int, F: int, out: Path) -> None:
    """A slides out (accelerating, blur growing), B slides in (decelerating, blur shrinking)."""
    h, a0, b0 = ranges(A, B, N)
    horiz = direction in ("left", "right")
    sign = -1 if direction in ("left", "up") else 1        # content moves toward `direction`
    span = W if horiz else H
    amp = 0.55 * span
    chains, labels = [], []
    for i in range(N):
        if i < h:
            src, fr, p = 0, a0 + i, ease(i / h)
            off = sign * amp * p
        else:
            j = i - h
            src, fr, p = 1, b0 + i, 1 - ease((j + 1) / (N - h))
            off = -sign * amp * p
        rad = int(round(60 * p))
        it = A if src == 0 else B
        base = seg_chain(it, fr, fr + 1, W, H, F)
        if horiz:
            geo = (f"split=3[m{i}][l{i}][r{i}];[l{i}]hflip[lf{i}];[r{i}]hflip[rf{i}];[lf{i}][m{i}][rf{i}]hstack=3,"
                   f"crop={W}:{H}:{int(W - off)}:0" + (f",dblur=angle=0:radius={rad}" if rad >= 1 else ""))
        else:
            geo = (f"split=3[m{i}][l{i}][r{i}];[l{i}]vflip[lf{i}];[r{i}]vflip[rf{i}];[lf{i}][m{i}][rf{i}]vstack=3,"
                   f"crop={W}:{H}:0:{int(H - off)}" + (f",dblur=angle=90:radius={rad}" if rad >= 1 else ""))
        chains.append(f"[{src}:v]{base},{geo},setpts=PTS-STARTPTS[f{i}]")
        labels.append(f"[f{i}]")
    fc = ";".join(chains) + ";" + "".join(labels) + f"concat=n={N}:v=1:a=0,setpts=N/({F}*TB),format=yuv420p[v]"
    ffmpeg("-i", A["media"], "-i", B["media"], "-filter_complex", fc, "-map", "[v]", "-frames:v", str(N), *encode_args(out, F))


def decode_frames(it: dict, a: int, b: int, W: int, H: int, F: int):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", it["media"], "-vf", seg_chain(it, a, b, W, H, F) + ",format=rgb24",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (W * H * 3)
    return np.frombuffer(raw[: n * W * H * 3], np.uint8).reshape(n, H, W, 3)


def encode_frames(frames, W: int, H: int, F: int, out: Path) -> None:
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(F), "-i", "-",
                          *encode_args(out, F)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("encode failed")


def zoom_blur(img, z: float, strength: float, taps: int = 7):
    import cv2
    import numpy as np
    H, W = img.shape[:2]
    acc = np.zeros(img.shape, np.float32)
    for t in range(taps):
        zz = z * (1 + strength * t / max(1, taps - 1))
        sw, sh = int(W * zz), int(H * zz)
        big = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_LINEAR)
        x, y = (sw - W) // 2, (sh - H) // 2
        acc += big[y:y + H, x:x + W].astype(np.float32)
    return (acc / taps).clip(0, 255).astype(np.uint8)


def render_zoom(A: dict, B: dict, N: int, W: int, H: int, F: int, out: Path) -> None:
    h, a0, b0 = ranges(A, B, N)
    fa = decode_frames(A, a0, a0 + h, W, H, F)
    fb = decode_frames(B, b0 + h, b0 + N, W, H, F)
    frames = []
    for i, f in enumerate(fa):              # A punches in, blur grows
        p = ease(i / h)
        frames.append(zoom_blur(f, 1 + 0.9 * p, 0.25 * p) if p > 0.02 else f)
    for j, f in enumerate(fb):              # B settles from 1.6x, blur shrinks
        p = 1 - ease((j + 1) / (N - h))
        frames.append(zoom_blur(f, 1 + 0.6 * p, 0.25 * p) if p > 0.02 else f)
    encode_frames(frames, W, H, F, out)


def render_ramp(it: dict, W: int, H: int, F: int, out: Path) -> dict:
    """Speed ramp over the whole V1 item from its HFR source: 1x -> 0.5x (or the source's max slow-down) by frame
    selection. Returns the ramp profile actually used."""
    import numpy as np
    s = it["source"]
    fps_src = float(s["fps"])
    L = it["rec_out"] - it["rec_in"]
    k = fps_src / F                        # source frames per output frame at 1x
    lo = max(1.0, k / 2)                   # slowest: every source frame, or 0.5x if the source is even faster
    x = np.arange(L) / max(1, L - 1)
    steps = np.where(x < 0.35, k, np.where(x < 0.6, k + (lo - k) * np.array([ease((v - 0.35) / 0.25) for v in x]), lo))
    idx = np.round(np.concatenate([[0.0], np.cumsum(steps[:-1])])).astype(int)
    start = int(round(float(s["t_in"]) * fps_src))
    sel = start + idx
    tm = TONEMAP + "," if s.get("hdr") else ""
    mw, mh = probe_wh(s["file"])
    need = int(sel[-1]) + 1
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", s["file"], "-vf",
                          f"{tm}trim=start_frame={start}:end_frame={need},setpts=PTS-STARTPTS,"
                          f"{framing(mw, mh, W, H, it.get('transform'))},format=rgb24", "-fps_mode", "passthrough",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (W * H * 3)
    fr = np.frombuffer(raw[: n * W * H * 3], np.uint8).reshape(n, H, W, 3)
    if n < need - start:
        raise RuntimeError(f"ramp needs {need - start} source frames, got {n}")
    encode_frames([fr[i] for i in idx], W, H, F, out)
    return {"source_fps": fps_src, "speed_start": round(k / k, 2), "speed_end": round(lo / k, 2), "source_frames": int(need - start)}


def render(jd: Path, plan: dict, u: dict, F: int, W: int, H: int) -> dict:
    v1 = {x["id"]: x for x in plan["tracks"]["V1"]}
    rg = u["regen"]
    kind = rg["kind"]
    N = u["rec_out"] - u["rec_in"]
    key = params_hash("v3", kind, rg, N, u["rec_in"], [v1[i].get("media") for i in (rg.get("a"), rg.get("b"), rg.get("item")) if i],
                      [v1[i].get("src_in") for i in (rg.get("a"), rg.get("b"), rg.get("item")) if i],
                      [v1[i].get("transform") for i in (rg.get("a"), rg.get("b"), rg.get("item")) if i], "t2")
    out = jd / "graphics" / f"tr_{u['id']}_{kind}_{key}.mp4"
    info = {}
    if not out.exists():
        if kind in BLENDS:
            render_blend(v1[rg["a"]], v1[rg["b"]], kind, N, W, H, F, out)
        elif kind == "whip":
            render_whip(v1[rg["a"]], v1[rg["b"]], rg.get("direction", "left"), N, W, H, F, out)
        elif kind == "zoom":
            render_zoom(v1[rg["a"]], v1[rg["b"]], N, W, H, F, out)
        elif kind == "ramp":
            info = render_ramp(v1[rg["item"]], W, H, F, out)
        else:
            raise RuntimeError(f"unknown transition kind {kind}")
    return {"media": out.as_posix(), "src_in": 0, "src_out": N, **({"ramp": info} if info else {})}


# ------------------------------------------------------------------ test

def psnr(a, b) -> float:
    import numpy as np
    m = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    return 99.0 if m < 1e-6 else 10 * math.log10(255 ** 2 / m)


def cmd_test(jd: Path, v: int) -> int:
    import cv2
    import numpy as np
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    F, W, H = int(parse_rate(plan["fps"])), plan["width"], plan["height"]
    v1 = {x["id"]: x for x in plan["tracks"]["V1"]}
    rows, report, ok = [], [], True
    ins = [u for tk, its in plan["tracks"].items() if tk != "V1" for u in its if u.get("kind") == "transition"]
    for u in sorted(ins, key=lambda x: x["rec_in"]):
        rg = u["regen"]
        N = u["rec_out"] - u["rec_in"]
        r = {"id": u["id"], "kind": rg["kind"], "rec": [u["rec_in"], u["rec_out"]]}
        if rg["kind"] == "dissolve":
            r["real"] = "Resolve cross dissolve via FCPXML (checked by build readback)"
            report.append(r)
            continue
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", u["media"], "-vf", "format=rgb24", "-f", "rawvideo", "-"],
                             capture_output=True).stdout
        n = len(raw) // (W * H * 3)
        fr = np.frombuffer(raw[: n * W * H * 3], np.uint8).reshape(n, H, W, 3)
        r["frames"] = n
        r["frames_ok"] = n == N
        if rg["kind"] == "ramp":
            it = v1[rg["item"]]
            r["planned"] = [it["rec_in"], it["rec_out"]]
            r["boundary_ok"] = u["rec_in"] == it["rec_in"] and u["rec_out"] == it["rec_out"]
            first_v1 = decode_frames(it, it["src_in"], it["src_in"] + 1, W, H, F)[0]
            r["first_frame_psnr_vs_v1"] = round(psnr(fr[0], first_v1), 1)
            r["continuity_ok"] = r["first_frame_psnr_vs_v1"] > 28
            before = decode_frames(it, it["src_in"], it["src_in"] + 1, W, H, F)[0]
            after = decode_frames(it, it["src_out"] - 1, it["src_out"], W, H, F)[0]
        else:
            A, B = v1[rg["a"]], v1[rg["b"]]
            c = B["rec_in"]
            r["cut"] = c
            r["boundary_ok"] = u["rec_in"] == c - N // 2 and u["rec_out"] == c - N // 2 + N and A["rec_out"] == c
            h, a0, b0 = ranges(A, B, N)
            before = decode_frames(A, a0 - 1, a0, W, H, F)[0]       # timeline frame rec_in - 1 (pure A)
            after = decode_frames(B, b0 + N, b0 + N + 1, W, H, F)[0]   # timeline frame rec_out (pure B)
            expect_first = decode_frames(A, a0, a0 + 1, W, H, F)[0]
            expect_last = decode_frames(B, b0 + N - 1, b0 + N, W, H, F)[0]
            r["first_frame_psnr_vs_A"] = round(psnr(fr[0], expect_first), 1)
            r["last_frame_psnr_vs_B"] = round(psnr(fr[-1], expect_last), 1)
            # every kind starts on A's frame a0 and ends on B's frame b0+N-1: check that they match best at offset 0
            # (absolute dB depends on texture/encoding; a 25 dB floor rules out a wrong shot)
            fa = {o: psnr(fr[0], decode_frames(A, a0 + o, a0 + o + 1, W, H, F)[0]) for o in (-2, -1, 0, 1, 2)}
            fb = {o: psnr(fr[-1], decode_frames(B, b0 + N - 1 + o, b0 + N + o, W, H, F)[0]) for o in (-2, -1, 0, 1, 2)
                  if b0 + N + o <= B["media_frames"]}
            r["first_best_offset"], r["last_best_offset"] = max(fa, key=fa.get), max(fb, key=fb.get)
            near = lambda sc: max(sc, key=sc.get) == 0 or sc[0] > 35  # static content: +-1 frame indistinguishable
            r["continuity_ok"] = near(fa) and near(fb) and fa[0] > 25 and fb[0] > 25
        ok &= bool(r["frames_ok"] and r["boundary_ok"] and r["continuity_ok"])
        report.append(r)
        # contact sheet row: before | insert frames | after, each 108x192 with a label
        idx = list(range(n)) if n <= 12 else [round(i * (n - 1) / 11) for i in range(12)]   # long inserts: 12 samples
        tiles = [before] + [fr[i] for i in idx] + [after]
        labels = ["A-1"] + [str(u["rec_in"] + i) for i in idx] + ["B+0"]
        small = []
        for k, t in enumerate(tiles):
            s = cv2.resize(t[..., ::-1], (108, 192), interpolation=cv2.INTER_AREA)
            lab = labels[k]
            cv2.putText(s, lab, (3, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (255, 255, 255), 1)
            small.append(s)
        head = np.zeros((192, 120, 3), np.uint8)
        cv2.putText(head, rg["kind"], (4, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        cv2.putText(head, f"{u['rec_in']}-{u['rec_out']}", (4, 115), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 200, 200), 1)
        rows.append(np.hstack([head] + small))
    if rows:
        Wm = max(r.shape[1] for r in rows)
        rows = [np.hstack([r, np.zeros((192, Wm - r.shape[1], 3), np.uint8)]) for r in rows]
        sheet = np.vstack([np.vstack([r, np.zeros((4, Wm, 3), np.uint8)]) for r in rows])
        cv2.imwrite(str(jd / "qa" / f"transitions_v{v}.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    save_json(jd / "qa" / f"transitions_v{v}.json", {"ok": ok, "inserts": report})
    for r in report:
        print(json.dumps(r))
    print(json.dumps({"ok": ok, "sheet": (jd / "qa" / f"transitions_v{v}.jpg").as_posix()}))
    return 0 if ok else 1


def lut_vf(plan: dict) -> str:
    lut = plan.get("lut")
    return f",lut3d=file='{Path(lut).as_posix().replace(':', chr(92) + ':')}'" if lut else ""


def frames_of(path: str, a: int, b: int, W: int, H: int, extra: str = ""):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS{extra},format=rgb24",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (W * H * 3)
    return np.frombuffer(raw[: n * W * H * 3], np.uint8).reshape(n, H, W, 3)


def cmd_render_check(jd: Path, v: int) -> int:
    """Final render vs plan: each insert must sit at offset 0 on the planned frames; the frames just outside it must be
    the graded V1 frames; a real dissolve must show blended frames between A and B."""
    import numpy as np
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    job = load_json(jd / "job.json")
    F, W, H = int(parse_rate(plan["fps"])), plan["width"], plan["height"]
    render = str(jd / "outputs" / f"{job['job']}_v{v}.mp4")
    v1 = {x["id"]: x for x in plan["tracks"]["V1"]}
    grade = lut_vf(plan)
    rows, ok = [], True
    ins = sorted([u for tk, its in plan["tracks"].items() if tk != "V1" for u in its if u.get("kind") == "transition"], key=lambda x: x["rec_in"])
    for u in ins:
        N = u["rec_out"] - u["rec_in"]
        exp = frames_of(u["media"], 0, N, W, H, grade)
        got = frames_of(render, u["rec_in"] - 2, u["rec_out"] + 2, W, H)
        scores = {}
        for off in range(-2, 3):
            seg = got[2 + off: 2 + off + N]
            if len(seg) == N:
                scores[off] = float(np.mean([psnr(x, y) for x, y in zip(seg, exp)]))
        best = max(scores, key=scores.get)
        r = {"id": u["id"], "kind": u["regen"]["kind"], "rec": [u["rec_in"], u["rec_out"]], "best_offset": best,
             "psnr_at_0": round(scores.get(0, 0), 1)}
        margin = scores[0] - max(v for o, v in scores.items() if o != 0)
        r["margin_db"] = round(margin, 1)
        r["ok"] = best == 0 and scores[0] > 25 and (margin > 0.5 or scores[0] > 35)
        ok &= r["ok"]
        rows.append(r)
    for d in plan.get("v1_transitions", []):
        A, B = v1[d["a"]], v1[d["b"]]
        h = d["cut"] - d["rec_in"]
        got = frames_of(render, d["rec_in"] - 1, d["rec_out"] + 1, W, H)
        a_prev = frames_of(A["media"], A["src_out"] - h - 1, A["src_out"] - h, W, H, "," + framing(*probe_wh(A["media"]), W, H, A.get("transform")) + grade)[0]
        b_next = frames_of(B["media"], B["src_in"] - h + d["frames"], B["src_in"] - h + d["frames"] + 1, W, H,
                           "," + framing(*probe_wh(B["media"]), W, H, B.get("transform")) + grade)[0]
        mid = len(got) // 2
        a_mid = frames_of(A["media"], A["src_out"] - h + mid - 1, A["src_out"] - h + mid, W, H,
                          "," + framing(*probe_wh(A["media"]), W, H, A.get("transform")) + grade)[0]
        b_mid = frames_of(B["media"], B["src_in"] - h + mid - 1, B["src_in"] - h + mid, W, H,
                          "," + framing(*probe_wh(B["media"]), W, H, B.get("transform")) + grade)[0]
        blend = ((a_mid.astype(np.float32) + b_mid.astype(np.float32)) / 2).astype(np.uint8)
        r = {"id": f"dissolve {d['a']}->{d['b']}", "kind": "dissolve (real)", "rec": [d["rec_in"], d["rec_out"]],
             "before_vs_A": round(psnr(got[0], a_prev), 1), "after_vs_B": round(psnr(got[-1], b_next), 1),
             "mid_vs_blend": round(psnr(got[mid], blend), 1), "mid_vs_A": round(psnr(got[mid], a_mid), 1),
             "mid_vs_B": round(psnr(got[mid], b_mid), 1)}
        # boundaries: the pure A/B frame must align best at offset 0 (clear margin over +-1..2 frames); absolute dB
        # depends on texture and the delivery bitrate. Middle: a real dissolve matches the A/B blend better than either.
        def align(frame, it, src):
            fb = "," + framing(*probe_wh(it["media"]), W, H, it.get("transform")) + grade
            sc = {o: psnr(frame, frames_of(it["media"], src + o, src + o + 1, W, H, fb)[0]) for o in (-2, -1, 0, 1, 2)}
            return max(sc, key=sc.get), sc[0] - max(v for o, v in sc.items() if o != 0)
        ba, ma = align(got[0], A, A["src_out"] - h - 1)
        bb, mb = align(got[-1], B, B["src_in"] - h + d["frames"])
        r.update({"before_offset": ba, "before_margin_db": round(ma, 1), "after_offset": bb, "after_margin_db": round(mb, 1)})
        # static/smooth shots cannot discriminate +-1 frame: then a near-identical match (>35 dB) is enough
        r["ok"] = (ba == 0 and (ma > 3 or r["before_vs_A"] > 35) and bb == 0 and (mb > 3 or r["after_vs_B"] > 35)
                   and r["mid_vs_blend"] > max(r["mid_vs_A"], r["mid_vs_B"]))
        ok &= r["ok"]
        rows.append(r)
    # contact sheet of the final render around every transition: rec_in-1 .. rec_out (long ones sampled to 12)
    import cv2
    wins = [(u["rec_in"], u["rec_out"], u["regen"]["kind"]) for u in ins] + [(d["rec_in"], d["rec_out"], "dissolve") for d in plan.get("v1_transitions", [])]
    lines = []
    for a, b, kind in sorted(wins):
        fr = frames_of(render, a - 1, b + 1, W, H)
        idx = list(range(len(fr))) if len(fr) <= 14 else [round(i * (len(fr) - 1) / 13) for i in range(14)]
        tiles = []
        for i in idx:
            t = cv2.resize(fr[i][..., ::-1], (108, 192), interpolation=cv2.INTER_AREA)
            cv2.putText(t, str(a - 1 + i), (3, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (255, 255, 255), 1)
            tiles.append(t)
        head = np.zeros((192, 120, 3), np.uint8)
        cv2.putText(head, kind, (4, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
        cv2.putText(head, f"{a}-{b}", (4, 115), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 200, 200), 1)
        lines.append(np.hstack([head] + tiles))
    if lines:
        Wm = max(x.shape[1] for x in lines)
        lines = [np.hstack([x, np.zeros((192, Wm - x.shape[1], 3), np.uint8)]) for x in lines]
        cv2.imwrite(str(jd / "qa" / f"transitions_render_v{v}.jpg"), np.vstack([np.vstack([x, np.zeros((4, Wm, 3), np.uint8)]) for x in lines]),
                    [cv2.IMWRITE_JPEG_QUALITY, 85])
    save_json(jd / "qa" / f"transitions_render_v{v}.json", {"ok": ok, "checks": rows})
    for r in rows:
        print(json.dumps(r))
    print(json.dumps({"ok": ok}))
    return 0 if ok else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("test")
    t.add_argument("job")
    t.add_argument("--version", type=int)
    t.add_argument("--render", action="store_true", help="check the final render against the plan instead")
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    v = a.version or latest(jd / "plan", "montage", ".json")
    sys.exit(cmd_render_check(jd, v) if a.render else cmd_test(jd, v))


if __name__ == "__main__":
    main()
