"""Phase 0 health check: toolchain, GPU, disk, MCP install, bridge, Resolve, WhisperX venv.

The live MCP round-trip (resolve_control get_version) is done by the agent after this;
this script checks everything reachable without the MCP.

Usage:
  python tools/doctor.py [--gpu]      # --gpu also imports torch in the WhisperX venv (~10 s)
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
from pathlib import Path

from _common import CONFIG, WHISPERX_PY, free_bytes, gb, load_json

HOME = Path.home()
MCP = HOME / "davinci-resolve-mcp"


def run(cmd: list[str], timeout: int = 30) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return (r.stdout or r.stderr).strip()
    except Exception as e:
        return f"ERR {e}"


def row(name: str, found: str, status: str, fix: str = "") -> None:
    print(f"{name:<22} {found[:58]:<58} {status:<8} {fix}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gpu", action="store_true")
    a = ap.parse_args()
    print(f"{'component':<22} {'found':<58} {'status':<8} fix")
    for exe, args, fix in [("ffmpeg", ["-version"], "winget install --id Gyan.FFmpeg -e"),
                           ("ffprobe", ["-version"], "winget install --id Gyan.FFmpeg -e"),
                           ("python", ["--version"], "winget install --id Python.Python.3.12 -e"),
                           ("uv", ["--version"], "winget install --id astral-sh.uv -e"),
                           ("node", ["--version"], "winget install --id OpenJS.NodeJS -e"),
                           ("git", ["--version"], "winget install --id Git.Git -e")]:
        p = shutil.which(exe)
        if not p:
            row(exe, "-", "MISSING", fix)
            continue
        out = run([p, *args]).splitlines()[0]
        status = "OK"
        if exe == "node":
            status = "OK" if int(out.lstrip("v").split(".")[0]) >= 22 else "OLD"
        row(exe, out, status, "" if status == "OK" else fix)

    smi = run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
    row("nvidia gpu", smi if not smi.startswith("ERR") else "no NVIDIA GPU", "OK" if not smi.startswith("ERR") else "CPU")
    free = free_bytes(Path("C:/"))
    row("disk C: free", gb(free), "OK" if free > 15e9 else "LOW", "" if free > 15e9 else "free space (budget ~15 GB)")

    venv = MCP / "venv" / "Scripts" / "python.exe"
    row("mcp venv", venv.as_posix(), "OK" if venv.exists() else "MISSING",
        "" if venv.exists() else f'cd "{MCP.as_posix()}"; python install.py --clients manual')
    bcfg = HOME / ".config" / "davinci-resolve-mcp" / "bridge.json"
    port = None
    if bcfg.exists():
        port = load_json(bcfg).get("port")
        row("bridge config", f"{bcfg.as_posix()} port {port}", "OK")
    else:
        row("bridge config", "-", "MISSING", f'cd "{MCP.as_posix()}"; python scripts/install_resolve_bridge.py')
    mcpj = Path(__file__).resolve().parent.parent / ".mcp.json"
    if mcpj.exists():
        env = json.loads(mcpj.read_text(encoding="utf-8"))["mcpServers"]["davinci-resolve"]["env"]
        good = env.get("DAVINCI_RESOLVE_BRIDGE") == "1" and env.get("PYTHONUTF8") == "1"
        row(".mcp.json", "davinci-resolve (bridge forced)" if good else "env incomplete", "OK" if good else "PROBLEM")

    tasks = run(["tasklist", "/FO", "CSV", "/NH"])
    resolve_up = "Resolve.exe" in tasks
    row("Resolve running", "yes" if resolve_up else "no", "OK" if resolve_up else "CLOSED", "" if resolve_up else "open Resolve + a project")
    if port:
        s = socket.socket()
        s.settimeout(1.5)
        listening = s.connect_ex(("127.0.0.1", int(port))) == 0
        s.close()
        row("bridge listener", f"127.0.0.1:{port}", "OK" if listening else "DOWN",
            "" if listening else "Resolve: Workspace > Scripts > resolve_bridge")
        if listening and not resolve_up:
            row("bridge listener", "listening but Resolve is closed", "STALE", "kill the stale fuscript.exe")

    row("whisperx venv", WHISPERX_PY.as_posix(), "OK" if WHISPERX_PY.exists() else "MISSING")
    if a.gpu and WHISPERX_PY.exists():
        out = run([str(WHISPERX_PY), "-c", "import torch;print(torch.__version__, torch.cuda.is_available())"], 120)
        row("whisperx torch", out.splitlines()[-1], "OK" if out.endswith("True") else "CPU")
    vers = load_json(CONFIG / "versions.json")
    row("hyperframes pin", vers.get("hyperframes") or "-", "OK" if vers.get("hyperframes") else "UNPINNED")
    print("next: agent pings the MCP (resolve_control get_version + project_manager get_current)")


if __name__ == "__main__":
    main()
