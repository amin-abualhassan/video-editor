"""Job-specific review pass for edinburgh-cannonball (applied after `plan.py draft`), then a cut audit.

- opener = c08s1 (bagpiper, Royal Mile), closer = c52s1 (Dugald Stewart Monument): loop
- whip on the drop cut, zoom on the strongest late snare cut (both neighbours >= 8 frames), short whoosh on each
- up to 2 short dissolves (8 frames) in the drumless intro
- riser = last 2.5 s before the drop; title EDINBURGH 2.5 s over the opener
- audit: every cut vs the nearest real kick/snare/hat or drum-grid point (must be <= 1 frame)

Usage: python projects/edinburgh-cannonball/review.py <plan version>
"""
import json
import subprocess
import sys

jd = "C:/Users/Vector/Movies/video-editor/projects/edinburgh-cannonball"
F = 24
v = sys.argv[1]
p = json.load(open(f"{jd}/plan/montage_v{v}.json", encoding="utf-8"))
m = json.load(open(f"{jd}/music/music.json", encoding="utf-8"))
cat = {s["id"]: s for s in json.load(open(f"{jd}/catalog.json", encoding="utf-8"))["shots"]}
V = p["tracks"]["V1"]


def setshot(it, sid):
    s = cat[sid]
    t = s.get("tags") or {}
    b = t.get("best") or [0.2, s["dur"] - 0.2]
    L = (it["rec_out"] - it["rec_in"]) / F
    speed = F / s["fps"]
    need = L * speed
    a, z = max(0, b[0]), min(s["dur"], b[1])
    st = a + max(0, ((z - a) - need) / 2)
    it.update({"shot": sid, "parent": sid, "why": f"{t.get('subject')}; hero {t.get('hero')} (review)"})
    it["source"].update({"file": s["file"], "name": s["name"], "shot_t0": s["t0"], "t_in": round(s["t0"] + st, 3),
                         "t_out": round(s["t0"] + st + need, 3), "speed": speed, "fps": s["fps"]})
    for k in ("media", "src_in", "src_out", "transform"):
        it.pop(k, None)


parents = [it.get("parent", it["shot"]) for it in V]
spare = sorted([s for s in cat.values() if s["id"] not in parents and "reject" not in ((s.get("tags") or {}).get("flags") or [])
                and ((s.get("tags") or {}).get("hero") or 0) >= 2], key=lambda s: -((s.get("tags") or {}).get("hero") or 0))
freed = [x.get("parent", x["shot"]) for x in (V[0], V[-1]) if x.get("parent", x["shot"]) not in ("c08s1", "c52s1")]
for it in V[1:-1]:  # the opener/closer takes move to the ends; whatever held the ends takes their slot
    if it.get("parent", it["shot"]) in ("c08s1", "c52s1"):
        setshot(it, freed.pop(0) if freed else spare.pop(0)["id"])
setshot(V[0], "c08s1")
setshot(V[-1], "c52s1")
for x, y in zip(V, V[1:]):  # no same-take neighbours after the swaps
    if x.get("parent") == y.get("parent"):
        setshot(y, spare.pop(0)["id"])

