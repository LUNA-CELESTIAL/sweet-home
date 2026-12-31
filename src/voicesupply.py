"""Duty voice supply, systematised (decision 2026-12-21):
all eight sisters, generated house-side from reference audio
+ the duty line, F0-checked, then handed to the duty render.
Luna no longer attaches a wav by hand each time.

The generator itself is an external command (Irodori-TTS on
Ruru's machine), configured by env — never hardcoded:
  IRODORI_CMD        command template with {ref} {text} {out}
                     {member} {seed} placeholders
  IRODORI_REF_DIR    directory holding <member>.wav references
Until both are set this module is inert and duty falls back
exactly as before (attached wav -> B -> C -> H3 -> prepared
wav posted voice-only -> VOICEVOX -> text; the voice-only
step added 2027-01-01 so a video-render outage still greets
in the member's own voice). F0 inspection: median F0 within ±15% of the
reference, else regenerate; of the candidates, the nearest
wins (2026-12-18 rule).
"""

import json
import math
import os
import shlex
import subprocess
import wave
from pathlib import Path

MAX_CANDIDATES = 3
F0_TOLERANCE = 0.15


def _read_wav(path: Path) -> tuple[list[float], int]:
    with wave.open(str(path)) as w:
        rate = w.getframerate()
        frames = w.readframes(w.getnframes())
        width = w.getsampwidth()
        channels = w.getnchannels()
    if width != 2:
        return [], rate
    samples = []
    step = 2 * channels
    for i in range(0, len(frames) - step + 1, step):
        samples.append(int.from_bytes(frames[i:i + 2], "little",
                                      signed=True) / 32768.0)
    return samples, rate


def median_f0(path: Path) -> float | None:
    """Autocorrelation F0 median over voiced frames. Plain and
    dependency-free; good enough for a ±15% gate."""
    samples, rate = _read_wav(path)
    if not samples or rate == 0:
        return None
    frame = int(rate * 0.04)
    hop = int(rate * 0.02)
    lo, hi = int(rate / 600), int(rate / 80)  # 80..600 Hz
    estimates = []
    for start in range(0, len(samples) - frame, hop):
        seg = samples[start:start + frame]
        energy = sum(x * x for x in seg) / frame
        if energy < 1e-4:
            continue
        best_lag, best_corr = None, 0.0
        for lag in range(lo, min(hi, frame // 2)):
            corr = sum(seg[i] * seg[i + lag]
                       for i in range(frame - lag)) / (frame - lag)
            if corr > best_corr:
                best_corr, best_lag = corr, lag
        if best_lag and best_corr > energy * 0.5:
            estimates.append(rate / best_lag)
    if not estimates:
        return None
    estimates.sort()
    return estimates[len(estimates) // 2]


def configured() -> bool:
    return bool(os.environ.get("IRODORI_CMD")
                and os.environ.get("IRODORI_REF_DIR"))


def generate_voice(member_id: str, text: str, out_path: Path,
                   runner=subprocess.run) -> Path | None:
    """Generate candidates until one passes the F0 gate; keep
    the nearest. None when unconfigured or every candidate
    fails — duty then falls back, never breaks."""
    if not configured():
        return None
    ref = Path(os.environ["IRODORI_REF_DIR"]) / f"{member_id}.wav"
    if not ref.exists():
        print(f"voicesupply: no reference for {member_id}",
              flush=True)
        return None
    ref_f0 = median_f0(ref)
    best: tuple[float, Path] | None = None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for i in range(MAX_CANDIDATES):
        cand = out_path.with_suffix(f".cand{i}.wav")
        cmd = os.environ["IRODORI_CMD"].format(
            ref=str(ref), text=text, out=str(cand),
            member=member_id, seed=20261221 + i)
        try:
            runner(shlex.split(cmd), timeout=600, check=True,
                   capture_output=True)
        except Exception as e:
            print(f"voicesupply: generation failed ({e!r})",
                  flush=True)
            continue
        if not cand.exists():
            continue
        f0 = median_f0(cand)
        if ref_f0 and f0:
            drift = abs(f0 - ref_f0) / ref_f0
        else:
            drift = 0.0
        if best is None or drift < best[0]:
            if best is not None:
                best[1].unlink(missing_ok=True)
            best = (drift, cand)
        else:
            cand.unlink(missing_ok=True)
        if drift <= F0_TOLERANCE:
            break
    if best is None:
        return None
    if best[0] > F0_TOLERANCE:
        print(f"voicesupply: {member_id} F0 drift "
              f"{best[0]:.0%} over tolerance; falling back",
              flush=True)
        best[1].unlink(missing_ok=True)
        return None
    best[1].replace(out_path)
    return out_path


def run_pending(out_dir: Path, today_iso: str,
                tomorrow_iso: str) -> bool:
    """Idle work: fill in missing duty voices for today and
    tomorrow from their prepared prompts, ahead of the slot."""
    if not configured():
        return False
    import dutyprompt as _dp
    from duty import duty_member
    import datetime
    for iso in (today_iso, tomorrow_iso):
        date = datetime.date.fromisoformat(iso)
        for slot in ("morning", "evening"):
            prompt = _dp.load_prompt(out_dir, iso, slot)
            if not prompt or prompt.get("voice_path"):
                continue
            member = duty_member(date, slot)
            out = (out_dir / _dp.PROMPT_DIR
                   / f"{iso}-{slot}-voice.wav")
            made = generate_voice(member["id"], prompt["line"], out)
            if made is None:
                continue
            # Record the voice on the prompt, same shape the
            # watcher writes for an attached wav.
            prompt_path = (out_dir / _dp.PROMPT_DIR
                           / f"{iso}-{slot}.json")
            try:
                data = json.loads(prompt_path.read_text(
                    encoding="utf-8"))
            except Exception:
                continue
            data["voice_file"] = out.name
            prompt_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=1),
                encoding="utf-8")
            print(f"voicesupply: {iso} {slot} voice ready "
                  f"({member['id']})", flush=True)
            return True
    return False
