"""Montage setup step 1: probe what the live Resolve MCP can do (free 21.0.4 over the bridge).

Creates a throwaway project `zz-montage-probe` with generated test media (in
projects/_selftest/probe/), exercises the 12 capabilities from SPEC §3, writes
projects/_selftest/probe/probe_report.json + .md, then deletes the throwaway projects
(after re-loading the project that was open before).

Usage:
  python tools/montage/probe_resolve.py            # full probe
  python tools/montage/probe_resolve.py --keep     # keep zz-montage-probe for inspection
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import PROJECTS, ensure_mcp_venv, ffmpeg  # noqa: E402

PROJ = "zz-montage-probe"
PROJ_IMP = "zz-montage-probe-drp"
OUT = PROJECTS / "_selftest" / "probe"
FPS = 30
W, H = 1080, 1920


def make_media() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    m = {
        "a": OUT / "probe_a_30p.mp4", "b": OUT / "probe_b_30p.mp4",
        "hfr": OUT / "probe_c_60p.mp4", "wav": OUT / "probe_tone.wav",
    }
    if not m["a"].exists():
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={W}x{H}:r={FPS}:d=6", "-f", "lavfi", "-i", "sine=f=440:d=6:sample_rate=48000",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-c:a", "aac", "-shortest", str(m["a"]))
        ffmpeg("-f", "lavfi", "-i", f"smptebars=s={W}x{H}:r={FPS}:d=6", "-f", "lavfi", "-i", "sine=f=660:d=6:sample_rate=48000",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-c:a", "aac", "-shortest", str(m["b"]))
        ffmpeg("-f", "lavfi", "-i", f"testsrc=s={W}x{H}:r=60:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30",
               str(m["hfr"]))
        ffmpeg("-f", "lavfi", "-i", "sine=f=220:d=8:sample_rate=48000", "-ac", "2", "-c:a", "pcm_s16le", str(m["wav"]))
    return m


def fcpxml(m: dict, path: Path) -> None:
    def uri(p: Path) -> str:
        return "file:///" + p.as_posix()
    x = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.9">
  <resources>
    <format id="r1" name="FFVideoFormatRateUndefined" frameDuration="1/{FPS}s" width="{W}" height="{H}"/>
    <asset id="r2" name="probe_a_30p" src="{uri(m['a'])}" start="0s" duration="180/{FPS}s" hasVideo="1" hasAudio="1" format="r1" audioSources="1" audioChannels="1" audioRate="48000"/>
    <asset id="r3" name="probe_b_30p" src="{uri(m['b'])}" start="0s" duration="180/{FPS}s" hasVideo="1" hasAudio="1" format="r1" audioSources="1" audioChannels="1" audioRate="48000"/>
    <effect id="r4" name="Cross Dissolve" uid="FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"/>
  </resources>
  <library>
    <event name="zz-probe">
      <project name="zz-fcpxml-import">
        <sequence format="r1" duration="150/{FPS}s" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
          <spine>
            <asset-clip ref="r2" offset="0s" name="probe_a_30p" start="30/{FPS}s" duration="75/{FPS}s" format="r1" tcFormat="NDF">
              <adjust-transform position="0 0" scale="1.2 1.2">
                <param name="scale">
                  <keyframeAnimation>
                    <keyframe time="30/{FPS}s" value="1 1"/>
                    <keyframe time="105/{FPS}s" value="1.4 1.4"/>
                  </keyframeAnimation>
                </param>
              </adjust-transform>
              <marker start="45/{FPS}s" duration="1/{FPS}s" value="fcpxml marker"/>
            </asset-clip>
            <transition name="Cross Dissolve" offset="60/{FPS}s" duration="30/{FPS}s">
              <filter-video ref="r4" name="Cross Dissolve"/>
            </transition>
            <asset-clip ref="r3" offset="75/{FPS}s" name="probe_b_30p" start="30/{FPS}s" duration="75/{FPS}s" format="r1" tcFormat="NDF">
              <timeMap>
                <timept time="0s" value="30/{FPS}s" interp="linear"/>
                <timept time="75/{FPS}s" value="67/{FPS}s" interp="linear"/>
              </timeMap>
              <adjust-blend amount="0.5"/>
            </asset-clip>
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""
    path.write_text(x, encoding="utf-8")


def otio(m: dict, path: Path) -> None:
    def clip(name, p, start, dur):
        return {"OTIO_SCHEMA": "Clip.2", "name": name, "metadata": {},
                "source_range": {"OTIO_SCHEMA": "TimeRange.1",
                                 "start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": start},
                                 "duration": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": dur}},
                "media_references": {"DEFAULT_MEDIA": {"OTIO_SCHEMA": "ExternalReference.1", "target_url": "file:///" + p.as_posix(),
                                                       "available_range": {"OTIO_SCHEMA": "TimeRange.1",
                                                                           "start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": 0},
                                                                           "duration": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": 180}}}},
                "active_media_reference_key": "DEFAULT_MEDIA", "effects": [], "markers": []}
    tr = {"OTIO_SCHEMA": "Transition.1", "name": "Cross Dissolve", "transition_type": "SMPTE_Dissolve", "metadata": {},
          "in_offset": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": 15},
          "out_offset": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": 15}}
    tl = {"OTIO_SCHEMA": "Timeline.1", "name": "zz-otio-import", "metadata": {},
          "global_start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": FPS, "value": 0},
          "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "metadata": {}, "effects": [], "markers": [],
                     "children": [{"OTIO_SCHEMA": "Track.1", "name": "V1", "kind": "Video", "metadata": {}, "effects": [],
                                   "markers": [], "children": [clip("probe_a_30p", m["a"], 30, 75), tr,
                                                               clip("probe_b_30p", m["b"], 30, 75)]}]}}
    path.write_text(json.dumps(tl, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    ensure_mcp_venv()
    from rlib import R

    rep: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "results": {}}

    def rec(key, ok, **info):
        rep["results"][key] = {"ok": ok, **info}
        print(f"{'PASS' if ok else 'FAIL'}  {key}: {json.dumps(info, default=str)[:300]}", flush=True)

    def test(key, fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            rec(key, False, error=str(e)[:500], trace=traceback.format_exc()[-600:])

    ver = R.call("resolve_control", "get_version")
    rep["resolve"] = ver.get("version_string")
    orig = R.call("project_manager", "get_current").get("name")
    rep["original_project"] = orig
    R.try_call("project_manager", "save")
    m = make_media()
    projects = R.call("project_manager", "list").get("projects", [])
    names = [p if isinstance(p, str) else p.get("name") for p in projects]
    for pn in (PROJ, PROJ_IMP):
        if pn in names:
            R.call("project_manager", "delete", {"name": pn, "close_current": True})
    R.call("project_manager", "create", {"name": PROJ})
    assert R.call("project_manager", "get_current")["name"] == PROJ

    # 1 resolution + fps
    def t1():
        res = {}
        res["mismatch_behavior"] = R.call("project_settings", "get_setting", {"name": "timelineInputResMismatchBehavior"}).get("settings")
        for k, v in (("timelineResolutionWidth", str(W)), ("timelineResolutionHeight", str(H)), ("timelineFrameRate", str(FPS)),
                     ("timelinePlaybackFrameRate", str(FPS))):
            ok, r = R.try_call("project_settings", "set_setting", {"name": k, "value": v})
            got = R.call("project_settings", "get_setting", {"name": k}).get("settings")
            res[k] = {"set_ok": ok, "readback": got, "detail": (r if not ok else None)}
        rec("1_project_resolution_fps", all(res[k]["set_ok"] for k in ("timelineResolutionWidth", "timelineResolutionHeight", "timelineFrameRate")), **res)
    test("1_project_resolution_fps", t1)

    ids = {}

    def t_import():
        r = R.call("media_pool", "safe_import_media", {"paths": [str(p) for p in m.values()]})
        imp = r.get("clips") or []
        for c in imp:
            nm = c.get("name", "")
            for k, p in m.items():
                if p.name == nm or p.stem == nm:
                    ids[k] = c.get("id") or c.get("clip_id")
        if len(ids) < 4:
            raise RuntimeError(f"import mapping incomplete: {json.dumps(r)[:400]}")
        fps = {k: R.call("media_pool_item", "get_clip_property", {"clip_id": v, "key": "FPS"}) for k, v in ids.items()}
        rec("0_import_media", True, ids=ids, fps=fps)
    test("0_import_media", t_import)
    if len(ids) < 4:
        return finish(R, rep, orig, a.keep)

    tl_name = "zz probe tl"

    # 2 placement on tracks at record frames
    def t2():
        R.call("media_pool", "create_timeline_from_clips", {"name": tl_name, "if_exists": "fail", "clip_infos": [
            {"clip_id": ids["a"], "start_frame": 0, "end_frame": 60, "record_frame": 0, "track_index": 1},
            {"clip_id": ids["b"], "start_frame": 30, "end_frame": 90, "record_frame": 60, "track_index": 1}]})
        cur = R.use_timeline(tl_name)
        start = cur.get("start_frame")
        R.try_call("timeline", "add_track", {"track_type": "video"})
        R.try_call("timeline", "add_track", {"track_type": "audio", "options": {"audioType": "stereo"}})
        r1 = R.call("media_pool", "append_to_timeline", {"clip_infos": [
            {"clip_id": ids["b"], "start_frame": 0, "end_frame": 30, "record_frame": 45, "record_frame_mode": "relative", "track_index": 2, "media_type": 1}]})
        r2 = R.call("media_pool", "append_to_timeline", {"clip_infos": [
            {"clip_id": ids["wav"], "start_frame": 0, "end_frame": 90, "record_frame": 15, "record_frame_mode": "relative", "track_index": 2, "media_type": 2}]})
        st = R.call("timeline", "probe_timeline_structure", {"track_types": ["video", "audio"]})
        v2 = [t for t in st["tracks"]["video"]["tracks"] if t["track_index"] == 2][0]["items"]
        a2 = [t for t in st["tracks"]["audio"]["tracks"] if t["track_index"] == 2][0]["items"]
        tl_set = {k: R.call("timeline", "get_setting", {"name": k}).get("settings")
                  for k in ("timelineResolutionWidth", "timelineResolutionHeight", "timelineFrameRate")}
        ok = bool(v2) and v2[0]["start"] - start == 45 and bool(a2) and a2[0]["start"] - start == 15
        rec("2_place_on_track_at_record_frame", ok, start_frame=start, v2=[(i["start"] - start, i["end"] - start, i["source_start"], i["source_end"]) for i in v2],
            a2=[(i["start"] - start, i["end"] - start) for i in a2], append_results=[r1, r2], timeline_settings=tl_set,
            note="append_to_timeline with record_frame_mode='relative'")
    test("2_place_on_track_at_record_frame", t2)

    item = {"track_type": "video", "track_index": 1, "item_index": 0}

    # 3 static transforms
    def t3():
        R.use_timeline(tl_name)
        R.call("timeline_item", "set_transform", {**item, "ZoomX": 1.35, "ZoomY": 1.35, "Pan": 120.0, "Tilt": -80.0})
        R.call("timeline_item", "set_crop", {**item, "CropLeft": 20.0, "CropRight": 20.0})
        R.call("timeline_item", "set_composite", {**item, "Opacity": 70.0, "CompositeMode": 6})
        tr = R.call("timeline_item", "get_transform", item)
        cr = R.call("timeline_item", "get_crop", item)
        co = R.call("timeline_item", "get_composite", item)
        ok = abs(float(tr.get("ZoomX", 0)) - 1.35) < 1e-3 and abs(float(tr.get("Pan", 0)) - 120) < 1e-3 and \
            abs(float(co.get("Opacity", 0)) - 70) < 1e-3 and float(cr.get("CropLeft", 0)) == 20.0
        rec("3_static_transforms", ok, transform=tr, crop=cr, composite=co)
    test("3_static_transforms", t3)

    # 4 clip FPS conform (60p -> 30)
    def t4():
        before = R.call("media_pool_item", "get_clip_property", {"clip_id": ids["hfr"], "key": "FPS"})
        ok_set, r = R.try_call("media_pool_item", "set_clip_property", {"clip_id": ids["hfr"], "key": "FPS", "value": "30"})
        after = R.call("media_pool_item", "get_clip_property", {"clip_id": ids["hfr"], "key": "FPS"})
        rec("4_clip_fps_conform", ok_set and "30" in json.dumps(after), before=before, after=after, set=r)
    test("4_clip_fps_conform", t4)

    # 5 transitions
    def t5():
        ok, r = R.try_call("timeline_item", "add_transition", {**item, "options": {"TransitionType": "Cross Dissolve", "Duration": 10}})
        rec("5_transitions_api", ok, result=r)
    test("5_transitions_api", t5)

    # 6 keyframes
    def t6():
        R.use_timeline(tl_name)
        r1 = R.try_call("timeline_item", "add_keyframe", {**item, "property": "ZoomX", "frame": 0, "value": 1.0})
        r2 = R.try_call("timeline_item", "add_keyframe", {**item, "property": "ZoomX", "frame": 30, "value": 1.5})
        kf = R.try_call("timeline_item", "get_keyframes", {**item, "property": "ZoomX"})
        ok = r1[0] and r2[0] and kf[0] and (kf[1].get("count") or 0) >= 2
        rec("6_keyframes_api", ok, add=[r1, r2], read=kf)
    test("6_keyframes_api", t6)

    # 7 volume + fades
    def t7():
        R.use_timeline(tl_name)
        ai = {"track_type": "audio", "track_index": 2, "item_index": 0}
        s = R.try_call("timeline_item", "set_audio", {**ai, "Volume": -6.0})
        g = R.try_call("timeline_item", "get_audio", ai)
        f = R.try_call("timeline_item", "set_fades", {**ai, "options": {"FadeIn": 5, "FadeOut": 5}})
        tv = R.try_call("timeline", "safe_set_audio_properties", {"properties": {"Volume": -6.0}, "track_type": "audio", "track_index": 1, "item_index": 0})
        vol = (g[1] or {}).get("Volume") if g[0] else None
        vol_ok = bool(s[0] and vol is not None and abs(float(vol) + 6) < 0.01)
        rec("7_audio_volume_fades", vol_ok, set_volume=s, get_audio=g, fades=f, safe_set=tv)
    test("7_audio_volume_fades", t7)

    # 8 markers
    def t8():
        R.use_timeline(tl_name)
        R.call("timeline_markers", "add", {"frame": 30, "color": "Blue", "name": "section", "note": "probe", "duration": 1})
        R.call("timeline_markers", "add", {"frame": 50, "color": "Red", "name": "degraded", "note": "probe", "duration": 1})
        allm = R.call("timeline_markers", "get_all")
        rec("8_markers", len(allm.get("markers") or {}) >= 2, markers=allm)
    test("8_markers", t8)

    # 9 LUT on all V1 items
    def t9():
        R.use_timeline(tl_name)
        cube = "LUT_3D_SIZE 2\n" + "".join(f"{r} {g} {b}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1))
        inst = R.call("lut", "install", {"name": "zz_probe_identity.cube", "source": cube, "overwrite": True})
        R.try_call("project_settings", "refresh_luts")
        lp = inst.get("set_lut_path")
        res = []
        for idx in (0, 1):
            src = {"track_type": "video", "track_index": 1, "item_index": idx}
            ok, r = R.try_call("graph", "set_lut", {**src, "source": "item", "node_index": 1, "lut_path": lp})
            got = R.try_call("graph", "get_lut", {**src, "source": "item", "node_index": 1})
            res.append({"set": [ok, r], "get": got})
        R.try_call("lut", "remove", {"name": "zz_probe_identity.cube"})
        rec("9_lut_all_v1", all(x["set"][0] for x in res), lut_path=lp, items=res)
    test("9_lut_all_v1", t9)

    # 10 timeline import (FCPXML + OTIO)
    def t10():
        out = {}
        for kind, fn, ext in (("fcpxml", fcpxml, ".fcpxml"), ("otio", otio, ".otio")):
            p = OUT / f"probe_import{ext}"
            fn(m, p)
            name = f"zz {kind} import"
            ok, r = R.try_call("media_pool", "import_timeline", {"path": str(p), "options": {"timelineName": name, "importSourceClips": True}})
            info = {"import": [ok, r]}
            if ok:
                try:
                    cur = R.use_timeline(name)
                    st = R.call("timeline", "probe_timeline_structure", {"track_types": ["video", "audio"]})
                    v = st["tracks"]["video"]["tracks"]
                    info["items"] = [[(i["start"] - cur["start_frame"], i["end"] - cur["start_frame"], i["source_start"], i["source_end"])
                                      for i in t["items"]] for t in v]
                    it0 = {"track_type": "video", "track_index": 1, "item_index": 0}
                    it1 = {"track_type": "video", "track_index": 1, "item_index": len(info["items"][0]) - 1}
                    info["transform0"] = R.try_call("timeline_item", "get_transform", it0)
                    info["zoom_keyframes0"] = R.try_call("timeline_item", "get_keyframes", {**it0, "property": "ZoomX"})
                    info["composite1"] = R.try_call("timeline_item", "get_composite", it1)
                    info["markers"] = R.try_call("timeline_markers", "get_all")
                    exp = OUT / f"roundtrip_{kind}.fcpxml"
                    e = R.try_call("timeline", "export_timeline_checked", {"path": str(exp), "format": "FCPXML_1_10", "require_temp_path": False})
                    info["export"] = e
                    inner = exp / "Info.fcpxml" if exp.is_dir() else exp
                    if inner.exists():
                        txt = inner.read_text(encoding="utf-8", errors="replace")
                        info["roundtrip_has_transition"] = "<transition" in txt
                        info["roundtrip_has_timeMap"] = "timeMap" in txt
                        info["roundtrip_has_keyframes"] = "keyframe" in txt
                except Exception as ex:  # noqa: BLE001
                    info["readback_error"] = str(ex)[:300]
            out[kind] = info
        rec("10_timeline_import", any(v["import"][0] for v in out.values()), **out)
    test("10_timeline_import", t10)

    # 11 render
    def t11():
        R.use_timeline(tl_name)
        rd = OUT / "render"
        rd.mkdir(exist_ok=True)
        codecs = R.try_call("render", "get_codecs", {"format": "mp4"})
        settings = {"SelectAllFrames": True, "TargetDir": str(rd), "CustomName": "probe_render", "FormatWidth": W, "FormatHeight": H,
                    "FrameRate": FPS, "VideoQuality": 20000, "ExportVideo": True, "ExportAudio": True,
                    "AudioCodec": "aac", "AudioSampleRate": 48000, "AudioBitDepth": 16}
        R.call("render", "set_format_and_codec", {"format": "mp4", "codec": "H264"})
        refused = [k for k, v_ in settings.items() if not R.try_call("render", "set_settings", {"settings": {k: v_}})[0]]
        good = {k: v_ for k, v_ in settings.items() if k not in refused}
        job = R.call("render", "prepare_render_job", {"target_dir": str(rd), "settings": good, "format": "mp4", "codec": "H264",
                                                      "custom_name": "probe_render", "require_temp_target": False})
        jid = job.get("job_id")
        R.call("render", "start", {"job_ids": [jid]})
        t0 = time.time()
        while time.time() - t0 < 240:
            time.sleep(2)
            if not R.call("render", "is_rendering").get("rendering"):
                break
        st = R.call("render", "get_job_status", {"job_id": jid})
        ver = R.try_call("render", "verify_output", {"job_id": jid, "expected_frames": 120})
        rec("11_render", ver[0] and bool((ver[1] or {}).get("output_exists")), refused_keys=refused, codecs=codecs, job=job, status=st, verify=ver,
            seconds=round(time.time() - t0, 1))
        R.try_call("render", "delete_job", {"job_id": jid})
    test("11_render", t11)

    # 12 .drp export/import + delete
    def t12():
        R.try_call("project_manager", "save")
        drp = OUT / "zz-montage-probe.drp"
        e = R.try_call("project_manager", "export_project", {"name": PROJ, "path": str(drp)})
        i = R.try_call("project_manager", "import_project", {"path": str(drp), "name": PROJ_IMP}) if drp.exists() else (False, "no drp")
        rec("12_drp_import", e[0] and i[0], export=e, imported=i, drp_exists=drp.exists())
    test("12_drp_import", t12)

    finish(R, rep, orig, a.keep)


def finish(R, rep, orig, keep):
    R.try_call("project_manager", "save")
    if not keep:
        dels = {}
        if orig and orig not in (PROJ, PROJ_IMP):
            dels["reload_original"] = R.try_call("project_manager", "load", {"name": orig})
        for pn in (PROJ_IMP, PROJ):
            dels[pn] = R.try_call("project_manager", "delete", {"name": pn, "close_current": True})
        names = [p if isinstance(p, str) else p.get("name") for p in R.call("project_manager", "list").get("projects", [])]
        dels["remaining_probe_projects"] = [n for n in names if n and n.startswith("zz-montage-probe")]
        rep["results"]["13_delete_project"] = {"ok": not dels["remaining_probe_projects"], **dels}
        print(f"cleanup: {json.dumps(dels, default=str)[:400]}")
    rep["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    r = rep["results"]
    ok = lambda k: bool(r.get(k, {}).get("ok"))  # noqa: E731
    caps = {"probed": rep["finished"], "resolve": rep.get("resolve"),
            "project_res_fps": ok("1_project_resolution_fps"), "place_track_record": ok("2_place_on_track_at_record_frame"),
            "static_transforms": ok("3_static_transforms"), "clip_fps_conform": ok("4_clip_fps_conform"),
            "transitions_api": ok("5_transitions_api"), "keyframes_api": ok("6_keyframes_api"),
            "audio_volume_api": ok("7_audio_volume_fades"), "markers": ok("8_markers"), "lut_per_item": ok("9_lut_all_v1"),
            "timeline_import": {k: bool(v.get("import", [False])[0]) for k, v in r.get("10_timeline_import", {}).items() if isinstance(v, dict)},
            "render": ok("11_render"), "render_codec": "H264",
            "render_refused_keys": (r.get("11_render") or {}).get("refused_keys"), "drp_import": ok("12_drp_import"), "delete_project": ok("13_delete_project"),
            "mismatch_behavior": (r.get("1_project_resolution_fps") or {}).get("mismatch_behavior")}
    from mcommon import MCONFIG
    (MCONFIG / "capabilities.json").write_text(json.dumps(caps, indent=1, default=str), encoding="utf-8")
    (OUT / "probe_report.json").write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    R.save_log(OUT / "probe_calls.json")
    print(f"report: {(OUT / 'probe_report.json').as_posix()}")


if __name__ == "__main__":
    main()
