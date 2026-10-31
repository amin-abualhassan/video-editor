"""Read-only check of the live Resolve bridge: what it reports vs. what bridge.json says.

Prints the bridge's own `health` payload (product, version, current project, session,
policy.media_roots/output_roots) and compares the live roots with the canonical
~/.config/davinci-resolve-mcp/bridge.json and every installed runtime copy
(<Resolve Fusion dir>/.davinci_mcp_runtime/bridge.json, which the launcher reads first).

`health` only calls GetProductName/GetVersionString/GetCurrentPage/GetCurrentProject/GetName,
so nothing in the open project changes.

Changing roots (no installer flag exists): add them to the canonical bridge.json, re-run
`scripts/install_resolve_bridge.py` (it keeps those roots and copies the file into each
runtime dir), then restart the bridge, or use --reload (the bridge re-reads its config in
place; handles go stale; the project is untouched).

Exit codes: 0 live roots match config (and every --expect-root is live), 1 mismatch, 2 bridge down.

Usage:
  python tools/bridge_health.py [--expect-root E:/Imperial_Reel ...] [--json] [--reload]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "montage"))

CANONICAL = Path.home() / ".config" / "davinci-resolve-mcp" / "bridge.json"
RUNTIME_COPIES = [
    Path(os.environ.get("APPDATA", "")) / "Blackmagic Design/DaVinci Resolve/Support/Fusion/.davinci_mcp_runtime/bridge.json",
    Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "Blackmagic Design/DaVinci Resolve/Fusion/.davinci_mcp_runtime/bridge.json",
]
KEYS = (("media_roots", "allowed_media_roots"), ("output_roots", "allowed_output_roots"))


def norm(roots) -> list[str]:
    """The bridge's own normalisation (PathPolicy._normalize): realpath(expanduser), deduped."""
    return list(dict.fromkeys(os.path.realpath(os.path.expanduser(r)) for r in roots or []))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--expect-root", action="append", default=[], metavar="PATH",
                    help="fail unless PATH is a live media AND output root (repeatable)")
    ap.add_argument("--json", action="store_true", help="print the full health payload")
    ap.add_argument("--reload", action="store_true",
                    help="first ask the bridge to re-read its runtime + config in place (not read-only)")
    args = ap.parse_args()

    from mcommon import ensure_mcp_venv, MCP_ROOT
    ensure_mcp_venv()
    sys.path.insert(0, str(MCP_ROOT))
    from src.utils.resolve_bridge_client import connect, BridgeUnavailable, BridgeCallError

    try:
        proxy = connect(require_enabled=False)
        if args.reload:
            r = proxy.bridge_reload()
            print(f"reload: session {r.get('session')} reloaded={r.get('reloaded')}")
        health = proxy.bridge_health() or {}
    except (BridgeUnavailable, BridgeCallError, OSError) as exc:
        print(f"bridge DOWN: {exc}")
        return 2

    if args.json:
        print(json.dumps(health, indent=2, sort_keys=True))
    policy = health.get("policy") or {}
    print(f"bridge  : {health.get('product')} {health.get('version')} ({health.get('edition')}), "
          f"session {health.get('session')}, page {health.get('current_page')}")
    print(f"project : {health.get('current_project')}")

    ok = True
    sources = {"canonical": CANONICAL, **{f"runtime{i + 1}": p for i, p in enumerate(RUNTIME_COPIES) if p.is_file()}}
    configs = {}
    for name, path in sources.items():
        try:
            configs[name] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"{name:9}: unreadable {path} ({exc})")
            ok = False
    for live_key, cfg_key in KEYS:
        live = list(policy.get(live_key) or [])
        print(f"{live_key:13} live: {live}")
        for name, cfg in configs.items():
            want = norm(cfg.get(cfg_key))
            if want != live:
                print(f"  MISMATCH vs {name} ({sources[name]}): {want}")
                ok = False
    for root in args.expect_root:
        r = norm([root])[0]
        for live_key, _ in KEYS:
            if r not in (policy.get(live_key) or []):
                print(f"  MISSING expected {live_key}: {r}")
                ok = False
    if ok:
        print(f"OK: live roots match bridge.json and all {len(configs) - 1} runtime copies")
    else:
        print("FAIL: live bridge differs from config -> restart the bridge (or --reload)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
