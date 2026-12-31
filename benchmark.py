#!/usr/bin/env python
"""Compare separation profiles on the SAME audio, with numbers instead of guesswork.

  python benchmark.py song.mp3                                  # original vs improved, first 60 s
  python benchmark.py song.mp3 --profiles original improved drum_cleanup consistent
  python benchmark.py song.mp3 --start 30 --seconds 45
  python benchmark.py song.mp3 --reference fadr_drums_bass.mp3 --ref-stems drums bass

Stems for every profile are kept in bench_out/<profile>/... so you can also listen and compare.
These metrics are PROXIES: there is no ground-truth set of stems for a normal song. Keep a change
only if the proxies improve AND it sounds better.
"""
import argparse
import json
import shutil
import subprocess
import time
from itertools import combinations
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

import pipeline
import refine

SR = 44100

# (key, label, which direction is better)
ROWS = [
    ("runtime_s", "Processing time (s)", "lower"),
    ("recon_snr_db", "Reconstruction: stems vs original mix (dB SNR)", "higher"),
    ("lowend_recon_snr_db", "Low end (30-150 Hz) rebuilt from stems vs mix (dB): is bass/kick lost?", "higher"),
    ("lowend_in_drums_bass_pct", "Low end held by drums+bass, %", "higher"),
    ("drums_sustained_tonal_pct", "Drums: sustained pitched content 200-4k, % (bleed)", "lower"),
    ("drums_transient_kurtosis", "Drums: transient sharpness 5-12 kHz", "higher"),
    ("bass_energy_above_2k_pct", "Bass: energy above 2 kHz, % (bleed)", "lower"),
    ("interstem_similarity", "Stems' similarity to each other (bleed proxy)", "lower"),
    ("peak_dbfs_max", "Loudest stem peak (dBFS)", "info"),
    ("samples_over_0dbfs", "Samples above 0 dBFS (clipping)", "lower"),
    ("max_length_diff_samples", "Stem length mismatch (samples, sync)", "0"),
]


def mono(x):
    return x.mean(axis=1) if x.ndim == 2 else x


def band_energy(x, lo, hi):
    f, p = signal.welch(x, SR, nperseg=8192)
    return float(p[(f >= lo) & (f < hi)].sum())


def sustained_share(x, lo, hi):
    f, _, s = signal.stft(x, SR, nperseg=4096, noverlap=3072)
    m = np.abs(s).astype(np.float32)
    h = signal.medfilt2d(m, [1, 17])
    p = signal.medfilt2d(m, [17, 1])
    k = (f >= lo) & (f < hi)
    return float((h[k] ** 2).sum() / ((h[k] ** 2).sum() + (p[k] ** 2).sum() + 1e-20))


def transient_kurtosis(x):
    sos = signal.butter(4, [5000, 12000], "bp", fs=SR, output="sos")
    y = np.abs(signal.sosfilt(sos, x))
    return float(((y - y.mean()) ** 4).mean() / (y.var() ** 2 + 1e-20))


def band_matrix(x):
    f, _, s = signal.stft(x, SR, nperseg=4096, noverlap=2048)
    pw = np.abs(s) ** 2
    edges = np.geomspace(30, 16000, 25)
    rows = [pw[(f >= a) & (f < b)].sum(axis=0) for a, b in zip(edges[:-1], edges[1:])]
    return 10 * np.log10(np.array(rows) + 1e-12)


def similarity(stems):
    mats = {k: band_matrix(mono(v)) for k, v in stems.items()}
    top = max(m.max() for m in mats.values())
    mats = {k: np.clip(m, top - 70, None).ravel() for k, m in mats.items()}
    return float(np.mean([np.corrcoef(mats[a], mats[b])[0, 1] for a, b in combinations(mats, 2)]))


def compute_metrics(stems, mix, runtime):
    lens = [len(v) for v in stems.values()]
    m = {"runtime_s": runtime, "max_length_diff_samples": max(lens) - min(lens)}
    n = min(lens + [len(mix)])
    stems = {k: v[:n] for k, v in stems.items()}
    mix = mix[:n]
    total = sum(stems.values())

    m["recon_snr_db"] = float(10 * np.log10((mix ** 2).sum() / (((mix - total) ** 2).sum() + 1e-20)))
    low = {k: band_energy(mono(v), 30, 150) for k, v in stems.items()}
    sos = signal.butter(4, [30, 150], "bp", fs=SR, output="sos")
    lm, lt = signal.sosfilt(sos, mono(mix)), signal.sosfilt(sos, mono(total))
    m["lowend_recon_snr_db"] = float(10 * np.log10((lm ** 2).sum() / (((lm - lt) ** 2).sum() + 1e-20)))
    m["lowend_in_drums_bass_pct"] = 100 * (low["drums"] + low["bass"]) / sum(low.values())
    d = mono(stems["drums"])
    m["drums_sustained_tonal_pct"] = 100 * sustained_share(d, 200, 4000)
    m["drums_transient_kurtosis"] = transient_kurtosis(d)
    b = mono(stems["bass"])
    m["bass_energy_above_2k_pct"] = 100 * band_energy(b, 2000, 20000) / band_energy(b, 20, 20000)
    m["interstem_similarity"] = similarity(stems)
    peak = max(float(np.abs(v).max()) for v in stems.values())
    m["peak_dbfs_max"] = 20 * np.log10(peak + 1e-12)
    m["samples_over_0dbfs"] = int(sum((np.abs(v) > 1.0).sum() for v in stems.values()))
    return m


