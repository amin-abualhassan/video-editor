"""M4: reference video -> style (or a style from the brief + music when there is no reference).

With a reference (job.inputs.reference):
  - cuts: PySceneDetect at full frame rate; cut alignment to the reference's own beats
    (beat_this): share on beat / on downbeat / off-beat, mean frames early(-)/late(+);
    shot length by music energy (low/mid/high).
  - flashes (luma spikes), black frames; colour stats (Lab mean/std) -> reference/lab_stats.json
    (the LUT transfer target in M6).
  - screen-recording hint: large static regions across frames suggest an editing-app UI;
    re-run with --crop x:y:w:h to analyse only the viewer.
  - contact sheets at 4 fps -> reference/sheets/. Exit 11: the model writes
    reference/style.json + style.md from style_auto.json and the sheets (text, layouts,
    transitions, effects, grade, SFX density, hook, ending).
Without a reference: writes style.json + style.md from the brief and music.json. Exit 0.

Usage:
  python tools/montage/reference_analyze.py <job> [--crop x:y:w:h]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import decide, ensure_venv, ffmpeg, job_path, load_job, load_json, save_job, save_json  # noqa: E402

DEFAULT_STYLE = {
    "source": "brief",
    "cuts": {"beats_per_shot": {"intro": 4, "verse": 2, "build": 2, "chorus": 1, "drop": 1, "outro": 4},
             "early_frames_on_hits": 0, "stutter": False},
    "text": {"approach": "minimal", "preset": "word-pop", "y": 42, "color": "#ffffff", "accent": "#ffd400", "behind_subject": False},
    "layouts": {"grid_moments": 1},
    "transitions": {"hard_cut_share": 0.9, "flash_on_section_change": True, "light_leak": False, "whip": False, "dissolve": False},
    "effects": {"grain": 0.25, "vignette": False, "letterbox": False, "punch_in_on_accents": True, "speed_ramp": False},
    "grade": {"look": "neutral-warm", "warmth": 0.15, "contrast": 0.1, "saturation": 0.0},
    "sfx": {"whoosh_on_section_changes": True, "whoosh_per_cut": 0.0, "riser_into_drop": True, "impact_on_drop": True, "ambience": 0.3},
    "hook": "strongest moving hero shot + hook text within 0.3 s",
    "ending": "loop back to the opener",
}


def style_from_brief(job: dict, music: dict) -> dict:
    st = json.loads(json.dumps(DEFAULT_STYLE))
    brief = (job["inputs"].get("brief") or "").lower()
    tempo = float(music.get("tempo") or 120)
    if tempo < 95 or any(w in brief for w in ("calm", "slow", "dreamy", "chill", "cinematic")):
        st["cuts"]["beats_per_shot"] = {"intro": 8, "verse": 4, "build": 4, "chorus": 2, "drop": 2, "outro": 8}
        st["transitions"]["flash_on_section_change"] = False
        st["effects"]["punch_in_on_accents"] = False
    if tempo > 135:  # very fast: 1 shot per 2 beats keeps shots >= ~0.9 s
        st["cuts"]["beats_per_shot"] = {"intro": 4, "verse": 4, "build": 2, "chorus": 2, "drop": 2, "outro": 4}
    if any(w in brief for w in ("energetic", "hype", "party", "punchy")):
        st["cuts"]["early_frames_on_hits"] = 1
        st["cuts"]["stutter"] = True
    if "less text" in brief or "no text" in brief:
        st["text"]["approach"] = "none" if "no text" in brief else "minimal"
    if any(w in brief for w in ("film", "vintage", "grain", "retro")):
        st["effects"]["grain"] = 0.5
    t = job["options"].get("text")
    if t:
        st["text"]["approach"] = t
    return st


def style_md(st: dict) -> str:
    c = st["cuts"]["beats_per_shot"]
    return "\n".join([
        f"- Source: {st['source']}.",
        f"- Cutting: drop/chorus {c['drop']}-{c['chorus']} beat(s) per shot, verses {c['verse']}, intro/outro {c['intro']}; "
        f"{st['cuts']['early_frames_on_hits']} frame(s) early on hits; stutters {'on' if st['cuts']['stutter'] else 'off'}.",
        f"- Text: {st['text']['approach']} ({st['text']['preset']}), behind subject {'yes' if st['text']['behind_subject'] else 'no'}.",
        f"- Transitions: {int(st['transitions']['hard_cut_share'] * 100)}% hard cuts; flash on section changes "
        f"{'yes' if st['transitions']['flash_on_section_change'] else 'no'}.",
        f"- Effects: grain {st['effects']['grain']}, punch-ins on accents {'yes' if st['effects']['punch_in_on_accents'] else 'no'}, "
        f"grids {st['layouts']['grid_moments']}.",
        f"- Grade: {st['grade']['look']} (warmth {st['grade']['warmth']}, contrast {st['grade']['contrast']}).",
        f"- SFX: whooshes on section changes, riser into the drop {'yes' if st['sfx']['riser_into_drop'] else 'no'}, "
        f"impact on the drop {'yes' if st['sfx']['impact_on_drop'] else 'no'}, ambience {st['sfx']['ambience']}.",
        f"- Hook: {st['hook']}. Ending: {st['ending']}.",
    ]) + "\n"


def analyse_reference(jd: Path, ref: str, crop: str | None) -> dict:
    import cv2
    import numpy as np
    rd = jd / "reference"
    rd.mkdir(exist_ok=True)
    src = ref
    if crop:
        x, y, w, h = crop.split(":")
        src = str(rd / "ref_cropped.mp4")
        ffmpeg("-i", ref, "-vf", f"crop={w}:{h}:{x}:{y}", "-c:v", "libx264", "-crf", "16", "-c:a", "copy", src)
    pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=r_frame_rate,width,height:format=duration", "-of", "json", src],
                                   capture_output=True, text=True).stdout)
    fps = eval(pr["streams"][0]["r_frame_rate"])  # noqa: S307 - "30000/1001" style
    dur = float(pr["format"]["duration"])
    from scenedetect import ContentDetector, detect
    scenes = detect(src, ContentDetector(threshold=27.0, min_scene_len=3), show_progress=False)
    cuts = [s.get_seconds() for s, _ in scenes[1:]]
    lens = np.diff([0.0] + cuts + [dur]) if cuts else np.array([dur])
    # the reference's own beats
    wav = rd / "ref_audio.wav"
    ffmpeg("-i", ref, "-vn", "-ac", "2", "-ar", "48000", str(wav), check=False)
    align = {}
    if wav.exists() and wav.stat().st_size > 10000:
        try:
            import torch
            from beat_this.inference import File2Beats
            b, db = File2Beats(checkpoint_path="final0", device="cuda" if torch.cuda.is_available() else "cpu", dbn=False)(str(wav))
            b, db = np.array(b), np.array(db)
            offs, on_beat, on_down = [], 0, 0
            for c in cuts:
                i = int(np.argmin(np.abs(b - c)))
                off = (c - b[i]) * fps
                offs.append(off)
                on_beat += abs(off) <= 1.5
                on_down += bool(len(db)) and float(np.min(np.abs(db - c))) * fps <= 1.5
            ibi = float(np.median(np.diff(b))) if len(b) > 1 else 0.5
            align = {"tempo": round(60 / ibi, 1), "cuts_on_beat": round(on_beat / max(1, len(cuts)), 2),
                     "cuts_on_downbeat": round(on_down / max(1, len(cuts)), 2),
                     "mean_offset_frames": round(float(np.mean(offs)), 2) if offs else 0,
                     "median_beats_per_shot": round(float(np.median(lens)) / ibi, 2)}
        except Exception as e:  # noqa: BLE001
            align = {"error": str(e)[:200]}
    # frames at 4 fps: flashes, colour stats, static-UI hint, contact sheets
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-vf", "fps=4,scale=160:-2,format=bgr24", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    h = int(json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                                       "-of", "json", src], capture_output=True, text=True).stdout)["streams"][0]["height"] * 160 /
            json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width",
                                       "-of", "json", src], capture_output=True, text=True).stdout)["streams"][0]["width"])
    h -= h % 2
    n = len(raw) // (160 * h * 3)
    fr = np.frombuffer(raw[: n * 160 * h * 3], np.uint8).reshape(n, h, 160, 3)
    luma = fr.mean(axis=(1, 2, 3))
    flashes = int(sum(1 for i in range(1, n - 1) if luma[i] - max(luma[i - 1], luma[i + 1]) > 40))
    lab = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2LAB).reshape(-1, 3) for f in fr[:: max(1, n // 40)]]).reshape(-1, 3).astype(np.float32)
    save_json(rd / "lab_stats.json", {"mean": lab.mean(0).tolist(), "std": lab.std(0).tolist()})
    static_frac = float((fr.std(axis=0).mean(axis=2) < 2).mean()) if n > 8 else 0.0
    sd = rd / "sheets"
    sd.mkdir(exist_ok=True)
    for f in sd.glob("*.jpg"):
        f.unlink()
    per = 60
    for k in range(0, n, per):
        tiles = list(fr[k:k + per])
        while len(tiles) % 10:
            tiles.append(np.zeros_like(fr[0]))
        rows = [np.hstack(tiles[r:r + 10]) for r in range(0, len(tiles), 10)]
        cv2.imwrite(str(sd / f"ref_{k // per + 1:02d}.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 80])
    auto = {"duration": round(dur, 2), "fps": round(fps, 3), "cuts": len(cuts), "shot_len_s": {"median": round(float(np.median(lens)), 2),
            "p25": round(float(np.percentile(lens, 25)), 2), "p75": round(float(np.percentile(lens, 75)), 2)},
            "beat_alignment": align, "flashes": flashes, "lab_mean": [round(x, 1) for x in lab.mean(0).tolist()],
            "lab_std": [round(x, 1) for x in lab.std(0).tolist()], "static_ui_fraction": round(static_frac, 3),
            "screen_recording_hint": static_frac > 0.25,
            "sheets": sorted(p.as_posix() for p in sd.glob("*.jpg")), "sheet_layout": "10 frames per row at 4 fps, rows in time order"}
    save_json(rd / "style_auto.json", auto)
    return auto


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    ap.add_argument("--crop")
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    job = load_job(jd)
    rd = jd / "reference"
    rd.mkdir(exist_ok=True)
    music = load_json(jd / "music" / "music.json") if (jd / "music" / "music.json").exists() else {}
    ref = job["inputs"].get("reference")
    if not ref:
        st = style_from_brief(job, music)
        save_json(rd / "style.json", st)
        (rd / "style.md").write_text(style_md(st), encoding="utf-8")
        decide(jd, "M4", f"no reference: style from brief + {music.get('tempo', '?')} BPM music "
                         f"(beats/shot drop {st['cuts']['beats_per_shot']['drop']}, text {st['text']['approach']})")
        job["stage"] = "M4"
        save_job(jd, job)
        print((rd / "style.md").read_text(encoding="utf-8"))
        return
    if (rd / "style.json").exists() and load_json(rd / "style.json").get("source") == "reference":
        print("style.json already written from the reference")
        job["stage"] = "M4"
        save_job(jd, job)
        return
    auto = analyse_reference(jd, ref, a.crop)
    base = style_from_brief(job, music)
    base["source"] = "reference (draft: numbers only; model must complete from sheets)"
    ba = auto.get("beat_alignment", {})
    if ba.get("median_beats_per_shot"):
        bps = max(1, round(ba["median_beats_per_shot"]))
        base["cuts"]["beats_per_shot"].update({"chorus": bps, "drop": bps, "verse": max(bps, 2 * bps)})
    if ba.get("mean_offset_frames", 0) <= -0.5:
        base["cuts"]["early_frames_on_hits"] = 1
    base["transitions"]["flash_on_section_change"] = auto["flashes"] > 0
    save_json(rd / "style_draft.json", base)
    print(json.dumps({k: auto[k] for k in ("cuts", "shot_len_s", "beat_alignment", "flashes", "screen_recording_hint", "sheets")}))
    print(f"NEED_MODEL: look at the sheets, then write {(rd / 'style.json').as_posix()} (start from style_draft.json; "
          f"set source='reference') and style.md (5-10 lines)")
    sys.exit(11)


if __name__ == "__main__":
    main()