acc = {round(h["t"] * F): h for h in m["drums"] if h["s"] >= 0.12}
drop_f = min((round(b * F) for b in m["beats"]), key=lambda f: abs(f - m["drop"] * F))
cuts = [(A, B) for A, B in zip(V, V[1:]) if min(A["rec_out"] - A["rec_in"], B["rec_out"] - B["rec_in"]) >= 8]
c_drop = min(cuts, key=lambda ab: abs(ab[1]["rec_in"] - drop_f))
late = [ab for ab in cuts if ab[1]["rec_in"] > drop_f + F * 8 and ab[1]["rec_in"] in acc and acc[ab[1]["rec_in"]]["kind"] == "snare"]
c_zoom = max(late, key=lambda ab: acc[ab[1]["rec_in"]]["s"]) if late else cuts[len(cuts) * 3 // 4]
calm = [ab for ab in zip(V, V[1:]) if ab[1]["rec_in"] < round(3.45 * F)
        and min(ab[0]["rec_out"] - ab[0]["rec_in"], ab[1]["rec_out"] - ab[1]["rec_in"]) >= 7][:2]


def whipdir(A):
    sa = cat[A.get("parent", A["shot"])]
    fl = ((sa.get("tags") or {}).get("flags") or [])
    d = next((x.split("-")[1] for x in fl if x.startswith("motion-")), None) or sa["motion"]["dir"]
    return d if d in ("left", "right", "up", "down") else "left"


for tk in [k for k in p["tracks"] if k != "V1"]:
    p["tracks"][tk] = [u for u in p["tracks"][tk] if u.get("kind") != "transition"]
p["tracks"] = {k: vv for k, vv in p["tracks"].items() if vv}
upper = [p["tracks"].pop(k) for k in sorted([k for k in p["tracks"] if k != "V1"], key=lambda k: int(k[1:]))]
p["tracks"]["V2"] = []  # transition lane just above V1; everything else stacks from V3
for n, its in enumerate(upper):
    p["tracks"][f"V{n + 3}"] = its
for n, ((A, B), kind) in enumerate([(c_drop, "whip"), (c_zoom, "zoom")]):
    c = B["rec_in"]
    rg = {"tool": "transitions", "kind": kind, "a": A["id"], "b": B["id"], "cut": c, "frames": 8}
    if kind == "whip":
        rg["direction"] = whipdir(A)
    p["tracks"]["V2"].append({"id": f"tr{n + 1}", "kind": "transition", "lane": "transition", "rec_in": c - 4, "rec_out": c + 4,
                              "composite": "Normal", "opacity": 100, "regen": rg})
N = 8
p["v1_transitions"] = [{"kind": "dissolve", "a": A["id"], "b": B["id"], "cut": B["rec_in"], "frames": N,
                        "rec_in": B["rec_in"] - N // 2, "rec_out": B["rec_in"] - N // 2 + N} for A, B in calm]


def alen(x):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", x],
                                capture_output=True, text=True).stdout.strip())


wh = "C:/Users/Vector/Movies/video-editor/library/sfx/hyperframes/whoosh-short.mp3"
L = round(min(1.0, alen(wh)) * F)
for tk in list(p["audio"]):
    p["audio"][tk] = [x for x in p["audio"][tk] if x["kind"] != "whoosh"]
ri = next((x for tk in p["audio"] for x in p["audio"][tk] if x["kind"] == "riser"), None)
if ri:
    ri.update({"rec_in": drop_f - 60, "rec_out": drop_f, "src_offset_s": round(max(0, alen(ri["file"]) - 2.5), 3)})
p["audio"] = {k: vv for k, vv in p["audio"].items() if vv}
p["audio"]["A3"] = [{"id": f"a_wh{n}", "kind": "whoosh", "file": wh, "rec_in": max(0, u["regen"]["cut"] - L // 2),
                     "rec_out": max(0, u["regen"]["cut"] - L // 2) + L, "rel_db": -12, "src_in": 0} for n, u in enumerate(p["tracks"]["V2"])]
for tk, its in p["tracks"].items():
    for u in its:
        if u.get("kind") == "text":
            u["rec_out"] = u["rec_in"] + 60
for t in p["texts"]:
    t["rec_out"] = t["rec_in"] + 60
json.dump(p, open(f"{jd}/plan/montage_v{v}.json", "w", encoding="utf-8"), indent=2)

# audit
hits = [(h["t"], h["kind"]) for h in m["drums"] if h["s"] >= 0.12] + [(h["t"], "hat") for h in m["hats"] if h["s"] >= 0.12]
g = m["drum_grid"]
gridpts = [g["phase"] + k * g["unit"] for k in range(int(27.3 / g["unit"]) + 2)]
rows = []
for it in V[1:]:
    t = it["rec_in"] / F
    h = min(hits, key=lambda x: abs(x[0] - t))
    gp = min(gridpts, key=lambda x: abs(x - t))
    on_hit = abs(h[0] - t) <= 1.0 / F  # a real kick/snare/hat within a frame counts as the hit, else the grid point
    rows.append((round(t, 3), h[1] if on_hit else "grid", round((abs(h[0] - t) if on_hit else abs(gp - t)) * 1000, 1)))
offs = [r[2] for r in rows]
kinds = {k: sum(1 for r in rows if r[1] == k) for k in ("kick", "snare", "hat", "grid")}
json.dump({"cuts": rows, "max_ms": max(offs), "mean_ms": round(sum(offs) / len(offs), 1), "by_kind": kinds}, open(f"{jd}/qa/cut_audit_v{v}.json", "w"), indent=0)
lens = [(it["rec_out"] - it["rec_in"]) / F for it in V]
print(f"shots {len(V)}, cuts {len(rows)}, avg shot {sum(lens) / len(lens):.2f}s (min {min(lens):.2f}, max {max(lens):.2f}) | cuts on {kinds} | "
      f"max offset {max(offs)} ms, mean {round(sum(offs) / len(offs), 1)} ms (1 frame = 41.7 ms)")
print("opener", V[0]["shot"], "closer", V[-1]["shot"], "| whip", round(c_drop[1]["rec_in"] / F, 2), "zoom", round(c_zoom[1]["rec_in"] / F, 2),
      "| dissolves", [round(d["cut"] / F, 2) for d in p["v1_transitions"]], "| distinct takes", len({it.get('parent', it['shot']) for it in V}))
