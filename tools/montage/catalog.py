"""M2: catalog footage (cached per file in ~/.cache/video-editor/catalog/<fast hash>/).

  analyze <job>             shots (PySceneDetect) + OpenCV numbers + SigLIP embeddings + contact
                            sheets of shots that still need vision tags -> catalog/sheets/*.jpg,
                            catalog/tags_needed.json. Exit 10 if tags are needed.
  tags <job> --file F       merge vision tags {shot_id: {...}} into the cache (never re-tag a clip)
  build <job>               write catalog.json (compact: numbers + tags) for planning
  search <job> "text" [-k 8]   text -> shots by SigLIP similarity

Numbers per shot: sharpness (Laplacian var), clipped highs/lows, brightness, mean colour,
dominant colours, camera motion (static/pan/tilt/push/walk/shake + content direction, shake
score) from Farneback flow, subject centroid from spectral-residual saliency (for reframing).
Shots failing the numbers (too short, blurry, very dark, shaky) are rejected before tagging.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import CATALOG, ensure_venv, job_path, load_job, load_json, save_job, save_json  # noqa: E402

AN_VER = 7           # bump to invalidate cached numbers
FPS_A = 4            # analysis frame rate
LONG = 320           # analysis frame long side
MAX_TAG = 150        # vision-tag at most this many shots per job (diversity-sampled)
TAG_KEYS = ["subject", "place", "size", "tod", "light", "mood", "colors", "hero", "best", "flags", "subject_x"]


def decode(path: str, hdr: bool, long_side: int = LONG, fps: float = FPS_A, still: bool = False):
    import numpy as np
    pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation",
                         "-of", "json", path], capture_output=True, text=True)
    st = json.loads(pr.stdout)["streams"][0]
    w, h = st["width"], st["height"]
    rot = 0
    for sd in st.get("side_data_list", []) or []:
        rot = int(float(sd.get("rotation", 0)))
    if abs(rot) % 180 == 90:
        w, h = h, w
    if w >= h:
        ow, oh = long_side, int(round(long_side * h / w / 2) * 2)
    else:
        oh, ow = long_side, int(round(long_side * w / h / 2) * 2)
    tm = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p," if hdr else ""
    vf = f"{tm}{'' if still else f'fps={fps},'}scale={ow}:{oh}:flags=area,format=bgr24"
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vf", vf, "-f", "rawvideo", "-"]
    if still:
        cmd[4:4] = ["-frames:v", "1"]
        cmd = ["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1", "-vf", vf, "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (ow * oh * 3)
    return np.frombuffer(raw[: n * ow * oh * 3], np.uint8).reshape(n, oh, ow, 3), (ow, oh)


def shots_for(path: str, dur: float) -> list[tuple[float, float]]:
    import os
    if dur < float(os.environ.get("MONTAGE_SCENE_MIN_S", "3.0")):  # short takes are one shot; skip the full-rate decode
        return [(0.0, dur)]
    from scenedetect import ContentDetector, detect
    try:
        sc = detect(path, ContentDetector(threshold=27.0, min_scene_len=15), show_progress=False)
    except Exception:  # noqa: BLE001
        sc = []
    out = [(s.get_seconds(), e.get_seconds()) for s, e in sc] or [(0.0, dur)]
    return [(round(a, 3), round(min(b, dur), 3)) for a, b in out if b - a > 0.05]


def saliency_centroid(gray):
    import numpy as np
    g = gray.astype(np.float32)
    small = np.array(__import__("cv2").resize(g, (64, int(64 * g.shape[0] / g.shape[1])))) + 1.0
    f = np.fft.fft2(small)
    la = np.log(np.abs(f) + 1e-6)
    sr = la - __import__("cv2").blur(la, (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(sr + 1j * np.angle(f)))) ** 2
    sal = __import__("cv2").GaussianBlur(sal, (9, 9), 2.5)
    sal = np.clip(sal - np.percentile(sal, 70), 0, None)
    s = sal.sum() + 1e-9
    ys, xs = np.mgrid[0:sal.shape[0], 0:sal.shape[1]]
    return float((sal * xs).sum() / s / sal.shape[1]), float((sal * ys).sum() / s / sal.shape[0])


def shot_numbers(frames, fps: float) -> dict:
    import cv2
    import numpy as np
    if len(frames) == 0:
        return {"empty": True}
    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    sharp = float(np.mean([cv2.Laplacian(g, cv2.CV_64F).var() for g in grays]))
    # coarse structure: Laplacian of a 2x-downscaled frame. Blur = coarse structure without fine detail.
    coarse = float(np.mean([cv2.Laplacian(cv2.resize(g, (g.shape[1] // 2, g.shape[0] // 2), interpolation=cv2.INTER_AREA), cv2.CV_64F).var() for g in grays]))
    allpx = np.stack(grays)
    hi = float((allpx > 250).mean())
    lo = float((allpx < 6).mean())
    bright = float(allpx.mean() / 255)
    p99 = float(np.percentile(allpx[:: max(1, len(allpx) // 8)], 99.8))
    mean_bgr = np.stack(frames).reshape(-1, 3).mean(axis=0)
    samp = np.stack(frames[:: max(1, len(frames) // 4)]).reshape(-1, 3)[::37].astype(np.float32)
    k = min(3, len(samp))
    _, lab, cen = cv2.kmeans(samp, k, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0), 2, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(lab.flatten(), minlength=k)
    dom = ["#%02x%02x%02x" % (int(c[2]), int(c[1]), int(c[0])) for c in cen[np.argsort(-counts)]]
    # motion
    vecs, divs = [], []
    small = [cv2.resize(g, (160, int(160 * g.shape[0] / g.shape[1]))) for g in grays]
    H, W = small[0].shape
    ys, xs = np.mgrid[0:H, 0:W]
    rx, ry = (xs - W / 2) / (W / 2), (ys - H / 2) / (H / 2)
    rn = np.sqrt(rx ** 2 + ry ** 2) + 1e-6
    for a_, b_ in zip(small, small[1:]):
        fl = cv2.calcOpticalFlowFarneback(a_, b_, None, 0.5, 3, 15, 3, 5, 1.2, 0)
        gx, gy = cv2.Sobel(a_, cv2.CV_32F, 1, 0), cv2.Sobel(a_, cv2.CV_32F, 0, 1)
        tex = np.hypot(gx, gy) > 20          # measure motion only where there is texture
        if tex.mean() < 0.01:
            tex = np.ones_like(tex)
        vecs.append((float(np.median(fl[..., 0][tex])), float(np.median(fl[..., 1][tex]))))
        divs.append(float(np.mean(((fl[..., 0] * rx + fl[..., 1] * ry) / rn)[tex])))
    mv = {"type": "static", "dir": "none", "speed": 0.0, "shake": 0.0}
    if vecs:
        v = np.array(vecs) * fps / W        # fraction of frame width per second
        mdx, mdy = float(np.median(v[:, 0])), float(np.median(v[:, 1]))
        div = float(np.median(divs)) * fps / W
        jitter = float(np.std(v - np.median(v, axis=0), axis=0).mean()) if len(v) > 2 else 0.0
        speed = float(np.hypot(mdx, mdy))
        shake = jitter
        if abs(div) > 0.04 and abs(div) > speed:
            t, d = "push", ("in" if div > 0 else "out")
        elif speed < 0.03:
            t, d = ("shake" if shake > 0.12 else "static"), "none"
        else:
            d = ("left" if mdx < 0 else "right") if abs(mdx) >= abs(mdy) else ("up" if mdy < 0 else "down")
            t = "walk" if shake > 0.08 else ("pan" if d in ("left", "right") else "tilt")
        mv = {"type": t, "dir": d, "speed": round(speed, 3), "shake": round(shake, 3), "div": round(div, 3)}
    cents = [saliency_centroid(g) for g in grays[:: max(1, len(grays) // 6)]]
    cx = float(np.mean([c[0] for c in cents]))
    cy = float(np.mean([c[1] for c in cents]))
    cstd = float(np.std([c[0] for c in cents]))
    return {"sharp": round(sharp, 1), "coarse": round(coarse, 1), "p99": round(p99, 1), "flat": coarse < 15, "clip_hi": round(hi, 4), "clip_lo": round(lo, 4), "bright": round(bright, 3),
            "mean_rgb": [int(mean_bgr[2]), int(mean_bgr[1]), int(mean_bgr[0])], "dominant": dom, "motion": mv,
            "subject_cx": round(cx, 3), "subject_cy": round(cy, 3), "subject_move": round(cstd, 3)}


class Embedder:
    def __init__(self):
        self.m = None

    def load(self):
        if self.m is None:
            import open_clip
            import torch
            dev = "cuda" if torch.cuda.is_available() else "cpu"
            self.m, _, self.pre = open_clip.create_model_and_transforms("ViT-B-16-SigLIP", pretrained="webli", device=dev)
            self.m.eval()
            self.tok = open_clip.get_tokenizer("ViT-B-16-SigLIP")
            self.dev = dev
        return self

    def images(self, bgr_list):
        import torch
        from PIL import Image
        self.load()
        ims = torch.stack([self.pre(Image.fromarray(b[..., ::-1])) for b in bgr_list]).to(self.dev)
        with torch.no_grad():
            e = self.m.encode_image(ims)
        e = e / e.norm(dim=-1, keepdim=True)
        v = e.mean(0)
        return (v / v.norm()).float().cpu().numpy()

    def text(self, s: str):
        import torch
        self.load()
        with torch.no_grad():
            e = self.m.encode_text(self.tok([s]).to(self.dev))
        return (e / e.norm(dim=-1, keepdim=True))[0].float().cpu().numpy()


def analyze_file(rec: dict, emb: Embedder) -> dict:
    import numpy as np
    cdir = CATALOG / rec["id"]
    meta_p = cdir / "shots.json"
    if meta_p.exists():
        m = load_json(meta_p)
        if m.get("ver") == AN_VER:
            return m
    cdir.mkdir(parents=True, exist_ok=True)
    hdr = bool(rec.get("hdr"))
    if rec["kind"] == "photo":  # PIL: EXIF orientation applied (ffmpeg ignores it for stills)
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(rec["path"])).convert("RGB")
        sc = LONG / max(im.size)
        im = im.resize((max(2, int(im.width * sc) // 2 * 2), max(2, int(im.height * sc) // 2 * 2)))
        frames, size = np.asarray(im)[None, :, :, ::-1].copy(), im.size
        spans = [(0.0, 8.0)]   # a photo can be held; 8 s nominal (slots are shorter)
        fr_sets = [frames]
    else:
        frames, size = decode(rec["path"], hdr)
        spans = shots_for(rec["path"], rec["duration"])
        fr_sets = [frames[int(a * FPS_A): max(int(a * FPS_A) + 1, int(b * FPS_A))] for a, b in spans]
    shots, embs = [], []
    for k, ((a, b), fr) in enumerate(zip(spans, fr_sets)):
        nums = shot_numbers(fr, FPS_A)
        pick = fr[[int(i) for i in np.linspace(0, len(fr) - 1, min(3, len(fr)))]] if len(fr) else fr
        embs.append(emb.images(list(pick)) if len(pick) else np.zeros(768, np.float32))
        idx = [int(i) for i in np.linspace(0, max(0, len(fr) - 1), min(6, max(1, len(fr))))]
        np.save(cdir / f"thumbs_{k}.npy", np.stack([fr[i] for i in idx]) if len(fr) else np.zeros((1, 8, 8, 3), np.uint8))
        shots.append({"k": k, "t0": a, "t1": b, "dur": round(b - a, 3), **nums})
    np.save(cdir / "emb.npy", np.stack(embs))
    m = {"ver": AN_VER, "file": rec["path"], "name": rec["name"], "size": list(size), "shots": shots}
    save_json(meta_p, m)
    return m


def reject_reason(s: dict, kind: str, med_sharp: float) -> str | None:
    if kind == "video" and s["dur"] < 0.6:
        return "too short"
    if s.get("empty"):
        return "no frames"
    if not s.get("flat") and s.get("coarse", 0) > 30 and s["sharp"] < 0.06 * s["coarse"] and s["sharp"] < 0.15 * med_sharp:
        return "blurry"
    if s["bright"] < 0.04 and s.get("p99", 0) < 60:
        return "very dark"
    if s["motion"]["shake"] > 0.35:
        return "shaky"
    return None


def make_sheets(jd: Path, todo: list[dict], per_sheet: int = 12) -> list[str]:
    import cv2
    import numpy as np
    out = jd / "catalog" / "sheets"
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.jpg"):
        f.unlink()
    TH = 200
    paths = []
    for si in range(0, len(todo), per_sheet):
        rows = []
        for s in todo[si: si + per_sheet]:
            th = np.load(CATALOG / s["file_id"] / f"thumbs_{s['k']}.npy")
            tiles = [cv2.resize(t, (int(TH * t.shape[1] / t.shape[0]), TH)) for t in th]
            label = np.full((TH, 110, 3), 24, np.uint8)
            cv2.putText(label, s["id"], (6, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 2)
            cv2.putText(label, f"{s['dur']:.1f}s", (6, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
            cv2.putText(label, s["motion"]["type"][:6], (6, 88), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
            rows.append(np.hstack([label] + tiles + [np.full((TH, 4, 3), 0, np.uint8)]))
        W = max(r.shape[1] for r in rows)
        rows = [np.hstack([r, np.zeros((TH, W - r.shape[1], 3), np.uint8)]) if r.shape[1] < W else r for r in rows]
        sheet = np.vstack([np.vstack([r, np.zeros((4, W, 3), np.uint8)]) for r in rows])
        p = out / f"sheet_{si // per_sheet + 1:02d}.jpg"
        cv2.imwrite(str(p), sheet, [cv2.IMWRITE_JPEG_QUALITY, 82])
        paths.append(p.as_posix())
    return paths


def all_shots(jd: Path) -> list[dict]:
    foot = load_json(jd / "footage.json")
    out = []
    for fi, rec in enumerate(foot["files"]):
        if "error" in rec:
            continue
        m = load_json(CATALOG / rec["id"] / "shots.json")
        tags = load_json(CATALOG / rec["id"] / "tags.json") if (CATALOG / rec["id"] / "tags.json").exists() else {}
        for s in m["shots"]:
            sid = f"c{fi + 1:02d}s{s['k'] + 1}"
            out.append({"id": sid, "file_id": rec["id"], "file": rec["path"], "name": rec["name"], "kind": rec["kind"],
                        "orientation": rec.get("orientation"), "fps": rec.get("fps"), "hfr": rec.get("hfr"), "hdr": rec.get("hdr"),
                        "vfr": rec.get("vfr"), "created": rec.get("creation_time"), "gps": rec.get("gps"),
                        "src_w": rec.get("disp_w"), "src_h": rec.get("disp_h"), **s, "tags": tags.get(str(s["k"]))})
    return out


def cmd_analyze(jd: Path) -> int:
    import numpy as np
    foot = load_json(jd / "footage.json")
    emb = Embedder()
    for rec in foot["files"]:
        if "error" not in rec:
            analyze_file(rec, emb)
    shots = all_shots(jd)
    med = float(np.median([s["sharp"] for s in shots if not s.get("empty")] or [1]))
    for s in shots:
        s["reject"] = reject_reason(s, s["kind"], med)
    todo = [s for s in shots if not s["reject"] and not s["tags"]]
    if len(todo) > MAX_TAG:
        # diversity sampling on embeddings, weighted by sharpness
        E = {s["file_id"]: np.load(CATALOG / s["file_id"] / "emb.npy") for s in todo}
        V = np.stack([E[s["file_id"]][s["k"]] for s in todo])
        q = np.array([np.log1p(s["sharp"]) for s in todo])
        chosen = [int(np.argmax(q))]
        dmin = 1 - V @ V[chosen[0]]
        while len(chosen) < MAX_TAG:
            i = int(np.argmax(dmin * (0.5 + q / q.max())))
            chosen.append(i)
            dmin = np.minimum(dmin, 1 - V @ V[i])
        keep = set(chosen)
        for i, s in enumerate(todo):
            if i not in keep:
                s["reject"] = "not sampled (diversity cap)"
        todo = [todo[i] for i in sorted(keep)]
    rej = [s for s in shots if s["reject"]]
    save_json(jd / "catalog" / "numbers.json", {"shots": shots})
    if todo:
        sheets = make_sheets(jd, todo)
        save_json(jd / "catalog" / "tags_needed.json", {"shots": [s["id"] for s in todo], "sheets": sheets,
                                                         "write_to": (jd / "catalog" / "tags_new.json").as_posix(),
                                                         "keys": TAG_KEYS})
        print(json.dumps({"shots": len(shots), "rejected": len(rej), "need_tags": len(todo), "sheets": sheets}))
        return 10
    cmd_build(jd)
    print(json.dumps({"shots": len(shots), "rejected": len(rej), "need_tags": 0}))
    return 0


def cmd_tags(jd: Path, file: Path) -> None:
    new = load_json(file)
    shots = {s["id"]: s for s in all_shots(jd)}
    by_file: dict[str, dict] = {}
    for sid, t in new.items():
        if sid not in shots:
            raise SystemExit(f"unknown shot id {sid}")
        s = shots[sid]
        by_file.setdefault(s["file_id"], {})[str(s["k"])] = {k: t.get(k) for k in TAG_KEYS if k in t}
    for fid, tags in by_file.items():
        p = CATALOG / fid / "tags.json"
        cur = load_json(p) if p.exists() else {}
        cur.update(tags)
        save_json(p, cur)
    print(f"merged tags for {len(new)} shots into the catalog cache")


def cmd_build(jd: Path) -> None:
    nums = {s["id"]: s for s in load_json(jd / "catalog" / "numbers.json")["shots"]}
    out = []
    for s in all_shots(jd):
        s["reject"] = nums.get(s["id"], {}).get("reject")
        keep = {k: s[k] for k in ("id", "file", "name", "kind", "orientation", "src_w", "src_h", "fps", "hfr", "hdr", "created", "gps", "t0", "t1", "dur",
                                  "sharp", "flat", "bright", "dominant", "motion", "subject_cx", "subject_cy", "subject_move", "tags", "reject")
                if k in s}
        out.append(keep)
    save_json(jd / "catalog.json", {"shots": out})
    job = load_job(jd)
    job["stage"] = "M2"
    save_job(jd, job)
    usable = [s for s in out if not s["reject"]]
    print(f"catalog.json: {len(out)} shots, {len(usable)} usable, {sum(1 for s in usable if s['tags'])} tagged")


def cmd_search(jd: Path, text: str, k: int) -> None:
    import numpy as np
    emb = Embedder()
    q = emb.text(text)
    rows = []
    for s in all_shots(jd):
        e = np.load(CATALOG / s["file_id"] / "emb.npy")[s["k"]]
        rows.append((float(e @ q), s["id"], s["name"]))
    for sc, sid, nm in sorted(rows, reverse=True)[:k]:
        print(f"{sid}\t{sc:.3f}\t{nm}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("analyze", "build"):
        sub.add_parser(c).add_argument("job")
    t = sub.add_parser("tags")
    t.add_argument("job")
    t.add_argument("--file", required=True)
    s = sub.add_parser("search")
    s.add_argument("job")
    s.add_argument("text")
    s.add_argument("-k", type=int, default=8)
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    if a.cmd == "analyze":
        sys.exit(cmd_analyze(jd))
    if a.cmd == "tags":
        cmd_tags(jd, Path(a.file))
    elif a.cmd == "build":
        cmd_build(jd)
    else:
        cmd_search(jd, a.text, a.k)


if __name__ == "__main__":
    main()
