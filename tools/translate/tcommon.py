"""Shared helpers for the reel-translation pipeline (tools/translate/*.py).

Job layout (one folder per reel):
  <job>/.env              elevenlabs=sk_...   (read by elevenlabs_key() only; never printed)
  <job>/source/           downloaded original (read-only) + info.json + sha256
  <job>/work/             every intermediate, decisions.md, scripts, inventories
  <job>/output/           <name>_EN.mp4

Heavy steps re-run themselves in a venv:
  tools-venv     ~/.cache/video-editor/tools-venv     (system 3.12; yt-dlp)
  montage-venv   ~/.cache/video-editor/montage-venv   (3.11, torch cu128, demucs, opencv, easyocr, lama)
  whisperx-venv  ~/.cache/video-editor/whisperx-venv  (3.11, whisperx 3.8.6)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("PYTHONUTF8", "1")
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
CACHE = Path.home() / ".cache" / "video-editor"
TOOLS_PY = CACHE / "tools-venv" / "Scripts" / "python.exe"
MONTAGE_PY = CACHE / "montage-venv" / "Scripts" / "python.exe"
WHISPERX_VENV = CACHE / "whisperx-venv"
WHISPERX_PY = WHISPERX_VENV / "Scripts" / "python.exe"
LIBRARY = ROOT / "library"
HF_PIN = json.loads((ROOT / "config" / "versions.json").read_text(encoding="utf-8"))["hyperframes"]
HF = ["npx.cmd" if os.name == "nt" else "npx", "-y", f"hyperframes@{HF_PIN}"]
DEFAULT_JOB = Path("C:/Users/Vector/Videos/DavinciResolve/videoTranslation")


def job_paths(job: str | Path | None = None) -> dict:
    j = Path(job) if job else DEFAULT_JOB
    p = {"job": j, "source": j / "source", "work": j / "work", "output": j / "output"}
    for k in ("source", "work", "output"):
        p[k].mkdir(parents=True, exist_ok=True)
    return p


def variant_paths(job: dict, variant: str | None = None) -> dict:
    """Per-language file layout. English (None/'en') keeps the original names in work/; any other variant
    (e.g. 'ar') lives in work/<variant>/ and shares probe, stems, tracks and the clean plate with English."""
    w = job["work"]
    if not variant or variant == "en":
        return {"tag": "EN", "lang": "en", "dir": w, "script": w / "script_en.json", "tts": w / "tts",
                "voice": w / "voice_en.wav", "words": w / "words_en.json", "mix": w / "mix_en.wav",
                "inventory": w / "inventory.json", "hf": w / "hf_overlay", "overlay": w / "overlay.mov",
                "layout": w / "overlay_layout.json", "qa": w / "qa", "md": w / "script_en.md"}
    d = w / variant
    d.mkdir(parents=True, exist_ok=True)
    return {"tag": variant.upper(), "lang": variant, "dir": d, "script": d / "script.json", "tts": d / "tts",
            "voice": d / "voice.wav", "words": d / "words.json", "mix": d / "mix.wav",
            "inventory": d / "inventory.json", "hf": d / "hf_overlay", "overlay": d / "overlay.mov",
            "layout": d / "overlay_layout.json", "qa": d / "qa", "md": w / f"script_{variant}.md"}


def target_text(seg: dict) -> str:
    """Target-language text of a script segment ('tx'; English scripts use 'en')."""
    return seg.get("tx") or seg["en"]


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def decide(job: dict, line: str) -> None:
    """Append one decision line to work/decisions.md."""
    f = job["work"] / "decisions.md"
    new = not f.exists()
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        if new:
            fh.write("# Decisions\n\n")
        fh.write(f"- {dt.datetime.now():%Y-%m-%d %H:%M} {line}\n")
    print("DECISION:", line)


def elevenlabs_key(job: dict) -> str:
    """Read the key from <job>/.env or its parent's .env (variable `elevenlabs`). Never print or log it."""
    cands = [job["job"] / ".env", job["job"].parent / ".env"]
    env = next((c for c in cands if c.exists()), cands[0])
    for line in env.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip().lower() == "elevenlabs":
                return v.strip().strip('"').strip("'")
    raise SystemExit(f"no `elevenlabs=` line in {env}")


def source_video(job: dict) -> Path:
    vids = [p for p in job["source"].iterdir() if p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv")]
    if not vids:
        raise SystemExit(f"no video in {job['source']}")
    return sorted(vids, key=lambda p: p.stat().st_size)[-1]


def ffprobe(path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    env.update(kw.pop("env", {}) or {})
    return subprocess.run([str(c) for c in cmd], env=env, **kw)


def _same(a, b) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except Exception:
        return False


def ensure(py: Path) -> None:
    """Re-run the calling script inside the given venv interpreter (no-op if already there)."""
    if not _same(sys.executable, py):
        if not py.exists():
            raise SystemExit(f"venv missing: {py}")
        r = run([py, Path(sys.argv[0]).resolve(), *sys.argv[1:]])
        sys.exit(r.returncode)


def whisperx_env() -> dict:
    env = {"HF_HUB_DISABLE_SYMLINKS_WARNING": "1"}
    site = WHISPERX_VENV / "Lib" / "site-packages"
    extra = [str(p) for p in (site / "nvidia").glob("*/bin")] if (site / "nvidia").exists() else []
    if (site / "torch" / "lib").exists():
        extra.append(str(site / "torch" / "lib"))
    env["PATH"] = os.pathsep.join(extra + [os.environ.get("PATH", "")])
    return env
