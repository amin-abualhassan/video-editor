"""Step 6b: build the HyperFrames composition with every English text event + karaoke captions, then render it
as a transparent overlay (ProRes 4444 MOV with alpha, source resolution and exact fps).

Layout per event (from the source, measured):
  - font size: from the original German `ref` string's ink width (PIL, same font) unless `size` is given;
  - first-line baseline: ink top of the original minus the ref's cap/ascender offset; Chrome baseline offset
    calibrated per font (Anton 0.92, EB Garamond 0.86 of the size at line-height 1);
  - x: centre / left edge / right edge of the original ink box (align);
  - shrink-to-fit when the English is wider than the allowed width (maxw or 1.15x the original).
Animation per event: per-frame opacity and (dx, dy) from work/tracks_clean.json (else tracks.json), set on one
paused GSAP timeline. Captions: phrases of <= 4 words / 24 chars from work/words_en.json; phrase on at its first
word, words go 30% -> 100% opacity at their spoken start, phrase off at the next phrase (or 0.45 s after its last
word when a pause follows).

Usage:
  python tools/translate/overlay.py [--job <folder>] [--snapshot 15.6,52.6] [--render] [--only-build]
Writes work/hf_overlay/ (index.html, fonts, gsap) and work/overlay.mov (ProRes 4444 + alpha) when --render.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

from tcommon import HF, LIBRARY, MONTAGE_PY, ensure, job_paths, load_json, save_json, variant_paths

FONTS = {"anton": ("Anton-Regular.ttf", "Anton", "normal", 0.92),
         "it": ("EBGaramond-Italic-Variable.ttf", "EBG", "italic", 0.86),
         "serif": ("EBGaramond-Variable.ttf", "EBG", "normal", 0.86)}
CITE = {"size": 23.7, "lh": 30.0}
CAPTION = {"size": 64.7, "baseline": 1409.5, "cx": 539.0, "maxw": 880, "dim": 0.3}
# Right-to-left variants (Arabic): one clean free Arabic font (Cairo, OFL) for every role. Sizes relative to the
# original's measured size per role; Chrome baseline at line-height 1 = 1.08 x size (calibrated snapshot).
RTL = {"font": "Cairo-Variable.ttf", "r": 1.08, "scale": {"anton": 1.0, "it": 0.85, "serif": 0.85},
       "cite": 20.0, "cite_lh": 30.0, "sources": 20.0, "caption": 62.0}
CSS_RTL = """
@font-face{font-family:"Cairo";src:url("fonts/Cairo-Variable.ttf");font-weight:200 1000}
.ev{direction:rtl}
.anton{font-family:"Cairo";font-weight:900}
.it,.serif{font-family:"Cairo";font-style:normal;font-weight:500}
.caps{font-family:"Cairo";letter-spacing:0;font-weight:700}
#cap{font-family:"Cairo";font-weight:800;direction:rtl}
.src{direction:rtl;text-align:right}
.src .b,.src .n{padding-left:0;padding-right:18px;text-indent:-18px}
.src .n{font-style:normal}
.src .lat{display:block;direction:ltr;text-align:right;font-size:0.92em;color:#CFCAC0}
bdi{unicode-bidi:isolate}
"""
# Left-to-right variants whose script the original fonts don't cover: per-role font swap. k keeps the original's
# cap height (Anton cap 0.859 em); r = Chrome baseline at line-height 1 from the font's typo metrics.
LANG_FONTS = {"ru": {"anton": {"file": "SofiaSansExtraCondensed-Variable.ttf", "family": "SofiaXC", "weight": 900,
                               "r": 0.80, "k": 1.311}}}
MAX_SHRINK = 0.90  # a translated text may be set at most 10 % smaller than the original; beyond that, reword


def swap(kind: str, lang: str | None) -> dict | None:
    return LANG_FONTS.get(lang or "", {}).get(kind)


def css_swaps(lang: str | None) -> str:
    out = []
    for kind, f in LANG_FONTS.get(lang or "", {}).items():
        out.append(f'@font-face{{font-family:"{f["family"]}";src:url("fonts/{f["file"]}");font-weight:1 1000}}')
        out.append(f'.{kind}{{font-family:"{f["family"]}";font-weight:{f["weight"]}}}')
        out.append(f'.ev .{kind}{{font-size:{f["k"]}em}}')  # inline spans keep the surrounding cap height
        if kind == "anton":
            out.append(f'#cap{{font-family:"{f["family"]}";font-weight:{f["weight"]}}}')
    return "\n".join(out)


NNBSP, THIN = " ", " "


def typo_html(s: str, lang: str | None = None) -> str:
    """French narrow no-break space (U+202F) -> thin space (U+2009, which Anton and EB Garamond have) glued to the
    following character in a no-wrap span: same look, no fallback font, no line break before ! ? : ; or ».
    Russian (text nodes only): a dash never starts a line (no-break space before it) and hyphenated words never
    break at the hyphen (3D-графика, пресс-релиз)."""
    s = re.sub(NNBSP + r"(\S)", lambda m: f"<span class='nb'>{THIN}{m.group(1)}</span>", s)
    if lang == "ru":
        parts = re.split(r"(<[^>]+>)", s)
        for i, p in enumerate(parts):
            if p.startswith("<"):
                continue
            p = re.sub(r" ([—–]) ", " \\1 ", p)
            parts[i] = re.sub(r"(\w+(?:-\w+)+)", r"<span class='nb'>\1</span>", p)
        s = "".join(parts)
    return s
SOURCES_HTML = (
    "<div class='src'>"
    "<p class='b'>• X. Wei, H. Adamson, M. Schwendemann, T. Goucha, A. D. Friederici, A. Anwander: “Native language differences "
    "in the structural connectome of the human brain”, <i>NeuroImage</i> 270 (2023) 119955 · Max Planck Institute for Human "
    "Cognitive and Brain Sciences, Leipzig (47 + 47 participants, p. 3; explanation pp. 7–9)</p>"
    "<p class='b'>• MPI CBS, press release “Our native language shapes the brain wiring”, 16 Mar 2023</p>"
    "<p class='b'>• Sībawayh, <i>al-Kitāb</i> 4/68: form <i>fāʿala</i> = action between two parties</p>"
    "<p class='b'>• Root k-t-b and patterns: basic Arabic grammar · Idea based on: Arabic 101, “Why Neuroscientists Are "
    "Telling People to Learn Arabic” (YouTube)</p>"
    "<p class='n'>The study measures connections in the brain, not performance. Our own 3D graphics, no brain images "
    "from the study.</p></div>")

CSS = """
@font-face{font-family:"Anton";src:url("fonts/Anton-Regular.ttf")}
@font-face{font-family:"EBG";src:url("fonts/EBGaramond-Variable.ttf");font-style:normal;font-weight:400 800}
@font-face{font-family:"EBG";src:url("fonts/EBGaramond-Italic-Variable.ttf");font-style:italic;font-weight:400 800}
html,body{margin:0;background:transparent}
#root{position:relative;width:__W__px;height:__H__px;overflow:hidden}
.ev{position:absolute;white-space:nowrap;opacity:0;will-change:opacity,transform}
.ev.wrap{white-space:normal}
.anton{font-family:"Anton";font-style:normal;font-weight:400}
.it{font-family:"EBG";font-style:italic;font-weight:400}
.serif{font-family:"EBG";font-style:normal;font-weight:400}
.ev .anton{line-height:0}
.gold{color:__gold__}.blue{color:__blue__}.white{color:__white__}.cream{color:__cream__}
.grey{color:__grey__}.muted{color:__muted__}.goldit{color:__goldit__}
.glow{text-shadow:0 0 10px color-mix(in srgb,currentColor 55%,transparent),0 0 26px color-mix(in srgb,currentColor 28%,transparent)}
.caps{font-family:"EBG";font-style:normal;font-weight:500;letter-spacing:0.07em;color:__gold__}
.cite{color:__grey__;text-align:center}
.src p{margin:0 0 8px 0}.src .b{padding-left:18px;text-indent:-18px;color:#E2DED2}.src .n{font-style:italic;color:__grey__;padding-left:18px;text-indent:-18px}
#cap{position:absolute;left:0;width:__W__px;text-align:center;font-family:"Anton";white-space:nowrap}
.ph{position:absolute;left:0;width:100%;opacity:0}
.w{opacity:__dim__;text-shadow:0 2px 6px rgba(0,0,0,0.55)}
.cw{color:#FFFFFF}.cg{color:__gold__}.cb{color:__blue__}
.nb{white-space:nowrap}
"""


def pil_font(kind: str, size: float = 100, lang: str | None = None):
    """PIL font of a role; with `lang`, the language's swap font (variable fonts set to the swap weight)."""
    from PIL import ImageFont
    sw = swap(kind, lang)
    f = ImageFont.truetype(str(LIBRARY / "fonts" / (sw["file"] if sw else FONTS[kind][0])), int(round(size)))
    if sw and sw.get("weight"):
        f.set_variation_by_axes([sw["weight"]])
    return f


def text_of(h: str) -> str:
    t = re.sub(r"<br\s*/?>", "\n", h)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t)


def curve(tr: dict, fps: float):
    """(frame, opacity, dx, dy) with smoothing / quantisation."""
    import numpy as np
    from scipy.ndimage import median_filter
    f = np.array(tr["f"])
    al = np.clip(np.array(tr["alpha"], float), 0, 1.2)
    al = np.where(np.array(tr["score"]) >= 0.5, al, 0.0)  # score gate: only while the tracked patch is this text
    al = median_filter(al, 3, mode="nearest")
    al = np.where(al >= 0.93, 1.0, al)
    al = np.where(al <= 0.05, 0.0, al)
    al = np.clip(np.round(al / 0.02) * 0.02, 0, 1)
    ok = (np.array(tr["score"]) >= 0.55) & (np.array(tr["alpha"]) >= 0.15)
    dx = np.array(tr["dx"], float); dy = np.array(tr["dy"], float)
    if ok.any():
        idx = np.where(ok)[0]
        near = idx[np.abs(np.arange(len(f))[:, None] - idx[None, :]).argmin(1)]
        dx, dy = dx[near], dy[near]
    else:
        dx[:] = 0; dy[:] = 0
    dx = median_filter(dx, 3, mode="nearest"); dy = median_filter(dy, 3, mode="nearest")
    # a lone shift of the template on a faint frame is noise: hold steady unless it persists 3+ frames
    return [(int(a), float(b), int(c), int(d)) for a, b, c, d in zip(f, al, dx, dy)]


def layout(e: dict, tr: dict | None, lang: str | None = None) -> dict:
    """Size and position of one event. S comes from the original German ink (original font); the target text
    (tx, else en) is measured in the font it will be set in (a language swap is scaled by k to the same cap height)."""
    kind = e["font"]
    sw = swap(kind, lang)
    ink = (tr or {}).get("ink_box") or e["box"]
    if e.get("kind") == "cite":
        S = CITE["size"]
    elif e.get("kind") == "sources":
        S = e.get("size") or 23.9
    elif e.get("size"):
        S = float(e["size"])
    else:
        ref = e.get("ref") or text_of(e["en"])
        b = pil_font(kind).getbbox(ref, anchor="ls")
        S = (ink[2] - ink[0]) / max(1, b[2] - b[0]) * 100
    if e["id"] == "e21":
        S = 45.5
    lh = e.get("lh", 1.0)
    S_orig = S
    if sw:
        S = S * sw["k"]
    out = {"S": round(S, 2), "lh": lh, "S_orig": round(S_orig, 2)}
    # RTL text is shaped and fitted in the browser (PIL can't shape Arabic), so only LTR targets are measured here
    tgt = e["en"] if lang == "ar" else (e.get("tx") or e["en"])
    en_plain = text_of(tgt if tgt != "SOURCES_HTML" else "").replace(NNBSP, THIN).split("\n")
    # width check / shrink-to-fit
    fnt = pil_font(kind, 100, lang)
    widths = [fnt.getlength(x) * S / 100 for x in en_plain]
    if e.get("tracking"):
        widths = [w + len(x) * e["tracking"] * S for w, x in zip(widths, en_plain)]
    ow = ink[2] - ink[0]
    maxw = e.get("maxw")
    if not maxw:
        if e.get("clip"):
            maxw = e["clip"][2] - ink[0] - 8
        elif "keepout" in e:
            maxw = e["keepout"][0][0] - ink[0] - 8
        elif e["align"] == "center":
            maxw = min(1000, max(ow * 1.15, ow + 60))
        else:
            maxw = ow * 1.3
    if e.get("kind") in ("cite", "sources"):
        maxw = None
    out["maxw"] = round(maxw, 1) if maxw else None
    out["ink"] = list(ink)
    if maxw and max(widths) > maxw:
        out["S"] = round(S * maxw / max(widths), 2)
        out["shrunk"] = round(maxw / max(widths), 3)
    S2 = out["S"]
    r = sw["r"] if sw else FONTS[kind][3]
    if e.get("kind") == "cite":
        n_lines_src = max(1, round((ink[3] - ink[1] + 8) / CITE["lh"]))
        out.update({"mode": "cite", "cx": (ink[0] + ink[2]) / 2, "cy": (ink[1] + ink[3]) / 2, "w": e.get("width", 800),
                    "lines_src": n_lines_src})
        return out
    if e.get("kind") == "sources":
        out.update({"mode": "sources", "x": 120, "top": 462, "w": 830})
        return out
    ref = e.get("ref") or en_plain[0]
    b = pil_font(kind).getbbox(ref, anchor="ls")
    base = ink[1] - b[1] * S_orig / 100       # baseline of the original first line
    top = base - ((lh - 1) / 2 + r) * S2     # css top of the line box
    if e["align"] == "center":
        out.update({"mode": "center", "cx": (ink[0] + ink[2]) / 2, "top": top})
    elif e["align"] == "left":
        out.update({"mode": "left", "x": ink[0] - b[0] * S_orig / 100, "top": top})
    else:
        out.update({"mode": "right", "x": ink[2], "top": top})
    out["base"] = round(base, 1)
    return out


# words a Russian / French caption phrase must not end on (they belong with the next word)
GLUE = {"ru": set("в во и а но не ни на с со к ко о об от до по за из у для как что же бы ли то при без над под".split()),
        "fr": set("à au aux de du des le la les l’ d’ un une et en ne n’ que qu’ qui sur par pour dans avec "
                  "sans ce cet cette ces se s’ s’y y son sa ses leur leurs ou mais entre chez vers sous selon "
                  "il elle on ils je tu nous vous plus très moins si tout".split())}

# French function words are short and Anton is narrow: longer phrases read better (24 chars ~ 620 px of 880)
PHRASE_LIMITS = {"fr": (5, 24)}


def glue_dashes(words: list[dict]) -> list[dict]:
    """A standalone dash belongs to the word before it (a caption phrase never starts with a dash)."""
    out = []
    for w in words:
        if out and re.fullmatch(r"[—–-]", w["w"]):
            out[-1] = dict(out[-1], w=out[-1]["w"] + " " + w["w"], e=w["e"])
        else:
            out.append(w)
    return out


def phrases(words_en: dict, lang: str | None = None) -> list[dict]:
    out = []
    glue = GLUE.get(lang or "")
    max_w, max_c = PHRASE_LIMITS.get(lang or "", (4, 20))  # words / characters per caption phrase
    # captions never run into a stretch the original shows without captions (e.g. the book reveal)
    stops = sorted(s["start"] for s in words_en["segments"] if not s.get("caption", True))
    segs = [s for s in words_en["segments"] if s.get("caption", True)]
    def split_glue(cur: list) -> tuple[list, list]:
        # don't end on a preposition / conjunction / particle / pronoun, nor on the one short word it binds to
        # ("друг | с другом"); re-check after every move ("surtout la | voie de")
        carry, short_used = [], False
        while len(cur) > 1:
            if cur[-1]["w"].lower().strip("«»\"").replace("'", "’") in glue:
                carry.insert(0, cur.pop())
            elif carry and not short_used and len(cur) > 2 and len(cur[-1]["w"]) <= 4 and cur[-1]["w"][-1].isalpha():
                carry.insert(0, cur.pop())
                short_used = True
            else:
                break
        return cur, carry

    for si, s in enumerate(segs):
        cur = []
        for w in (glue_dashes(s["words"]) if glue else s["words"]):
            if glue and len(cur) >= 2 and len(" ".join(x["w"] for x in cur + [w])) > max_c + 6:
                head, carry = split_glue(cur)  # this word would make the phrase too long: close before it
                out.append(head); cur = carry
            cur.append(w)
            txt = " ".join(x["w"] for x in cur)
            end_punct = re.search(r"[,.:;?!،؛؟]$", w["w"])
            if len(cur) >= max_w or len(txt) >= max_c or (end_punct and len(cur) >= 2):
                carry = []
                if glue and not end_punct:
                    cur, carry = split_glue(cur)
                out.append(cur); cur = carry
        if cur:
            if out and len(cur) == 1 and len(" ".join(x["w"] for x in out[-1] + cur)) <= 26 and out[-1][0] in s["words"]:
                out[-1] = out[-1] + cur
            else:
                out.append(cur)
    res = []
    for i, p in enumerate(out):
        start = p[0]["s"] - 0.04
        nxt = out[i + 1][0]["s"] - 0.04 if i + 1 < len(out) else p[-1]["e"] + 0.6
        end = nxt if nxt - p[-1]["e"] < 0.8 else p[-1]["e"] + 0.45
        stop = next((x for x in stops if x > start), None)
        if stop is not None:
            end = min(end, stop - 0.02)
        res.append({"words": p, "start": round(max(0, start), 3), "end": round(end, 3)})
    return res


def build(job: dict, a) -> Path:
    Wd = job["work"]
    vp = variant_paths(job, getattr(a, "variant", None))
    rtl = vp["lang"] == "ar"
    inv = load_json(vp["inventory"])
    probe = load_json(Wd / "probe.json")
    W, H = probe["width"], probe["height"]
    fr = Fraction(probe["fps"])
    fps = float(fr)
    dur = probe["nb_frames"] / fps
    pre = load_json(Wd / "tracks.json")
    tp = Wd / "tracks_clean.json"
    tracks = dict(pre)
    if tp.exists():  # clean-plate opacity where it was refined, source pre-pass elsewhere
        tracks.update({k: v for k, v in load_json(tp).items() if k != "captions"})
    if vp["words"].exists():
        words = load_json(vp["words"])
    else:  # layout check before the voice exists: events only, no captions
        print(f"note: {vp['words'].name} missing -> building without captions")
        words = {"segments": []}
    proj = vp["hf"]
    (proj / "fonts").mkdir(parents=True, exist_ok=True)
    for k in FONTS.values():
        shutil.copy2(LIBRARY / "fonts" / k[0], proj / "fonts" / k[0])
    if rtl:
        shutil.copy2(LIBRARY / "fonts" / RTL["font"], proj / "fonts" / RTL["font"])
    for f in LANG_FONTS.get(vp["lang"], {}).values():
        shutil.copy2(LIBRARY / "fonts" / f["file"], proj / "fonts" / f["file"])
    shutil.copy2(LIBRARY / "js" / "gsap.min.js", proj / "gsap.min.js")
    css = CSS.replace("__W__", str(W)).replace("__H__", str(H)).replace("__dim__", str(CAPTION["dim"]))
    if rtl:
        css += CSS_RTL
    css += css_swaps(vp["lang"])
    for k, v in inv["colors"].items():
        css = css.replace(f"__{k}__", v)

    divs, anims, report = [], {}, {}
    for e in inv["events"]:
        tr = tracks.get(e["id"])
        # ink box and shifts come from the source pre-pass; opacity from the clean refinement when present
        lt = layout(e, pre.get(e["id"]), vp["lang"])
        report[e["id"]] = lt
        kind = e["font"]
        cls = ["ev", kind]
        if e.get("glow"):
            cls.append("glow")
        S = lt["S"]
        st = [f"font-size:{S}px", f"line-height:{round(lt['lh'] * S, 2)}px"]
        text = e.get("tx") or e["en"]
        inner = typo_html(text if text != "SOURCES_HTML" else (inv.get("sources_html") or SOURCES_HTML), vp["lang"])
        data = ""
        if rtl and lt["mode"] in ("center", "left", "right"):
            # same box, Arabic size per role; blocks that sat against an edge are right-aligned (RTL start) at
            # their own right edge or a shared group edge (ar_anchor); final fit + baseline are set in the browser
            S = round(lt["S"] / lt.get("shrunk", 1.0) * RTL["scale"][kind] * e.get("ar_scale", 1.0), 2)
            lt["base"] = round(lt["base"] + e.get("ar_dy", 0), 1)  # per-event nudge (taller Arabic ascenders)
            lt["S_rtl"] = S
            st = [f"font-size:{S}px", f"line-height:{round(lt['lh'] * S, 2)}px", f"top:{lt['top']:.1f}px"]
            if lt["mode"] == "center":
                st += [f"left:{lt['cx'] - 540:.1f}px", "width:1080px", "text-align:center"]
            else:
                xr = e.get("ar_anchor") or (lt["ink"][2] if lt["mode"] == "left" else lt["x"])
                st += [f"left:{xr - 1000:.1f}px", "width:1000px", "text-align:right"]
            mw = lt.get("maxw") or 1000
            if e.get("ar_anchor") and lt["mode"] == "left":
                mw = max(mw, e["ar_anchor"] - lt["ink"][0])
            data = f" data-base='{lt['base']}' data-r='{RTL['r']}' data-lh='{lt['lh']}' data-maxw='{mw:.0f}'"
            inner = f"<span class='in'>{inner}</span>"
            divs.append(f"<div id='{e['id']}' class='{' '.join(cls + (['glow'] if False else []))}' "
                        f"style='{';'.join(st)}'{data}>{inner}</div>")
        elif rtl and lt["mode"] == "cite":
            cls += ["wrap", "cite"]
            st = [f"font-size:{RTL['cite']}px", f"line-height:{RTL['cite_lh']}px", f"left:{lt['cx'] - lt['w'] / 2:.1f}px",
                  f"width:{lt['w']}px", f"top:{lt['cy']:.1f}px"]
            lt["center_v"] = True
            divs.append(f"<div id='{e['id']}' class='{' '.join(cls)}' style='{';'.join(st)}'>{inner}</div>")
        elif rtl and lt["mode"] == "sources":
            cls += ["wrap"]
            st = [f"font-size:{RTL['sources']}px", "line-height:30px", f"left:{lt['x']}px", f"width:{lt['w']}px",
                  f"top:{lt['top']}px"]
            divs.append(f"<div id='{e['id']}' class='{' '.join(cls)}' style='{';'.join(st)}'>{inner}</div>")
        if rtl:
            pass
        elif lt["mode"] == "center":
            st += [f"left:{lt['cx'] - 540:.1f}px", "width:1080px", "text-align:center", f"top:{lt['top']:.1f}px"]
        elif lt["mode"] == "left":
            st += [f"left:{lt['x']:.1f}px", f"top:{lt['top']:.1f}px"]
        elif lt["mode"] == "right":
            st += [f"left:{lt['x'] - 1000:.1f}px", "width:1000px", "text-align:right", f"top:{lt['top']:.1f}px"]
        elif lt["mode"] == "cite":
            cls += ["wrap", "cite"]
            st = [f"font-size:{S}px", f"line-height:{CITE['lh']}px", f"left:{lt['cx'] - lt['w'] / 2:.1f}px", f"width:{lt['w']}px",
                  f"top:{lt['cy']:.1f}px", "transform-origin:50% 0"]
            lt["center_v"] = True
        elif lt["mode"] == "sources":
            cls += ["wrap"]
            st = [f"font-size:{S}px", "line-height:30px", f"left:{lt['x']}px", f"width:{lt['w']}px", f"top:{lt['top']}px"]
        if not rtl:
            if e.get("tracking"):
                st.append(f"letter-spacing:{e['tracking']}em")
            divs.append(f"<div id='{e['id']}' class='{' '.join(cls)}' style='{';'.join(st)}'>{inner}</div>")
        if tr:
            # opacity from `tr` (clean refinement if present), positions from the pre-pass
            pmap = {f: (dx, dy) for f, _, dx, dy in curve(pre[e["id"]], fps)} if e["id"] in pre else {}
            keys, last = [], None
            for f, al, dx, dy in curve(tr, fps):
                dx, dy = pmap.get(f, (dx, dy))
                v = (round(al, 2), dx, dy) if al > 0 else (0.0, 0, 0)
                if v != last:
                    keys.append([round(f / fps, 4), *v])
                    last = v
            if last and last[0] > 0:
                keys.append([round((tr["f"][-1] + 1) / fps, 4), 0.0, 0, 0])
            anims[e["id"]] = {"keys": keys, "vcenter": bool(lt.get("center_v"))}

    # captions
    ph = phrases(words, vp["lang"])
    cap_divs = []
    csw = swap("anton", vp["lang"])
    cap_size = RTL["caption"] if rtl else round(CAPTION["size"] * (csw["k"] if csw else 1.0), 2)
    cap_top = CAPTION["baseline"] - (RTL["r"] if rtl else (csw["r"] if csw else FONTS["anton"][3])) * cap_size
    for i, p in enumerate(ph):
        spans = []
        for j, w in enumerate(p["words"]):
            c = {"g": "cg", "b": "cb"}.get(w.get("accent") or "", "cw")
            spans.append(f"<span id='p{i}w{j}' class='w {c}'>{html.escape(w['w']).replace(NNBSP, THIN)}</span>")
        cap_divs.append(f"<div id='p{i}' class='ph'><span class='pin'>{' '.join(spans)}</span></div>")
    cap_html = (f"<div id='cap' style='top:{cap_top:.1f}px;font-size:{cap_size}px;line-height:{cap_size}px'>"
                + "".join(cap_divs) + "</div>")
    cap_anim = [{"id": f"p{i}", "start": p["start"], "end": p["end"],
                 "words": [round(max(p["start"], w["s"] - 0.06), 3) for w in p["words"]]} for i, p in enumerate(ph)]

    script = """
(function(){
  var A = __ANIMS__, C = __CAPS__;
  function fit(){
    // RTL text: shrink to the allowed width as shaped by the browser, then set the top from the baseline
    document.querySelectorAll('.ev[data-maxw]').forEach(function(el){
      var mw = parseFloat(el.dataset.maxw), fs = parseFloat(el.style.fontSize), lh = parseFloat(el.dataset.lh);
      var w = el.querySelector('.in').getBoundingClientRect().width;
      if (w > mw) { fs = fs * mw / w; el.style.fontSize = fs + 'px'; el.style.lineHeight = (fs * lh) + 'px'; }
      el.style.top = (parseFloat(el.dataset.base) - ((lh - 1) / 2 + parseFloat(el.dataset.r)) * fs) + 'px';
    });
    document.querySelectorAll('.ph .pin').forEach(function(pin){
      var w = pin.getBoundingClientRect().width, mw = __CAPMAXW__;
      if (w > mw) { pin.style.fontSize = (100 * mw / w) + '%'; }
    });
  }
  function go(){
    fit();
    var tl = gsap.timeline({paused:true});
    Object.keys(A).forEach(function(id){
      var el = document.getElementById(id), a = A[id];
      if (a.vcenter) { el.style.top = (parseFloat(el.style.top) - el.offsetHeight/2) + 'px'; }
      a.keys.forEach(function(k){ tl.set(el, {opacity:k[1], x:k[2], y:k[3]}, k[0]); });
    });
    C.forEach(function(p){
      var el = document.getElementById(p.id);
      tl.set(el, {opacity:1}, p.start);
      tl.set(el, {opacity:0}, p.end);
      p.words.forEach(function(t, j){
        tl.to('#' + p.id + 'w' + j, {opacity:1, duration:0.1, ease:'none'}, t);
      });
    });
    tl.set({}, {}, __DUR__);
    window.__timelines = window.__timelines || {};
    window.__timelines["main"] = tl;
  }
  document.fonts.ready.then(go);
})();
""".replace("__ANIMS__", json.dumps(anims)).replace("__CAPS__", json.dumps(cap_anim)).replace("__DUR__", f"{dur:.4f}") \
      .replace("__CAPMAXW__", str(CAPTION["maxw"]))
    fps_attr = str(fr.numerator) if fr.denominator == 1 else f"{fr.numerator}/{fr.denominator}"
    page = f"""<!doctype html>
<html lang="{vp['lang']}">
<head><meta charset="UTF-8"><meta name="viewport" content="width={W}, height={H}"><title>Reel {vp['tag']} overlay</title>
<script src="gsap.min.js"></script>
<style>{css}</style></head>
<body><div id="root" data-composition-id="main" data-start="0" data-width="{W}" data-height="{H}" data-fps="{fps_attr}" data-duration="{dur:.4f}">
{''.join(divs)}
{cap_html}
</div>
<script>{script}</script></body></html>
"""
    (proj / "index.html").write_text(page, encoding="utf-8")
    save_json(vp["layout"], {"events": report, "captions": [{"text": " ".join(w["w"] for w in p["words"]),
                                                                         "start": p["start"], "end": p["end"]} for p in ph]})
    shr = {k: v["shrunk"] for k, v in report.items() if "shrunk" in v}
    print(f"built {proj / 'index.html'}: {len(divs)} events, {len(ph)} caption phrases; shrunk: {shr}")
    too = {k: v for k, v in shr.items() if v < MAX_SHRINK}
    if too and not rtl:
        print(f"WARN shrink below {MAX_SHRINK} (reword or rebalance these): {too}")
    return proj


def hf(args: list, cwd: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, NO_COLOR="1", PYTHONUTF8="1", HYPERFRAMES_SKIP_SKILLS="1")
    return subprocess.run(HF + [str(x) for x in args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", default=None)
    ap.add_argument("--snapshot", default="")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--only-build", action="store_true")
    ap.add_argument("--variant", default=None, help="language variant (e.g. ar): files under work/<variant>/")
    a = ap.parse_args()
    ensure(MONTAGE_PY)
    job = job_paths(a.job)
    proj = build(job, a)
    if a.only_build:
        return
    r = hf(["lint", "."], proj)
    print("lint:", (r.stdout + r.stderr).strip().splitlines()[-3:])
    if a.snapshot:
        sd = variant_paths(job, a.variant)["dir"] / "overlay_snap"
        shutil.rmtree(sd, ignore_errors=True)
        from tcommon import source_video
        r = hf(["snapshot", ".", "--at", a.snapshot, "--no-end", "--describe", "false", "-o", sd, "--timeout", "20000",
                "--against", source_video(job)], proj)
        print("snapshot:", r.returncode, (r.stdout + r.stderr).strip().splitlines()[-2:])
    if a.render:
        # MOV (ProRes 4444 + alpha) streams frames at --workers 1; png-sequence would park every frame on disk
        # first (~43 GB for 172 s at 1080x1920), more than C: has free.
        out = variant_paths(job, a.variant)["overlay"]
        r = hf(["render", ".", "--format", "mov", "--workers", "1", "-o", out, "--quiet"], proj)
        print("render:", r.returncode, (r.stdout + r.stderr).strip()[-1500:])
        if r.returncode != 0:
            raise SystemExit("overlay render failed")
        pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                             "stream=codec_name,pix_fmt,width,height,r_frame_rate,nb_frames,color_space",
                             "-of", "json", str(out)], capture_output=True, text=True).stdout
        print(f"overlay frames: {pr}")


if __name__ == "__main__":
    main()
