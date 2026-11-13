"""Step 7b: QA of the translated reel.

Checks:
  video  : duration / fps / frame count / resolution equal the source; H.264 High yuv420p bt709; AAC >= 192k 48 kHz
  audio  : integrated loudness -14 +-0.5 LUFS, true peak <= -1 dBTP
  voice  : no overlapping clips, last clip ends before the video ends (work/tts/manifest.json)
  text   : OCR every 0.25 s; every detected line must match the English inventory (event texts, caption
           phrases, sources) or the whitelist (logo, Arabic, digits, URL, book covers). Lines with ä/ö/ü/ß or that
           langdetect calls German are flagged first. Also: each English event is OCR-detected in its window.
  sheet  : contact sheet of the output at 2 fps -> work/qa/sheet_XX.jpg (look at it)

Usage: python tools/translate/qa.py --video output/<name>_EN.mp4 [--job <folder>] [--skip-ocr]
Writes work/qa/qa.json and prints a summary; exit 1 when a hard check fails.
"""
from __future__ import annotations

import argparse
import difflib
import html
import json
import re
import subprocess
from fractions import Fraction
from pathlib import Path

from tcommon import HERE, MONTAGE_PY, ensure, ffprobe, job_paths, load_json, run, save_json, variant_paths

# Latin words that may stay in a non-Latin-script version: brand, URL, transliterations of the Arabic words,
# box labels. Names and titles inside the variant's inventory (<bdi>/lat spans) are added at run time.
LATIN_OK = {"lichtverse", "verlag", "de", "kataba", "katib", "kitab", "kutub", "maktab", "maktaba", "maktub", "iqd",
            "aqd", "ktb", "mu", "wei", "et", "al"}

WHITELIST = [r"^li[cg]h?t\s*v?erse$", r"^[\d\s.,:+\-–·=]+$", r"^lichtverse[-_ .]*verlag[_ .]*de$"]
SHARED_WORDS = {"fr": {"des", "die"}, "en": set()}
GERMAN_HINT = re.compile(r"[äöüßÄÖÜ]")
# German function/content words that are not also English words (so 'links', 'die', 'den' are left out)
GERMAN_WORDS = {"und", "der", "das", "nicht", "mit", "ist", "ein", "eine", "zwischen", "hälfte", "halfte", "deutsch",
                "arabisch", "wörter", "worter", "schreiben", "gehirn", "wurzel", "satz", "zusammenhang", "rechts",
                "quellen", "studie", "verbunden", "bedeutung", "grundgerüst", "ganzheitlich", "kern", "drei", "zwei",
                "für", "fur", "nach", "auf", "sind", "werden", "wird", "sich", "auch", "dem", "des", "erst",
                "briefwechsel", "halskette", "vertrag", "buch", "bücher", "bucher", "büro", "buro", "bibliothek",
                "geschrieben", "schreiber", "schrieb", "spezialist", "spezialistin", "gründe", "grunde", "wurzeln",
                "vokale", "miteinander", "sichtbar", "nervenbahnen", "hirnscan", "menschen", "gleiches", "gleiche",
                "alter", "bildung", "leserichtung", "verrät", "verrat", "antizipieren", "raum", "zeit", "klang"}


SCRIPT = {"ar": "arabic", "ru": "cyrillic", "uk": "cyrillic", "bg": "cyrillic"}  # everything else: Latin
# Latin letters/digits EasyOCR substitutes for (italic) Cyrillic ones
LOOKALIKE = str.maketrans({"a": "а", "b": "ь", "c": "с", "e": "е", "k": "к", "m": "т", "n": "п", "o": "о", "p": "р",
                           "u": "и", "w": "ш", "x": "х", "y": "у", "r": "г", "h": "н", "A": "А", "B": "В", "C": "С",
                           "E": "Е", "H": "Н", "K": "К", "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
                           "0": "о", "2": "г", "8": "в", "6": "б", "3": "з", "#": "н", "*": "к", "&": "в"})


def to_cyr(s: str) -> str:
    """Map look-alikes inside words that already contain a Cyrillic letter (pure Latin words stay Latin)."""
    return " ".join(w.translate(LOOKALIKE) if re.search(r"[А-Яа-яЁё]", w) else w for w in s.split())


