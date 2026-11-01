"""Resolve helper ops for landscape master jobs (runs in the MCP venv over the in-app bridge).

  pool <job>                              dump every bin's clips -> resolve/pool.json
                                          {name: {id, file_path, bin, fps, frames, start_tc, proxy}}
  import <job> --bin NAME FILE...         safe_import_media into Master/NAME (creates the bin), then pool
  link-proxies <job> --manifest M         link each Footage clip to its proxy (proxies.json from
                                          make_proxies.py), read back "Proxy"/"Proxy Media Path"
                                          -> resolve/proxies_linked.json. Exit 1 if any link fails.
  decode-test <job> --clip C0534 --start-frame N [--frames 48] --out DIR
                                          throwaway timeline with N..N+frames of the clip, render
                                          ProRes 422 HQ to DIR, compare every frame with ffmpeg's
                                          decode of the same source frames (PSNR), then delete the
                                          timeline and the render. -> resolve/decode_test.json
  render-preset <job> --name NAME         (after a render setup) save the loaded render settings as NAME

All writes are read back. Timelines are targeted by name.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_mcp_venv, job_path, load_json, save_json  # noqa: E402

PROPS = ["File Path", "FPS", "Frames", "Start TC", "Proxy", "Proxy Media Path", "Resolution", "Video Codec",
         "Audio Ch", "Duration"]


def get_bins(R) -> list[str]:
    root = R.call("media_pool", "get_root_folder").get("name") or "Master"
    subs = R.call("folder", "get_subfolders", {"path": root}).get("subfolders") or []
    names = [s.get("name") if isinstance(s, dict) else s for s in subs]
    return [root] + [f"{root}/{n}" for n in names]


def cmd_pool(jd: Path, R) -> dict:
    out = {}
    for b in get_bins(R):
        clips = R.call("folder", "get_clips", {"path": b}).get("clips") or []
        for c in clips:
            cid = c.get("id") or c.get("clip_id")
            nm = c.get("name")
            pr = R.call("media_pool_item", "get_clip_property", {"clip_id": cid, "key": PROPS}).get("properties") or {}
            out[nm] = {"id": cid, "bin": b.split("/")[-1], "file_path": pr.get("File Path"), "fps": pr.get("FPS"),
                       "frames": pr.get("Frames"), "start_tc": pr.get("Start TC"), "proxy": pr.get("Proxy"),
                       "proxy_path": pr.get("Proxy Media Path"), "resolution": pr.get("Resolution"),
                       "codec": pr.get("Video Codec"), "audio_ch": pr.get("Audio Ch"), "duration": pr.get("Duration")}
    save_json(jd / "resolve" / "pool.json", out)
    print(json.dumps({"clips": len(out), "bins": sorted({v["bin"] for v in out.values()})}))
    return out


def cmd_import(jd: Path, R, bin_name: str, files: list[str]) -> None:
    root = R.call("media_pool", "get_root_folder").get("name") or "Master"
    if f"{root}/{bin_name}" not in get_bins(R):
        R.call("media_pool", "add_subfolder", {"name": bin_name})
    pool = load_json(jd / "resolve" / "pool.json") if (jd / "resolve" / "pool.json").exists() else {}
    have = {str(Path(v["file_path"] or "")).lower() for v in pool.values() if v.get("file_path")}
    todo = [str(Path(f)) for f in files if str(Path(f)).lower() not in have]
    if todo:
        r = R.call("media_pool", "safe_import_media", {"paths": todo, "target_folder": f"{root}/{bin_name}"})
        print(f"imported {r.get('imported')} into {bin_name}")
    cmd_pool(jd, R)


def cmd_link_proxies(jd: Path, R, manifest: Path) -> int:
    man = load_json(manifest)
    pool = cmd_pool(jd, R)
    res, bad = {}, []
    for name, m in sorted(man.items()):
        if not m.get("ok"):
            bad.append(name)
            res[name] = {"ok": False, "why": "proxy not verified"}
            continue
        c = pool.get(name)
        if not c:
            bad.append(name)
            res[name] = {"ok": False, "why": "not in pool"}
            continue
        ok, r = R.try_call("media_pool", "link_proxy_checked", {"clip_id": c["id"], "proxy_path": str(Path(m["proxy_path"])),
                                                                "check_compatibility": True, "require_compatible": False})
        if not ok:
            ok, r = R.try_call("media_pool_item", "link_proxy", {"clip_id": c["id"], "proxy_path": str(Path(m["proxy_path"]))})
        pr = R.call("media_pool_item", "get_clip_property", {"clip_id": c["id"], "key": ["Proxy", "Proxy Media Path"]}).get("properties") or {}
        linked = str(Path(pr.get("Proxy Media Path") or "")).lower() == str(Path(m["proxy_path"])).lower()
        res[name] = {"ok": linked, "call_ok": ok, "proxy": pr.get("Proxy"), "proxy_media_path": pr.get("Proxy Media Path"),
                     "call": r if not ok else None}
        if not linked:
            bad.append(name)
    save_json(jd / "resolve" / "proxies_linked.json", res)
    R.try_call("project_manager", "save")
    print(json.dumps({"linked": len(res) - len(bad), "bad": bad}))
    return 1 if bad else 0


def _psnr(render: Path, src: str, s0: int, n: int) -> list[float]:
    """Per-frame luma PSNR (ffmpeg psnr filter, 960x540) of render frames 0..n-1 vs source frames s0..s0+n-1."""
    fc = (f"[0:v]setpts=N/TB,scale=960:540:flags=area,format=gray[a];"
          f"[1:v]select='between(n\\,{s0}\\,{s0 + n - 1})',setpts=N/TB,scale=960:540:flags=area,format=gray[b];"
          f"[a][b]psnr=stats_file=-")
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(render), "-i", src, "-filter_complex", fc, "-frames:v", str(n),
                        "-f", "null", "-"], capture_output=True, text=True)
    vals = []
    for ln in r.stdout.splitlines():
        for tok in ln.split():
            if tok.startswith("psnr_avg:") or tok.startswith("psnr_y:"):
                v = tok.split(":", 1)[1]
                vals.append(99.0 if v == "inf" else round(float(v), 2))
                break
    return vals


def psnr_frames(a: Path, src: str, start_frame: int, n: int, fps: str):
    out = _psnr(a, src, start_frame, n)
    best = {}  # alignment: does a +-2 frame source offset match better than 0?
    for off in (-2, -1, 0, 1, 2):
        v = _psnr(a, src, start_frame + off, n) if off else out
        best[off] = round(sum(v) / len(v), 2) if v else None
    cnt = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_frames", "-of", "csv=p=0", str(a)], capture_output=True, text=True).stdout.strip()
    cnt = next((t for t in cnt.split() if t.isdigit()), "0")
    return out, best, (int(cnt), n)


def cmd_decode_test(jd: Path, R, clip: str, start: int, n: int, out_dir: Path) -> int:
    pool = cmd_pool(jd, R)
    c = pool[clip if clip.upper().endswith(".MP4") else clip + ".MP4"]
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "_decode_test"
    tls = [t.get("name") if isinstance(t, dict) else t for t in R.call("timeline", "list").get("timelines", [])]
    custom = f"decode_test_{clip}"
    prev = out_dir / f"{custom}.mov"
    if name in tls and prev.exists():  # resume after a crash between render and compare
        cur = R.use_timeline(name)
        ver = {"output_path": str(prev), "warnings": ["resumed: existing test render reused"]}
    else:
        if name in tls:
            raise SystemExit("a _decode_test timeline exists without its render; delete it first")
        R.call("media_pool", "create_timeline_from_clips", {"name": name, "if_exists": "fail", "clip_infos": [
            {"clip_id": c["id"], "start_frame": start, "end_frame": start + n, "record_frame": 0, "track_index": 1}]})
        cur = R.use_timeline(name)
    st = R.call("timeline", "probe_timeline_structure", {"track_types": ["video"]})
    items = st["tracks"]["video"]["tracks"][0]["items"]
    if not prev.exists():
        R.call("render", "set_format_and_codec", {"format": "mov", "codec": "ProRes422HQ"})
        job_id = R.call("render", "prepare_render_job", {"target_dir": str(out_dir), "format": "mov", "codec": "ProRes422HQ",
                                                          "custom_name": custom, "require_temp_target": False,
                                                          "settings": {"SelectAllFrames": True, "TargetDir": str(out_dir),
                                                                       "CustomName": custom, "ExportVideo": True,
                                                                       "ExportAudio": False}}).get("job_id")
        R.call("render", "start", {"job_ids": [job_id]})
        t0 = time.time()
        while time.time() - t0 < 600:
            time.sleep(2)
            if not R.call("render", "is_rendering").get("rendering"):
                break
        ver = R.call("render", "verify_output", {"job_id": job_id, "expected_frames": n})
        R.try_call("render", "delete_job", {"job_id": job_id})
    outp = Path(ver.get("output_path") or "")
    res = {"clip": clip, "start_frame": start, "frames": n, "timeline_items": [
        {k: it.get(k) for k in ("start", "end", "source_start", "source_end", "source_fps")} for it in items],
        "render": str(outp), "render_exists": outp.exists(), "verify_warnings": ver.get("warnings")}
    if outp.exists():
        ps, offs, counts = psnr_frames(outp, c["file_path"], start, n, "24000/1001")
        res.update({"psnr_per_frame": ps, "psnr_min": min(ps) if ps else None,
                    "psnr_mean": round(sum(ps) / len(ps), 2) if ps else None, "offset_psnr": offs,
                    "frame_counts_render_src": counts})
        res["decodes_ok"] = bool(ps) and min(ps) > 35 and (offs[0] or 0) >= max(v or 0 for v in offs.values()) - 0.01             and counts[0] == n
    else:
        res["decodes_ok"] = False
    # clean up: timeline + render file
    tl_id = cur.get("id")
    okd, rd = R.try_call("media_pool", "delete_timelines", {"timeline_ids": [tl_id]})
    if not okd:
        try:
            R.call("media_pool", "delete_timelines", {"timeline_ids": [tl_id]}, confirm=True)
            okd = True
        except Exception as e:  # noqa: BLE001
            rd = str(e)
    tls = [t.get("name") if isinstance(t, dict) else t for t in R.call("timeline", "list").get("timelines", [])]
    res["timeline_deleted"] = name not in tls
    res["timelines_after"] = tls
    if outp.exists():
        outp.unlink()
    res["render_deleted"] = not outp.exists()
    R.try_call("project_manager", "save")
    save_json(jd / "resolve" / "decode_test.json", res)
    print(json.dumps({k: v for k, v in res.items() if k != "psnr_per_frame"}))
    return 0 if res["decodes_ok"] else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pool").add_argument("job")
    i = sub.add_parser("import")
    i.add_argument("job")
    i.add_argument("--bin", required=True)
    i.add_argument("files", nargs="+")
    lp = sub.add_parser("link-proxies")
    lp.add_argument("job")
    lp.add_argument("--manifest", required=True)
    d = sub.add_parser("decode-test")
    d.add_argument("job")
    d.add_argument("--clip", required=True)
    d.add_argument("--start-frame", type=int, required=True)
    d.add_argument("--frames", type=int, default=48)
    d.add_argument("--out", required=True)
    a = ap.parse_args()
    ensure_mcp_venv()
    from rlib import R
    jd = job_path(a.job)
    (jd / "resolve").mkdir(exist_ok=True)
    if a.cmd == "pool":
        cmd_pool(jd, R)
    elif a.cmd == "import":
        cmd_import(jd, R, a.bin, a.files)
    elif a.cmd == "link-proxies":
        sys.exit(cmd_link_proxies(jd, R, Path(a.manifest)))
    elif a.cmd == "decode-test":
        sys.exit(cmd_decode_test(jd, R, a.clip, a.start_frame, a.frames, Path(a.out)))


if __name__ == "__main__":
    main()
