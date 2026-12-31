"""Separation pipeline shared by the web app and the benchmark.

Runs Demucs htdemucs_6s (six stems are a hard requirement) with automatic GPU/CPU
detection, parallel CPU jobs, minimal overlap to stay fast and crisp, and optional
in-memory bleed cleanup via refine.py.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import refine

MODEL = "htdemucs_6s"
STEMS = refine.STEMS

# Fast crisp single-pass Demucs settings: minimal overlap cuts redundant chunk work
# and avoids double-shift overlap smearing. Bleed cleanup happens in refine.py.
FAST_ARGS = ["--shifts", "1", "--overlap", "0.1"]
CLEAN_ARGS = ["--shifts", "1", "--overlap", "0.1", "--float32", "--clip-mode", "none"]

PROFILES = {
    "faster": {
        "label": "Faster(Baseline)",
        "demucs_args": FAST_ARGS,
        "refine": [],
    },
    "better": {
        "label": "Better(Recommended)",
        "demucs_args": CLEAN_ARGS,
        "refine": ["drum_hpss", "debleed_gentle"],
    },
    "wilder": {
        "label": "Wilder(Experimental)",
        "demucs_args": CLEAN_ARGS,
        "refine": ["drum_hpss", "debleed_strong", "consistency"],
    },
}
DEFAULT_PROFILE = "better"


def detect_device():
    """Use GPU acceleration whenever available (CUDA, then MPS), else CPU."""
    try:
        import torch
        if torch.cuda.is_available():
            return "cuda"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
    except Exception:  # noqa: BLE001
        pass
    return "cpu"


def _cpu_jobs():
    """Choose a safe parallel worker count for CPU separation without blowing RAM."""
    cores = os.cpu_count() or 2
    return max(1, min(4, cores // 2))


def _passes(args):
    return int(args[args.index("--shifts") + 1]) if "--shifts" in args else 1


def _drop_flag(args, flag):
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a == flag:
            skip = True
        else:
            out.append(a)
    return out


def _spawn(cmd, passes, on_progress, scale):
    """Run Demucs, turning its tqdm output into one smooth 0..scale progress value."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    tail, last, pass_i = "", 0, 0
    while True:
        chunk = proc.stderr.read1(256)
        if not chunk:
            break
        text = chunk.decode("utf-8", "ignore")
        tail = (tail + text)[-2000:]
        for m in re.findall(r"(\d{1,3})%", text):
            pct = min(int(m), 100)
            if pct < last - 30:
                pass_i = min(pass_i + 1, passes - 1)
            last = pct
            on_progress(scale * (pass_i + pct / 100.0) / passes, "Separating")
    return proc.wait(), tail


def separate(src, out_dir, profile_id, on_progress=lambda frac, stage=None: None):
    """Returns the folder holding the six stem WAVs."""
    prof = PROFILES[profile_id]
    src, out_dir = Path(src), Path(out_dir)
    args = list(prof["demucs_args"])
    scale = 0.86 if prof["refine"] else 1.0
    device = detect_device()

    for attempt in range(3):
        extra = ["-j", str(_cpu_jobs())] if device == "cpu" else []
        cmd = [sys.executable, "-m", "demucs", "-n", MODEL, "-d", device, *extra, "-o", str(out_dir), *args, str(src)]
        code, tail = _spawn(cmd, _passes(args), on_progress, scale)
        if code == 0:
            break
        # Older Demucs builds may not know --clip-mode none: retry once without it.
        if attempt == 0 and "--clip-mode" in args and re.search(r"invalid choice|unrecognized arguments", tail):
            args = _drop_flag(args, "--clip-mode")
            continue
        # If GPU runs out of memory or hits a driver error, fall back cleanly to CPU.
        if device != "cpu" and re.search(r"cuda|out of memory|mps|device", tail, re.IGNORECASE):
            on_progress(0.0, "GPU unavailable, falling back to CPU")
            device = "cpu"
            continue
        raise RuntimeError(tail.strip()[-400:] or f"Demucs exited with code {code}")

    stem_dir = out_dir / MODEL / src.stem
    missing = [s for s in STEMS if not (stem_dir / f"{s}.wav").exists()]
    if missing:
        raise RuntimeError(f"Demucs finished but these stems are missing: {', '.join(missing)}")

    if prof["refine"]:
        on_progress(0.90, "Cleaning stem bleed")
        refine.apply(src, stem_dir, prof["refine"])
    return stem_dir
