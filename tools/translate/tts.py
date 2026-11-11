"""Step 4: generate the dubbed voice with ElevenLabs, one clip per speech segment.

- Request stitching: previous_text / next_text = neighbouring segments' TTS text.
- /with-timestamps gives character timings -> per-word timings (for synced captions).
- Leading silence is trimmed (clip starts on the voice), trailing kept to 80 ms.
- Fit: each clip starts at its segment's original start and must end before the next one starts
  (and before the video ends). Overflow is reported; rephrase first. A per-segment "speed"
  (<= 1.12, ElevenLabs voice_settings.speed) is applied only when set in script_en.json or with
  --auto-speed for overflows <= 12 %.
- Cached by request hash in work/tts/cache, so re-runs spend no credits for unchanged lines.

Usage:
  python tools/translate/tts.py [--job <folder>] [--voice JBFqnCBsd6RMkjVDRZzb] [--model eleven_multilingual_v2]
                                [--only s05,s07] [--auto-speed] [--dry-run]
Writes work/tts/<id>.wav (44.1 kHz mono s16) and work/tts/manifest.json; appends credit use to work/tts/credits.json.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import json
import re
import wave
from array import array
from pathlib import Path

from eleven import ElevenError, call, tts_with_timestamps
from tcommon import decide, job_paths, load_json, save_json

SR = 44100
GAP = 0.06  # minimum silence between consecutive clips (s)
SETTINGS = {"stability": 0.5, "similarity_boost": 0.75, "style": 0.0, "use_speaker_boost": True, "speed": 1.0}
MARK = re.compile(r"\{[a-z]\}")


def plain(s: str) -> str:
    return MARK.sub("", s).strip()


def tts_text(seg: dict) -> str:
    return plain(seg.get("tts") or seg["en"])


def words_from_alignment(al: dict, offset: float) -> list[dict]:
    chars = al.get("characters") or []
    st = al.get("character_start_times_seconds") or []
    en = al.get("character_end_times_seconds") or []
    out, cur = [], None
    for c, s, e in zip(chars, st, en):
        if c.isspace():
            if cur:
                out.append(cur)
                cur = None
            continue
        if cur is None:
            cur = {"w": "", "s": s, "e": e}
        cur["w"] += c
        cur["e"] = e
    if cur:
        out.append(cur)
    for w in out:
        w["s"] = round(max(0.0, w["s"] - offset), 3)
        w["e"] = round(max(0.0, w["e"] - offset), 3)
    return out


def trim(pcm: array, thr_db: float = -45.0, pre: float = 0.015, post: float = 0.08) -> tuple[array, float]:
    thr = 32768 * 10 ** (thr_db / 20)
    win = int(SR * 0.005)
    n = len(pcm)
    first = next((i for i in range(0, n, win) if max(abs(x) for x in pcm[i:i + win]) > thr), 0)
    last = next((i for i in range(n - win, 0, -win) if max(abs(x) for x in pcm[i:i + win]) > thr), n)
    a = max(0, first - int(pre * SR))
    b = min(n, last + win + int(post * SR))
    return pcm[a:b], a / SR


def decode(audio: bytes, fmt: str) -> bytes:
    """ElevenLabs bytes -> raw s16le mono 44.1 kHz (pcm_* passes through, mp3 is decoded with ffmpeg)."""
    if fmt == f"pcm_{SR}":
        return audio
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(SR), "pipe:1"],
                       input=audio, capture_output=True, check=True)
    return r.stdout


def write_wav(path: Path, pcm: array) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", default=None)
    ap.add_argument("--script", default=None, help="default work/script_en.json")
    ap.add_argument("--voice", default="JBFqnCBsd6RMkjVDRZzb")
    ap.add_argument("--model", default="eleven_multilingual_v2")
    ap.add_argument("--only", default="", help="comma list of segment ids to (re)generate")
    ap.add_argument("--auto-speed", action="store_true")
    ap.add_argument("--format", default="mp3_44100_192", help="ElevenLabs output_format (pcm_44100 needs Pro tier)")
    ap.add_argument("--dry-run", action="store_true", help="print texts and char count only")
    ap.add_argument("--video-dur", type=float, default=None)
    a = ap.parse_args()
    job = job_paths(a.job)
    sc = load_json(a.script or job["work"] / "script_en.json")
    segs = sc["segments"]
    vdur = a.video_dur or load_json(job["work"] / "probe.json")["duration_s"]
    out = job["work"] / "tts"
    cache = out / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    only = set(x for x in a.only.split(",") if x)
    man_path = out / "manifest.json"
    manifest = {m["id"]: m for m in (load_json(man_path)["clips"] if man_path.exists() else [])}
    spent = 0
    texts = [tts_text(s) for s in segs]
    if a.dry_run:
        print(f"{sum(len(t) for t in texts)} chars in {len(texts)} segments")
        return

    for i, s in enumerate(segs):
        if only and s["id"] not in only and s["id"] in manifest:
            continue
        nxt = segs[i + 1]["start"] if i + 1 < len(segs) else vdur - 0.25
        avail = round(nxt - s["start"] - GAP, 3)
        settings = dict(SETTINGS)
        if s.get("speed"):
            settings["speed"] = min(1.12, float(s["speed"]))
        prev_t = " ".join(texts[max(0, i - 2):i]) or None
        next_t = texts[i + 1] if i + 1 < len(segs) else None
        for attempt in range(2):
            key = hashlib.sha256(json.dumps([texts[i], prev_t, next_t, a.model, a.voice, settings, s.get("seed"), a.format],
                                            ensure_ascii=False).encode()).hexdigest()[:16]
            cw, cj = cache / f"{key}.pcm", cache / f"{key}.json"
            if not (cw.exists() and cj.exists()):
                try:
                    audio, al = tts_with_timestamps(job, a.voice, texts[i], a.model, settings, prev_t, next_t,
                                                    output_format=a.format, seed=s.get("seed"))
                except ElevenError as e:
                    if e.status == 401 or "quota" in e.body.lower() or "credit" in e.body.lower() or "invalid_api_key" in e.body:
                        raise SystemExit(f"BLOCKER ElevenLabs: {e}")
                    raise
                cw.write_bytes(decode(audio, a.format))
                save_json(cj, al)
                spent += len(texts[i])
            pcm = array("h")
            pcm.frombytes(cw.read_bytes())
            al = load_json(cj)
            pcm, off = trim(pcm)
            dur = round(len(pcm) / SR, 3)
            over = dur - avail
            if over > 0 and a.auto_speed and attempt == 0 and settings["speed"] < 1.12:
                need = (dur / avail) * settings["speed"] * 1.02
                if need <= 1.12:
                    settings["speed"] = round(need, 3)
                    decide(job, f"tts {s['id']}: {dur:.2f}s > slot {avail:.2f}s after rephrase; speed {settings['speed']}")
                    continue
            break
        write_wav(out / f"{s['id']}.wav", pcm)
        words = words_from_alignment(al, off)
        manifest[s["id"]] = {"id": s["id"], "start": s["start"], "dur": dur, "avail": avail,
                             "end": round(s["start"] + dur, 3), "over": round(max(0.0, dur - avail), 3),
                             "speed": settings["speed"], "text": texts[i], "words": words,
                             "file": f"{s['id']}.wav", "chars": len(texts[i]), "key": key}
        flag = "  OVER" if dur > avail else ""
        print(f"{s['id']:4} {dur:5.2f}s / slot {avail:5.2f}s  speed {settings['speed']:.2f}{flag}  {texts[i]}")

    clips = [manifest[s["id"]] for s in segs if s["id"] in manifest]
    save_json(man_path, {"voice": a.voice, "model": a.model, "settings": SETTINGS, "clips": clips})
    cred = out / "credits.json"
    log = load_json(cred) if cred.exists() else {"calls_chars": 0}
    log["calls_chars"] += spent
    try:
        sub = call(job, "GET", "/v1/user/subscription")
        log["account_character_count"] = sub.get("character_count")
        log["account_character_limit"] = sub.get("character_limit")
    except Exception:
        pass
    save_json(cred, log)
    overs = [c for c in clips if c["over"] > 0]
    print(f"chars this run: {spent}; total via this job: {log['calls_chars']}; overflows: {[c['id'] for c in overs]}")


if __name__ == "__main__":
    main()
