"""One line per job: name | stage | duration | language | latest cut | timelines | graphics.

Usage:
  python tools/status.py
"""
from __future__ import annotations

import argparse

from _common import all_jobs, fmt_s, latest_version, load_job, load_json


def main() -> None:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    jobs = all_jobs()
    if not jobs:
        print("no jobs")
        return
    for jd in jobs:
        j = load_job(jd)
        dur = ""
        if (jd / "probe.json").exists():
            dur = fmt_s(load_json(jd / "probe.json")["summary"]["duration_s"])
        cv = latest_version(jd / "edit", "cuts", ".json")
        cut = ""
        if cv:
            st = load_json(jd / "edit" / f"cuts_v{cv}.json")["stats"]
            cut = f"cut v{cv} {fmt_s(st['cut_s'])} (-{st['removed_pct']}%)"
        tls = len(j.get("resolve", {}).get("timelines", []))
        gv = latest_version(jd / "graphics", "plan", ".md")
        flags = ",".join(j.get("flags", []))
        print(" | ".join(x for x in [j["job"], j["stage"], dur, j.get("language") or "",
                                     cut, f"{tls} timeline(s)" if tls else "", f"graphics plan v{gv}" if gv else "",
                                     f"flags: {flags}" if flags else ""] if x))


if __name__ == "__main__":
    main()
