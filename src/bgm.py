"""House BGM: one fixed motif, five patterns (朝/昼/夜/楽しい/
慌ただしい), rendered by waveform calculation (numpy only).
Decided with るる 2026-12-22: like the voices, the music is made
by the house, not left to the video model. Same motif every time
so familiarity grows — the base of the same house's day.
"""
from pathlib import Path

import numpy as np, wave, os

SR = 44100
BPM = 72
BEAT = 60.0 / BPM
BAR = BEAT * 4
BARS = 8
TAIL = 2.0
DUR = BAR * BARS + TAIL
N = int(SR * DUR)

PIANO = [(1, 1.0), (2, 0.42), (3, 0.18), (4, 0.07), (5, 0.03)]
BOX   = [(1, 1.0), (2, 0.22), (3, 0.10), (4.16, 0.05)]
PAD   = [(1, 1.0), (2, 0.12)]

chords = [
    (48, [52, 55, 59, 62]),
    (45, [52, 55, 60, 64]),
    (41, [53, 57, 60, 64]),
    (43, [55, 59, 64, 67]),
    (48, [52, 55, 59, 62]),
    (45, [52, 55, 60, 64]),
    (41, [53, 57, 60, 64]),
    (48, [52, 55, 59, 62]),
]

# house motif (bar, beat, midi, gain)
melody = [
    (0, 0.0, 76, .30), (0, 1.5, 79, .27), (0, 2.5, 81, .25),
    (1, 0.0, 79, .26), (1, 1.0, 76, .24), (1, 2.5, 72, .22),
    (2, 0.0, 81, .26), (2, 1.5, 79, .23), (2, 2.5, 77, .22),
    (3, 0.0, 76, .24), (3, 1.5, 74, .21), (3, 2.5, 71, .20),
    (4, 0.0, 76, .30), (4, 1.5, 79, .27), (4, 2.5, 81, .25),
    (5, 0.0, 79, .26), (5, 1.0, 76, .24), (5, 2.5, 74, .21),
    (6, 0.0, 77, .24), (6, 1.5, 76, .22), (6, 2.5, 74, .20),
    (7, 0.0, 72, .27), (7, 2.0, 76, .16), (7, 3.0, 79, .12),
]

def freq(midi): return 440.0 * 2 ** ((midi - 69) / 12)

