"""M5: treatment + montage plan (plan/montage_vN.json is the single source of truth).

  draft <job> [--version N]    build treatment.md + montage_vN.json from catalog.json, music.json,
                               reference/style.json, options and content. Deterministic; the
                               model reviews/edits it afterwards.
  validate <job> [--version N] [--media]   schema + timing checks (exit 1 on errors). --media also
                               checks that every media file exists and every range fits it (after M6).
  shotlist <job> [--version N] one line per V1 shot (for the `review` option).

Plan frames are TIMELINE frames at job fps, relative to timeline start. V1 items carry
`source` (original file + seconds + speed); M6 adds `media` (working file) and `src_in/src_out`
(working-file frames, out exclusive). Upper video tracks hold grid cells, text, flashes, grain,
cutouts; A1 music, A2-A4 SFX, A5 natural sound / VO.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import FORMATS, LIBRARY, decide, job_path, latest, load_job, load_json, parse_rate, save_job, save_json  # noqa: E402

LABEL_KEY = {"intro": "intro", "verse": "verse", "build": "build", "chorus": "chorus", "drop": "drop", "outro": "outro"}
COMPOSITE = {"Normal": 0, "Add": 1, "Screen": 5, "Overlay": 6, "SoftLight": 8}


# ---------------------------------------------------------------- helpers

def content_texts(job: dict) -> dict:
    c = job["inputs"].get("content")
    out = {"hook": None, "lines": [], "vo": None, "lyrics_file": None}
    if not c:
        return out
    if isinstance(c, dict) and c.get("file"):
        p = Path(c["file"])
        if p.suffix.lower() in (".wav", ".mp3", ".m4a", ".aac", ".flac"):
            out["vo"] = str(p)
            return out
        txt = p.read_text(encoding="utf-8")
        if p.stem.lower().startswith("lyrics"):
            out["lyrics_file"] = str(p)
            return out
        c = txt
    s = str(c)
    parts = [x.strip() for x in s.replace("\n", ";").split(";") if x.strip()]
    for p in parts:
        if p.lower().startswith("hook="):
            out["hook"] = p[5:].strip()
        elif p.lower().startswith(("caption=", "quote=", "line=")):
            out["lines"].append(p.split("=", 1)[1].strip())
        elif not out["hook"] and len(p.split()) <= 8:
            out["hook"] = p
        else:
            out["lines"].append(p)
    return out


def section_of(t: float, secs: list) -> str:
    for s in secs:
        if s["t0"] - 1e-3 <= t < s["t1"] - 1e-3:
            return LABEL_KEY.get(s.get("label", "verse"), "verse")
    return "verse"


def shot_motion_energy(s: dict) -> float:
    m = s["motion"]
    base = {"static": 0.1, "push": 0.6, "pan": 0.55, "tilt": 0.5, "walk": 0.75, "shake": 0.8}.get(m["type"], 0.3)
    return min(1.0, base + m.get("speed", 0) * 1.5)


def usable_window(s: dict) -> tuple[float, float]:
    t = s.get("tags") or {}
    b = t.get("best")
    if b and len(b) == 2 and b[1] > b[0]:
        a, z = max(0.0, float(b[0])), min(s["dur"], float(b[1]))
    else:
        a, z = min(0.2, s["dur"] * 0.1), max(s["dur"] - 0.2, s["dur"] * 0.9)
    return a, z


# ---------------------------------------------------------------- draft

def drum_cuts(music: dict, style: dict, F: int, D: int, factor: int) -> list[int]:
    """Cut frames on real drum hits, chosen globally (dynamic programming) rather than greedily: candidates are kicks and
    snares (weight 1 + strength), hi-hats if `use_hats` (0.3 + 0.7 x strength) and the drum-fitted grid (0.2: below the cut cost, so only to fill gaps
    with no hits, e.g. a drumless intro). Consecutive cuts are the section's drum_min_s..drum_max_s apart; each cut costs
    `cut_cost`, so the path takes the strongest hits and never locks onto an off-beat phase. The drop is a forced cut."""
    cfg = style["cuts"]
    acc_min, cost = float(cfg.get("accent_min", 0.25)), float(cfg.get("cut_cost", 0.25))
    cand = {}

    def add(t, w, kind):
        k = round(t * F)
        if 0 < k < D and w > cand.get(k, (0, ""))[0]:
            cand[k] = (w, kind)
    g = music.get("drum_grid")
    if g:
        for k in range(int(D / F / g["unit"]) + 2):
            add(g["phase"] + k * g["unit"], 0.2, "grid")
    for b_ in music["beats"]:
        add(b_, 0.2, "grid")
    if cfg.get("use_hats"):
        for h in music.get("hats") or []:
            if h["s"] >= float(cfg.get("hat_min", 0.15)):
                add(h["t"], 0.3 + 0.7 * h["s"], "hat")
    for h in music.get("drums") or []:
        if h["s"] >= acc_min:
            add(h["t"], 1.0 + h["s"], h.get("kind", "hit"))
    drop = music.get("drop")
    drop_f = None
    if drop is not None:
        near = [k for k in cand if abs(k / F - drop) < 0.08 and cand[k][1] != "grid"]
        drop_f = max(near, key=lambda k: cand[k][0]) if near else min(cand, key=lambda k: abs(k / F - drop))
    secs = music.get("sections") or []
    mn_map = cfg.get("drum_min_s", {"intro": 0.8, "verse": 0.8, "build": 0.6, "chorus": 0.4, "drop": 0.4, "outro": 0.8})
    mx_map = cfg.get("drum_max_s", {"intro": 1.7, "verse": 1.7, "build": 1.3, "chorus": 1.3, "drop": 1.3, "outro": 1.7})

    def lim(k):
        lab = section_of(k / F + 1e-3, secs)
        return round(mn_map.get(lab, 0.7) * factor * F), round(mx_map.get(lab, 1.3) * factor * F)
    nodes = [0] + sorted(cand) + [D]
    best = {0: (0.0, None)}
    for j in nodes[1:]:
        opts = []
        for i in nodes:
            if i >= j:
                break
            if i not in best:
                continue
            mn, mx = lim(i)
            if j == D:
                mn = max(round(0.35 * F), round(mn * 0.8))
            if not (mn <= j - i <= mx):
                continue
            if drop_f is not None and i < drop_f < j:
                continue  # never jump over the drop
            opts.append((best[i][0] + (0 if j == D else cand[j][0] - cost), i))
        if opts:
            best[j] = max(opts)
    if D not in best:
        raise ValueError("drum_cuts: no cut path satisfies drum_min_s/drum_max_s")
    out, k = [], best[D][1]
    while k:
        out.append(k)
        k = best[k][1]
    return [0] + sorted(out)


def make_slots(music: dict, style: dict, F: int, D: int, factor: int, cap_s: float = 1e9) -> list[dict]:
    beats = music["beats"]
    if style["cuts"].get("mode") == "drums" and music.get("drums"):
        cuts = drum_cuts(music, style, F, D, factor) + [D]
        secs = music.get("sections") or []
        strong = {round(h["t"] * F) for h in music["drums"] if h["s"] >= 0.5} | {round((music.get("drop") or -9) * F)}
        slots = [{"rec_in": a, "rec_out": b, "section": section_of(a / F + 1e-3, secs), "beat_frame": a,
                  "hit": a in strong} for a, b in zip(cuts, cuts[1:])]
        eb = music.get("energy_beat") or []
        if eb:
            lo, hi = min(eb), max(eb)
            for sl in slots:
                idx = [k for k, t in enumerate(beats) if sl["rec_in"] / F - 0.5 <= t < sl["rec_out"] / F]
                e = sum(eb[k] for k in idx if k < len(eb)) / max(1, len(idx)) if idx else lo
                sl["energy"] = round((e - lo) / (hi - lo + 1e-9), 3)
        return slots
    secs = music.get("sections") or [{"t0": 0, "t1": music["section"]["duration"], "label": "verse"}]
    bps_map = style["cuts"]["beats_per_shot"]
    cuts = [0]
    i = 0
    while i < len(beats):
        lab = section_of(beats[i], secs)
        beat_s = 60 / music["tempo"]
        bps = max(1, min(int(bps_map.get(lab, 2)) * factor, int(cap_s / beat_s)))
        j = i + bps
        # never run a shot across a section boundary: cut at the next section start
        nxt = next((s["t0"] for s in secs if beats[i] + 1e-3 < s["t0"] < (beats[j] if j < len(beats) else 1e9) - 1e-3), None)
        if nxt is not None:
            j = min(range(len(beats)), key=lambda k: abs(beats[k] - nxt))
        if j >= len(beats):
            break
        f = round(beats[j] * F)
        if D - f < max(8, F // 3):
            break
        cuts.append(f)
        i = j
    cuts = sorted(set(c for c in cuts if 0 <= c < D)) + [D]
    hits = {round((music.get("drop") or -9) * F)} | {round(a["t"] * F) for a in music.get("accents", []) if a["s"] >= 0.8}
    early = int(style["cuts"].get("early_frames_on_hits", 0))
    slots = []
    for a, b in zip(cuts, cuts[1:]):
        t = a / F
        slots.append({"rec_in": a, "rec_out": b, "section": section_of(t + 1e-3, secs),
                      "beat_frame": a, "hit": any(abs(a - h) <= 1 for h in hits)})
    if early:
        for k in range(1, len(slots)):
            if slots[k]["hit"]:
                slots[k]["rec_in"] -= early
                slots[k - 1]["rec_out"] -= early
    eb = music.get("energy_beat") or []
    if eb:
        lo, hi = min(eb), max(eb)
        for s in slots:
            idx = [k for k, t in enumerate(beats) if s["rec_in"] / F - 1e-3 <= t < s["rec_out"] / F - 1e-3]
            e = sum(eb[k] for k in idx if k < len(eb)) / max(1, len(idx)) if idx else lo
            s["energy"] = round((e - lo) / (hi - lo + 1e-9), 3)
    return slots


def assign_shots(slots: list, pool: list, F: int, order: str, jd: Path, slowmo: bool = False,
                 take_gap: int = 6, per_take: int = 3) -> list:
    used: set[str] = set()
    prev = None
    ordered = sorted(pool, key=lambda s: (s.get("created") or "", s["name"], s["t0"]))
    first = None
    out = []
    for k, sl in enumerate(slots):
        need = (sl["rec_out"] - sl["rec_in"]) / F
        cands = [s for s in ordered if s["id"] not in used]
        if order == "story" and k > 0:  # chronological: the next 5 unused TAKES (sub-shots of one take count once)
            seen = {o["shot"].get("parent", o["shot"]["id"]) for o in out}
            fresh = [c for c in cands if c.get("parent", c["id"]) not in seen]  # new takes first, second moments last
            nxt = list(dict.fromkeys(c.get("parent", c["id"]) for c in (fresh or cands)))[:5]
            cands = [c for c in cands if c.get("parent", c["id"]) in nxt] or cands
        best, pick = -1e18, None
        for s in cands:
            a, z = usable_window(s)
            speed = 1.0
            if slowmo and s.get("hfr"):  # job-wide slow motion: every source frame becomes one timeline frame
                speed = F / s["fps"]
                if need * speed > z - a:
                    continue
            elif need > z - a:
                if s.get("hfr") and (z - a) * (s["fps"] / F) >= need:
                    speed = F / s["fps"]
                else:
                    continue
            t = s.get("tags") or {}
            flags = set(t.get("flags") or [])
            sc = float(t.get("hero") or 2)
            sc -= 2.0 * abs(shot_motion_energy(s) - sl.get("energy", 0.5))
            if k == 0:
                sc += 3 * ("opener" in flags) + 1.5 * (s["motion"]["type"] != "static") + float(t.get("hero") or 2)
                sc -= 4 * (s["bright"] < 0.08)
            if k == len(slots) - 1:
                sc += 3 * ("closer" in flags)
                sc -= 4 * (s["bright"] < 0.08)   # a near-black last frame reads as an error and loops badly
                if first:
                    sc -= 2 * abs(s["bright"] - first["bright"])
            if prev:
                pt = prev.get("tags") or {}
                if s["motion"]["dir"] != "none" and s["motion"]["dir"] == prev["motion"]["dir"]:
                    sc += 0.5
                if {s["motion"]["dir"], prev["motion"]["dir"]} in ({"left", "right"}, {"up", "down"}):
                    sc -= 0.5
                if t.get("size") and t.get("size") == pt.get("size"):
                    sc -= 0.6
                sc -= 2.0 * abs(s["bright"] - prev["bright"])
                if t.get("subject") and t.get("subject") == pt.get("subject") and t.get("size") == pt.get("size"):
                    sc -= 3
                if s.get("parent", s["id"]) == prev.get("parent", prev["id"]):
                    continue  # never two moments of the same take back to back (jump cut)
                recent = [o["shot"].get("parent", o["shot"]["id"]) for o in out[-take_gap:]]
                if s.get("parent", s["id"]) in recent:
                    sc -= 6  # a take coming back within a few shots reads as A-B-A ping-pong
                elif any(o["shot"].get("parent", o["shot"]["id"]) == s.get("parent", s["id"]) for o in out):
                    sc -= 2  # prefer a fresh take over a second moment of one already seen
            if speed < 1 and sl["section"] in ("intro", "build", "verse", "outro"):
                sc += 0.5
            if s["kind"] == "photo":
                sc -= 0.3 if sl["section"] in ("intro", "verse", "outro", "build") else 1.0
            if sc > best:
                best, pick = sc, (s, speed)
        if not pick:
            raise SystemExit(f"no shot fits slot {k} ({need:.2f}s); too few usable shots")
        s, speed = pick
        used.add(s["id"])
        a, z = usable_window(s)
        src_need = need * (1 / speed if speed < 1 else 1)
        src_need = need * speed if speed < 1 else need
        start = a + max(0.0, ((z - a) - src_need) / 2)
        out.append({**sl, "shot": s, "speed": speed, "t_in": round(start, 3), "t_out": round(start + src_need, 3)})
        used.update({x["id"] for x in pool if x.get("parent") and x.get("parent") == s.get("parent") and
                     sum(1 for o in out if o["shot"].get("parent") == s.get("parent")) >= per_take})  # moments per take
        prev = s
        first = first or s
    return out


def reframe(s: dict, W: int, H: int) -> dict:
    if s["kind"] == "photo":  # baked in M6: cover crop at the subject + slow push-in
        return {"mode": "photo", "cx": float((s.get("tags") or {}).get("subject_x", s.get("subject_cx", 0.5)))}
    sw, sh = s.get("src_w") or W, s.get("src_h") or H
    src_ar, tl_ar = sw / sh, W / H
    if abs(src_ar - tl_ar) < 0.02:
        return {"mode": "none"}
    cx = (s.get("tags") or {}).get("subject_x", s.get("subject_cx", 0.5))
    if s.get("subject_move", 0) > 0.08:
        return {"mode": "tracked", "cx": cx}
    # Resolve default "scale entire image to fit": fitted width = W if src wider than tall... compute cover zoom
    fit = min(W / sw, H / sh)
    cover = max(W / sw, H / sh)
    zoom = cover / fit
    shown_w = sw * cover
    pan = (0.5 - float(cx)) * shown_w
    lim = (shown_w - W) / 2
    return {"mode": "static", "cx": round(float(cx), 3), "zoom": round(zoom, 4),
            "pan": round(max(-lim, min(lim, pan)), 1), "tilt": 0.0}


def pick_sfx(kind: str) -> str | None:
    order = [LIBRARY / "sfx", LIBRARY / "sfx" / "hyperframes", LIBRARY / "sfx" / "generated"]
    pats = {"whoosh": ["whoosh"], "riser": ["riser"], "impact": ["impact"], "wind": ["wind", "ambience", "ambient"]}[kind]
    for d in order:
        if not d.exists():
            continue
        fs = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in (".wav", ".mp3", ".m4a", ".flac")
                    and any(x in p.stem.lower() for x in pats))
        if fs:
            return fs[0].as_posix()
    return None


def audio_len(p: str) -> float:
    import subprocess
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 1.0


def cmd_draft(jd: Path, v: int | None, order_opt: str | None = None, pace: int = 1) -> int:
    job = load_job(jd)
    F = int(parse_rate(job["fps"]))
    W, H = FORMATS[job["options"].get("format") or "reel"]
    music = load_json(jd / "music" / "music.json")
    style = load_json(jd / "reference" / "style.json")
    cat = load_json(jd / "catalog.json")["shots"]
    pool = [s for s in cat if not s.get("reject") and s["kind"] in ("video", "photo")
            and "reject" not in ((s.get("tags") or {}).get("flags") or []) and ((s.get("tags") or {}).get("hero") or 2) > 1]
    cat_by_id = {s["id"]: s for s in cat}
    if style["cuts"].get("subshots"):  # fast pacing: distinct moments of long takes become separate shots
        spacing = float(style["cuts"].get("subshot_spacing_s", 1.2))
        extra = []
        for s in pool:
            a, z = usable_window(s)
            n = min(int(style["cuts"].get("subshots_max", 4)), int((z - a) // spacing))
            if n < 2:
                continue
            for k in range(n):
                c = a + (k + 0.5) * (z - a) / n
                t = dict(s.get("tags") or {})
                t["best"] = [round(max(a, c - 0.5), 3), round(min(z, c + 0.5), 3)]
                extra.append({**s, "id": f"{s['id']}_{k + 1}", "parent": s["id"], "tags": t})
                cat_by_id[extra[-1]["id"]] = extra[-1]
        parents = {e["parent"] for e in extra}
        pool = [s for s in pool if s["id"] not in parents] + extra
    D = round(music["section"]["duration"] * F)
    # density: slow the cutting until the unique shots cover the slots (never repeat shots)
    import statistics
    wins = sorted(usable_window(s)[1] - usable_window(s)[0] for s in pool)
    cap_s = max(1.0, wins[int(0.7 * (len(wins) - 1))] if wins else 4.0)   # a slot must fit most shots' best windows
    slowmo = bool(job["options"].get("slowmo_all"))
    if slowmo:
        cap_s = 8.0  # 0.2x: a slot consumes a fifth of its length in source
    factor = max(1, int(pace))
    while True:
        slots = make_slots(music, style, F, D, factor, cap_s)
        if len(slots) <= len(pool) or factor >= 8:
            break
        factor *= 2
    if factor > max(1, int(pace)):
        decide(jd, "M5", f"only {len(pool)} usable shots: beats-per-shot x{factor} so no shot repeats ({len(slots)} cuts)")
    order = order_opt or job["options"].get("order") or "story"
    v1 = assign_shots(slots, pool, F, order, jd, slowmo, int(style["cuts"].get("take_gap", 6)),
                      int(style["cuts"].get("subshots_per_take", 3)))
    items_v1 = []
    for k, it in enumerate(v1):
        s = it["shot"]
        rf = reframe(s, W, H)
        items_v1.append({"id": f"v{k + 1:02d}", "shot": s["id"], "parent": s.get("parent", s["id"]), "rec_in": it["rec_in"], "rec_out": it["rec_out"],
                         "section": it["section"], "hit": it["hit"],
                         "source": {"file": s.get("file") or s["name"], "name": s["name"], "shot_t0": s["t0"],
                                    "t_in": round(s["t0"] + it["t_in"], 3), "t_out": round(s["t0"] + it["t_out"], 3),
                                    "speed": it["speed"], "hdr": s.get("hdr"), "vfr": s.get("vfr"), "fps": s.get("fps"),
                                    "photo": s["kind"] == "photo"},
                         "reframe": rf, "zoom": 1.0, "why": f"{(s.get('tags') or {}).get('subject', s['name'])}; hero {(s.get('tags') or {}).get('hero')}"})
    # punch-ins on accents (split the shot; 2nd part zoomed) - at most 3, only inside slots >= 1 s
    punches = 0
    if style["effects"].get("punch_in_on_accents"):
        accents = sorted(music.get("accents", []), key=lambda a: -a["s"])
        beat_frames = {round(b * F) for b in music["beats"]}
        for a in accents:
            if punches >= 3:
                break
            f = round(a["t"] * F)
            if f not in beat_frames and all(abs(f - b) > 1 for b in beat_frames):
                continue
            for k, it in enumerate(items_v1):
                if not it["source"].get("photo") and it["rec_in"] + F <= f <= it["rec_out"] - F // 2 and "punch_of" not in it and not any(x.get("punch_of") == it["id"] for x in items_v1):
                    frac = (f - it["rec_in"]) / (it["rec_out"] - it["rec_in"])
                    src = it["source"]
                    split_t = round(src["t_in"] + (src["t_out"] - src["t_in"]) * frac, 4)
                    second = json.loads(json.dumps(it))
                    second.update({"id": it["id"] + "p", "rec_in": f, "zoom": 1.15, "punch_of": it["id"], "hit": True,
                                   "why": "punch-in on accent"})
                    second["source"]["t_in"] = split_t
                    it["rec_out"] = f
                    it["source"]["t_out"] = split_t
                    items_v1.insert(k + 1, second)
                    punches += 1
                    break
    # stutter: one half-beat repeat in the drop, when the style asks for it
    if style["cuts"].get("stutter") and music.get("drop") is not None:
        half = round(60 / music["tempo"] / 2 * F)
        for k, it in enumerate(items_v1):
            if it["section"] in ("drop", "chorus") and it["rec_out"] - it["rec_in"] >= 2 * half + 4 and "punch_of" not in it \
                    and not it["source"].get("photo"):
                a = it["rec_in"]
                second = json.loads(json.dumps(it))
                second.update({"id": it["id"] + "s", "rec_in": a + half, "stutter_of": it["id"], "why": "deliberate stutter (repeat)"})
                it["rec_out"] = a + half
                it["source"]["t_out"] = round(it["source"]["t_in"] + half / F * it["source"]["speed"], 4)
                items_v1.insert(k + 1, second)
                break
    tracks: dict[str, list] = {"V1": items_v1}
    upper: list[dict] = []
    markers = []
    degraded = []
    secs = music.get("sections") or []
    sec_cuts = sorted({round(s["t0"] * F) for s in secs if 0 < s["t0"] * F < D - 5})
    for f in sec_cuts:
        lab = next((s["label"] for s in secs if abs(round(s["t0"] * F) - f) <= 1), "section")
        markers.append({"frame": f, "color": "Blue", "name": lab, "note": f"section: {lab}"})
    # flashes on section changes
    if style["transitions"].get("flash_on_section_change"):
        for f in sec_cuts:
            upper.append({"kind": "flash", "rec_in": max(0, f - 2), "rec_out": f + 4, "composite": "Add", "opacity": 85,
                          "regen": {"tool": "prepare_media", "what": "flash", "frames": 6}})
    # light leaks from library/overlays (Screen) on section changes; letterbox / vignette overlays; unsupported -> degrade
    tr, fx = style["transitions"], style["effects"]
    leaks = sorted(p for p in (LIBRARY / "overlays").glob("*") if p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv"))
    if tr.get("light_leak"):
        if leaks:
            for k, f in enumerate(sec_cuts):
                L = min(round(0.8 * F), D - max(0, f - round(0.2 * F)))
                a = max(0, f - round(0.2 * F))
                upper.append({"kind": "leak", "rec_in": a, "rec_out": a + L, "composite": "Screen", "opacity": 90,
                              "overlay_file": leaks[k % len(leaks)].as_posix(), "regen": {"tool": "prepare_media", "what": "leak"}})
        else:
            degraded.append({"what": "light leaks", "why": "library/overlays/ is empty; flash on section changes instead"})
            if not tr.get("flash_on_section_change"):
                for f in sec_cuts:
                    upper.append({"kind": "flash", "rec_in": max(0, f - 2), "rec_out": f + 4, "composite": "Add", "opacity": 85,
                                  "regen": {"tool": "prepare_media", "what": "flash", "frames": 6}})
    if fx.get("letterbox"):
        upper.append({"kind": "letterbox", "rec_in": 0, "rec_out": D, "composite": "Normal", "opacity": 100,
                      "regen": {"tool": "prepare_media", "what": "letterbox", "aspect": fx.get("letterbox_aspect")}})
    if fx.get("vignette"):
        upper.append({"kind": "vignette", "rec_in": 0, "rec_out": D, "composite": "Normal", "opacity": 100,
                      "regen": {"tool": "prepare_media", "what": "vignette", "strength": float(fx.get("vignette_strength", 0.5))}})
    # grid moment: 2x2 static grid of portrait shots appearing on successive beats
    grid_n = int(style["layouts"].get("grid_moments", 0))
    port = [s for s in pool if s.get("orientation") == "portrait" and s["kind"] == "video"]
    if grid_n and len(port) >= 4:
        gf = [s for s in port if "grid-friendly" in ((s.get("tags") or {}).get("flags") or [])]
        cells_src = (gf + [s for s in port if s not in gf])[:4]
        cands = [it for it in items_v1 if it["section"] in ("chorus", "drop") and it["rec_out"] - it["rec_in"] >= 4 * round(60 / music["tempo"] * F) * 0.95
                 and "punch_of" not in it and "stutter_of" not in it]
        if cands:
            host = cands[len(cands) // 2]
            beat = round(60 / music["tempo"] * F)
            for c, s in enumerate(cells_src):
                a = host["rec_in"] + c * beat
                aa, zz = usable_window(s)
                need = (host["rec_out"] - a) / F
                if zz - aa < need:
                    continue
                t_in = s["t0"] + aa + max(0, ((zz - aa) - need) / 2)
                upper.append({"kind": "grid_cell", "shot": s["id"], "rec_in": a, "rec_out": host["rec_out"],
                              "source": {"file": s.get("file") or s["name"], "name": s["name"], "t_in": round(t_in, 3),
                                         "t_out": round(t_in + need, 3), "speed": 1.0, "hdr": s.get("hdr"), "vfr": s.get("vfr"), "fps": s.get("fps")},
                              "transform": {"ZoomX": 0.5, "ZoomY": 0.5, "Pan": [-W / 4, W / 4, -W / 4, W / 4][c],
                                            "Tilt": [H / 4, H / 4, -H / 4, -H / 4][c]}, "composite": "Normal", "opacity": 100})
            markers.append({"frame": host["rec_in"], "color": "Purple", "name": "grid", "note": "2x2 grid, cells on successive beats"})
        else:
            degraded.append({"what": "grid moment", "why": "no chorus/drop shot long enough (4 beats)"})
    elif grid_n:
        degraded.append({"what": "grid moment", "why": "fewer than 4 usable portrait shots"})
    ramp_item = None
    if fx.get("speed_ramp"):
        hfr = [it for it in items_v1 if (it["source"].get("fps") or 0) >= 48 and not it["source"].get("photo")
               and (it.get("reframe") or {}).get("mode") != "tracked" and not it.get("punch_of") and not it.get("stutter_of")]
        if hfr:
            it = ramp_item = max(hfr, key=lambda x: (x["section"] in ("drop", "chorus"), x.get("hit", False), x["rec_out"] - x["rec_in"]))
            upper.append({"kind": "transition", "lane": "transition", "rec_in": it["rec_in"], "rec_out": it["rec_out"],
                          "composite": "Normal", "opacity": 100,
                          "regen": {"tool": "transitions", "kind": "ramp", "item": it["id"], "source_fps": it["source"]["fps"]}})
            markers.append({"frame": it["rec_in"], "color": "Cyan", "name": "speed ramp", "note": f"{it['id']} from {it['source']['fps']:.0f} fps"})
        else:
            degraded.append({"what": "speed ramps", "why": "no 50/60/120 fps shot to ramp; constant speed (no interpolation)"})
    # transitions: real dissolves on V1 (FCPXML import) + pre-rendered inserts on the transition lane above V1
    v1_transitions, whoosh_cuts = [], []
    ttypes = list(tr.get("types") or []) or list(tr.get("hit_types") or []) + list(tr.get("calm_types") or [])
    if not ttypes:
        ttypes = (["dissolve"] if tr.get("dissolve") else []) + (["whip"] if tr.get("whip") else []) + \
                 (["zoom"] if tr.get("zoom") else []) + list(tr.get("blends") or [])
    if ttypes:
        frames_for = {"dissolve": 12, "whip": 10, "zoom": 10, **{b: 10 for b in ("fade", "fadeblack", "fadewhite", "smoothleft",
                                                                                   "smoothright", "zoomin", "hblur")}}
        frames_for.update(tr.get("frames") or {})
        grid_host = next((m["frame"] for m in markers if m["name"] == "grid"), None)
        host_item = next((it for it in items_v1 if it["rec_in"] == grid_host), None)
        cuts = []
        for A, B in zip(items_v1, items_v1[1:]):
            if B.get("punch_of") or B.get("stutter_of") or A.get("stutter_of"):
                continue
            if host_item and B["rec_in"] in (host_item["rec_in"], host_item["rec_out"]):
                continue
            if ramp_item and B["rec_in"] in (ramp_item["rec_in"], ramp_item["rec_out"]):
                continue  # a ramped shot keeps hard cuts: an insert would show un-ramped frames beside ramped ones
            cuts.append((A, B))
        if tr.get("hit_types") or tr.get("calm_types"):  # typed mode: dissolves on calm cuts, whips/zooms on big hits only
            hits = [ab for ab in cuts if ab[1].get("hit") or any(abs(ab[1]["rec_in"] - s_) <= 1 for s_ in sec_cuts)]
            hits = sorted(hits, key=lambda ab: -(ab[1].get("energy") or 0))[: int(tr.get("max_hit", 2))]
            calm = [ab for ab in cuts if ab not in hits and ab[1]["section"] in ("intro", "verse", "build", "outro")
                    and (ab[1].get("energy") or 0) < 0.6]
            k = int(tr.get("max_calm", 3))
            calm = calm[:: max(1, len(calm) // max(1, k))][:k]
            typed = [(ab, (tr.get("hit_types") or ["whip"])[n % len(tr.get("hit_types") or ["whip"])]) for n, ab in enumerate(hits)]
            typed += [(ab, (tr.get("calm_types") or ["dissolve"])[0]) for ab in calm]
            cuts = []
        else:
            typed = None
        near_sec = lambda ab: any(abs(ab[1]["rec_in"] - s_) <= 1 for s_ in sec_cuts)  # noqa: E731
        prio = [ab for ab in cuts if near_sec(ab)]
        rest = [ab for ab in cuts if not near_sec(ab)]
        n_want = max(len(prio), round((1 - float(tr.get("hard_cut_share", 0.9))) * len(cuts)))
        k = max(0, n_want - len(prio))
        chosen = prio[:n_want] + (rest[:: max(1, len(rest) // k)][:k] if k else [])
        plan_list = sorted(typed, key=lambda x: x[0][1]["rec_in"]) if typed is not None else \
            [(ab, ttypes[n % len(ttypes)]) for n, ab in enumerate(sorted(chosen, key=lambda ab: ab[1]["rec_in"]))]
        for (A, B), kind in plan_list:
            N = int(frames_for.get(kind, 10))
            c = B["rec_in"]
            if min(A["rec_out"] - A["rec_in"], B["rec_out"] - B["rec_in"]) < N // 2 + 3:
                continue
            if kind == "dissolve":
                v1_transitions.append({"kind": "dissolve", "a": A["id"], "b": B["id"], "cut": c, "frames": N,
                                       "rec_in": c - N // 2, "rec_out": c - N // 2 + N})
            else:
                sa = cat_by_id.get(A["shot"]) or {}
                flags = ((sa.get("tags") or {}).get("flags") or [])
                d = next((f.split("-")[1] for f in flags if f.startswith("motion-")), None) or sa.get("motion", {}).get("dir") or "left"
                d = d if d in ("left", "right", "up", "down") else "left"
                upper.append({"kind": "transition", "lane": "transition", "rec_in": c - N // 2, "rec_out": c - N // 2 + N,
                              "composite": "Normal", "opacity": 100,
                              "regen": {"tool": "transitions", "kind": kind, "a": A["id"], "b": B["id"], "cut": c, "frames": N,
                                        **({"direction": d} if kind == "whip" else {})}})
                if kind in ("whip", "zoom"):
                    whoosh_cuts.append(c)
            # a flash on the same cut is redundant under a transition
            upper[:] = [u for u in upper if not (u["kind"] == "flash" and u["rec_in"] <= c < u["rec_out"])]
            markers.append({"frame": c, "color": "Cyan", "name": f"transition {kind}", "note": f"{A['id']} -> {B['id']}, {N} frames"})
    # text
    ct = content_texts(job)
    text_mode = style["text"].get("approach", "minimal")
    texts = []
    tstyle = style["text"]
    beat_s = 60 / music["tempo"]
    if text_mode != "none" and ct["hook"]:
        words = ct["hook"].split()
        end = min(D, round((music["downbeats"][2] if len(music["downbeats"]) > 2 else 3.0) * F))
        times = [round(0.1 + k * beat_s / 2, 3) for k in range(len(words))]
        texts.append({"id": "t01", "role": "hook", "text": ct["hook"], "preset": tstyle.get("preset", "word-pop"),
                      "rec_in": 0, "rec_out": max(end, round((times[-1] + 1.0) * F)), "y": tstyle.get("y", 42),
                      "times": times, "behind_subject": False})
    if text_mode in ("full", "minimal") and ct["lines"]:
        slots_t = [s for s in music["downbeats"] if s > (texts[-1]["rec_out"] / F if texts else 0) + 1][:: 4]
        for n, (line, t0) in enumerate(zip(ct["lines"][: (1 if text_mode == "minimal" else 99)], slots_t), 2):
            a = round(t0 * F)
            texts.append({"id": f"t{n:02d}", "role": "line", "text": line, "preset": "stagger" if len(line.split()) > 3 else "slam",
                          "rec_in": a, "rec_out": min(D, a + round(4 * beat_s * F)), "y": tstyle.get("y", 42), "times": None,
                          "behind_subject": False})
    if text_mode == "lyrics" and (jd / "music" / "lyrics.json").exists():
        ly = load_json(jd / "music" / "lyrics.json")
        for n, ph in enumerate(ly.get("phrases", []), len(texts) + 1):
            a, b = round(ph["t0"] * F), min(D, round(ph["t1"] * F) + 6)
            texts.append({"id": f"t{n:02d}", "role": "lyric", "text": ph["text"], "preset": "word-color", "rec_in": a, "rec_out": b,
                          "y": tstyle.get("y", 42), "times": [round(w["t"] - ph["t0"], 3) for w in ph["words"]], "behind_subject": False})
    if tstyle.get("behind_subject") and texts:
        placed = 0
        for t in sorted(texts, key=lambda x: (x["role"] != "hook", x["rec_in"])):
            if placed >= 2:
                break
            host = next((it for it in items_v1 if it["rec_in"] <= t["rec_in"] < it["rec_out"] - F // 2
                         and not it["source"].get("photo")
                         and {"behind-subject-friendly", "people"} <= set(((cat_by_id.get(it["shot"]) or {}).get("tags") or {}).get("flags") or [])),
                        None)
            if not host:
                continue
            t["behind_subject"] = True
            t["rec_out"] = min(t["rec_out"], host["rec_out"])
            upper.append({"kind": "cutout", "host": host["id"], "rec_in": t["rec_in"], "rec_out": t["rec_out"], "composite": "Normal",
                          "opacity": 100, "regen": {"tool": "prepare_media", "what": "cutout (hyperframes remove-background)",
                                                    "source_range": [host["source"]["name"], host["source"]["t_in"], host["source"]["t_out"]]}})
            placed += 1
        if not placed:
            degraded.append({"what": "text behind subject", "why": "no people shot tagged behind-subject-friendly under a text event; text in front"})
    for t in texts:
        markers.append({"frame": t["rec_in"], "color": "Green", "name": f"text {t['id']}", "note": t["text"][:60]})
        upper.append({"kind": "text", "text_id": t["id"], "rec_in": t["rec_in"], "rec_out": t["rec_out"], "composite": "Normal",
                      "opacity": 100, "lane": "text_behind" if t["behind_subject"] else "text",
                      "regen": {"tool": "text_render", "preset": t["preset"], "text": t["text"], "y": t["y"], "times": t["times"],
                                **({"size": tstyle["size"]} if tstyle.get("size") else {})}})
    # grain overlay
    g = float(style["effects"].get("grain", 0))
    if g > 0:
        upper.append({"kind": "grain", "rec_in": 0, "rec_out": D, "composite": "Overlay", "opacity": round(min(60, 20 + g * 60)),
                      "regen": {"tool": "prepare_media", "what": "grain", "strength": g}})
    # allocate upper tracks: cells, text, flash, grain (each kind stacks upward, no overlaps per track)
    order_k = ["transition", "grid_cell", "text_behind", "cutout", "text", "flash", "leak", "vignette", "grain", "letterbox"]   # cutout sits above the text it hides
    vt = 2
    for kind in order_k:
        items = sorted([u for u in upper if u.get("lane", u["kind"]) == kind], key=lambda u: u["rec_in"])
        lanes: list[list] = []
        for u in items:
            for lane in lanes:
                if lane[-1]["rec_out"] <= u["rec_in"]:
                    lane.append(u)
                    break
            else:
                lanes.append([u])
        for lane in lanes:
            tracks[f"V{vt}"] = lane
            vt += 1
    n = 0
    for tk in sorted(tracks):
        if tk == "V1":
            continue
        for u in tracks[tk]:
            n += 1
            u["id"] = u.get("id") or f"u{n:02d}"
    # audio
    A: dict[str, list] = {"A1": [{"id": "music", "kind": "music", "rec_in": 0, "rec_out": D, "file": (jd / "music" / "section.wav").as_posix(),
                                  "src_in": 0, "volume_db": None, "target_peak_dbfs": -6.0}]}
    sfx = []
    wh = pick_sfx("whoosh")
    if wh and (whoosh_cuts or style["sfx"].get("whoosh_on_section_changes")):
        L = audio_len(wh)
        for f in sorted((set(sec_cuts) if style["sfx"].get("whoosh_on_section_changes") else set()) | set(whoosh_cuts)):
            a = max(0, f - round(L / 2 * F))
            sfx.append({"kind": "whoosh", "file": wh, "rec_in": a, "rec_out": min(D, a + round(L * F)), "rel_db": -9})
    ri = pick_sfx("riser")
    if style["sfx"].get("riser_into_drop") and ri and music.get("drop"):
        L = min(audio_len(ri), music["drop"])
        a = round((music["drop"] - L) * F)
        sfx.append({"kind": "riser", "file": ri, "rec_in": max(0, a), "rec_out": round(music["drop"] * F), "rel_db": -10,
                    "src_offset_s": round(max(0.0, audio_len(ri) - L), 3)})
    im = pick_sfx("impact")
    if style["sfx"].get("impact_on_drop") and im and music.get("drop"):
        a = round(music["drop"] * F)
        sfx.append({"kind": "impact", "file": im, "rec_in": a, "rec_out": min(D, a + round(min(1.2, audio_len(im)) * F)), "rel_db": -8})
    lanes = []
    for s in sorted(sfx, key=lambda x: x["rec_in"]):
        for lane in lanes:
            if lane[-1]["rec_out"] <= s["rec_in"]:
                lane.append(s)
                break
        else:
            lanes.append([s])
    for k, lane in enumerate(lanes[:2]):
        A[f"A{k + 2}"] = lane
    amb = float(style["sfx"].get("ambience", 0))
    wind = pick_sfx("wind")
    if amb > 0 and wind:
        A["A4"] = [{"kind": "ambience", "file": wind, "rec_in": 0, "rec_out": min(D, round(audio_len(wind) * F)), "rel_db": -22}]
    vo = ct["vo"]
    if vo:
        A["A5"] = [{"kind": "vo", "file": vo, "rec_in": round(0.3 * F), "rec_out": min(D, round((0.3 + audio_len(vo)) * F)), "rel_db": 0,
                    "duck_music_db": -10}]
    k = 0
    for tk in A:
        for it in A[tk]:
            k += 1
            it.setdefault("id", f"a{k:02d}")
            it.setdefault("src_in", 0)
    for d in degraded:
        markers.append({"frame": 0, "color": "Red", "name": "degraded", "note": f"{d['what']}: {d['why']}"})
        decide(jd, "M5", f"degraded {d['what']}: {d['why']}")
    if job["options"].get("markers") == "red":  # this job: red markers only (simplifications)
        markers = [m for m in markers if m["color"] == "Red"]
    v = v or latest(jd / "plan", "montage", ".json") + 1
    plan = {"version": v, "job": job["job"], "format": job["options"].get("format") or "reel", "width": W, "height": H,
            "fps": str(F), "duration_frames": D, "music_section": music["section"], "tempo": music["tempo"],
            "tracks": tracks, "v1_transitions": v1_transitions, "audio": A, "texts": texts, "markers": sorted(markers, key=lambda m: m["frame"]),
            "lut": None, "degraded": degraded, "style": {"source": style["source"], "early_frames": style["cuts"].get("early_frames_on_hits", 0)}}
    pd = jd / "plan"
    save_json(pd / f"montage_v{v}.json", plan)
    tr = [f"# Treatment v{v}: {job['job']}", "",
          f"- **Concept:** {job['inputs'].get('brief') or 'montage'}; order {order}.",
          f"- **Format:** {plan['format']} {W}x{H} @ {F} fps, {D / F:.1f} s.",
          f"- **Song section:** {music['section']['start']:.2f}-{music['section']['end']:.2f} s ({music['section']['why']}); {music['tempo']:.1f} BPM.",
          f"- **Arc:** hook ({items_v1[0]['why']}) -> build -> peak at the drop ({music.get('drop')} s) -> resolve/loop into the opener.",
          f"- **Cutting:** {len([i for i in items_v1])} V1 items, {len(items_v1) - 1} cuts; beats/shot x{factor} of style; "
          f"{punches} punch-in(s); stutter {'yes' if any('stutter_of' in i for i in items_v1) else 'no'}.",
          f"- **Text:** {text_mode}; {len(texts)} event(s).",
          f"- **Effects:** flashes {sum(1 for u in upper if u['kind'] == 'flash')}, grid {'yes' if any(u['kind'] == 'grid_cell' for u in upper) else 'no'}, grain {g}.",
          f"- **Grade:** {style['grade'].get('look')}; one LUT on V1.",
          f"- **SFX:** {', '.join(s['kind'] for s in sfx) or 'none'}{'; ambience bed' if 'A4' in A else ''}."]
    if degraded:
        tr.append("- **Degraded:** " + "; ".join(f"{d['what']} ({d['why']})" for d in degraded))
    (pd / "treatment.md").write_text("\n".join(tr) + "\n", encoding="utf-8")
    job["plan_version"] = v
    job["stage"] = "M5"
    save_job(jd, job)
    print("\n".join(tr))
    return v


# ---------------------------------------------------------------- validate

def cmd_validate(jd: Path, v: int | None, media: bool) -> int:
    v = v or latest(jd / "plan", "montage", ".json")
    p = load_json(jd / "plan" / f"montage_v{v}.json")
    F, D = int(parse_rate(p["fps"])), p["duration_frames"]
    errs, warns = [], []
    V1 = sorted(p["tracks"]["V1"], key=lambda x: x["rec_in"])
    if not V1 or V1[0]["rec_in"] != 0 or V1[-1]["rec_out"] != D:
        errs.append(f"V1 must cover 0..{D}")
    for a, b in zip(V1, V1[1:]):
        if a["rec_out"] != b["rec_in"]:
            errs.append(f"V1 gap/overlap between {a['id']} and {b['id']}")
        if (a["shot"] == b["shot"] or (a.get("parent") and a.get("parent") == b.get("parent"))) and not (b.get("punch_of") or b.get("stutter_of")):
            errs.append(f"jump cut / repeat: {a['id']} -> {b['id']} same shot")
    seen = {}
    for it in V1:
        if it["rec_out"] - it["rec_in"] < 6:
            errs.append(f"{it['id']} shorter than 6 frames")
        if it["shot"] in seen and not (it.get("punch_of") or it.get("stutter_of")):
            errs.append(f"shot {it['shot']} repeated ({seen[it['shot']]}, {it['id']})")
        seen.setdefault(it["shot"], it["id"])
    # beat sync
    music = load_json(jd / "music" / "music.json")
    bf = [round(b * F) for b in music["beats"]] + [round(h["t"] * F) for h in (music.get("drums") or []) + (music.get("hats") or [])]
    g_ = music.get("drum_grid")
    if g_:
        bf += [round((g_["phase"] + k * g_["unit"]) * F) for k in range(int(D / F / g_["unit"]) + 2)]
    hb = [round((a + b) / 2 * F) for a, b in zip(music["beats"], music["beats"][1:])]  # half-beats (stutters)
    early = p["style"].get("early_frames", 0)
    devs = []
    for it in V1[1:]:
        grid = bf + hb if it.get("stutter_of") else bf
        d = min(abs(it["rec_in"] - f) for f in grid)
        d_e = min(abs(it["rec_in"] + early - f) for f in grid) if early else d
        devs.append(min(d, d_e))
    if devs and max(devs) > 1:
        errs.append(f"cut off-beat by {max(devs)} frames")
    for tk, items in p["tracks"].items():
        if tk == "V1":
            continue
        its = sorted(items, key=lambda x: x["rec_in"])
        for a, b in zip(its, its[1:]):
            if a["rec_out"] > b["rec_in"]:
                errs.append(f"{tk}: overlap {a['id']} / {b['id']}")
        for u in its:
            if u["rec_in"] < 0 or u["rec_out"] > D or u["rec_out"] <= u["rec_in"]:
                errs.append(f"{tk}:{u['id']} out of range")
    v1_by_id = {it["id"]: it for it in V1}
    for tk, items in p["tracks"].items():
        for u in items:
            if u.get("kind") != "transition":
                continue
            rg = u["regen"]
            if rg["kind"] == "ramp":
                it = v1_by_id.get(rg["item"])
                if not it or (u["rec_in"], u["rec_out"]) != (it["rec_in"], it["rec_out"]):
                    errs.append(f"{tk}:{u['id']} ramp must cover its V1 item exactly")
            else:
                A, B = v1_by_id.get(rg["a"]), v1_by_id.get(rg["b"])
                N = u["rec_out"] - u["rec_in"]
                if not A or not B or A["rec_out"] != B["rec_in"] or u["rec_in"] != B["rec_in"] - N // 2:
                    errs.append(f"{tk}:{u['id']} insert not centred on the {rg.get('a')}->{rg.get('b')} cut")
    for d in p.get("v1_transitions", []):
        A, B = v1_by_id.get(d["a"]), v1_by_id.get(d["b"])
        if not A or not B or A["rec_out"] != B["rec_in"] or d["cut"] != B["rec_in"]:
            errs.append(f"dissolve {d['a']}->{d['b']} does not sit on a V1 cut")
    for tk, items in p["audio"].items():
        if tk not in ("A1", "A2", "A3", "A4", "A5"):
            errs.append(f"audio track {tk} not allowed")
        its = sorted(items, key=lambda x: x["rec_in"])
        for a, b in zip(its, its[1:]):
            if a["rec_out"] > b["rec_in"]:
                errs.append(f"{tk}: overlap {a['id']} / {b['id']}")
    for t in p["texts"]:
        if not 18 <= float(t["y"]) <= 66:
            warns.append(f"text {t['id']} y={t['y']}% near the IG UI (keep 18-66%)")
    if media:
        import subprocess
        for tk, items in list(p["tracks"].items()) + list(p["audio"].items()):
            for it in items:
                m = it.get("media") or it.get("file")
                if not m or not Path(m).exists():
                    errs.append(f"{tk}:{it['id']} media missing: {m}")
                    continue
                if tk.startswith("V") and "src_in" in it:
                    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                                        "stream=nb_read_packets", "-of", "csv=p=0", m], capture_output=True, text=True)
                    try:
                        nb = int(r.stdout.strip().split(",")[0])
                    except ValueError:
                        nb = None
                    if nb is not None and it["src_out"] > nb:
                        errs.append(f"{tk}:{it['id']} src_out {it['src_out']} > {nb} frames in {Path(m).name}")
                    if it["src_out"] - it["src_in"] != it["rec_out"] - it["rec_in"]:
                        errs.append(f"{tk}:{it['id']} source length != record length")
    res = {"version": v, "errors": errs, "warnings": warns, "v1_items": len(V1), "cuts": len(V1) - 1,
           "max_cut_offbeat_frames": max(devs) if devs else 0, "tracks": sorted(p["tracks"]), "audio": sorted(p["audio"])}
    print(json.dumps(res))
    return 1 if errs else 0


def cmd_shotlist(jd: Path, v: int | None) -> None:
    v = v or latest(jd / "plan", "montage", ".json")
    p = load_json(jd / "plan" / f"montage_v{v}.json")
    F = int(parse_rate(p["fps"]))
    for it in p["tracks"]["V1"]:
        s = it["source"]
        print(f"{it['id']:5} {it['rec_in'] / F:6.2f}-{it['rec_out'] / F:6.2f}s  {it['section']:6} {it['shot']:6} "
              f"{s['name'][:26]:26} src {s['t_in']:.2f}-{s['t_out']:.2f}{' slow x' + str(round(1 / s['speed'], 1)) if s['speed'] < 1 else ''}"
              f"{' zoom ' + str(it['zoom']) if it['zoom'] != 1 else ''}  {it['why'][:50]}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft")
    d.add_argument("job")
    d.add_argument("--version", type=int)
    d.add_argument("--order", choices=["story", "vibe"], help="override the job's order (variants)")
    d.add_argument("--pace", type=int, default=1, help="multiply beats per shot (2 = cut half as often; variants)")
    vv = sub.add_parser("validate")
    vv.add_argument("job")
    vv.add_argument("--version", type=int)
    vv.add_argument("--media", action="store_true")
    s = sub.add_parser("shotlist")
    s.add_argument("job")
    s.add_argument("--version", type=int)
    a = ap.parse_args()
    jd = job_path(a.job)
    if a.cmd == "draft":
        cmd_draft(jd, a.version, a.order, a.pace)
    elif a.cmd == "validate":
        sys.exit(cmd_validate(jd, a.version, a.media))
    else:
        cmd_shotlist(jd, a.version)


if __name__ == "__main__":
    main()
