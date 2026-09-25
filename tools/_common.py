"""Shared helpers for the video-editor tools. Stdlib only (system Python 3.12).

All time math that ends up on a Resolve timeline goes through Fraction.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from array import array
from fractions import Fraction
from pathlib import Path

os.environ.setdefault("PYTHONUTF8", "1")
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "projects"
INCOMING = PROJECTS / "_incoming"
CONFIG = ROOT / "config"
CACHE = Path.home() / ".cache" / "video-editor"
WHISPERX_VENV = CACHE / "whisperx-venv"
WHISPERX_PY = WHISPERX_VENV / "Scripts" / "python.exe"
TRANSCRIPT_CACHE = CACHE / "transcripts"


# ---------- json / files ----------

def load_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=_json_default)
        f.write("\n")
    os.replace(tmp, path)


def _json_default(o):
    if isinstance(o, Fraction):
        return f"{o.numerator}/{o.denominator}"
    if isinstance(o, Path):
        return o.as_posix()
    raise TypeError(f"not JSON serialisable: {type(o)}")


def sha256_file(path: Path, bufsize: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(bufsize):
            h.update(chunk)
    return h.hexdigest()


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(Path(path).anchor or path).free


def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


# ---------- jobs ----------

def job_dir(ref: str) -> Path:
    """Resolve a job reference: a job name, '_incoming/<hash8>', a bare hash8, or a path."""
    p = Path(ref)
    if p.is_absolute() and (p / "job.json").exists():
        return p
    for cand in (PROJECTS / ref, INCOMING / ref, ROOT / ref):
        if (cand / "job.json").exists():
            return cand.resolve()
    raise SystemExit(f"job not found: {ref!r} (looked in {PROJECTS.as_posix()})")


def all_jobs() -> list[Path]:
    out = []
    for jf in sorted(PROJECTS.glob("*/job.json")) + sorted(INCOMING.glob("*/job.json")):
        out.append(jf.parent)
    return out


def load_job(jd: Path) -> dict:
    return load_json(jd / "job.json")


def save_job(jd: Path, job: dict) -> None:
    save_json(jd / "job.json", job)


def raw_file(jd: Path, job: dict | None = None) -> Path:
    job = job or load_job(jd)
    return jd / "raw" / job["raw_file"]


def latest_version(folder: Path, stem: str, ext: str) -> int:
    """Highest N for files like <stem>_vN<ext>; 0 if none."""
    best = 0
    for f in folder.glob(f"{stem}_v*{ext}"):
        tail = f.name[len(stem) + 2 : -len(ext)]
        if tail.isdigit():
            best = max(best, int(tail))
    return best


# ---------- time / frames (exact) ----------

def parse_rate(s) -> Fraction:
    """'30000/1001', '29.97', 30, Fraction → exact Fraction. 29.97/23.976/59.94 map to NTSC rationals."""
    if isinstance(s, Fraction):
        return s
    if isinstance(s, int):
        return Fraction(s)
    s = str(s).strip()
    if "/" in s:
        n, d = s.split("/")
        return Fraction(int(n), int(d))
    ntsc = {"23.976": Fraction(24000, 1001), "29.97": Fraction(30000, 1001),
            "47.952": Fraction(48000, 1001), "59.94": Fraction(60000, 1001),
            "119.88": Fraction(120000, 1001)}
    for k, v in ntsc.items():
        if abs(float(s) - float(k)) < 0.005:
            return v
    return Fraction(s).limit_denominator(1001)


def rate_str(r: Fraction) -> str:
    return f"{r.numerator}/{r.denominator}"


def sec(x) -> Fraction:
    """Float seconds (from whisper/ffprobe) → exact Fraction at microsecond resolution."""
    if isinstance(x, Fraction):
        return x
    return Fraction(round(float(x) * 1_000_000), 1_000_000)


def frame_floor(t, fps: Fraction) -> int:
    return math.floor(sec(t) * fps)


def frame_ceil(t, fps: Fraction) -> int:
    return math.ceil(sec(t) * fps)


def frame_time(f: int, fps: Fraction) -> Fraction:
    return Fraction(f) / fps


def fmt_tc(frame: int, fps: Fraction, start_frame: int = 0) -> str:
    """Non-drop timecode label for display (HH:MM:SS:FF at the nominal integer rate)."""
    nominal = round(fps)
    f = frame + start_frame
    ff = f % nominal
    s = f // nominal
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{ff:02d}"


def fmt_s(t) -> str:
    t = float(t)
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:05.2f}"


# ---------- ffprobe ----------

def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if out.returncode != 0:
        raise SystemExit(f"ffprobe failed on {path}: {out.stderr.strip()}")
    return json.loads(out.stdout)


# ---------- transcript access ----------

def load_words(jd: Path) -> list[dict]:
    """Flat word list: {i, w, s, e, p, interp}."""
    return load_json(jd / "transcript" / "words.json")["words"]


def load_lines(jd: Path) -> list[dict]:
    rows = []
    with open(jd / "transcript" / "lines.tsv", encoding="utf-8") as f:
        header = f.readline().rstrip("\n").split("\t")
        for ln in f:
            parts = ln.rstrip("\n").split("\t")
            r = dict(zip(header, parts))
            a, b = r["words"].split("-")
            rows.append({"id": r["id"], "s": float(r["start"]), "e": float(r["end"]),
                         "w0": int(a), "w1": int(b), "text": r["text"]})
    return rows


def load_envelope(jd: Path) -> tuple[float, array]:
    """Energy envelope in dBFS, one value per hop (10 ms). Returns (hop_s, values)."""
    meta = load_json(jd / "transcript" / "energy.json")
    vals = array("f")
    with open(jd / "transcript" / meta["file"], "rb") as f:
        vals.frombytes(f.read())
    if sys.byteorder != "little":
        vals.byteswap()
    return float(meta["hop_s"]), vals
