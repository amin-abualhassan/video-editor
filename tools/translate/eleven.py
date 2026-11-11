"""ElevenLabs REST helpers (stdlib only). The key is read from <job>/.env by tcommon.elevenlabs_key()
and only ever sent in the xi-api-key header; it is never printed or logged.

Usage:
  python tools/translate/eleven.py account [--job <folder>]     # subscription / character budget
  python tools/translate/eleven.py models  [--job <folder>]
  python tools/translate/eleven.py voices  [--job <folder>] [--gender male] [--lang en]
Library: tts_with_timestamps(job, voice_id, text, model_id, settings, previous_text, next_text, ...)
"""
from __future__ import annotations

import argparse
import base64
import json
import time
import urllib.error
import urllib.request

from tcommon import elevenlabs_key, job_paths

API = "https://api.elevenlabs.io"


class ElevenError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:600]}")
        self.status, self.body = status, body


def call(job: dict, method: str, path: str, body: dict | None = None, query: str = "", timeout: int = 120) -> dict:
    url = API + path + (("?" + query) if query else "")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("xi-api-key", elevenlabs_key(job))
    req.add_header("accept", "application/json")
    if data is not None:
        req.add_header("content-type", "application/json")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            if e.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise ElevenError(e.code, txt) from None
    raise RuntimeError("unreachable")


def tts_with_timestamps(job: dict, voice_id: str, text: str, model_id: str, settings: dict,
                        previous_text: str | None = None, next_text: str | None = None,
                        output_format: str = "pcm_44100", language_code: str | None = None,
                        seed: int | None = None) -> tuple[bytes, dict]:
    """POST /v1/text-to-speech/{voice}/with-timestamps -> (audio bytes, alignment dict)."""
    body = {"text": text, "model_id": model_id, "voice_settings": settings}
    if previous_text:
        body["previous_text"] = previous_text
    if next_text:
        body["next_text"] = next_text
    if language_code:
        body["language_code"] = language_code
    if seed is not None:
        body["seed"] = seed
    d = call(job, "POST", f"/v1/text-to-speech/{voice_id}/with-timestamps", body, query=f"output_format={output_format}")
    return base64.b64decode(d["audio_base64"]), (d.get("normalized_alignment") or d.get("alignment") or {})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["account", "models", "voices"])
    ap.add_argument("--job", default=None)
    ap.add_argument("--gender", default=None)
    ap.add_argument("--lang", default=None)
    a = ap.parse_args()
    job = job_paths(a.job)
    if a.what == "account":
        s = call(job, "GET", "/v1/user/subscription")
        print(json.dumps({k: s.get(k) for k in ("tier", "status", "character_count", "character_limit",
                                                 "next_character_count_reset_unix", "can_use_instant_voice_cloning",
                                                 "voice_slots_used", "max_voice_add_edits")}, indent=1))
    elif a.what == "models":
        for m in call(job, "GET", "/v1/models"):
            langs = [l.get("language_id") for l in m.get("languages", [])]
            print(f"{m['model_id']:32} tts={m.get('can_do_text_to_speech')} en={'en' in langs} nlang={len(langs)} "
                  f"maxchars={m.get('maximum_text_length_per_request')} cost={m.get('model_rates', {}).get('character_cost_multiplier')} "
                  f"| {m.get('name')} | {(m.get('description') or '')[:110]}")
    else:
        vs = call(job, "GET", "/v1/voices").get("voices", [])
        for v in vs:
            lab = v.get("labels") or {}
            if a.gender and lab.get("gender") != a.gender:
                continue
            print(f"{v['voice_id']} {v['name'][:28]:28} cat={v.get('category')} {json.dumps(lab, ensure_ascii=False)} "
                  f"| {(v.get('description') or '')[:90]}")


if __name__ == "__main__":
    main()
