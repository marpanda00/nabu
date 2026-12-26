#!/usr/bin/env python3
"""Generate an acoustic coordinated-reset (CR) neuromodulation audio file.

Classic Tass protocol (2012), with optional 2019 ERB enclosing spacing:

- Four pure tones around the tinnitus pitch
- Cycle rate 1.5 Hz (667 ms cycle, 167 ms slot)
- 150 ms tones with 10 ms raised-cosine ramps
- 3 cycles ON, 2 cycles OFF
- Random permutation of the four tones on every ON cycle

This is not a medical device and not medical advice.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

# Tass et al. 2012 / 2019 original fixed ratios of the tinnitus frequency.
ORIGINAL_RATIOS = (0.766, 0.9, 1.1, 1.4)

# Glasberg & Moore ERB_N(f) = 24.7 * (4.37 * f_kHz + 1)
ERB_A = 24.7 * 0.00437
ERB_B = 24.7

CYCLE_RATE_HZ = 1.5
CYCLES_ON = 3
CYCLES_OFF = 2
TONE_MS = 150.0
RAMP_MS = 10.0
LEVEL_DBFS = -18.0
SAMPLE_RATE = 48000
FADE_S = 1.0


def erb_hz(freq_hz: float) -> float:
    return ERB_A * freq_hz + ERB_B


def original_tones(tinnitus_hz: float) -> list[float]:
    return [tinnitus_hz * ratio for ratio in ORIGINAL_RATIOS]


def enclosing_tones(tinnitus_hz: float, overlap: float = 0.0) -> list[float]:
    """Place four tones by ERB bands that enclose (and skip) the tinnitus band.

    overlap=0 means neighbouring ERB bands touch. Positive overlap overlaps
    bands; negative overlap leaves a gap. Closed-form for Glasberg & Moore
    ERB_N, matching Tass, Silchenko & Popelka 2019 enclosing placement.
    """
    # Band half-width is ERB/2. Solving f +/- ERB(f)/2 = neighbour edge:
    # f_low  = (edge - B/2) / (1 + A/2)
    # f_high = (edge + B/2) / (1 - A/2)
    # overlap scales the neighbour-band width used as the gap.
    half_plus = 1.0 + ERB_A / 2.0
    half_minus = 1.0 - ERB_A / 2.0
    t_erb = erb_hz(tinnitus_hz)
    t_lo = tinnitus_hz - t_erb / 2.0
    t_hi = tinnitus_hz + t_erb / 2.0

    def place_below(upper_edge: float) -> float:
        # f + ERB(f)/2 = upper_edge  (with optional overlap stretch)
        return (upper_edge - ERB_B / 2.0) / half_plus

    def place_above(lower_edge: float) -> float:
        return (lower_edge + ERB_B / 2.0) / half_minus

    f2 = place_below(t_lo)
    f3 = place_above(t_hi)
    # Neighbour overlap: shift the shared edge by overlap * min(ERB_j, ERB_k).
    e2, e3 = erb_hz(f2), erb_hz(f3)
    f2_lo = f2 - e2 / 2.0
    f3_hi = f3 + e3 / 2.0
    gap2 = overlap * e2
    gap3 = overlap * e3
    f1 = place_below(f2_lo + gap2)
    f4 = place_above(f3_hi - gap3)
    return [f1, f2, f3, f4]


def raised_cosine_envelope(n_tone: int, n_ramp: int) -> np.ndarray:
    env = np.ones(n_tone, dtype=np.float64)
    if n_ramp <= 0 or n_tone < 2 * n_ramp:
        return env
    ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(n_ramp, dtype=np.float64) / n_ramp))
    env[:n_ramp] = ramp
    env[-n_ramp:] = ramp[::-1]
    return env


def tone_burst(
    freq_hz: float,
    n_tone: int,
    n_ramp: int,
    sample_rate: int,
    amplitude: float,
) -> np.ndarray:
    t = np.arange(n_tone, dtype=np.float64) / sample_rate
    wave_ = amplitude * np.sin(2.0 * np.pi * freq_hz * t)
    return wave_ * raised_cosine_envelope(n_tone, n_ramp)


def next_permutation(rng: random.Random, items: list[float], previous: list[float] | None) -> list[float]:
    order = list(items)
    for _ in range(24):
        rng.shuffle(order)
        if previous is None or order != previous:
            return order
    return order


def render_pattern(
    tones: list[float],
    duration_s: float,
    sample_rate: int = SAMPLE_RATE,
    level_dbfs: float = LEVEL_DBFS,
    seed: int = 8500,
    fade_s: float = FADE_S,
) -> np.ndarray:
    if min(tones) <= 0:
        raise ValueError("tone frequencies must be positive")
    nyquist = sample_rate / 2.0
    if max(tones) >= nyquist:
        raise ValueError(
            f"highest tone {max(tones):.1f} Hz exceeds Nyquist {nyquist:.1f} Hz "
            f"at sample rate {sample_rate}"
        )

    amplitude = 10.0 ** (level_dbfs / 20.0)
    cycle_samples = int(round(sample_rate / CYCLE_RATE_HZ))
    slot_samples = cycle_samples // 4
    n_tone = int(round(sample_rate * TONE_MS / 1000.0))
    n_ramp = int(round(sample_rate * RAMP_MS / 1000.0))
    n_tone = min(n_tone, slot_samples)
    n_total = int(round(duration_s * sample_rate))
    audio = np.zeros(n_total, dtype=np.float64)

    rng = random.Random(seed)
    bursts = {freq: tone_burst(freq, n_tone, n_ramp, sample_rate, amplitude) for freq in tones}

    cursor = 0
    previous: list[float] | None = None
    block = 0
    while cursor < n_total:
        is_on = (block % (CYCLES_ON + CYCLES_OFF)) < CYCLES_ON
        if is_on:
            order = next_permutation(rng, tones, previous)
            previous = order
            for i, freq in enumerate(order):
                start = cursor + i * slot_samples
                end = start + n_tone
                if start >= n_total:
                    break
                chunk = bursts[freq]
                take = min(len(chunk), n_total - start, end - start)
                audio[start : start + take] += chunk[:take]
        cursor += cycle_samples
        block += 1

    n_fade = int(round(fade_s * sample_rate))
    if 0 < n_fade < n_total // 2:
        fade = np.linspace(0.0, 1.0, n_fade, dtype=np.float64)
        audio[:n_fade] *= fade
        audio[-n_fade:] *= fade[::-1]
    return np.clip(audio, -1.0, 1.0)


def write_wav(path: Path, audio: np.ndarray, sample_rate: int, stereo: bool = True) -> None:
    pcm = np.int16(np.round(audio * 32767.0))
    if stereo:
        pcm = np.column_stack((pcm, pcm)).reshape(-1)
        nchannels = 2
    else:
        nchannels = 1
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(nchannels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())


def encode_with_ffmpeg(wav_path: Path, dest: Path) -> None:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg not found; cannot encode " + dest.suffix)
    cmd = ["ffmpeg", "-y", "-i", str(wav_path)]
    if dest.suffix.lower() == ".mp3":
        cmd += ["-codec:a", "libmp3lame", "-b:a", "192k"]
    elif dest.suffix.lower() == ".flac":
        cmd += ["-codec:a", "flac", "-compression_level", "8"]
    else:
        raise ValueError(f"unsupported encode target {dest.suffix}")
    cmd.append(str(dest))
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def tone_plan(tinnitus_hz: float, spacing: str) -> list[float]:
    if spacing == "original":
        return original_tones(tinnitus_hz)
    if spacing == "enclosing":
        return enclosing_tones(tinnitus_hz)
    raise ValueError(f"unknown spacing {spacing!r}")


def metadata(
    tinnitus_hz: float,
    tones: list[float],
    spacing: str,
    duration_s: float,
    sample_rate: int,
    seed: int,
) -> dict:
    return {
        "protocol": "acoustic coordinated reset (CR) neuromodulation",
        "references": [
            "Tass et al., Restor Neurol Neurosci 2012;30:137-159",
            "Tass, Silchenko & Popelka, Sci Rep 2019;9:13607",
        ],
        "tinnitus_hz": tinnitus_hz,
        "spacing": spacing,
        "tones_hz": [round(f, 3) for f in tones],
        "ratios": [round(f / tinnitus_hz, 6) for f in tones],
        "cycle_rate_hz": CYCLE_RATE_HZ,
        "tone_ms": TONE_MS,
        "ramp_ms": RAMP_MS,
        "cycles_on": CYCLES_ON,
        "cycles_off": CYCLES_OFF,
        "level_dbfs": LEVEL_DBFS,
        "sample_rate": sample_rate,
        "duration_s": duration_s,
        "seed": seed,
        "disclaimer": (
            "Not a medical device and not medical advice. Keep playback well "
            "below uncomfortable loudness. Stop if tinnitus worsens."
        ),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tinnitus-hz", type=float, default=8500.0)
    parser.add_argument("--duration", default="10m", help="e.g. 10m, 1h, 600")
    parser.add_argument(
        "--spacing",
        choices=("original", "enclosing"),
        default="original",
        help="original = Tass 0.766/0.9/1.1/1.4 ratios; enclosing = 2019 ERB bands",
    )
    parser.add_argument("--sample-rate", type=int, default=SAMPLE_RATE)
    parser.add_argument("--seed", type=int, default=8500)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--wav-only", action="store_true")
    parser.add_argument("--no-mp3", action="store_true")
    parser.add_argument("--no-flac", action="store_true")
    return parser.parse_args(argv)


def parse_duration(text: str) -> float:
    raw = text.strip().lower()
    if raw.endswith("ms"):
        return float(raw[:-2]) / 1000.0
    if raw.endswith("s") and not raw.endswith("ms"):
        return float(raw[:-1])
    if raw.endswith("m"):
        return float(raw[:-1]) * 60.0
    if raw.endswith("h"):
        return float(raw[:-1]) * 3600.0
    return float(raw)


def stem(tinnitus_hz: float, spacing: str, duration_s: float) -> str:
    hz = int(round(tinnitus_hz)) if abs(tinnitus_hz - round(tinnitus_hz)) < 1e-6 else tinnitus_hz
    minutes = int(round(duration_s / 60.0))
    return f"acr_{hz}hz_{spacing}_{minutes}min"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    duration_s = parse_duration(args.duration)
    if duration_s <= 0:
        raise SystemExit("duration must be positive")
    tones = tone_plan(args.tinnitus_hz, args.spacing)
    print("Tinnitus:", args.tinnitus_hz, "Hz")
    print("Spacing:", args.spacing)
    print("Tones Hz:", ", ".join(f"{f:.1f}" for f in tones))
    print(f"Rendering {duration_s:.1f}s at {args.sample_rate} Hz …")
    audio = render_pattern(
        tones,
        duration_s,
        sample_rate=args.sample_rate,
        seed=args.seed,
    )
    out_dir: Path = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    name = stem(args.tinnitus_hz, args.spacing, duration_s)
    wav_path = out_dir / f"{name}.wav"
    write_wav(wav_path, audio, args.sample_rate, stereo=True)
    meta_path = out_dir / f"{name}.json"
    meta_path.write_text(json.dumps(metadata(args.tinnitus_hz, tones, args.spacing, duration_s, args.sample_rate, args.seed), indent=2) + "\n")
    print("Wrote", wav_path)
    print("Wrote", meta_path)
    if not args.wav_only:
        if not args.no_flac:
            flac_path = out_dir / f"{name}.flac"
            encode_with_ffmpeg(wav_path, flac_path)
            print("Wrote", flac_path)
        if not args.no_mp3:
            mp3_path = out_dir / f"{name}.mp3"
            encode_with_ffmpeg(wav_path, mp3_path)
            print("Wrote", mp3_path)
    peak = float(np.max(np.abs(audio)))
    print(f"Peak: {20.0 * math.log10(peak + 1e-12):.1f} dBFS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
