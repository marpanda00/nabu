#!/usr/bin/env python3
"""Unit tests for the 8500 Hz acoustic CR generator."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import numpy as np

from generate_acr import (
    CYCLE_RATE_HZ,
    CYCLES_OFF,
    CYCLES_ON,
    ORIGINAL_RATIOS,
    TONE_MS,
    enclosing_tones,
    original_tones,
    parse_duration,
    render_pattern,
    stem,
    tone_plan,
    write_wav,
)


class DurationTests(unittest.TestCase):
    def test_parse_duration(self) -> None:
        self.assertEqual(parse_duration("10m"), 600.0)
        self.assertEqual(parse_duration("1h"), 3600.0)
        self.assertEqual(parse_duration("30s"), 30.0)
        self.assertEqual(parse_duration("600"), 600.0)


class TonePlanTests(unittest.TestCase):
    def test_original_8500(self) -> None:
        tones = original_tones(8500.0)
        expected = [8500.0 * r for r in ORIGINAL_RATIOS]
        self.assertEqual(len(tones), 4)
        for got, want in zip(tones, expected):
            self.assertAlmostEqual(got, want, places=6)
        self.assertEqual(tones, [6511.0, 7650.0, 9350.0, 11900.0])

    def test_two_below_two_above(self) -> None:
        for spacing in ("original", "enclosing"):
            tones = tone_plan(8500.0, spacing)
            self.assertEqual(sum(f < 8500 for f in tones), 2)
            self.assertEqual(sum(f > 8500 for f in tones), 2)
            self.assertTrue(all(f > 0 for f in tones))
            self.assertEqual(tones, sorted(tones))

    def test_enclosing_bands_touch_tinnitus(self) -> None:
        f1, f2, f3, f4 = enclosing_tones(8500.0)
        # Neighbouring ERB bands should touch (overlap 0).
        from generate_acr import erb_hz

        t_lo = 8500.0 - erb_hz(8500.0) / 2.0
        t_hi = 8500.0 + erb_hz(8500.0) / 2.0
        self.assertAlmostEqual(f2 + erb_hz(f2) / 2.0, t_lo, places=4)
        self.assertAlmostEqual(f3 - erb_hz(f3) / 2.0, t_hi, places=4)
        self.assertAlmostEqual(f1 + erb_hz(f1) / 2.0, f2 - erb_hz(f2) / 2.0, places=4)
        self.assertAlmostEqual(f4 - erb_hz(f4) / 2.0, f3 + erb_hz(f3) / 2.0, places=4)
        self.assertLess(f4, 11900.0)

    def test_stem(self) -> None:
        self.assertEqual(stem(8500.0, "original", 600.0), "acr_8500hz_original_10min")


class RenderTests(unittest.TestCase):
    def test_fft_peaks_match_original_tones(self) -> None:
        tones = original_tones(8500.0)
        sample_rate = 48000
        audio = render_pattern(tones, duration_s=20.0, sample_rate=sample_rate, seed=8500, fade_s=0.0)
        window = np.hanning(len(audio))
        spectrum = np.abs(np.fft.rfft(audio * window))
        freqs = np.fft.rfftfreq(len(audio), 1.0 / sample_rate)
        for tone in tones:
            band = (freqs > tone - 40) & (freqs < tone + 40)
            self.assertTrue(np.any(band))
            peak = freqs[band][int(np.argmax(spectrum[band]))]
            self.assertAlmostEqual(peak, tone, delta=8.0)

    def test_on_off_duty_cycle(self) -> None:
        tones = original_tones(8500.0)
        sample_rate = 48000
        audio = render_pattern(tones, duration_s=10.0, sample_rate=sample_rate, seed=1, fade_s=0.0)
        cycle = int(round(sample_rate / CYCLE_RATE_HZ))
        n_cycles = len(audio) // cycle
        on_cycles = 0
        for i in range(n_cycles):
            chunk = audio[i * cycle : (i + 1) * cycle]
            if np.max(np.abs(chunk)) > 1e-4:
                on_cycles += 1
        expected_on = int(np.ceil(n_cycles * CYCLES_ON / (CYCLES_ON + CYCLES_OFF)))
        self.assertAlmostEqual(on_cycles / n_cycles, expected_on / n_cycles, delta=0.08)

    def test_no_clipping_and_wav_header(self) -> None:
        tones = original_tones(8500.0)
        audio = render_pattern(tones, duration_s=2.0, seed=8500)
        self.assertLessEqual(float(np.max(np.abs(audio))), 1.0)
        path = Path("/tmp/acr_test_8500.wav")
        write_wav(path, audio, 48000, stereo=True)
        self.assertGreater(path.stat().st_size, 1000)

    def test_tone_fits_in_slot(self) -> None:
        slot_ms = 1000.0 / CYCLE_RATE_HZ / 4.0
        self.assertLess(TONE_MS, slot_ms)


class MetadataRoundtripTests(unittest.TestCase):
    def test_json_roundtrip_shape(self) -> None:
        from generate_acr import metadata

        tones = original_tones(8500.0)
        meta = metadata(8500.0, tones, "original", 600.0, 48000, 8500)
        dumped = json.loads(json.dumps(meta))
        self.assertEqual(dumped["tinnitus_hz"], 8500.0)
        self.assertEqual(dumped["tones_hz"], [6511.0, 7650.0, 9350.0, 11900.0])
        self.assertEqual(dumped["cycles_on"], 3)
        self.assertEqual(dumped["cycles_off"], 2)


if __name__ == "__main__":
    unittest.main()
