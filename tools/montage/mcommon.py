"""Shared helpers for montage tools (tools/montage/*.py).

- Heavy tools call ensure_venv() first: they re-run themselves inside
  ~/.cache/video-editor/montage-venv (numpy/opencv/librosa/torch cu128).
- Resolve tools call ensure_mcp_venv(): they re-run inside the MCP repo venv with the same
  env as .mcp.json (bridge forced), so `import src.server` drives Resolve over the bridge.
- Job layout, decisions.md logging, fast content hash, ffprobe, exact frame math.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # tools/ for _common
from _common import (CACHE, PROJECTS, ROOT, ffprobe, load_json, parse_rate, rate_str,  # noqa: E402,F401
                     save_json, sec)

MONTAGE_VENV = CACHE / "montage-venv"
MONTAGE_PY = MONTAGE_VENV / "Scripts" / "python.exe"
WHISPERX_PY = CACHE / "whisperx-venv" / "Scripts" / "python.exe"
MCP_ROOT = Path.home() / "davinci-resolve-mcp"
MCP_PY = MCP_ROOT / "venv" / "Scripts" / "python.exe"
CATALOG = CACHE / "catalog"
LIBRARY = ROOT / "library"
MCONFIG = ROOT / "config" / "montage"
HF_PIN = json.loads((ROOT / "config" / "versions.json").read_text(encoding="utf-8"))["hyperframes"]
HF = ["npx", "-y", f"hyperframes@{HF_PIN}"]

FORMATS = {"reel": (1080, 1920), "feed": (1080, 1350), "square": (1080, 1080), "landscape": (1920, 1080)}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".webm", ".3gp", ".insv", ".lrv"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".dng"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}


def _same(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except Exception:
        return False


def _reexec(py: Path, env_extra: dict | None = None, cwd: Path | None = None) -> None:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra or {})
    r = subprocess.run([str(py), str(Path(sys.argv[0]).resolve()), *sys.argv[1:]], env=env, cwd=cwd)
    sys.exit(r.returncode)


def ensure_venv() -> None:
    """Re-run the calling script inside the montage venv (no-op if already there)."""
    if not _same(sys.executable, MONTAGE_PY):
        if not MONTAGE_PY.exists():
            raise SystemExit(f"montage venv missing: {MONTAGE_PY}")
        _reexec(MONTAGE_PY)


def mcp_env() -> dict:
    cfg = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    return dict(cfg["mcpServers"]["davinci-resolve"]["env"])


def ensure_mcp_venv() -> None:
    """Re-run inside the MCP repo venv with the .mcp.json env (bridge forced)."""
    if not _same(sys.executable, MCP_PY):
        _reexec(MCP_PY, mcp_env())


# ---------- hashing ----------

def fast_hash(path: Path, chunk: int = 4 << 20) -> str:
    """size + first/last 4 MB -> sha1 hex (cache key for catalog/working files)."""
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(p, "rb") as f:
        h.update(f.read(chunk))
        if size > 2 * chunk:
            f.seek(-chunk, os.SEEK_END)
            h.update(f.read(chunk))
    return h.hexdigest()[:20]


def params_hash(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:12]


# ---------- jobs ----------

def job_path(ref: str) -> Path:
    p = Path(ref)
    if (p / "job.json").exists():
        return p.resolve()
    if (PROJECTS / ref / "job.json").exists():
        return PROJECTS / ref
    raise SystemExit(f"montage job not found: {ref}")


def load_job(jd: Path) -> dict:
    return load_json(jd / "job.json")


def save_job(jd: Path, job: dict) -> None:
    job["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    save_json(jd / "job.json", job)


def decide(jd: Path, stage: str, text: str) -> None:
    """Append one autonomous decision to decisions.md (and echo it)."""
    line = f"- [{stage}] {text}"
    with open(jd / "decisions.md", "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")
    print("DECISION " + line, flush=True)


def job_fps(job: dict) -> Fraction:
    return parse_rate(job["fps"])


def latest(folder: Path, stem: str, ext: str) -> int:
    best = 0
    for f in Path(folder).glob(f"{stem}_v*{ext}"):
        t = f.name[len(stem) + 2: -len(ext)]
        if t.isdigit():
            best = max(best, int(t))
    return best


def run(cmd: list, check: bool = True, quiet: bool = False, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if check and r.returncode != 0:
        tail = (r.stderr or r.stdout)[-2000:]
        raise RuntimeError(f"command failed ({r.returncode}): {' '.join(map(str, cmd))[:300]}\n{tail}")
    if not quiet and r.returncode == 0 and r.stdout.strip() and os.environ.get("MONTAGE_VERBOSE"):
        print(r.stdout[-1000:])
    return r


def ffmpeg(*args, check: bool = True) -> subprocess.CompletedProcess:
    return run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *args], check=check)


def free_gb(path: Path = Path("C:/")) -> float:
    import shutil
    return shutil.disk_usage(path).free / 1e9


def audio_chain(it: dict) -> str:
    """ffmpeg audio filter for one planned audio item, shared by the pre-mix (M6) and the bake (M7):
    music is mastered with loudnorm (true-peak aware), everything else gets its planned gain;
    post_db is a final trim after any mastering."""
    m = it.get("master")
    if m:
        pre = f"volume={m['pre_db']}dB,alimiter=limit=0.891:level=disabled," if m.get("pre_db") else ""
        f = f"{pre}loudnorm=I={m['I']}:TP={m['TP']}:LRA=11,aresample=48000"
    else:
        f = f"volume={it.get('volume_db') or 0}dB"
    if it.get("post_db"):
        f += f",volume={it['post_db']}dB"
    return f
