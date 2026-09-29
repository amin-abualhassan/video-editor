"""Job-specific review pass for edinburgh-outro (applied after `plan.py draft`), then a cut audit.

The draft's cut grid is kept (bars -> build snares -> snare roll -> climax backbeats); the shots are
re-assigned by hand to the arc:
  3-bar pickup: dark, quiet details (dissolves)      -> bar 4 swell: bright castle reveal + EDINBURGH
  phrase 1: daytime city, one shot per bar            -> phrase 2: greenery, castle, flags; towers on the snare roll
  climax (bar 20): castle lit gold on the hit -> golden-hour city -> dusk/night silhouettes -> monument at dusk (fade)

Usage: python projects/edinburgh-outro/review.py <plan version>
"""
import json
import sys

jd = "C:/Users/Vector/Movies/video-editor/projects/edinburgh-outro"
F = 24
v = sys.argv[1]
p = json.load(open(f"{jd}/plan/montage_v{v}.json", encoding="utf-8"))
m = json.load(open(f"{jd}/music/music.json", encoding="utf-8"))
cat = {s["id"]: s for s in json.load(open(f"{jd}/catalog.json", encoding="utf-8"))["shots"]}
V = p["tracks"]["V1"]

SEQ = (["c48", "c03", "c45",                                   # pickup (bars 1-3); v1 had c07 (soft, blurry railing blobs)
        "c05",                                                 # bar 4 reveal + title
        "c18", "c08", "c14", "c02", "c13", "c01", "c40",       # phrase 1, a bar each
        "c36", "c34", "c33", "c29", "c31", "c06", "c12", "c37", "c46", "c38",   # phrase 2
        "c22", "c35", "c17",                                   # snare roll: flags + towers
        "c19",                                                 # CLIMAX hit: castle lit gold
        "c28", "c16", "c09", "c18", "c39", "c20", "c14", "c42", "c30", "c41", "c49",   # golden-hour city
        "c24", "c21", "c23", "c55", "c53", "c26", "c27", "c54", "c24",                # dusk -> night (v1 had c50: a blue-sky spire)
        "c52"])                                                # monument at dusk through the fade
SEQ = [s + "s1" for s in SEQ]
assert len(SEQ) == len(V), f"{len(SEQ)} shots for {len(V)} slots"


def setshot(it, sid, k, n):
    """Moment k of n inside the take's best window (a second use of a take shows a different moment)."""
    s = cat[sid]
    t = s.get("tags") or {}
    b = t.get("best") or [0.2, s["dur"] - 0.2]
    L = (it["rec_out"] - it["rec_in"]) / F
    speed = F / s["fps"]
    need = L * speed
    a, z = max(0, b[0]), min(s["dur"], b[1])
    c = a + (k + 0.5) * (z - a) / n
    st = min(max(a, c - need / 2), z - need) if z - a >= need else max(0.0, a - (need - (z - a)) / 2)
    it.update({"shot": sid if n == 1 else f"{sid}_{k + 1}", "parent": sid, "why": f"{t.get('subject')}; hero {t.get('hero')} (review)", "reframe": {"mode": "none"}})
    it["source"].update({"file": s["file"], "name": s["name"], "shot_t0": s["t0"], "t_in": round(s["t0"] + st, 3),
                         "t_out": round(s["t0"] + st + need, 3), "speed": speed, "fps": s["fps"]})
    for key in ("media", "src_in", "src_out", "transform"):
        it.pop(key, None)


uses = {s: SEQ.count(s) for s in SEQ}
seen = {}
for it, sid in zip(V, SEQ):
    setshot(it, sid, seen.get(sid, 0), uses[sid])
    seen[sid] = seen.get(sid, 0) + 1
for x, y in zip(V, V[1:]):
    assert x["parent"] != y["parent"], ("adjacent same take", x["id"], y["id"])

# calm dissolves: into bars 2 and 3 of the pickup (16 f) and at the phrase-2 downbeat (12 f); the reveal and climax are hard cuts
p["v1_transitions"] = []
for a_, b_, n in ((0, 1, 16), (1, 2, 16), (10, 11, 12)):
    A, B = V[a_], V[b_]
    c = B["rec_in"]
    p["v1_transitions"].append({"kind": "dissolve", "a": A["id"], "b": B["id"], "cut": c, "frames": n,
                                "rec_in": c - n // 2, "rec_out": c - n // 2 + n})

# title on the bar-4 reveal: in a few frames after the cut, out just before bar 5
t_in, t_out = V[3]["rec_in"] + 6, V[4]["rec_in"] - 3
for t in p["texts"]:
    t.update({"rec_in": t_in, "rec_out": t_out, "times": [0.1]})
for tk, its in p["tracks"].items():
    for u in its:
        if u.get("kind") == "text":
            u.update({"rec_in": t_in, "rec_out": t_out})
json.dump(p, open(f"{jd}/plan/montage_v{v}.json", "w", encoding="utf-8"), indent=2)

# audit: every cut vs a real kick/snare (>= 0.35) within a frame, else the bar/pulse grid (pre-drum part)
hits = [(h["t"], h["kind"], h["s"]) for h in m["drums"] if h["s"] >= 0.35]
g = m["drum_grid"]
rows = []
for it in V[1:]:
    t = it["rec_in"] / F
    h = min(hits, key=lambda x: abs(x[0] - t))
    gp = g["phase"] + round((t - g["phase"]) / g["unit"]) * g["unit"]
    on_hit = abs(h[0] - t) <= 1.0 / F
    bar = abs(((t - g["phase"]) / g["bar"]) - round((t - g["phase"]) / g["bar"])) * g["bar"] < 1.0 / F
    rows.append((round(t, 3), h[1] if on_hit else ("bar" if bar else "pulse"), round((abs(h[0] - t) if on_hit else abs(gp - t)) * 1000, 1)))
offs = [r[2] for r in rows]
kinds = {k: sum(1 for r in rows if r[1] == k) for k in ("kick", "snare", "bar", "pulse")}
json.dump({"cuts": rows, "max_ms": max(offs), "mean_ms": round(sum(offs) / len(offs), 1), "by_kind": kinds},
          open(f"{jd}/qa/cut_audit_v{v}.json", "w"), indent=0)
lens = [(it["rec_out"] - it["rec_in"]) / F for it in V]
print(f"shots {len(V)}, cuts {len(rows)}, avg {sum(lens) / len(lens):.2f}s (min {min(lens):.2f}, max {max(lens):.2f}) | cuts on {kinds} | "
      f"max offset {max(offs)} ms, mean {round(sum(offs) / len(offs), 1)} ms (1 frame = 41.7 ms) | distinct takes {len(set(SEQ))}")
print("climax cut at", round(V[24]["rec_in"] / F, 3), "s, shot", V[24]["shot"], "| title", t_in, "-", t_out, "| dissolves", [d["cut"] for d in p["v1_transitions"]])