def reference_metrics(stems, names, ref):
    """How close is the sum of the chosen stems to an external reference (e.g. another tool's output)?"""
    mine = sum(stems[k] for k in names)
    a, b = mono(ref), mono(mine)
    probe = min(len(a), len(b), SR * 20)
    c = signal.correlate(a[:probe], b[:probe], mode="full", method="fft")
    lag = int(np.argmax(c) - (probe - 1))
    a, b = (a[lag:], b) if lag > 0 else (a, b[-lag:])
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    b = b * ((a @ b) / (b @ b + 1e-20))
    out = {"ref_lag_samples": lag,
           "ref_residual_db": float(10 * np.log10(((a - b) ** 2).sum() / ((a ** 2).sum() + 1e-20)))}
    for lo, hi in [(30, 150), (150, 500), (500, 2000), (2000, 8000), (8000, 16000)]:
        sos = signal.butter(4, [lo, hi], "bp", fs=SR, output="sos")
        ya, yr = signal.sosfilt(sos, a), signal.sosfilt(sos, a - b)
        out[f"ref_residual_{lo}_{hi}_db"] = float(10 * np.log10((yr ** 2).sum() / ((ya ** 2).sum() + 1e-20)))
    return out


def cut_clip(src, dst, start, seconds):
    """Decode once to 44.1 kHz stereo float WAV so every profile starts from identical samples."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", str(start)]
    if seconds:
        cmd += ["-t", str(seconds)]
    cmd += ["-i", str(src), "-ar", str(SR), "-ac", "2", "-c:a", "pcm_f32le", str(dst)]
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("audio")
    ap.add_argument("--profiles", nargs="+", default=["original", "improved"], choices=list(pipeline.PROFILES))
    ap.add_argument("--start", type=float, default=0.0, help="start offset in seconds")
    ap.add_argument("--seconds", type=float, default=60.0, help="length to test; 0 = whole file")
    ap.add_argument("--out", default="bench_out")
    ap.add_argument("--reference", help="another tool's output to compare against")
    ap.add_argument("--ref-stems", nargs="+", default=["drums", "bass"], choices=pipeline.STEMS)
    a = ap.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    clip = out / "clip.wav"
    cut_clip(a.audio, clip, a.start, a.seconds)
    mix = refine.decode_mix(clip, SR)
    ref = None
    if a.reference:
        ref_clip = out / "reference_clip.wav"
        cut_clip(a.reference, ref_clip, a.start, a.seconds)
        ref = refine.decode_mix(ref_clip, SR)

    results = {}
    for pid in a.profiles:
        print(f"\n=== {pid}: {pipeline.PROFILES[pid]['label']}", flush=True)
        pdir = out / pid
        shutil.rmtree(pdir, ignore_errors=True)
        t0 = time.time()
        stem_dir = pipeline.separate(clip, pdir, pid,
                                     lambda f, s=None: print(f"\r  {s or ''} {f * 100:5.1f}%", end="", flush=True))
        runtime = time.time() - t0
        print()
        stems = {s: sf.read(str(stem_dir / f"{s}.wav"), dtype="float32", always_2d=True)[0] for s in pipeline.STEMS}
        results[pid] = compute_metrics(stems, mix, runtime)
        if ref is not None:
            results[pid].update(reference_metrics(stems, a.ref_stems, ref))
        print(f"  stems saved in {stem_dir}")

    w = 14
    print("\n" + "Metric".ljust(62) + "".join(p[:w - 1].rjust(w) for p in results) + "  better")
    print("-" * (62 + w * len(results) + 8))
    for key, label, better in ROWS:
        vals = "".join(f"{results[p][key]:{w}.2f}" for p in results)
        print(label[:61].ljust(62) + vals + f"  {better}")
    if ref is not None:
        print("-" * (62 + w * len(results) + 8))
        for key in next(iter(results.values())):
            if key.startswith("ref_"):
                vals = "".join(f"{results[p][key]:{w}.2f}" for p in results)
                note = "closer to 0 lag" if key == "ref_lag_samples" else "lower (more similar to reference)"
                print(key.ljust(62) + vals + f"  {note}")
    (out / "report.json").write_text(json.dumps(results, indent=2))
    print(f"\nFull report: {out / 'report.json'}")
    print("Reminder: these are proxies. Trust your ears as the final judge.")


if __name__ == "__main__":
    main()
