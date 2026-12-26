# Acoustic CR neuromodulation — 8500 Hz

Loopable **acoustic coordinated reset (CR)** stimulation file tuned to a
tinnitus match of **8500 Hz**, plus a generator so you can rebuild or retune it.

This is **not a medical device** and **not medical advice**. Talk to an
audiologist or ENT about tinnitus. Keep the volume low — about as loud as the
tinnitus, never uncomfortable. Stop if the sound is unpleasant or tinnitus
gets worse.

## Files

| File | What it is |
|---|---|
| `acr_8500hz_original_10min.flac` | 10-minute lossless stereo file (best quality) |
| `acr_8500hz_original_10min.mp3` | Same session, 192 kbit/s, easy to play on a phone |
| `acr_8500hz_original_10min.json` | Tone plan and protocol parameters |
| `generate_acr.py` | Rebuild or retune the file |

Play the 10-minute file on **repeat**. Clinical studies used 4–6 hours a day
over many weeks, through headphones, at a low level.

## Tone plan (8500 Hz, original Tass ratios)

The tinnitus pitch itself is **not** played. Four neighbours are:

| Tone | Frequency | Ratio to 8500 Hz |
|---|---|---|
| 1 | 6511 Hz | 0.766 |
| 2 | 7650 Hz | 0.900 |
| 3 | 9350 Hz | 1.100 |
| 4 | 11900 Hz | 1.400 |

Timing follows Tass et al. 2012 (unchanged in the 2019 paper):

- Cycle rate **1.5 Hz** (667 ms cycle, ~167 ms slot)
- **150 ms** pure tones with **10 ms** raised-cosine ramps
- **3 cycles ON, 2 cycles OFF**
- Random order of the four tones on every ON cycle (seed `8500`)
- Peak level **−18 dBFS** — set player volume by ear

## Generate

```bash
python3 generate_acr.py --tinnitus-hz 8500 --duration 10m --spacing original
```

2019 ERB enclosing spacing (often gentler at high pitch matches, because the
top tone stays below 12 kHz):

```bash
python3 generate_acr.py --tinnitus-hz 8500 --duration 10m --spacing enclosing
```

## References

- Tass et al., *Counteracting tinnitus by acoustic coordinated reset neuromodulation*. Restor Neurol Neurosci. 2012.
- Tass, Silchenko & Popelka, *Acoustic coordinated reset therapy for tinnitus with perceptually relevant frequency spacing and levels*. Sci Rep. 2019.
