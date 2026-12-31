"""Fast stem refinement steps applied in-memory after Demucs.

All steps operate on a shared in-memory STFT cache with HOP=1024 (2x faster than HOP=512,
exact COLA reconstruction with a Hann window) so each stem is read once, transformed once,
and written once.

  drum_hpss       Moves sustained, pitched content above ~200 Hz out of drums into "other".
  debleed_softmask Power-weighted dominance masking attenuates quiet cross-stem bleed bins
                  while leaving primary notes and natural tails intact.
  consistency     Wiener-style re-projection against the original mix so stems sum tightly.
"""
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import ndimage, signal

STEMS = ["vocals", "drums", "bass", "guitar", "piano", "other"]
N_FFT = 2048
HOP = 1024  # 50% overlap: exact Hann COLA reconstruction at 2x the speed of HOP=512


def _read(path):
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return data, sr


def _write(path, data, sr):
    sf.write(str(path), data, sr, subtype="FLOAT")


def _stft(x):
    """x: (samples, channels) -> complex64 (channels, freq, time)."""
    _, _, z = signal.stft(x.T, nperseg=N_FFT, noverlap=N_FFT - HOP, window="hann")
    return z.astype(np.complex64)


def _istft(z, n):
    _, x = signal.istft(z, nperseg=N_FFT, noverlap=N_FFT - HOP, window="hann")
    x = x.T[:n].astype(np.float32)
    if len(x) < n:
        x = np.pad(x, ((0, n - len(x)), (0, 0)))
    return x


def decode_mix(src, sr):
    """Decode the original file stereo float at the model sample rate."""
    cmd = ["ffmpeg", "-v", "error", "-i", str(src), "-f", "f32le", "-ac", "2", "-ar", str(sr), "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype="<f4").reshape(-1, 2).astype(np.float32)


def _drum_hpss_stft(stfts, sr, margin=2.0, crossover=(150.0, 250.0), time_bins=9, freq_bins=9):
    """In-place HPSS on the cached STFT dict: moves sustained pitched energy out of drums into other."""
    s_drums = stfts["drums"]
    s_other = stfts["other"]
    mag = np.abs(s_drums).mean(axis=0)
    # ndimage.median_filter is markedly faster than signal.medfilt2d on large float32 arrays.
    sustained = ndimage.median_filter(mag, size=(1, time_bins))
    percussive = ndimage.median_filter(mag, size=(freq_bins, 1))
    ratio = sustained / (percussive + 1e-10)

    freqs = np.fft.rfftfreq(N_FFT, 1.0 / sr)
    lo, hi = crossover
    band = np.clip((freqs - lo) / (hi - lo), 0.0, 1.0)[:, None]
    remove = (band * np.clip((ratio - margin) / margin, 0.0, 1.0)).astype(np.float32)

    moved = s_drums * remove[None]
    stfts["drums"] = s_drums - moved
    stfts["other"] = s_other + moved


def _debleed_stft(stfts, power=2.5, floor_thresh=0.16, atten_power=1.4):
    """In-place dominance soft-masking across all cached stem STFTs."""
    mags_p = {}
    den = None
    for name in STEMS:
        mp = np.abs(stfts[name]).mean(axis=0) ** power
        mags_p[name] = mp
        den = mp if den is None else den + mp
    den = den + 1e-10

    for name in STEMS:
        share = np.clip(mags_p[name] / den, 0.0, 1.0)
        mask = np.where(
            share >= floor_thresh,
            1.0,
            np.power(np.clip(share / max(floor_thresh, 1e-6), 0.0, 1.0), atten_power),
        ).astype(np.float32)
        stfts[name] = stfts[name] * mask[None]


def _consistency_stft(stfts, src, sr, n, power=2.0):
    """In-place Wiener re-projection onto the original mix using cached stem STFTs."""
    try:
        mix = decode_mix(src, sr)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"[refine] Skipping consistency step (ffmpeg decode failed): {exc}")
        return
    m = min(len(mix), n)
    x = _stft(mix[:m])
    t_len = min(x.shape[2], next(iter(stfts.values())).shape[2])
    x = x[:, :, :t_len]

    mags_p = {}
    den = None
    for name in STEMS:
        s = stfts[name][:, :, :t_len]
        stfts[name] = s
        a = np.abs(s) ** power
        mags_p[name] = a
        den = a if den is None else den + a
    den = den + 1e-10

    for name in STEMS:
        stfts[name] = x * (mags_p[name] / den)


def apply(src, stem_dir, steps):
    if not steps:
        return
    stem_dir = Path(stem_dir)

    # Single disk read + single STFT pass across all six stems.
    audios = {}
    sr = None
    n = None
    for name in STEMS:
        data, rate = _read(stem_dir / f"{name}.wav")
        sr = rate if sr is None else sr
        n = len(data) if n is None else min(n, len(data))
        audios[name] = data

    stfts = {name: _stft(audios[name][:n]) for name in STEMS}

    for step in steps:
        if step == "drum_hpss":
            _drum_hpss_stft(stfts, sr)
        elif step == "debleed_gentle":
            _debleed_stft(stfts, power=2.5, floor_thresh=0.16, atten_power=1.4)
        elif step == "debleed_strong":
            _debleed_stft(stfts, power=3.2, floor_thresh=0.24, atten_power=2.2)
        elif step == "consistency":
            _consistency_stft(stfts, src, sr, n)
        else:
            raise ValueError(f"Unknown refine step: {step}")

    # Single iSTFT + single disk write pass across all six stems.
    for name in STEMS:
        _write(stem_dir / f"{name}.wav", _istft(stfts[name], n), sr)
