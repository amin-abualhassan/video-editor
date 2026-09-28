"""M7/M8: build the montage in Resolve from plan/montage_vN.json, read it back, render it.

Runs in the MCP venv and drives Resolve in-process over the in-app bridge (rlib).

  build <job> [--version N]          project (from config/resolve-templates/<fps>-vertical.drp if present),
                                     resolution/fps, bins Footage/Graphics/Inserts/Music/SFX, V1 via one
                                     create_timeline_from_clips, upper video + A1-A5 via append at relative
                                     record frames, transforms/composite/opacity, clip volumes (API or baked),
                                     LUT on every V1 item, markers, readback of every item, save.
                                     -> resolve/build_vN.json. Exit 30 on a core failure.
  render <job> [--version N] [--nomusic] [--suffix S]
                                     H.264 MP4 at timeline res/fps, ~22 Mbps, AAC 48 kHz -> outputs/.
  levels <job> --delta DB [--version N]   shift every audio item's volume by DB (loudness fix).

Timeline name: "<job> — montage vN". Never overwrites an existing timeline.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import MCONFIG, ROOT, ensure_mcp_venv, job_path, latest, load_job, load_json, save_job, save_json  # noqa: E402

COMPOSITE = {"Normal": 0, "Add": 1, "Screen": 5, "Overlay": 6, "SoftLight": 8}
BINS = {"V1": "Footage", "grid_cell": "Footage", "text": "Graphics", "flash": "Inserts", "grain": "Inserts",
        "cutout": "Graphics", "insert": "Inserts", "transition": "Inserts", "leak": "Inserts", "letterbox": "Inserts", "vignette": "Inserts", "music": "Music", "vo": "Music", "sfx": "SFX"}


def tl_name(job: str, v: int, opts: dict | None = None) -> str:
    if opts and opts.get("timeline_name"):
        n = opts["timeline_name"]
        return n[:-3] + f" v{v}" if n.endswith(" v1") else n + (f" v{v}" if v > 1 else "")
    return f"{job} — montage v{v}"


def caps() -> dict:
    p = MCONFIG / "capabilities.json"
    return load_json(p) if p.exists() else {}


def walk_clips(node, out: dict) -> None:
    if isinstance(node, dict):
        cid = node.get("id") or node.get("clip_id") or node.get("unique_id")
        nm = node.get("name") or node.get("clip_name")
        fp = node.get("file_path") or node.get("File Path") or (node.get("properties") or {}).get("File Path")
        if cid and (nm or fp):
            out[str(fp or nm)] = cid
            if nm:
                out.setdefault(str(nm), cid)
        for v in node.values():
            walk_clips(v, out)
    elif isinstance(node, list):
        for v in node:
            walk_clips(v, out)


def ensure_project(R, name: str, fps: str, W: int, H: int, log: list) -> None:
    cur = R.call("project_manager", "get_current").get("name")
    if cur == name:
        return
    R.try_call("project_manager", "save")
    names = [p if isinstance(p, str) else p.get("name") for p in R.call("project_manager", "list").get("projects", [])]
    if name in names:
        R.call("project_manager", "load", {"name": name})
        log.append(f"loaded existing project {name}")
    else:
        tpl = ROOT / "config" / "resolve-templates" / f"{fps}-vertical.drp"
        if tpl.exists():
            R.call("project_manager", "import_project", {"path": str(tpl), "name": name})
            R.call("project_manager", "load", {"name": name})
            log.append(f"project from template {tpl.name}")
        else:
            R.call("project_manager", "create", {"name": name})
            log.append("new project (no template)")
    if R.call("project_manager", "get_current").get("name") != name:
        raise RuntimeError(f"could not open project {name}")


def set_project_format(R, fps: str, W: int, H: int, log: list) -> dict:
    res = {}
    for k, v in (("timelineResolutionWidth", str(W)), ("timelineResolutionHeight", str(H)), ("timelineFrameRate", fps),
                 ("timelinePlaybackFrameRate", fps)):
        ok, r = R.try_call("project_settings", "set_setting", {"name": k, "value": v})
        got = R.call("project_settings", "get_setting", {"name": k}).get("settings")
        res[k] = {"ok": ok, "readback": got}
    log.append(f"project settings: {json.dumps(res)[:300]}")
    return res


def import_bins(R, files_by_bin: dict[str, list[str]], jd: Path) -> dict[str, str]:
    mp = jd / "resolve" / "media_map.json"
    known = load_json(mp) if mp.exists() else {}
    root = R.call("media_pool", "get_root_folder").get("name") or "Master"
    ids: dict[str, str] = {}
    for b, files in files_by_bin.items():
        files = sorted(set(files))
        R.try_call("media_pool", "add_subfolder", {"name": b})
        R.call("media_pool", "set_current_folder", {"path": f"{root}/{b}"})
        todo = []
        for f in files:
            cid = known.get(f)
            if cid and R.try_call("media_pool_item", "get_name", {"clip_id": cid})[0]:
                ids[f] = cid
            else:
                todo.append(f)
        if todo:
            r = R.call("media_pool", "safe_import_media", {"paths": [str(Path(f)) for f in todo]})
            found: dict[str, str] = {}
            walk_clips(r, found)
            if len(found) < len(todo):
                walk_clips(R.call("media_pool", "probe_media_pool", {"depth": 4}), found)
            for f in todo:
                p = Path(f)
                cid = found.get(str(p)) or found.get(p.as_posix()) or found.get(p.name) or found.get(p.stem)
                if not cid:
                    raise RuntimeError(f"import failed or clip id not found: {p.name}")
                ids[f] = cid
    R.call("media_pool", "set_current_folder", {"path": root})
    known.update(ids)
    save_json(mp, known)
    return ids


def bake(it: dict) -> str:
    """Bake the planned level/mastering (mcommon.audio_chain) into a wav: Resolve has no clip-volume API on free 21.0.4."""
    from mcommon import audio_chain, params_hash
    ch = audio_chain(it)
    if ch == "volume=0dB" or ch == "volume=0.0dB":
        return it["media"]
    out = Path(it["media"]).with_name(Path(it["media"]).stem + f"_mix{params_hash(ch)}.wav")
    if not out.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", it["media"], "-af", ch + ",aformat=sample_rates=48000",
                        "-c:a", "pcm_s24le", str(out)], check=True)
    return out.as_posix()


def write_v1_fcpxml(jd: Path, plan: dict, v: int, name: str) -> Path:
    """V1 (shots + real cross dissolves) as FCPXML 1.9, for media already in the pool (probe: dissolves survive import)."""
    from xml.sax.saxutils import quoteattr
    F, W, H = int(plan["fps"]), plan["width"], plan["height"]
    t = lambda fr: f"{int(fr)}/{F}s"  # noqa: E731
    v1 = sorted(plan["tracks"]["V1"], key=lambda x: x["rec_in"])
    assets, lines = {}, []
    for it in v1:
        if it["media"] not in assets:
            assets[it["media"]] = f"r{len(assets) + 3}"
    res = [f'    <format id="r1" name="FFVideoFormatRateUndefined" frameDuration="1/{F}s" width="{W}" height="{H}"/>',
           '    <effect id="r2" name="Cross Dissolve" uid="FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"/>']
    frames = {it["media"]: it.get("media_frames") or (it["src_out"] + F) for it in v1}
    for m, rid in assets.items():
        res.append(f'    <asset id="{rid}" name={quoteattr(Path(m).stem)} src={quoteattr("file:///" + Path(m).as_posix())} start="0s" '
                   f'duration="{t(frames[m])}" hasVideo="1" hasAudio="0" format="r1"/>')
    diss = {d["b"]: d for d in plan.get("v1_transitions", [])}
    for it in v1:
        d = diss.get(it["id"])
        if d:
            lines.append(f'            <transition name="Cross Dissolve" offset="{t(d["rec_in"])}" duration="{t(d["frames"])}">'
                         f'<filter-video ref="r2" name="Cross Dissolve"/></transition>')
        lines.append(f'            <asset-clip ref="{assets[it["media"]]}" offset="{t(it["rec_in"])}" name={quoteattr(Path(it["media"]).stem)} '
                     f'start="{t(it["src_in"])}" duration="{t(it["rec_out"] - it["rec_in"])}" format="r1" tcFormat="NDF"/>')
    x = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n<fcpxml version="1.9">\n  <resources>\n' + "\n".join(res) +
         f'\n  </resources>\n  <library>\n    <event name={quoteattr(name)}>\n      <project name={quoteattr(name)}>\n'
         f'        <sequence format="r1" duration="{t(plan["duration_frames"])}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">\n          <spine>\n' +
         "\n".join(lines) + '\n          </spine>\n        </sequence>\n      </project>\n    </event>\n  </library>\n</fcpxml>\n')
    out = jd / "resolve" / f"v1_v{v}.fcpxml"
    out.write_text(x, encoding="utf-8")
    return out


def cmd_build(jd: Path, v: int) -> int:
    from rlib import R
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    fps, W, H, D = str(plan["fps"]), plan["width"], plan["height"], plan["duration_frames"]
    name = tl_name(job["job"], v, job["options"])
    cap = caps()
    pre = job["options"].get("bin_prefix")
    if pre:  # this job: everything we create goes into new "Montage — …" bins in the open project
        for k, b in list(BINS.items()):
            BINS[k] = {"Footage": pre + "Working", "Music": pre + "Music"}.get(b, pre + b)
    log: list[str] = []
    report = {"version": v, "timeline": name, "project": job["job"], "ok": False, "log": log, "checks": []}
    try:
        ensure_project(R, job["resolve"].get("project") or job["job"], fps, W, H, log)
        tls = [t.get("name") if isinstance(t, dict) else t for t in R.call("timeline", "list").get("timelines", [])]
        if name in tls:
            raise RuntimeError(f"timeline '{name}' already exists; never overwrite (make v{v + 1})")
        report["settings"] = set_project_format(R, fps, W, H, log)
        # audio volume path: API or baked
        vol_api = bool(cap.get("audio_volume_api"))
        for tk, items in plan["audio"].items():
            for it in items:
                it["resolve_media"] = bake(it)   # levels + mastering baked (identical to the M6 pre-mix)
        log.append("audio levels baked into the files (no clip-volume API on free 21.0.4)")
        by_bin: dict[str, list[str]] = {}
        for tk, items in plan["tracks"].items():
            for it in items:
                by_bin.setdefault(BINS["V1" if tk == "V1" else it.get("kind", "insert")], []).append(it["media"])
        for tk, items in plan["audio"].items():
            for it in items:
                by_bin.setdefault(BINS["music"] if it["kind"] in ("music", "vo") else BINS["sfx"], []).append(it["resolve_media"])
        ids = import_bins(R, by_bin, jd)
        log.append(f"imported/reused {len(ids)} media")
        # V1: real dissolves -> FCPXML import (probe: they survive), otherwise one create_timeline_from_clips
        v1 = sorted(plan["tracks"]["V1"], key=lambda x: x["rec_in"])
        diss = plan.get("v1_transitions") or []
        v1_route = "api"
        if diss and (cap.get("timeline_import") or {}).get("fcpxml"):
            fx = write_v1_fcpxml(jd, plan, v, name)
            root_name = R.call("media_pool", "get_root_folder").get("name") or "Master"
            R.try_call("media_pool", "set_current_folder", {"path": f"{root_name}/{BINS['V1']}"})  # imported clips land in our bin
            ok, r = R.try_call("media_pool", "import_timeline", {"path": str(fx), "options": {
                "timelineName": name, "importSourceClips": True, "sourceClipsPath": str(jd / "media")}})
            reason = None if ok else f"import failed: {str(r)[:160]}"
            if ok:
                try:
                    cur = R.use_timeline(name)
                    st0 = R.call("timeline", "probe_timeline_structure", {"track_types": ["video"]})
                    t1 = next(t for t in st0["tracks"]["video"]["tracks"] if int(t["track_index"]) == 1)["items"]
                    clips = sorted([g for g in t1 if g.get("source_start") is not None], key=lambda g: g["start"])
                    trans = sorted([g for g in t1 if g.get("source_start") is None], key=lambda g: g["start"])
                    s0 = int(cur["start_frame"])
                    pos_ok = [(g["start"] - s0, g["end"] - s0) for g in clips] == [(it["rec_in"], it["rec_out"]) for it in v1]
                    tr_ok = [(g["start"] - s0, g["end"] - s0) for g in trans] == [(d["rec_in"], d["rec_out"]) for d in diss]
                    # every V1 clip must point at the planned working file (an FCPXML import can link offline stand-ins)
                    norm = lambda x: str(Path(x)).lower() if x else ""  # noqa: E731
                    paths = []
                    for g in clips:
                        pr = R.call("media_pool_item", "get_clip_property", {"clip_id": g.get("media_pool_item_id"), "key": "File Path"})
                        pv = pr.get("properties")
                        paths.append(pv.get("File Path") if isinstance(pv, dict) else pv)
                    media_ok = [norm(x) for x in paths] == [norm(it["media"]) for it in v1]
                    if pos_ok and tr_ok and media_ok:
                        v1_route = "fcpxml"
                        log.append(f"V1 via FCPXML: {len(clips)} clips, {len(trans)} real dissolves, media paths verified")
                    else:
                        bad = [Path(str(x)).name for x, it in zip(paths, v1) if norm(x) != norm(it["media"])]
                        reason = f"readback mismatch (clips {pos_ok}, dissolves {tr_ok}, media {media_ok}: {bad[:3]})"
                except Exception as e:  # noqa: BLE001
                    reason = f"readback failed: {e}"
                if v1_route != "fcpxml":
                    tl = R.call("timeline", "get_current")
                    R.try_call("media_pool", "delete_timelines", {"timeline_ids": [tl.get("id")]})
            if v1_route != "fcpxml":
                plan["degraded"].append({"what": "dissolves", "why": f"FCPXML V1 {reason}; hard cuts"})
                plan["markers"] += [{"frame": d["cut"], "color": "Red", "name": "degraded", "note": "dissolve -> hard cut"} for d in diss]
                log.append(f"dissolves degraded: {reason}")
        elif diss:
            plan["degraded"].append({"what": "dissolves", "why": "FCPXML import not available (probe); hard cuts"})
        if v1_route == "api":
            R.call("media_pool", "create_timeline_from_clips", {"name": name, "if_exists": "fail", "clip_infos": [
                {"clip_id": ids[it["media"]], "start_frame": it["src_in"], "end_frame": it["src_out"], "record_frame": it["rec_in"],
                 "track_index": 1, "media_type": 1} for it in v1]})
        report["v1_route"] = v1_route
        R.try_call("media_pool", "set_current_folder", {"path": R.call("media_pool", "get_root_folder").get("name") or "Master"})
        cur = R.use_timeline(name)
        if v1_route == "fcpxml":  # FCPXML import makes A1 mono (stereo music would fold down ~3 dB): swap in a stereo A1
            sub = R.call("timeline", "get_track_sub_type", {"track_type": "audio", "index": 1}).get("sub_type")
            if sub != "stereo":
                R.call("timeline", "add_track", {"track_type": "audio", "options": {"audioType": "stereo"}})
                R.call("timeline", "delete_track", {"track_type": "audio", "index": 1}, confirm=True)
                sub = R.call("timeline", "get_track_sub_type", {"track_type": "audio", "index": 1}).get("sub_type")
                if sub != "stereo":
                    raise RuntimeError(f"A1 is {sub} after the FCPXML import and could not be made stereo")
                log.append("A1 made stereo (FCPXML import creates it mono)")
        start = int(cur["start_frame"])
        report["start_frame"] = start
        # tracks
        vmax = max(int(k[1:]) for k in plan["tracks"])
        amax = max([int(k[1:]) for k in plan["audio"]] + [1])
        while int(R.call("timeline", "get_track_count", {"track_type": "video"}).get("count", 1)) < vmax:
            R.call("timeline", "add_track", {"track_type": "video"})
        while int(R.call("timeline", "get_track_count", {"track_type": "audio"}).get("count", 1)) < amax:
            R.call("timeline", "add_track", {"track_type": "audio", "options": {"audioType": "stereo"}})
        # upper video + audio
        for tk in sorted((k for k in plan["tracks"] if k != "V1"), key=lambda k: int(k[1:])):
            infos = [{"clip_id": ids[it["media"]], "start_frame": it["src_in"], "end_frame": it["src_out"], "record_frame": it["rec_in"],
                      "record_frame_mode": "relative", "track_index": int(tk[1:]), "media_type": 1}
                     for it in sorted(plan["tracks"][tk], key=lambda x: x["rec_in"])]
            R.call("media_pool", "append_to_timeline", {"clip_infos": infos})
        for tk in sorted(plan["audio"], key=lambda k: int(k[1:])):
            infos = [{"clip_id": ids[it["resolve_media"]], "start_frame": it.get("src_in", 0),
                      "end_frame": it.get("src_in", 0) + it["rec_out"] - it["rec_in"], "record_frame": it["rec_in"],
                      "record_frame_mode": "relative", "track_index": int(tk[1:]), "media_type": 2}
                     for it in sorted(plan["audio"][tk], key=lambda x: x["rec_in"])]
            R.call("media_pool", "append_to_timeline", {"clip_infos": infos})
        R.use_timeline(name)
        st = R.call("timeline", "probe_timeline_structure", {"track_types": ["video", "audio"]})

        def items_on(tt, idx):
            """Items in Resolve's list order (item_index refers to this order), incl. V1 transition items."""
            for t in st["tracks"].get(tt, {}).get("tracks", []):
                if int(t["track_index"]) == idx:
                    return sorted(t["items"], key=lambda i: (i["start"], i.get("source_start") is not None))
            return []

        def clips_on(tt, idx):
            return [g for g in items_on(tt, idx) if g.get("source_start") is not None or tt == "audio"]

        # properties
        for tk, items in plan["tracks"].items():
            got = items_on("video", int(tk[1:]))
            for it in sorted(items, key=lambda x: x["rec_in"]):
                k = next((i for i, g in enumerate(got) if g["start"] - start == it["rec_in"] and g.get("source_start") is not None), None)
                if k is None:
                    continue
                ref = {"track_type": "video", "track_index": int(tk[1:]), "item_index": k}
                tr = it.get("transform")
                if tr:
                    R.call("timeline_item", "set_transform", {**ref, **{a: b for a, b in tr.items() if a in ("ZoomX", "ZoomY", "Pan", "Tilt")}})
                if it.get("composite") and it["composite"] != "Normal" or it.get("opacity", 100) != 100:
                    R.call("timeline_item", "set_composite", {**ref, "CompositeMode": COMPOSITE[it.get("composite", "Normal")],
                                                              "Opacity": float(it.get("opacity", 100))})
        if False:  # clip volume via API is unavailable (probe); levels are baked
            for tk, items in plan["audio"].items():
                got = items_on("audio", int(tk[1:]))
                for it in items:
                    k = next((i for i, g in enumerate(got) if g["start"] - start == it["rec_in"]), None)
                    if k is not None and it.get("volume_db") is not None:
                        R.call("timeline_item", "set_audio", {"track_type": "audio", "track_index": int(tk[1:]), "item_index": k,
                                                              "Volume": float(it["volume_db"])})
        # LUT on V1
        lut_res = "skipped"
        if plan.get("lut"):
            ok, inst = R.try_call("lut", "install", {"name": f"{job['job']}_v{v}.cube", "source_path": plan["lut"], "overwrite": True})
            if ok:
                R.try_call("project_settings", "refresh_luts")
                n_ok = 0
                allv1 = items_on("video", 1)
                for k in [i for i, g in enumerate(allv1) if g.get("source_start") is not None]:
                    n_ok += R.try_call("graph", "set_lut", {"source": "item", "track_type": "video", "track_index": 1, "item_index": k,
                                                            "node_index": 1, "lut_path": inst["set_lut_path"]})[0]
                lut_res = f"{n_ok}/{len(v1)} V1 items"
                # transition inserts are rendered from ungraded working files: grade them with the same LUT
                n_tr = n_tr_ok = 0
                for tk, items in plan["tracks"].items():
                    if tk == "V1":
                        continue
                    got_t = items_on("video", int(tk[1:]))
                    for it in items:
                        if it.get("kind") != "transition":
                            continue
                        k = next((i for i, g in enumerate(got_t) if g["start"] - start == it["rec_in"]), None)
                        n_tr += 1
                        if k is not None:
                            n_tr_ok += R.try_call("graph", "set_lut", {"source": "item", "track_type": "video", "track_index": int(tk[1:]),
                                                                       "item_index": k, "node_index": 1, "lut_path": inst["set_lut_path"]})[0]
                if n_tr:
                    lut_res += f", {n_tr_ok}/{n_tr} transition inserts"
                    if n_tr_ok != n_tr:
                        plan["degraded"].append({"what": "LUT on transition inserts", "why": f"{n_tr_ok}/{n_tr} set"})
            else:
                lut_res = f"install failed: {inst}"
            if not lut_res.startswith(f"{len(v1)}/{len(v1)} V1 items"):
                plan["degraded"].append({"what": "LUT", "why": lut_res})
        log.append(f"LUT: {lut_res}")
        # markers
        for m in plan["markers"]:
            R.try_call("timeline_markers", "add", {"frame": m["frame"], "color": m["color"], "name": m["name"], "note": m["note"], "duration": 1})
        # readback
        st = R.call("timeline", "probe_timeline_structure", {"track_types": ["video", "audio"]})
        save_json(jd / "resolve" / f"readback_v{v}.json", st)
        checks, errors = [], []
        dmap_a = {d["a"]: d["frames"] // 2 for d in diss} if v1_route == "fcpxml" else {}
        dmap_b = {d["b"]: d["frames"] - d["frames"] // 2 for d in diss} if v1_route == "fcpxml" else {}
        if v1_route == "fcpxml":
            tr_items = [g for g in items_on("video", 1) if g.get("source_start") is None]
            got_tr = [(g["start"] - start, g["end"] - start) for g in sorted(tr_items, key=lambda g: g["start"])]
            want_tr = [(d["rec_in"], d["rec_out"]) for d in diss]
            if got_tr != want_tr:
                errors.append(f"V1 dissolves {got_tr} != plan {want_tr}")
            checks.append({"id": "v1_dissolves", "track": "V1", "rec": got_tr})
        for tk, items in plan["tracks"].items():
            allg = items_on("video", int(tk[1:]))
            got = clips_on("video", int(tk[1:]))
            if len(got) != len(items):
                errors.append(f"{tk}: {len(got)} items in Resolve, {len(items)} planned")
            for it, g in zip(sorted(items, key=lambda x: x["rec_in"]), got):
                row = {"id": it["id"], "track": tk, "rec": [g["start"] - start, g["end"] - start], "src": [g["source_start"], g["source_end"]]}
                want = ([it["rec_in"], it["rec_out"]], [it["src_in"], it["src_out"]])
                # a clip under a real dissolve may read back including the handle the dissolve uses
                # source_start anchors the content and must be exact; a dissolve's neighbours may read back a source_end
                # extended by up to the dissolve length (Resolve counts the overlap)
                ext = dmap_a.get(it["id"], 0) + dmap_b.get(it["id"], 0)
                src_ok = row["src"] == want[1] or (tk == "V1" and ext and row["src"][0] == it["src_in"]
                                                   and it["src_out"] <= row["src"][1] <= it["src_out"] + 2 * ext)
                if row["rec"] != want[0] or not src_ok:
                    errors.append(f"{tk}:{it['id']} rec {row['rec']} src {row['src']} != plan {want}")
                k = allg.index(g)
                ref = {"track_type": "video", "track_index": int(tk[1:]), "item_index": k}
                if it.get("transform"):
                    t = R.call("timeline_item", "get_transform", ref)
                    for a_, b_ in it["transform"].items():
                        if a_ in ("ZoomX", "ZoomY", "Pan", "Tilt") and abs(float(t.get(a_, 0)) - float(b_)) > 1e-2:
                            errors.append(f"{tk}:{it['id']} {a_} {t.get(a_)} != {b_}")
                    row["transform"] = {a_: t.get(a_) for a_ in ("ZoomX", "Pan", "Tilt")}
                if it.get("composite") and it["composite"] != "Normal":
                    c = R.call("timeline_item", "get_composite", ref)
                    if int(c.get("CompositeMode", -1)) != COMPOSITE[it["composite"]]:
                        errors.append(f"{tk}:{it['id']} composite {c.get('CompositeMode')} != {it['composite']}")
                    row["composite"] = c
                checks.append(row)
        for tk, items in plan["audio"].items():
            got = items_on("audio", int(tk[1:]))
            if len(got) != len(items):
                errors.append(f"{tk}: {len(got)} audio items, {len(items)} planned")
            for it, g in zip(sorted(items, key=lambda x: x["rec_in"]), got):
                if [g["start"] - start, g["end"] - start] != [it["rec_in"], it["rec_out"]]:
                    errors.append(f"{tk}:{it['id']} rec {[g['start'] - start, g['end'] - start]} != {[it['rec_in'], it['rec_out']]}")
                checks.append({"id": it["id"], "track": tk, "rec": [g["start"] - start, g["end"] - start]})
        mk = R.call("timeline_markers", "get_all").get("markers") or {}
        report["markers"] = len(mk)
        report["checks"] = checks
        report["errors"] = errors
        if errors:  # our own just-created timeline failed its readback: remove it so a retry can rebuild cleanly
            tl = R.call("timeline", "get_current")
            if tl.get("name") == name:
                R.try_call("media_pool", "delete_timelines", {"timeline_ids": [tl.get("id")]})
                log.append("failed timeline deleted (readback saved)")
        R.call("project_manager", "save")
        report["ok"] = not errors
    except Exception as e:  # noqa: BLE001
        report["errors"] = report.get("errors", []) + [f"{type(e).__name__}: {e}"]
        if "already exists" not in str(e):  # remove the timeline this attempt created, so a retry starts clean
            try:
                tl = R.call("timeline", "get_current")
                if tl.get("name") == name:
                    R.try_call("media_pool", "delete_timelines", {"timeline_ids": [tl.get("id")]})
                    log.append("failed timeline deleted")
            except Exception:  # noqa: BLE001
                pass
    report["calls"] = len(R.log)
    save_json(jd / "resolve" / f"build_v{v}.json", report)
    R.save_log(jd / "resolve" / f"calls_v{v}.json")
    if report["ok"]:
        job["resolve"]["timelines"] = sorted(set(job["resolve"].get("timelines", []) + [name]))
        job["stage"] = "M7"
        save_job(jd, job)
        save_json(jd / "plan" / f"montage_v{v}.json", plan)
    print(json.dumps({"ok": report["ok"], "timeline": name, "items_checked": len(report["checks"]), "markers": report.get("markers"),
                      "errors": report["errors"][:10], "log": log[-4:]}))
    return 0 if report["ok"] else 30


def cmd_render(jd: Path, v: int, nomusic: bool, suffix: str | None) -> int:
    from rlib import R
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    name = tl_name(job["job"], v, job["options"])
    out_dir = jd / "outputs"
    out_dir.mkdir(exist_ok=True)
    custom = f"{job['job']}_v{v}{'_nomusic' if nomusic else ''}{suffix or ''}"
    for f in out_dir.glob(custom + ".*"):
        f.unlink()
    try:
        R.use_timeline(name)
        if nomusic:
            R.call("timeline", "set_track_enable", {"track_type": "audio", "index": 1, "enabled": False})
        settings = {"SelectAllFrames": True, "TargetDir": str(out_dir), "CustomName": custom,
                    "FormatWidth": plan["width"], "FormatHeight": plan["height"], "FrameRate": float(plan["fps"]),
                    "ExportVideo": True, "ExportAudio": True,
                    "AudioCodec": "aac", "AudioSampleRate": 48000, "AudioBitDepth": 16}
        codec = caps().get("render_codec", "H264")
        R.call("render", "set_format_and_codec", {"format": "mp4", "codec": codec})
        for q in ("Best", 100):  # a bitrate number is refused on free 21.0.4
            if R.try_call("render", "set_settings", {"settings": {"VideoQuality": q}})[0]:
                settings["VideoQuality"] = q
                break
        job_id = R.call("render", "prepare_render_job", {"target_dir": str(out_dir), "settings": settings, "format": "mp4",
                                                          "codec": codec, "custom_name": custom,
                                                          "require_temp_target": False}).get("job_id")
        R.call("render", "start", {"job_ids": [job_id]})
        t0 = time.time()
        while time.time() - t0 < 1800:
            time.sleep(2)
            if not R.call("render", "is_rendering").get("rendering"):
                break
        status = R.call("render", "get_job_status", {"job_id": job_id})
        ver = R.call("render", "verify_output", {"job_id": job_id, "expected_frames": plan["duration_frames"]})
        R.try_call("render", "delete_job", {"job_id": job_id})
    finally:
        if nomusic:
            R.try_call("timeline", "set_track_enable", {"track_type": "audio", "index": 1, "enabled": True})
        R.try_call("project_manager", "save")
    outp = ver.get("output_path")
    res = {"ok": bool(ver.get("output_exists")), "output": outp, "video_quality": settings.get("VideoQuality"), "status": status.get("status") if isinstance(status, dict) else status,
           "seconds": round(time.time() - t0, 1), "warnings": ver.get("warnings")}
    save_json(jd / "resolve" / f"render_v{v}{'_nomusic' if nomusic else ''}.json", {**res, "verify": ver})
    print(json.dumps(res))
    return 0 if res["ok"] else 30


def cmd_levels(jd: Path, v: int, delta: float) -> int:
    from rlib import R
    if not caps().get("audio_volume_api"):
        print(json.dumps({"ok": False, "why": "no audio volume API; re-bake instead"}))
        return 2
    job = load_job(jd)
    plan = load_json(jd / "plan" / f"montage_v{v}.json")
    R.use_timeline(tl_name(job["job"], v))
    n = 0
    for tk, items in plan["audio"].items():
        for k, it in enumerate(sorted(items, key=lambda x: x["rec_in"])):
            it["volume_db"] = round(float(it.get("volume_db") or 0) + delta, 2)
            R.call("timeline_item", "set_audio", {"track_type": "audio", "track_index": int(tk[1:]), "item_index": k, "Volume": it["volume_db"]})
            n += 1
    save_json(jd / "plan" / f"montage_v{v}.json", plan)
    R.call("project_manager", "save")
    print(json.dumps({"ok": True, "items": n, "delta_db": delta}))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("job")
    b.add_argument("--version", type=int)
    r = sub.add_parser("render")
    r.add_argument("job")
    r.add_argument("--version", type=int)
    r.add_argument("--nomusic", action="store_true")
    r.add_argument("--suffix")
    lv = sub.add_parser("levels")
    lv.add_argument("job")
    lv.add_argument("--delta", type=float, required=True)
    lv.add_argument("--version", type=int)
    a = ap.parse_args()
    ensure_mcp_venv()
    jd = job_path(a.job)
    v = a.version or latest(jd / "plan", "montage", ".json")
    if a.cmd == "build":
        sys.exit(cmd_build(jd, v))
    if a.cmd == "render":
        sys.exit(cmd_render(jd, v, a.nomusic, a.suffix))
    sys.exit(cmd_levels(jd, v, a.delta))


if __name__ == "__main__":
    main()
