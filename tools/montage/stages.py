"""Stage runner for run_montage.py. Each stage is a script; state is job.json['done'].

Model hand-offs exit with the codes documented in run_montage.py; re-run `run <job>` afterwards
and it resumes at the first stage not yet done (or --from).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from mcommon import MCP_PY, MONTAGE_PY, decide, latest, load_job, load_json, mcp_env, save_job

HERE = Path(__file__).resolve().parent
ORDER = ["M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9"]


def sh(py: Path, script: str, *args, env_extra: dict | None = None) -> tuple[int, str]:
    import os
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", **(env_extra or {})}
    r = subprocess.run([str(py), str(HERE / script), *map(str, args)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    out = (r.stdout or "") + ("\n" + r.stderr[-1500:] if r.returncode not in (0, 10, 11, 12, 13, 14, 20) and r.stderr else "")
    lines = [ln for ln in out.splitlines() if ln.strip() and "Warning" not in ln and "warn(" not in ln]
    print(f"[{script} {' '.join(map(str, args[:1]))}] exit {r.returncode}\n" + "\n".join(lines[-12:]), flush=True)
    return r.returncode, out


def mark(jd: Path, st: str) -> None:
    job = load_job(jd)
    if st not in job["done"]:
        job["done"].append(st)
    job["stage"] = st
    save_job(jd, job)


def run_stages(jd: Path, frm: str | None, to: str | None, retry: bool) -> int:
    job = load_job(jd)
    if frm:
        job["done"] = [s for s in job["done"] if ORDER.index(s) < ORDER.index(frm)]
        save_job(jd, job)
    last = ORDER.index(to) if to else len(ORDER) - 1
    for st in ORDER[: last + 1]:
        job = load_job(jd)
        if st in job["done"]:
            continue
        rc = globals()[f"stage_{st}"](jd, retry)
        if rc != 0:
            return rc
        mark(jd, st)
    return 0


def stage_M1(jd, retry):
    rc, _ = sh(MONTAGE_PY, "probe_footage.py", jd.name)
    return 0 if rc == 0 else 30


def stage_M2(jd, retry):
    tn = jd / "catalog" / "tags_new.json"
    if tn.exists():
        sh(MONTAGE_PY, "catalog.py", "tags", jd.name, "--file", tn)
        tn.rename(tn.with_name(f"tags_merged_{len(list(tn.parent.glob('tags_merged_*'))) + 1}.json"))
    rc, _ = sh(MONTAGE_PY, "catalog.py", "analyze", jd.name)
    if rc == 10:
        print(f"NEED_MODEL vision tags: run the clip-cataloguer agent on {jd.name} (catalog/tags_needed.json), then `run {jd.name}` again")
        return 10
    return 0 if rc == 0 else 30


def stage_M3(jd, retry):
    rc, _ = sh(MONTAGE_PY, "music_analyze.py", jd.name)
    if rc == 20:
        return 20
    if rc != 0:
        return 30
    if str(load_job(jd)["options"].get("text") or "") == "lyrics":
        rcl, out = sh(MONTAGE_PY, "lyrics_align.py", jd.name)
        if rcl != 0:  # enhancement: degrade to no lyric text, keep going
            decide(jd, "M3", f"lyrics failed ({out.strip().splitlines()[-1][:120] if out.strip() else rcl}); no lyric text")
    return 0


def stage_M4(jd, retry):
    rc, _ = sh(MONTAGE_PY, "reference_analyze.py", jd.name)
    if rc == 11:
        return 11
    return 0 if rc == 0 else 30


def stage_M5(jd, retry):
    job = load_job(jd)
    v = latest(jd / "plan", "montage", ".json")
    reviewed = job.get("plan_reviewed") == v and v > 0
    if not v:
        rc, _ = sh(MONTAGE_PY, "plan.py", "draft", jd.name)
        if rc != 0:
            return 30
        v = latest(jd / "plan", "montage", ".json")
    rc, _ = sh(MONTAGE_PY, "plan.py", "validate", jd.name)
    if rc != 0:
        print("NEED_MODEL: plan invalid - fix plan/montage_vN.json (see errors above)")
        return 12
    if not reviewed:
        job = load_job(jd)
        job["plan_reviewed"] = v  # the next run proceeds; the model edits the plan in between if it wants to
        save_job(jd, job)
        sh(MONTAGE_PY, "plan.py", "shotlist", jd.name)
        print(f"NEED_MODEL plan review: read plan/treatment.md + the shot list; edit plan/montage_v{v}.json if needed "
              f"(then `plan.py validate`), log changes in decisions.md; then `run {jd.name}` again"
              + ("  [review option: show the user and STOP]" if job["options"].get("review") else ""))
        return 12
    return 0


def stage_M6(jd, retry):
    rc, _ = sh(MONTAGE_PY, "prepare_media.py", jd.name)
    if rc != 0:
        return 30
    rc, _ = sh(MONTAGE_PY, "plan.py", "validate", jd.name, "--media")
    return 0 if rc == 0 else 30


def stage_M7(jd, retry):
    for attempt in (1, 2):
        rc, out = sh(MCP_PY, "build_resolve.py", "build", jd.name, env_extra=mcp_env())
        if rc == 0:
            return 0
        if "already exists" in out:
            print("timeline exists: bump the plan version (plan.py draft --version N+1 or copy + edit) and re-run")
            return 30
        if "BRIDGE" in out or "not answering" in out:
            print("NEED_USER: Resolve bridge not answering (open Resolve + a project, Workspace > Scripts > resolve_bridge; "
                  "check for a modal dialog)")
            return 20
        decide(jd, "M7", f"build attempt {attempt} failed; " + ("retrying" if attempt == 1 else "giving up"))
    return 30


def stage_M8(jd, retry):
    job = load_job(jd)
    v = latest(jd / "plan", "montage", ".json")
    for attempt in (1, 2):
        rc, _ = sh(MCP_PY, "build_resolve.py", "render", jd.name, env_extra=mcp_env())
        if rc == 0:
            break
        decide(jd, "M8", f"render attempt {attempt} failed")
    else:
        return 30
    rc, out = sh(MONTAGE_PY, "qa.py", "conform", jd.name)
    if '"conformed": true' in out:
        decide(jd, "M8", "render bitrate above 30 Mbps (Resolve refuses quality settings): video re-encoded to ~22 Mbps, audio copied")
    rc, out = sh(MONTAGE_PY, "qa.py", "check", jd.name)
    rep = load_json(jd / "qa" / f"report_v{v}.json")
    fix = rep.get("loudness_fix_db", 0.0)
    off = abs(rep["loudness"]["integrated"] + 14) > 1.0 or rep["loudness"]["true_peak"] > -1.0
    if off and abs(fix) > 0.05:
        rcl, _ = sh(MCP_PY, "build_resolve.py", "levels", jd.name, "--delta", fix, env_extra=mcp_env())
        if rcl == 0:
            decide(jd, "M8", f"loudness {rep['loudness']['integrated']} LUFS: all track levels {fix:+.2f} dB, re-render")
            sh(MCP_PY, "build_resolve.py", "render", jd.name, env_extra=mcp_env())
            sh(MONTAGE_PY, "qa.py", "conform", jd.name)
            sh(MONTAGE_PY, "qa.py", "check", jd.name)
            rep = load_json(jd / "qa" / f"report_v{v}.json")
        if abs(rep["loudness"]["integrated"] + 14) > 1.0 or rep["loudness"]["true_peak"] > -1.0:
            g = rep["loudness_fix_db"]
            sh(MONTAGE_PY, "qa.py", "gain", jd.name, "--db", g)
            decide(jd, "M8", f"loudness still off after track levels: single {g:+.2f} dB gain on the deliverable audio (video copied)")
            sh(MONTAGE_PY, "qa.py", "check", jd.name)
    rep = load_json(jd / "qa" / f"report_v{v}.json")
    job = load_job(jd)
    if job.get("visual_qa") != v:
        job["visual_qa"] = v
        save_job(jd, job)
        print(f"NEED_MODEL visual QA: look at {rep['sheets']} (text legibility, safe areas, text over faces, repeats/jump cuts, "
              f"colour jumps, cut-off heads). Fix -> new plan version (max 2 fix passes) or accept; then `run {jd.name}` again")
        return 13
    return 0


def stage_M9(jd, retry):
    job = load_job(jd)
    v = latest(jd / "plan", "montage", ".json")
    rc, _ = sh(MONTAGE_PY, "deliver.py", "needs-nomusic", jd.name)
    if rc == 0 and not (jd / "outputs" / f"{jd.name}_v{v}_nomusic.mp4").exists():
        sh(MONTAGE_PY, "deliver.py", "nomusic", jd.name)
        decide(jd, "M9", "no-music version: Resolve video + offline mix of SFX/natural sound (ig-sound or commercial/unknown-licence track)")
    sh(MONTAGE_PY, "deliver.py", "cover", jd.name)
    sh(MONTAGE_PY, "deliver.py", "caption-draft", jd.name)
    sh(MONTAGE_PY, "deliver.py", "report", jd.name)
    if not (jd / "outputs" / "caption.txt").exists():
        print(f"NEED_MODEL caption: write {(jd / 'outputs' / 'caption.txt').as_posix()} from caption_draft.txt, then `run {jd.name}` again")
        return 14
    return 0