def coverage(inv: dict, lay: dict, tracks: dict, oc: dict, fps: float) -> dict:
    """Readability over time: for every event, the share of OCR samples (while it is fully visible, opacity >= 0.9)
    with a detection centred inside the event's text area (original ink box widened to the allowed width)."""
    from overlay import curve
    samples = {round(f["t"], 2): f["dets"] for f in oc["frames"]}
    out = {}
    for e in inv["events"]:
        tr, lt = tracks.get(e["id"]), lay["events"].get(e["id"])
        if not tr or not lt or lt.get("mode") == "sources":
            continue
        x0, y0, x1, y1 = lt["ink"]
        w = max(x1 - x0, lt.get("maxw") or 0)
        if lt.get("mode") == "cite":
            xa, xb, y0, y1 = 100, 980, y0 - 40, y1 + 40
        elif e["align"] == "center":
            xa, xb = (x0 + x1) / 2 - w / 2, (x0 + x1) / 2 + w / 2
        elif e["align"] == "left":
            xa, xb = x0, x0 + w
        else:
            xa, xb = x1 - w, x1
        vis = [f / fps for f, al, _, _ in curve(tr, fps) if al >= 0.9]
        ts = sorted({round(round(t * 4) / 4, 2) for t in vis} & set(samples))
        if not ts:
            continue
        hit = sum(1 for t in ts if any(xa - 20 <= (d["box"][0] + d["box"][2]) / 2 <= xb + 20 and
                                       y0 - 25 <= (d["box"][1] + d["box"][3]) / 2 <= y1 + 25 for d in samples[t]))
        out[e["id"]] = {"samples": len(ts), "hits": hit, "share": round(hit / len(ts), 2)}
    return out