def render(name, cfg, out_path):
    global BEAT, BAR, DUR, N
    BEAT = 60.0 / cfg.get("bpm", 72); BAR = BEAT * 4
    DUR = BAR * BARS + TAIL; N = int(SR * DUR)
    mix = np.zeros((N, 2), dtype=np.float64)
    rng = np.random.default_rng(cfg["seed"])

    def add_tone(start, midi, dur, gain, pan, partials, tau, attack=0.004):
        s = int(start * SR); n = int(dur * SR)
        if s >= N: return
        n = min(n, N - s)
        t = np.arange(n) / SR
        f = freq(midi)
        sig = np.zeros(n)
        for mult, amp in partials:
            sig += amp * np.sin(2 * np.pi * f * mult * t + rng.uniform(0, 0.02))
        env = (1 - np.exp(-t / attack)) * np.exp(-t / tau)
        rel = int(0.05 * SR)
        if n > rel: env[-rel:] *= np.linspace(1, 0, rel)
        sig = sig * env * gain
        l = np.sqrt((1 - pan) / 2); r = np.sqrt((1 + pan) / 2)
        mix[s:s+n, 0] += sig * l * np.sqrt(2)
        mix[s:s+n, 1] += sig * r * np.sqrt(2)

    for bar, (root, tones) in enumerate(chords):
        t0 = bar * BAR
        add_tone(t0, root, 3.2, cfg["root_gain"], -0.15, PIANO, tau=cfg["piano_tau"], attack=0.008)
        for i, beat in enumerate(cfg["arp_beats"]):
            add_tone(t0 + beat * BEAT, tones[i % len(tones)], 2.6, cfg["arp_gain"],
                     -0.05 + 0.05 * (i % 4), PIANO, tau=cfg["piano_tau"], attack=0.008)
        if cfg["pad_gain"] > 0:
            for tone in tones[:3]:
                add_tone(t0, tone - 12, BAR + 0.4, cfg["pad_gain"], 0.0, PAD,
                         tau=cfg["pad_tau"], attack=0.7)

    for bar, beat, midi, gain in melody:
        if cfg.get("motif_bars") is not None and bar not in cfg["motif_bars"]:
            continue
        add_tone(bar * BAR + beat * BEAT, midi + cfg.get("motif_shift", 0), 2.4, gain * cfg["motif_gain"], 0.18,
                 BOX, tau=cfg["box_tau"])
        if cfg.get("motif_double"):
            add_tone(bar * BAR + beat * BEAT, midi + cfg.get("motif_shift", 0) - 12, 2.2, gain * 0.35, -0.1,
                     PIANO, tau=1.2, attack=0.008)

    ir_len = int(cfg["ir_len"] * SR)
    t = np.arange(ir_len) / SR
    wet = np.zeros_like(mix)
    for ch in range(2):
        ir = rng.standard_normal(ir_len) * np.exp(-t / cfg["ir_tau"])
        ir /= np.sqrt(np.sum(ir ** 2))
        size = 1 << int(np.ceil(np.log2(N + ir_len)))
        wet[:, ch] = np.fft.irfft(np.fft.rfft(mix[:, ch], size) * np.fft.rfft(ir, size), size)[:N]
    out = mix + wet * cfg["wet"]

    fade_in = int(0.06 * SR); fade_out = int(1.6 * SR)
    out[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    out[-fade_out:] *= np.linspace(1, 0, fade_out)[:, None] ** 1.5
    out *= 0.72 / np.max(np.abs(out))

    path = str(out_path)
    pcm = (out * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    print(path, f"{DUR:.1f}s")

PATTERNS = {
    "morning": dict(bpm=80, motif_shift=12, seed=20261223, root_gain=0.16, arp_beats=[0.0, 2.0], arp_gain=0.09,
                       piano_tau=1.1, pad_gain=0.0, pad_tau=2.2, motif_gain=1.15,
                       box_tau=0.85, ir_len=1.2, ir_tau=0.32, wet=0.4),
    "day": dict(seed=20261224, root_gain=0.18, arp_beats=[0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5],
                   arp_gain=0.075, piano_tau=1.15, pad_gain=0.02, pad_tau=2.4,
                   motif_gain=0.9, motif_double=True, box_tau=0.9,
                   ir_len=1.5, ir_tau=0.38, wet=0.5),
    "night": dict(bpm=60, motif_shift=-12, seed=20261225, root_gain=0.18, arp_beats=[0.0, 2.0], arp_gain=0.08,
                     piano_tau=1.6, pad_gain=0.04, pad_tau=3.0, motif_gain=0.95,
                     motif_bars={0, 1, 4, 5, 7}, box_tau=1.15,
                     ir_len=2.2, ir_tau=0.55, wet=0.65),
    "fun": dict(bpm=104, seed=20261226, root_gain=0.15,
                   arp_beats=[0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5], arp_gain=0.085,
                   piano_tau=0.7, pad_gain=0.0, pad_tau=2.0, motif_gain=1.05,
                   box_tau=0.6, ir_len=1.0, ir_tau=0.28, wet=0.35),
    "busy": dict(bpm=126, seed=20261227, root_gain=0.14,
                    arp_beats=[0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5, 3.75],
                    arp_gain=0.055, piano_tau=0.45, pad_gain=0.0, pad_tau=2.0,
                    motif_gain=0.9, motif_bars={0, 2, 4, 6}, box_tau=0.45,
                    ir_len=0.8, ir_tau=0.22, wet=0.3),
}

ALIASES = {"朝": "morning", "昼": "day", "夕方": "night", "夜": "night",
           "楽しい": "fun", "慌ただしい": "busy"}


def ensure_bgm(pattern: str, cache_dir) -> "Path | None":
    """Render (once, cached) the house BGM pattern wav. Waveform
    calculation only — no model, no download (2026-12-22)."""
    from pathlib import Path
    name = ALIASES.get(pattern.strip(), pattern.strip())
    if name not in PATTERNS:
        return None
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"house-{name}.wav"
    if not out.exists():
        render(name, PATTERNS[name], out)
    return out


def lay_under_video(video_path, pattern: str, out_path, cache_dir,
                    voice_wav=None, use_video_audio: bool = False,
                    volume: float = 0.55) -> bool:
    """Lay a house BGM pattern under a video cut.

    The video model's own sound is replaced: with a voice (a wav,
    or the video's own audio track when ``use_video_audio``) the
    music sidechains down while she speaks; without one the BGM
    is the cut's only sound. Small environmental sounds the model
    happened to make (a bell, a cup) go away with its track —
    accepted by るる on 2026-12-23 in favour of the house's own
    music. Returns False on any failure; callers keep the
    original cut, so BGM never blocks a screening or a greeting.
    """
    import subprocess
    from pathlib import Path
    video_path, out_path = Path(video_path), Path(out_path)
    wav = ensure_bgm(pattern, cache_dir)
    if wav is None:
        print(f"bgm: pattern unknown: {pattern!r}", flush=True)
        return False
    duration = 5.0
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration", "-of", "csv=p=0", str(video_path)],
            capture_output=True, text=True, timeout=30)
        duration = float(r.stdout.strip())
    except Exception:
        pass
    fade_start = max(0.0, duration - 0.8)
    # Trim/pad every audio leg to the video's length: a duty
    # voice is shorter than its cut (the closing gesture follows
    # the line), and -shortest would cut that gesture off.
    bg = (f"[1:a]volume={volume},"
          f"afade=t=out:st={fade_start:.2f}:d=0.8,"
          f"atrim=0:{duration:.3f}[bg]")
    if voice_wav:
        cmd = ["ffmpeg", "-y", "-i", str(video_path), "-i", str(wav),
               "-i", str(voice_wav), "-filter_complex",
               bg + f";[2:a]apad,atrim=0:{duration:.3f},"
               "asplit=2[voice][sc];"
               "[bg][sc]sidechaincompress=threshold=0.015:ratio=10:"
               "attack=15:release=700[ducked];"
               "[ducked][voice]amix=inputs=2:duration=first:"
               "dropout_transition=0,alimiter=limit=0.89[a]",
               "-map", "0:v", "-map", "[a]", "-c:v", "copy",
               str(out_path)]
    elif use_video_audio:
        cmd = ["ffmpeg", "-y", "-i", str(video_path), "-i", str(wav),
               "-filter_complex",
               bg + ";[0:a]asplit=2[voice][sc];"
               "[bg][sc]sidechaincompress=threshold=0.015:ratio=10:"
               "attack=15:release=700[ducked];"
               "[ducked][voice]amix=inputs=2:duration=first:"
               "dropout_transition=0,alimiter=limit=0.89[a]",
               "-map", "0:v", "-map", "[a]", "-c:v", "copy",
               str(out_path)]
    else:
        cmd = ["ffmpeg", "-y", "-i", str(video_path), "-i", str(wav),
               "-filter_complex", bg.replace("[bg]", "[a]"),
               "-map", "0:v", "-map", "[a]", "-c:v", "copy",
               str(out_path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=180)
    except Exception as e:
        print(f"bgm: mux failed ({pattern}): {e}", flush=True)
        return False
    if r.returncode != 0:
        print(f"bgm: mux failed ({pattern}): {r.stderr[-300:]}",
              flush=True)
        return False
    print(f"bgm: laid ({pattern}) under {video_path.name}",
          flush=True)
    return True
