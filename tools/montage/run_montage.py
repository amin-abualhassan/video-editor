"""Montage orchestrator: create a job, run stages M1-M9, resume from job.json.

  new <name> --footage DIR [--music F] [--reference F] [--brief TEXT] [--content TEXT|FILE]
             [--opt key=value ...]          create projects/<name>/job.json
  run <job> [--from M3] [--to M8]           run stages until done or a model decision is needed
  status [<job>]                            one line per montage job

Exit codes of `run`:
  0   delivered (or reached --to)
  10  needs the model: vision tags  (run the clip-cataloguer agent on the listed sheets)
  11  needs the model: reference style  (write reference/style.json + style.md)
  12  needs the model: treatment/plan review  (edit plan/montage_vN.json, or accept; `review` option stops here)
  13  needs the model: visual QA  (look at qa sheets; fix or accept)
  14  needs the model: caption  (write outputs/caption.txt)
  20  needs the USER (allowed stop): no music / install / upload
  30  core-path failure (probe, catalog, plan, build, render) after retries
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import PROJECTS, ROOT, decide, job_path, load_job, save_job  # noqa: E402

HERE = Path(__file__).resolve().parent
STAGES = ["M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9"]
DEFAULT_OPTS = {"format": "reel", "length": None, "section": None, "fps": None, "text": None, "order": None,
                "variants": 1, "review": False, "ig_sound": False}


def parse_opts(items: list[str]) -> dict:
    o = {}
    for it in items or []:
        if "=" in it:
            k, v = it.split("=", 1)
        else:
            k, v = it, True
        k = k.replace("-", "_")
        if isinstance(v, str) and v.lower() in ("true", "false"):
            v = v.lower() == "true"
        elif isinstance(v, str) and v.isdigit():
            v = int(v)
        o[k] = v
    return o


def cmd_new(a) -> None:
    jd = PROJECTS / a.name
    if (jd / "job.json").exists():
        raise SystemExit(f"job exists: {jd.as_posix()} (use run)")
    foot = Path(a.footage).resolve()
    if not foot.is_dir():
        raise SystemExit(f"footage folder not found: {foot}")
    for sub in ("reference", "music", "plan", "media", "graphics", "resolve", "qa", "outputs"):
        (jd / sub).mkdir(parents=True, exist_ok=True)
    opts = {**DEFAULT_OPTS, **parse_opts(a.opt)}
    content = a.content
    if content and Path(content).is_file():
        content = {"file": str(Path(content).resolve())}
    job = {
        "job": a.name, "kind": "montage", "stage": "new", "created": dt.datetime.now().isoformat(timespec="seconds"),
        "inputs": {"footage": foot.as_posix(), "music": str(Path(a.music).resolve()) if a.music else None,
                   "reference": str(Path(a.reference).resolve()) if a.reference else None,
                   "brief": a.brief, "content": content},
        "options": opts, "fps": None, "resolution": None, "plan_version": 0, "resolve": {"project": a.name, "timelines": []},
        "done": [],
    }
    save_job(jd, job)
    (jd / "decisions.md").write_text(f"# Decisions: {a.name}\n\n", encoding="utf-8")
    print(f"created {jd.as_posix()}")


def step(script: str, *args) -> int:
    r = subprocess.run([sys.executable, str(HERE / script), *map(str, args)])
    return r.returncode


def cmd_run(a) -> None:
    from stages import run_stages  # noqa: E402  (stage logic lives in stages.py)
    sys.exit(run_stages(job_path(a.job), a.frm, a.to, a.retry))


def cmd_status(a) -> None:
    jobs = [job_path(a.job)] if a.job else [p.parent for p in sorted(PROJECTS.glob("*/job.json"))]
    for jd in jobs:
        j = load_job(jd)
        if j.get("kind") != "montage":
            continue
        outs = sorted((jd / "outputs").glob("*.mp4"))
        print(" | ".join(x for x in [j["job"], j["stage"], f"fps {j.get('fps')}" if j.get("fps") else "",
                                     f"plan v{j.get('plan_version')}" if j.get("plan_version") else "",
                                     f"{len(j['resolve'].get('timelines', []))} timeline(s)",
                                     outs[-1].name if outs else ""] if x))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("name")
    n.add_argument("--footage", required=True)
    n.add_argument("--music")
    n.add_argument("--reference")
    n.add_argument("--brief")
    n.add_argument("--content")
    n.add_argument("--opt", nargs="*", default=[])
    r = sub.add_parser("run")
    r.add_argument("job")
    r.add_argument("--from", dest="frm")
    r.add_argument("--to")
    r.add_argument("--retry", action="store_true", help="re-run the stage that failed")
    s = sub.add_parser("status")
    s.add_argument("job", nargs="?")
    a = ap.parse_args()
    {"new": cmd_new, "run": cmd_run, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    main()