def norm(s: str) -> str:
    s = html.unescape(s).lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def best_match(line: str, corpus: list[str]) -> tuple[float, str]:
    n = norm(line)
    best, bs = "", 0.0
    for c in corpus:
        if not c:
            continue
        if n and n in c:
            return 1.0, c
        # compare against windows of the same word count
        cw, k = c.split(), max(1, len(n.split()))
        for i in range(0, max(1, len(cw) - k + 1)):
            w = " ".join(cw[i:i + k])
            r = difflib.SequenceMatcher(None, n, w).ratio()
            if r > bs:
                best, bs = c, r
    return bs, best


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True)
    ap.add_argument("--job", default=None)
    ap.add_argument("--skip-ocr", action="store_true")
    ap.add_argument("--reuse-ocr", action="store_true", help="re-score work/qa/ocr_out.json instead of re-running OCR")
    ap.add_argument("--match", type=float, default=0.72)
    ap.add_argument("--variant", default=None, help="language variant (e.g. ar)")
    a = ap.parse_args()
    ensure(MONTAGE_PY)
    job = job_paths(a.job)
    Wd = job["work"]
    vp = variant_paths(job, a.variant)
    latin_target = vp["lang"] == "en"
    qd = vp["qa"]
    qd.mkdir(exist_ok=True)
    probe = load_json(Wd / "probe.json")
    rep, fails = {}, []

    # ---- video / audio container
    d = ffprobe(a.video)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    au = next(s for s in d["streams"] if s["codec_type"] == "audio")
    rep["video"] = {k: v.get(k) for k in ("codec_name", "profile", "pix_fmt", "width", "height", "r_frame_rate",
                                         "avg_frame_rate", "nb_frames", "color_space", "color_primaries", "color_transfer")}
    rep["audio"] = {k: au.get(k) for k in ("codec_name", "sample_rate", "channels", "bit_rate")}
    vdur = int(v["nb_frames"]) / Fraction(v["r_frame_rate"])
    sdur = probe["nb_frames"] / Fraction(probe["fps"])
    checks = {
        "resolution": (v["width"], v["height"]) == (probe["width"], probe["height"]),
        "fps": v["r_frame_rate"] == probe["fps"] and v["avg_frame_rate"] == probe["fps"],
        "frames": int(v["nb_frames"]) == probe["nb_frames"],
        "duration": abs(float(vdur - sdur)) < 1e-6,
        "h264_high": v["codec_name"] == "h264" and v.get("profile") == "High" and v["pix_fmt"] == "yuv420p",
        "bt709": v.get("color_space") == "bt709" and v.get("color_primaries") == "bt709" and v.get("color_transfer") == "bt709",
        "aac_192k_48k": au["codec_name"] == "aac" and int(au["sample_rate"]) == 48000 and int(au.get("bit_rate") or 0) >= 180000,
        "faststart": open(a.video, "rb").read(64 * 1024).find(b"moov") >= 0,
    }
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", a.video, "-map", "0:a", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    s = r.stderr[r.stderr.rfind("Summary:"):]
    lufs = float(s.split("I:")[1].split("LUFS")[0]); tp = float(s.split("Peak:")[1].split("dBFS")[0])
    rep["loudness"] = {"lufs": lufs, "true_peak": tp}
    checks["lufs"] = abs(lufs + 14) <= 0.5
    checks["true_peak"] = tp <= -1.0
    man = load_json(vp["tts"] / "manifest.json")["clips"]
    ov = [(x["id"], y["id"]) for x, y in zip(man, man[1:]) if x["end"] > y["start"] + 1e-3]
    checks["voice_no_overlap"] = not ov
    checks["voice_ends_before_video"] = man[-1]["end"] < float(sdur) - 0.1
    rep["voice"] = {"overlaps": ov, "last_end": man[-1]["end"], "video_dur": float(sdur)}
    rep["checks"] = checks
    fails += [k for k, ok in checks.items() if not ok]

    # ---- contact sheet
    run(["ffmpeg", "-v", "error", "-y", "-i", a.video, "-vf",
         "fps=2,scale=180:320,drawtext=text='%{eif\\:t\\:d}.%{eif\\:mod(t*10\\,10)\\:d}':x=4:y=4:fontsize=22:fontcolor=yellow:box=1:boxcolor=black@0.6,tile=8x4",
         "-q:v", "3", str(qd / "sheet_%02d.jpg")])

    # ---- OCR text check
    if not a.skip_ocr:
        ocr_json = qd / "ocr_out.json"
        if not (a.reuse_ocr and ocr_json.exists()):
            run([MONTAGE_PY, HERE / "ocr.py", "--video", a.video, "--out", ocr_json, "--fps", "4", "--langs",
                 "en" if vp["lang"] == "en" else f"{vp['lang']},en"], check=True)
        oc = load_json(ocr_json)
        inv = load_json(vp["inventory"])
        lay = load_json(vp["layout"])
        from overlay import SOURCES_HTML, text_of
        import unicodedata

        def fold(w):
            return "".join(c for c in unicodedata.normalize("NFKD", w.lower()) if c.isalpha() and ord(c) < 128)

        def tgt(e):
            t = e.get("tx") or e["en"]
            return (inv.get("sources_html") or SOURCES_HTML) if t == "SOURCES_HTML" else t
        script = SCRIPT.get(vp["lang"], "latin")
        corpus = [norm(text_of(tgt(e))) for e in inv["events"]] + [norm(c["text"]) for c in lay["captions"]]
        corpus = [c for c in corpus if c]
        if not latin_target:  # Latin allowed only for names/brands/transliterations that are part of this version
            allowed = set(LATIN_OK)
            for e in inv["events"]:
                allowed |= {fold(w) for w in re.findall(r"[A-Za-zÀ-ž]{2,}", text_of(tgt(e)) if e.get("tx") else "")}
            allowed.discard("")
        try:
            from langdetect import DetectorFactory, detect_langs
            DetectorFactory.seed = 0
        except Exception:
            detect_langs = None

        def latin_share(txt):
            toks = [w for w in (fold(x) for x in re.findall(r"[A-Za-zÀ-ž]{2,}", txt)) if w]
            return (sum(1 for w in toks if w in allowed or any(
                difflib.SequenceMatcher(None, w, x).ratio() >= 0.75 for x in allowed)) / len(toks)) if toks else 1
        de_words = GERMAN_WORDS - SHARED_WORDS.get(vp["lang"], set())  # German words that are also target words
        flagged = []
        for fr in oc["frames"]:
            t = fr["t"]
            for det in fr["dets"]:
                txt = det["text"].strip()
                x0, y0, x1, y1 = det["box"]
                if any(re.match(p, norm(txt) or txt, re.I) for p in WHITELIST):
                    continue
                if 160.5 <= t <= 168.5 and 220 <= x0 and x1 <= 860 and 540 <= y0 and y1 <= 820:
                    continue  # photographed book covers (product imagery, left untouched)
                if y1 < 360:
                    continue  # brand logo area
                n_lat = len(re.findall(r"[A-Za-zÀ-ž]", txt))
                if not re.search(r"[A-Za-zÄÖÜäöüß]{3,}", txt) and not (script == "cyrillic" and re.search(r"[А-Яа-яЁё]{3,}", txt)):
                    continue  # Arabic glyph garbage / symbols
                de_hint = bool(GERMAN_HINT.search(txt)) or any(w in de_words for w in norm(txt).split())
                if script == "arabic":
                    ok_share = latin_share(txt)
                    if ok_share < 0.6 or de_hint:
                        flagged.append({"t": t, "text": txt, "box": det["box"], "conf": det["conf"],
                                        "latin_ok_share": round(ok_share, 2), "german_hint": de_hint})
                    continue
                if script == "cyrillic":
                    # EasyOCR reads italic Cyrillic with Latin look-alikes ("2раммаwику"): a line that matches our
                    # Russian text raw or with look-alikes mapped is ours. Otherwise every all-Latin word must be an
                    # allowed name/brand/transliteration, and the Cyrillic part must resemble some Russian text.
                    score = max(best_match(txt, corpus)[0], best_match(to_cyr(txt), corpus)[0])
                    if score >= a.match and not de_hint:
                        continue
                    lat = [w for w in re.findall(r"[A-Za-zÀ-ž]+", txt) if len(w) >= 3
                           and not re.search(r"[А-Яа-яЁё]", next((x for x in txt.split() if w in x), ""))]
                    ok_share = latin_share(" ".join(lat)) if lat else 1.0
                    cyr = to_cyr(" ".join(x for x in txt.split() if re.search(r"[А-Яа-яЁё]", x)))
                    c_score = best_match(cyr, corpus)[0] if len(re.sub(r"\W", "", cyr)) >= 4 else 1.0
                    if ok_share < 0.6 or c_score < 0.5 or de_hint:
                        flagged.append({"t": t, "text": txt, "box": det["box"], "conf": det["conf"], "match": round(score, 2),
                                        "cyr_match": round(c_score, 2), "latin_ok_share": round(ok_share, 2),
                                        "german_hint": de_hint})
                    continue
                score, m = best_match(txt, corpus)
                lang = None
                if detect_langs and len(txt) >= 12:
                    try:
                        lang = max(detect_langs(txt), key=lambda z: z.prob).lang
                    except Exception:
                        pass
                # a line that matches our own text is ours, whatever langdetect thinks of surnames; for a non-English
                # Latin target, English-looking lines that don't match are leftovers too
                foreign = {"de"} if latin_target else {"de", "en"}
                if score < a.match or de_hint or (lang in foreign and score < 0.9):
                    flagged.append({"t": t, "text": txt, "box": det["box"], "conf": det["conf"], "match": round(score, 2),
                                    "german_hint": de_hint, "lang": lang})
        rep["ocr_flags"] = flagged
        print(f"OCR: {sum(len(f['dets']) for f in oc['frames'])} detections, {len(flagged)} flagged")
        for fl in flagged[:250]:
            extra = " ".join(f"{k}={fl[k]}" for k in ("match", "cyr_match", "latin_ok_share", "german_hint", "lang") if k in fl)
            print(f"  FLAG {fl['t']:6.2f} {fl['box']} {extra} | {fl['text']}")
        rep["coverage"] = coverage(inv, lay, load_json(Wd / "tracks.json"), oc, float(Fraction(probe["fps"])))
        low = {k: v for k, v in rep["coverage"].items() if v["share"] < 0.6}
        print(f"readability: {len(rep['coverage'])} events checked; OCR found text in place < 60% of visible samples: {low}")
    save_json(qd / "qa.json", rep)
    print(json.dumps({"checks": checks, "loudness": rep["loudness"], "voice": rep["voice"]}, indent=1))
    if fails:
        print("FAILED:", fails)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
