"""Audio for a landscape master job: music section, VO cleanup, offline pre-mix with baked levels.

Resolve free can't set clip volume from the API, so levels and ducking are baked into the WAVs that go on
A1 (music) and A2 (VO); Resolve's mix of the two at unity equals the pre-mix written here.

  vo <job> --src WAV [--noise A-B] [--nr 10] [--tail-fade A]
        adeclip -> highpass 80 Hz -> afftdn (noise profile sampled from A-B s, nr dB) -> gentle compressor
        (2:1 above -16 dBFS, ~3 dB on peaks) -> de-esser only if the 5-9 kHz band is hot on sibilants -> optional fade of the
        room-noise tail from A s to the end (speech untouched). Full length kept. -> audio/vo_clean.wav (48k/24)
  music <job> --src F --start S --end E [--fade-in-ms 5] [--fade-out-s 0.5]
        cut the song section [S, E) (seconds in the original) -> music/section.wav (48k/24 stereo)
  premix <job> --vo-at T [--speech A-B] [--duck-db auto|0|10] [--target -14] [--tp -1.2] [--vo-lufs -16]
        place vo_clean at T s (timeline = section time), duck the music under the speech if the VO isn't
        >= 10 LU above it (10-12 dB, 300 ms ramps), then one common gain so the mix hits target LUFS with
        true peak <= tp (a soft limiter on the music only if needed).
        -> audio/a1_music_vN.wav, audio/a2_vo_vN.wav (each full timeline length from its own start), qa/premix.json
Run in the montage venv (numpy/soundfile/pyloudnorm-free: uses ffmpeg ebur128 for loudness).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcommon import ensure_venv, job_path, save_json  # noqa: E402

SR = 48000


def ff(*args) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(r.stderr[-1500:])


def loud(path: Path) -> dict:
    r = subprocess.run(["ffmpeg", "-nostats", "-v", "info", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True)
    s = r.stderr[r.stderr.rfind("Summary:"):]
    g = lambda k: float(re.search(k + r":\s+(-?[\d.]+|-inf)", s).group(1).replace("-inf", "-120"))  # noqa: E731
    return {"I": g("I"), "LRA": g("LRA"), "TP": g("Peak")}


def st_loud(y, sr: int = SR):
    """Short-term-ish loudness proxy: K-weighting skipped; RMS dB of 400 ms windows (relative comparisons only)."""
    import numpy as np
    m = y.mean(1) if y.ndim > 1 else y
    w = int(0.4 * sr)
    return np.array([20 * np.log10(np.sqrt(np.mean(m[i:i + w] ** 2)) + 1e-9) for i in range(0, max(1, len(m) - w), int(0.1 * sr))])


def cmd_vo(jd: Path, src: Path, noise: str, nr: float, tail: float | None) -> None:
    import numpy as np
    import soundfile as sf
    a, b = [float(x) for x in noise.split("-")]
    y, sr = sf.read(str(src))
    dur = len(y) / sr
    # sibilance check: 5-9 kHz energy share in the loudest 20 ms frames
    spec_hot = False
    m = y if y.ndim == 1 else y.mean(1)
    fr = int(0.02 * sr)
    frames = [m[i:i + fr] for i in range(0, len(m) - fr, fr)]
    shares = []
    for f in frames:
        F = np.abs(np.fft.rfft(f * np.hanning(len(f)))) ** 2
        fq = np.fft.rfftfreq(len(f), 1 / sr)
        tot = F[(fq > 80)].sum() + 1e-12
        shares.append(F[(fq > 5000) & (fq < 9000)].sum() / tot)
    shares = np.array(shares)
    spec_hot = float(np.percentile(shares, 98)) > 0.35
    # the noise profile must exist from sample 0: prepend the noise stretch, sample it there, trim it off after
    pre = y[int(a * sr): int(b * sr)]
    tmp_in = jd / "audio" / "_vo_pre.wav"
    sf.write(str(tmp_in), np.concatenate([pre, y]), sr, subtype="PCM_24")
    pd = len(pre) / sr
    chain = ["adeclip=w=55:o=75:a=8:t=10:n=1000",
             "highpass=f=80:poles=2",
             f"asendcmd=c='0.02 afftdn sn start\\; {pd - 0.02:.3f} afftdn sn stop'",
             f"afftdn=nr={nr}:nf=-35:tn=0:om=o",
             "acompressor=threshold=-16dB:ratio=2:attack=12:release=180:knee=6:makeup=1",
             f"atrim=start_sample={len(pre)},asetpts=PTS-STARTPTS"]
    if spec_hot:
        chain.append("deesser=i=0.25:m=0.5:f=0.5:s=o")
    if tail is not None:
        chain.append(f"afade=t=out:st={tail:.3f}:d={dur - tail:.3f}:curve=qsin")
    out = jd / "audio" / "vo_clean.wav"
    ff("-i", tmp_in, "-af", ",".join(chain), "-ar", SR, "-c:a", "pcm_s24le", out)
    tmp_in.unlink(missing_ok=True)
    y2, _ = sf.read(str(out))
    res = {"src": str(src), "out": out.as_posix(), "dur_in": round(dur, 4), "dur_out": round(len(y2) / SR, 4),
           "chain": chain, "deesser": spec_hot, "sibilant_share_p98": round(float(np.percentile(shares, 98)), 3),
           "noise_profile_s": [a, b], "loud_in": loud(src), "loud_out": loud(out)}
    save_json(jd / "audio" / "vo_clean.json", res)
    print(json.dumps(res))


def cmd_music(jd: Path, src: Path, s: float, e: float, fin_ms: float, fout: float) -> None:
    out = jd / "music" / "section.wav"
    d = e - s
    af = f"afade=t=in:st=0:d={fin_ms / 1000:.4f},afade=t=out:st={d - fout:.4f}:d={fout:.4f}"
    ff("-ss", f"{s:.4f}", "-t", f"{d:.4f}", "-i", src, "-af", af, "-ar", SR, "-ac", 2, "-c:a", "pcm_s24le", out)
    res = {"src": str(src), "start": s, "end": e, "dur": round(d, 4), "fade_in_ms": fin_ms, "fade_out_s": fout,
           "out": out.as_posix(), "loud": loud(out)}
    save_json(jd / "music" / "section.json", res)
    print(json.dumps(res))


def cmd_premix(jd: Path, vo_at: float, speech: str, duck: str, target: float, tp_max: float, v: int,
               vo_lufs: float | None = None) -> None:
    import numpy as np
    import soundfile as sf
    mus, _ = sf.read(str(jd / "music" / "section.wav"), always_2d=True)
    vo, _ = sf.read(str(jd / "audio" / "vo_clean.wav"), always_2d=True)
    vo = np.repeat(vo, 2, axis=1) if vo.shape[1] == 1 else vo
    spf = 2002  # samples per frame at 48 kHz and 24000/1001 fps: pad the VO with silence to whole frames (nothing cut)
    vo = np.pad(vo, ((0, (-len(vo)) % spf), (0, 0)))
    i0 = int(round(vo_at * SR))
    n = max(len(mus), i0 + len(vo))
    M = np.zeros((n, 2))
    M[: len(mus)] = mus
    V = np.zeros((n, 2))
    V[i0: i0 + len(vo)] = vo
    sa, sb = [float(x) for x in speech.split("-")]
    ta, tb = vo_at + sa, vo_at + sb
    seg = slice(int(ta * SR), int(tb * SR))
    gap = float(np.mean(st_loud(V[seg]) - st_loud(M[seg])))  # VO over music during speech (RMS dB, 400 ms)
    duck_db = 0.0
    if duck == "auto":
        duck_db = 10.0 if gap < 10.0 else 0.0
    else:
        duck_db = float(duck)
    env = np.ones(n)
    if duck_db > 0:
        r = int(0.3 * SR)
        a, b = int((ta - 0.35) * SR), int((tb + 0.25) * SR)
        g = 10 ** (-duck_db / 20)
        env[a:b] = g
        env[a - r: a] = np.linspace(1, g, r)
        env[b: b + r] = np.linspace(g, 1, r)
    M2 = M * env[:, None]
    gap2 = float(np.mean(st_loud(V[seg]) - st_loud(M2[seg])))
    tmp = jd / "audio" / "_premix_tmp.wav"
    # VO: its own gain to vo_lufs (integrated, gated), then a gentle peak limiter so the line stays under tp
    vo_lim = False
    gv = 0.0
    if vo_lufs is not None:
        sf.write(str(tmp), vo, SR, subtype="PCM_24")   # stereo (dual mono), as it sits on the stereo A2 track
        I_vo = loud(tmp)["I"]
        gv = vo_lufs - I_vo
        tmpv = jd / "audio" / "_vo_lim.wav"
        ff("-i", tmp, "-af", f"volume={gv:.3f}dB,alimiter=limit={10 ** ((tp_max - 0.8) / 20):.4f}:attack=2:release=50:level=disabled",
           "-c:a", "pcm_f32le", tmpv)
        vo2, _ = sf.read(str(tmpv), always_2d=True)
        vo2 = np.pad(vo2, ((0, max(0, len(vo) - len(vo2))), (0, 0)))[: len(vo)]
        vo_lim = bool(np.abs(vo * 10 ** (gv / 20)).max() > 10 ** ((tp_max - 0.8) / 20))
        tmpv.unlink(missing_ok=True)
    else:
        vo2 = vo
    V2 = np.zeros((n, 2))
    V2[i0: i0 + len(vo2)] = vo2
    # music: common gain so the mix hits the target (two passes), limiter on the music only if TP is too hot
    sf.write(str(tmp), M2, SR, subtype="PCM_24")
    gm = target - loud(tmp)["I"]
    lim = False
    for _ in range(3):
        mix = M2 * 10 ** (gm / 20) + (V2 if vo_lufs is not None else V2 * 10 ** (gm / 20))
        sf.write(str(tmp), mix, SR, subtype="PCM_24")
        L = loud(tmp)
        sf.write(str(tmp), M2 * 10 ** (gm / 20), SR, subtype="PCM_24")
        tp_m = loud(tmp)["TP"]
        sf.write(str(tmp), mix, SR, subtype="PCM_24")
        if L["TP"] > tp_max and tp_m > tp_max - 0.3 and not lim:
            lim = True
            sf.write(str(tmp), M2 * 10 ** (gm / 20), SR, subtype="PCM_24")
            tmp2 = jd / "audio" / "_mus_lim.wav"
            ff("-i", tmp, "-af", f"alimiter=limit={10 ** ((tp_max - 0.6) / 20):.4f}:attack=3:release=60:level=disabled",
               "-c:a", "pcm_f32le", tmp2)
            Ml, _ = sf.read(str(tmp2), always_2d=True)
            M2 = np.pad(Ml, ((0, max(0, n - len(Ml))), (0, 0)))[:n] / 10 ** (gm / 20)
            tmp2.unlink(missing_ok=True)
            continue
        if abs(L["I"] - target) <= 0.15:
            break
        gm += target - L["I"]
    gvo = gv if vo_lufs is not None else gm
    a1 = jd / "audio" / f"a1_music_v{v}.wav"
    a2 = jd / "audio" / f"a2_vo_v{v}.wav"
    sf.write(str(a1), (M2 * 10 ** (gm / 20))[: len(mus)], SR, subtype="PCM_24")
    sf.write(str(a2), vo2 if vo_lufs is not None else vo * 10 ** (gm / 20), SR, subtype="PCM_24")
    final = jd / "audio" / f"premix_v{v}.wav"
    sf.write(str(final), mix, SR, subtype="PCM_24")
    Lf = loud(final)
    sf.write(str(tmp), (V2 if vo_lufs is not None else V2 * 10 ** (gm / 20))[i0: i0 + len(vo)], SR, subtype="PCM_24")
    Lvo = loud(tmp)
    gapf = float(np.mean(st_loud(mix[seg] - M2[seg] * 10 ** (gm / 20)) - st_loud(M2[seg] * 10 ** (gm / 20))))
    tmp.unlink(missing_ok=True)
    res = {"version": v, "vo_at_s": vo_at, "speech_tl_s": [round(ta, 3), round(tb, 3)], "vo_over_music_db_before": round(gap, 1),
           "duck_db": duck_db, "vo_over_music_db_after": round(gapf, 1), "music_gain_db": round(gm, 2), "vo_gain_db": round(gvo, 2),
           "vo_lufs_in_mix": Lvo, "vo_limited": vo_lim, "music_limited": lim,
           "premix": Lf, "a1": a1.as_posix(), "a2": a2.as_posix(), "a1_dur": round(len(mus) / SR, 4), "a2_dur": round(len(vo) / SR, 4),
           "mix_dur": round(n / SR, 4)}
    (jd / "qa").mkdir(exist_ok=True)
    save_json(jd / "qa" / f"premix_v{v}.json", res)
    print(json.dumps(res))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("vo")
    a.add_argument("job")
    a.add_argument("--src", required=True)
    a.add_argument("--noise", default="1.55-2.10")
    a.add_argument("--nr", type=float, default=10)
    a.add_argument("--tail-fade", type=float)
    m = sub.add_parser("music")
    m.add_argument("job")
    m.add_argument("--src", required=True)
    m.add_argument("--start", type=float, required=True)
    m.add_argument("--end", type=float, required=True)
    m.add_argument("--fade-in-ms", type=float, default=5)
    m.add_argument("--fade-out-s", type=float, default=0.5)
    p = sub.add_parser("premix")
    p.add_argument("job")
    p.add_argument("--vo-at", type=float, required=True)
    p.add_argument("--speech", default="0.65-4.22")
    p.add_argument("--duck-db", default="auto")
    p.add_argument("--target", type=float, default=-14.0)
    p.add_argument("--tp", type=float, default=-1.2)
    p.add_argument("--version", type=int, default=1)
    p.add_argument("--vo-lufs", type=float, help="VO integrated loudness in the mix (own gain + gentle limiter)")
    x = ap.parse_args()
    ensure_venv()
    jd = job_path(x.job)
    if x.cmd == "vo":
        cmd_vo(jd, Path(x.src), x.noise, x.nr, x.tail_fade)
    elif x.cmd == "music":
        cmd_music(jd, Path(x.src), x.start, x.end, x.fade_in_ms, x.fade_out_s)
    else:
        cmd_premix(jd, x.vo_at, x.speech, x.duck_db, x.target, x.tp, x.version, x.vo_lufs)


if __name__ == "__main__":
    main()
