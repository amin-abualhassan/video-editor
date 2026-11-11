"""Write work/source_script.md (timed source transcript + on-screen text inventory) and work/script_en.md
(original and English side by side, with timings) from the job's JSON files.

Usage: python tools/translate/scripts_md.py [--job <folder>] [--structure "free text for the structure section"]
"""
from __future__ import annotations

import argparse
import re

from tcommon import job_paths, load_json, target_text, variant_paths

FPS = 30.0


def anim_of(tr: dict | None) -> str:
    if not tr:
        return "-"
    vis = [(f, dx, dy) for f, a, s, dx, dy in zip(tr["f"], tr["alpha"], tr["score"], tr["dx"], tr["dy"]) if a > 0.3 and s >= 0.5]
    if not vis:
        return "fade"
    first = vis[0]
    fin = vis[-1]
    mv = []
    if abs(first[1]) >= 4:
        mv.append("slide in from " + ("right" if first[1] > 0 else "left"))
    if abs(first[2]) >= 3:
        mv.append("rise" if first[2] > 0 else "drop")
    a = tr["alpha"]
    dims = any(0.15 < x < 0.8 for x in a[len(a) // 3: 2 * len(a) // 3])
    s = "fade in/out" + (", " + ", ".join(mv) if mv else "") + (", dims while others highlight" if dims else "")
    return s


def plain(s: str) -> str:
    s = re.sub(r"<br\s*/?>", " / ", s)
    return re.sub(r"<[^>]+>", "", s).replace("{g}", "").replace("{b}", "")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", default=None)
    ap.add_argument("--structure", default="")
    ap.add_argument("--variant", default=None, help="write work/script_<variant>.md (German | English | target)")
    a = ap.parse_args()
    job = job_paths(a.job)
    W = job["work"]
    if a.variant and a.variant != "en":
        variant_md(job, a.variant)
        return
    probe = load_json(W / "probe.json")
    sc = load_json(W / "script_en.json")["segments"]
    inv = load_json(W / "inventory.json")
    tr = load_json(W / "tracks.json")
    man = {c["id"]: c for c in load_json(W / "tts" / "manifest.json")["clips"]}
    lay = load_json(W / "overlay_layout.json") if (W / "overlay_layout.json").exists() else {"events": {}}

    L = [f"# Source script — {probe['file'].split('/')[-1]}", "",
         f"{probe['width']}x{probe['height']} @ {probe['fps']} fps, {probe['nb_frames']} frames, {probe['duration_s']:.3f} s. "
         f"Source URL: {probe.get('url', '')}", "", "## Structure", "", a.structure or "(see decisions.md)", "",
         "## Timed transcript (German, corrected)", "", "| id | start | end | German |", "|---|---|---|---|"]
    for s in sc:
        L.append(f"| {s['id']} | {s['start']:.2f} | {s['end_de']:.2f} | {s['de']} |")
    L += ["", "## On-screen text inventory", "",
          "Boxes are ink boxes in source pixels [x0,y0,x1,y1]. Times are the measured visible window (opacity > 0.05).",
          "Burned-in speech captions are listed separately below.", "",
          "| id | visible (s) | frames | box | style | animation | German |", "|---|---|---|---|---|---|---|"]
    for e in inv["events"]:
        t = tr.get(e["id"])
        if t:
            on = [f for f, al, s in zip(t["f"], t["alpha"], t["score"]) if al > 0.05 and s >= 0.5]
            win = f"{on[0] / FPS:.2f}–{on[-1] / FPS:.2f}" if on else f"{e['t0']}–{e['t1']}"
            frs = f"{on[0]}–{on[-1]}" if on else "-"
            box = t.get("ink_box") or e["box"]
        else:
            win, frs, box = f"{e['t0']}–{e['t1']}", "-", e["box"]
        font = {"anton": "Anton (condensed bold caps)", "it": "EB Garamond Italic", "serif": "EB Garamond"}[e["font"]]
        col = re.findall(r"class='([a-z ]+)'", e["en"])
        style = f"{font}, {lay['events'].get(e['id'], {}).get('S', '?')} px, {e['align']}"
        if e.get("glow"):
            style += ", soft glow"
        if e.get("kind") == "cite":
            style += ", gold letter-spaced caps lead-in + grey italic, on faint dark band"
        if e.get("clip"):
            style += ", inside dark box with gold 2 px border, radius ~10"
        if col:
            style += ", colours: " + "/".join(sorted(set(" ".join(col).split()) - {"anton", "it", "serif"}))
        L.append(f"| {e['id']} | {win} | {frs} | {box} | {style} | {anim_of(t)} | {e['de']} |")
    L += ["", "### Burned-in speech captions", "",
          "Karaoke captions of the narration, bottom centre (baseline y ≈ 1410), Anton 64.7 px, white with gold "
          "(Arabic-related) or blue-grey (German-related) keywords, soft dark shadow. A phrase of 2–5 words cuts in "
          "on its first word with the other words at ~30 % opacity; each word lights to 100 % within ~0.1 s of being "
          "spoken; the phrase cuts out when the next one starts. Present 0.0–161.9 s and briefly at 168.0 s.", "",
          "### Left untouched", "", "Lichtverse logo (top), all Arabic script, the 47/47 numbers and table numbers, "
          "transliterations (kataba, kātib …), the K-T-B / MU-Ā-A box labels, LICHTVERSE-VERLAG.DE, the photographed "
          "book covers, all non-text graphics (brains, dot grids, arcs, icons)."]
    (W / "source_script.md").write_text("\n".join(L) + "\n", encoding="utf-8")

    E = ["# English script", "", "Voice: ElevenLabs " + load_json(W / "tts" / "manifest.json")["model"] +
         ", voice " + load_json(W / "tts" / "manifest.json")["voice"] + ". Each clip starts at its original segment start.", "",
         "## Speech", "", "| id | DE start–end | EN start–end | German | English | fit |", "|---|---|---|---|---|---|"]
    for s in sc:
        c = man.get(s["id"], {})
        fit = f"speed {c['speed']}" if c.get("speed", 1) != 1 else ""
        if not s.get("caption", True):
            fit = (fit + ", " if fit else "") + "no caption (book reveal)"
        E.append(f"| {s['id']} | {s['start']:.2f}–{s['end_de']:.2f} | {c.get('start', 0):.2f}–{c.get('end', 0):.2f} | "
                 f"{s['de']} | {plain(s['en'])} | {fit} |")
    E += ["", "## On-screen text", "", "| id | visible (s) | German | English |", "|---|---|---|---|"]
    for e in inv["events"]:
        t = tr.get(e["id"])
        on = [f for f, al, s in zip(t["f"], t["alpha"], t["score"]) if al > 0.05 and s >= 0.5] if t else []
        win = f"{on[0] / FPS:.2f}–{on[-1] / FPS:.2f}" if on else f"{e['t0']}–{e['t1']}"
        en = plain(e["en"]) if e["en"] != "SOURCES_HTML" else "(English sources list)"
        E.append(f"| {e['id']} | {win} | {e['de']} | {en} |")
    (W / "script_en.md").write_text("\n".join(E) + "\n", encoding="utf-8")
    print(f"wrote {W / 'source_script.md'} and {W / 'script_en.md'}")


def variant_md(job: dict, variant: str) -> None:
    """German, English and the variant side by side, with timings."""
    W = job["work"]
    vp = variant_paths(job, variant)
    de_en = {x["id"]: x for x in load_json(W / "script_en.json")["segments"]}
    sc = load_json(vp["script"])["segments"]
    man_d = load_json(vp["tts"] / "manifest.json")
    man = {c["id"]: c for c in man_d["clips"]}
    inv_en = {e["id"]: e for e in load_json(W / "inventory.json")["events"]}
    inv_v = load_json(vp["inventory"])
    tr = load_json(W / "tracks.json")
    L = [f"# Script — German / English / {vp['tag']}", "",
         f"Voice: ElevenLabs {man_d['model']}, voice {man_d['voice']}, language_code {man_d.get('language_code')}. "
         "Each clip starts at its original German segment start.", "",
         "## Speech", "", f"| id | DE start–end | {vp['tag']} start–end | German | English | {vp['tag']} | fit |",
         "|---|---|---|---|---|---|---|"]
    for x in sc:
        c = man.get(x["id"], {})
        fit = []
        if c.get("tempo", 1) != 1:
            fit.append(f"atempo {c['tempo']}")
        if not c.get("stitched", True):
            fit.append("unstitched")
        if not x.get("caption", True):
            fit.append("no caption (book reveal)")
        L.append(f"| {x['id']} | {x['start']:.2f}–{x['end_de']:.2f} | {c.get('start', 0):.2f}–{c.get('end', 0):.2f} | {x['de']} | "
                 f"{plain(de_en[x['id']]['en']) if x['id'] in de_en else ''} | {plain(target_text(x))} | {', '.join(fit)} |")
    L += ["", "## On-screen text", "", f"| id | visible (s) | German | English | {vp['tag']} |", "|---|---|---|---|---|"]
    for e in inv_v["events"]:
        t = tr.get(e["id"])
        on = [f for f, al, s_ in zip(t["f"], t["alpha"], t["score"]) if al > 0.05 and s_ >= 0.5] if t else []
        win = f"{on[0] / FPS:.2f}–{on[-1] / FPS:.2f}" if on else f"{e['t0']}–{e['t1']}"
        en = inv_en[e["id"]]["en"]
        en = plain(en) if en != "SOURCES_HTML" else "(English sources list)"
        tx = e.get("tx", "")
        tx = plain(tx) if tx != "SOURCES_HTML" else f"({vp['tag']} sources list)"
        L.append(f"| {e['id']} | {win} | {e['de']} | {en} | {tx} |")
    vp["md"].write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {vp['md']}")


if __name__ == "__main__":
    main()
