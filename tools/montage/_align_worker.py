"""WhisperX forced alignment of given text against audio (runs in the WhisperX venv).
Called by lyrics_align.py. Args: --audio WAV --text FILE --lang xx --start S --end S --out JSON
"""
import argparse
import json
import os
import sys
import warnings

os.environ.setdefault("PYTHONUTF8", "1")
warnings.filterwarnings("ignore")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--text", required=True)
    ap.add_argument("--lang", default="en")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    import torch
    import whisperx
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    audio = whisperx.load_audio(a.audio)
    text = " ".join(open(a.text, encoding="utf-8").read().split())
    model, meta = whisperx.load_align_model(language_code=a.lang, device=dev)
    res = whisperx.align([{"text": text, "start": a.start, "end": a.end}], model, meta, audio, dev, return_char_alignments=False)
    words = [{"w": w.get("word"), "s": w.get("start"), "e": w.get("end"), "p": w.get("score")}
             for sg in res["segments"] for w in sg.get("words", [])]
    json.dump({"words": words}, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"aligned {len(words)} words")


if __name__ == "__main__":
    sys.exit(main())
