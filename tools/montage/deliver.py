"""M9: deliverables: cover, caption draft, no-music version, report.

  cover <job> [--version N]      cover_vN.jpg (1080x1920) from the best hero frame of the render, with the
                                 hook as title text when the style uses text; key content kept inside the
                                 centre 3:4 (profile-grid crop).
  caption-draft <job>            outputs/caption_draft.txt: facts for the caption (places, subjects, music
                                 credit, section start, hashtag candidates). The model writes caption.txt
                                 in the user's voice from it.
  report <job> [--version N]     outputs/report_vN.md (paths, song section, length, cuts, avg shot length,
                                 simplifications, Resolve names, playback-fps reminder).
  needs-nomusic <job>            exit 0 if a no-music version is required (ig-sound, or a commercial track).
  nomusic <job> [--version N]    <job>_vN_nomusic.mp4: the Resolve-rendered video (stream copy) + an offline mix of every
                                 non-music audio item with the same baked levels (Resolve ignores a disabled audio
                                 track when rendering on free 21.0.4).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import LIBRARY, ensure_venv, job_path, latest, load_job, load_json, parse_rate  # noqa: E402


def music_tags(src: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", src], capture_output=True, text=True)
    try:
        t = json.loads(r.stdout).get("format", {}).get("tags", {})
    except json.JSONDecodeError:
        t = {}
    return {k.lower(): v for k, v in t.items()}


def is_commercial(src: str) -> bool:
    p = Path(src)
    lic = [p.with_suffix(".license"), p.with_suffix(".txt"), p.parent / "LICENSE.txt"]
    if str(p.resolve()).lower().startswith(str((LIBRARY / "music").resolve()).lower()) and any(x.exists() for x in lic):
        return False
    t = music_tags(src)
    return bool(t.get("artist") and t.get("title")) or not str(p.resolve()).lower().startswith(str(LIBRARY.resolve()).lower())


def cmd_cover(jd: Path, v: int) -> None:
    import cv2
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    F = float(parse_rate(plan["fps"]))
    cat = {s["id"]: s for s in load_json(jd / "catalog.json")["shots"]}
    v1 = plan["tracks"]["V1"]
    best = max(v1, key=lambda it: ((cat.get(it["shot"], {}).get("tags") or {}).get("hero") or 0, -it["rec_in"]))
    t = (best["rec_in"] + best["rec_out"]) / 2 / F
    render = jd / "outputs" / f"{job['job']}_v{v}.mp4"
    out = jd / "outputs" / f"cover_v{v}.jpg"
    # frame from the V1 working file (no text/flash on it), then title on top
    frame = jd / "qa" / "_cover_base.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{(best['src_in'] + (best['src_out'] - best['src_in']) / 2) / F:.3f}",
                    "-i", best["media"], "-frames:v", "1", "-vf",
                    f"scale={plan['width']}:{plan['height']}:force_original_aspect_ratio=increase,crop={plan['width']}:{plan['height']}",
                    str(frame)], check=True)
    hook = next((x["text"] for x in plan["texts"] if x["role"] == "hook"), None)
    if hook and load_json(jd / "reference" / "style.json")["text"].get("approach") != "none":
        ov = jd / "qa" / "_cover_text.mov"
        subprocess.run([sys.executable, str(Path(__file__).with_name("text_render.py")), "--preset", "slam", "--text", hook, "--dur", "1.2",
                        "--w", str(plan["width"]), "--h", str(plan["height"]), "--fps", str(plan["fps"]), "-o", str(ov), "--set", "y=50"],
                       check=True, capture_output=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(frame), "-ss", "1.0", "-i", str(ov), "-filter_complex",
                        "[0:v][1:v]overlay=format=auto", "-frames:v", "1", "-q:v", "2", str(out)], check=True)
    else:
        img = cv2.imread(str(frame))
        cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    frame.unlink(missing_ok=True)
    print(json.dumps({"cover": out.as_posix(), "from": best["id"], "t": round(t, 2), "title": hook}))


def cmd_caption(jd: Path) -> None:
    job = load_job(jd)
    cat = load_json(jd / "catalog.json")["shots"]
    music = load_json(jd / "music" / "music.json")
    places = sorted({(s.get("tags") or {}).get("place") for s in cat if (s.get("tags") or {}).get("place")})
    subjects = [(s.get("tags") or {}).get("subject") for s in cat if s.get("tags")][:12]
    gps = sorted({s["gps"] for s in cat if s.get("gps")})[:3]
    mt = music_tags(music["source"]) if music.get("source") else {}
    credit = f"{mt.get('artist', 'unknown artist')} - {mt.get('title', Path(music.get('source', 'music')).stem)}"
    lines = [f"brief: {job['inputs'].get('brief') or ''}", f"hook: {next(iter([job['inputs'].get('content')]), '')}",
             f"places: {', '.join(places) or 'none tagged'}", f"gps: {', '.join(gps) or 'none'}",
             f"subjects: {'; '.join(x for x in subjects if x)}", f"music credit: {credit}",
             f"song section start (for adding the licensed track in Instagram): {int(music['section']['start'] // 60)}:{music['section']['start'] % 60:05.2f}",
             "write outputs/caption.txt: 1-3 lines in the user's voice, 5-10 relevant hashtags, 'Location:' suggestion, "
             "'Music:' credit, and (if a _nomusic.mp4 exists) 'Add the song at <start> in Instagram'."]
    p = jd / "outputs" / "caption_draft.txt"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(p.as_posix())


def cmd_nomusic(jd: Path, v: int) -> None:
    from mcommon import audio_chain
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    F = float(parse_rate(plan["fps"]))
    D = plan["duration_frames"]
    src = jd / "outputs" / f"{job['job']}_v{v}.mp4"
    out = jd / "outputs" / f"{job['job']}_v{v}_nomusic.mp4"
    args, chains, k = [], [], 0
    for tk, items in plan["audio"].items():
        for it in items:
            if it["kind"] == "music":
                continue
            L = (it["rec_out"] - it["rec_in"]) / F
            ms = int(round(it["rec_in"] / F * 1000))
            args += ["-i", it["media"]]
            chains.append(f"[{k + 1}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{L:.4f},asetpts=PTS-STARTPTS,"
                          f"{audio_chain(it)},aformat=sample_rates=48000,adelay={ms}|{ms}[a{k}]")
            k += 1
    if k:
        fc = ";".join(chains) + ";" + "".join(f"[a{i}]" for i in range(k)) + \
            f"amix=inputs={k}:normalize=0:duration=longest,apad=whole_dur={D / F:.4f},atrim=0:{D / F:.4f}[m]"
        extra, amap = [], ["-filter_complex", fc, "-map", "0:v", "-map", "[m]"]
    else:
        extra = ["-f", "lavfi", "-t", f"{D / F:.4f}", "-i", "anullsrc=r=48000:cl=stereo"]
        amap = ["-map", "0:v", "-map", "1:a"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), *args, *extra, *amap, "-c:v", "copy", "-c:a", "aac",
                    "-b:a", "320k", "-ar", "48000", "-shortest", str(out)], check=True)
    print(json.dumps({"nomusic": out.as_posix(), "items": k}))


def cmd_report(jd: Path, v: int) -> None:
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    F = float(parse_rate(plan["fps"]))
    qa = load_json(jd / "qa" / f"report_v{v}.json") if (jd / "qa" / f"report_v{v}.json").exists() else {}
    build = load_json(jd / "resolve" / f"build_v{v}.json") if (jd / "resolve" / f"build_v{v}.json").exists() else {}
    v1 = plan["tracks"]["V1"]
    outs = sorted(p.name for p in (jd / "outputs").glob(f"*v{v}*"))
    pb = (build.get("settings") or {}).get("timelinePlaybackFrameRate", {})
    lines = [f"# {job['job']} - montage v{v}", "",
             f"- Files: {', '.join(outs)} (in {(jd / 'outputs').as_posix()})",
             f"- Song section: {plan['music_section']['start']:.2f}-{plan['music_section']['end']:.2f} s ({plan['music_section']['why']})",
             f"- Length {plan['duration_frames'] / F:.1f} s, {len(v1) - 1} cuts, average shot {plan['duration_frames'] / F / len(v1):.2f} s",
             f"- Loudness: {qa.get('loudness', {}).get('integrated')} LUFS, TP {qa.get('loudness', {}).get('true_peak')} dBTP; "
             f"cut sync max offset {qa.get('sync', {}).get('max_abs_offset')} frame(s)",
             "- Simplified: " + ("; ".join(f"{d['what']} ({d['why']})" for d in plan.get("degraded", [])) or "nothing"),
             f"- Resolve: project `{job['job']}`, timeline `{build.get('timeline')}`"]
    if not pb.get("ok"):
        lines.append(f"- Reminder: set Project Settings > Master Settings > **Playback frame rate** to {plan['fps']} before previewing in Resolve.")
    if qa.get("problems"):
        lines.append("- Still imperfect: " + "; ".join(qa["problems"]))
    p = jd / "outputs" / f"report_v{v}.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("cover", "caption-draft", "report", "needs-nomusic", "nomusic"):
        s = sub.add_parser(c)
        s.add_argument("job")
        s.add_argument("--version", type=int)
    a = ap.parse_args()
    ensure_venv()
    jd = job_path(a.job)
    v = a.version or latest(jd / "plan", "montage", ".json")
    if a.cmd == "cover":
        cmd_cover(jd, v)
    elif a.cmd == "caption-draft":
        cmd_caption(jd)
    elif a.cmd == "report":
        cmd_report(jd, v)
    elif a.cmd == "nomusic":
        cmd_nomusic(jd, v)
    else:
        job = load_job(jd)
        src = load_json(jd / "music" / "music.json").get("source")
        need = bool(job["options"].get("ig_sound")) or (bool(src) and is_commercial(src))
        print(json.dumps({"nomusic": need}))
        sys.exit(0 if need else 1)


if __name__ == "__main__":
    main()
