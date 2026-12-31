"""Stem Splitter backend: FastAPI wrapper around the Demucs six-stem pipeline.
Everything runs locally. No API keys, no accounts, no external services."""
import shutil
import struct
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.ndimage import gaussian_filter
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

import pipeline

BASE = Path(__file__).resolve().parent
UPLOADS = BASE / "data" / "uploads"
OUTPUTS = BASE / "data" / "outputs"
UPLOADS.mkdir(parents=True, exist_ok=True)
OUTPUTS.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_MB = 200
KEEP_HOURS = 24
ALLOWED_EXT = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"}

app = FastAPI(title="Stem Splitter")
jobs = {}                          # job_id -> state dict (in memory only)
run_slot = threading.Semaphore(1)  # one separation at a time keeps RAM sane


def cleanup_old():
    """Delete uploads/outputs older than KEEP_HOURS so the disk doesn't fill up."""
    cutoff = time.time() - KEEP_HOURS * 3600
    for root in (UPLOADS, OUTPUTS):
        for p in root.iterdir():
            if p.stat().st_mtime < cutoff:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)


def write_pcm24(path, data, sr):
    """Write 24-bit WAV. Only ever turns the level DOWN (if it would clip); never boosts.
    Returns the gain applied in dB (0.0 when untouched)."""
    peak = float(np.abs(data).max()) if data.size else 0.0
    gain_db = 0.0
    if peak > 0.999:
        g = 0.999 / peak
        data = data * g
        gain_db = float(20 * np.log10(g))
    sf.write(str(path), data, sr, subtype="PCM_24")
    return gain_db


def _encode_png_rgb(rgb: np.ndarray) -> bytes:
    """Encode an (H, W, 3) uint8 numpy array as PNG bytes using stdlib struct + zlib (fast level 1)."""
    h, w, _ = rgb.shape
    raw = np.empty((h, w * 3 + 1), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb.reshape(h, w * 3)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw.tobytes(), 1)) + chunk(b"IEND", b"")


# Palette-matched spectrogram colormap on pure black (#E4EEEA / #A9CDB8 / #3E8E7E / #123B36).
_SPEC_STOPS = np.array([0.00, 0.16, 0.40, 0.66, 0.87, 1.00], dtype=np.float32)
_SPEC_COLORS = np.array([
    [0, 0, 0],        # pure black floor
    [10, 34, 31],     # deep pine shadow
    [18, 59, 54],     # #123B36 deep forest teal
    [62, 142, 126],   # #3E8E7E vivid teal neon
    [169, 205, 184],  # #A9CDB8 glowing sage mint
    [228, 238, 234],  # #E4EEEA luminous mint highlight
], dtype=np.float32)

_LUT_X = np.linspace(0.0, 1.0, 256, dtype=np.float32)
_SPEC_LUT = np.stack([np.interp(_LUT_X, _SPEC_STOPS, _SPEC_COLORS[:, c]) for c in range(3)], axis=1).astype(np.uint8)
_WIN_CACHE = {}


def _hann(n: int) -> np.ndarray:
    w = _WIN_CACHE.get(n)
    if w is None:
        w = np.hanning(n).astype(np.float32)
        _WIN_CACHE[n] = w
    return w


def generate_spectrogram_png(wav_path: Path, out_path: Path, width: int = 800, height: int = 112) -> Path:
    """Fast vectorized log-frequency spectrogram PNG matching the Color Hunt palette on pure black."""
    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    # Mono downmix; for >=40 kHz audio, stride by 2 for 2x faster FFT while preserving 0-11 kHz music energy.
    if sr >= 40000:
        y = data[::2].mean(axis=1)
        sr = sr // 2
    else:
        y = data.mean(axis=1)

    nperseg = 1024
    if y.size < 64:
        out_path.write_bytes(_encode_png_rgb(np.zeros((height, width, 3), dtype=np.uint8)))
        return out_path
    if y.size < nperseg:
        y = np.pad(y, (0, nperseg - y.size))

    # Sample exactly `width` evenly spaced Hann-windowed frames in one vectorized rfft call (~15ms/stem).
    starts = np.linspace(0, y.size - nperseg, width, dtype=np.int64)
    offsets = np.arange(nperseg, dtype=np.int64)
    frames = y[starts[:, None] + offsets[None, :]] * _hann(nperseg)[None, :]
    mag = np.abs(np.fft.rfft(frames, axis=1)).T.astype(np.float32)  # (freq, width)

    db = 20.0 * np.log10(np.maximum(mag, 1e-7))
    p_high = float(np.percentile(db, 99.6))
    if p_high < -68.0:
        out_path.write_bytes(_encode_png_rgb(np.zeros((height, width, 3), dtype=np.uint8)))
        return out_path

    p_low = max(p_high - 58.0, float(np.percentile(db, 20))) - 3.0
    norm = np.clip((db - p_low) / max(p_high - p_low, 1e-6), 0.0, 1.0)
    norm = np.power(norm, 1.12)

    # Map linear FFT bins onto log-spaced rows (low Hz bottom, high Hz top).
    freqs = np.fft.rfftfreq(nperseg, 1.0 / sr)
    f_min = max(40.0, float(freqs[1]) if freqs.size > 1 else 40.0)
    f_max = min(sr * 0.5, 11000.0)
    log_freqs = np.geomspace(f_min, max(f_max, f_min + 1.0), height)
    f_idx = np.clip(np.searchsorted(freqs, log_freqs), 0, len(freqs) - 1)
    img = norm[f_idx][::-1, :]

    # Subtle glowing bloom on bright harmonics.
    bright = np.clip(img - 0.16, 0.0, 1.0)
    glow = gaussian_filter(bright, sigma=(1.2, 1.5))
    img = np.clip(np.maximum(img, glow * 0.68), 0.0, 1.0)

    rgb = _SPEC_LUT[np.clip((img * 255.0).astype(np.int32), 0, 255)]
    out_path.write_bytes(_encode_png_rgb(rgb))
    return out_path


def _gen_one_spec(stem_dir: Path, stem: str):
    try:
        generate_spectrogram_png(stem_dir / f"{stem}.wav", stem_dir / f"{stem}.spec.png")
    except Exception as exc:  # noqa: BLE001
        print(f"[spectrogram] Failed for {stem}: {exc}")


def run_job(job_id: str, src: Path, profile: str):
    job = jobs[job_id]

    def on_progress(frac, stage=None):
        job["progress"] = max(0, min(int(frac * 100), 99))
        if stage:
            job["stage"] = stage

    try:
        with run_slot:
            job.update(status="processing", stage="Separating")
            stem_dir = pipeline.separate(src, OUTPUTS / job_id, profile, on_progress)
            sr = sf.info(str(stem_dir / "vocals.wav")).samplerate
            job.update(stage="Generating spectrograms", progress=97)
            with ThreadPoolExecutor(max_workers=len(pipeline.STEMS)) as ex:
                list(ex.map(lambda s: _gen_one_spec(stem_dir, s), pipeline.STEMS))
            job.update(status="done", progress=100, stems=list(pipeline.STEMS),
                       dir=str(stem_dir), sample_rate=sr)
    except Exception as e:  # noqa: BLE001
        job.update(status="error", error=str(e))
    finally:
        src.unlink(missing_ok=True)


@app.get("/api/profiles")
def list_profiles():
    return [{"id": k, "label": v["label"], "default": k == pipeline.DEFAULT_PROFILE}
            for k, v in pipeline.PROFILES.items() if v.get("ui", True)]


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), profile: str = Form(pipeline.DEFAULT_PROFILE)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, f"Unsupported file type. Use one of: {', '.join(sorted(ALLOWED_EXT))}")
    if profile not in pipeline.PROFILES:
        raise HTTPException(400, "Unknown processing profile.")

    cleanup_old()
    job_id = uuid.uuid4().hex
    dest = UPLOADS / f"{job_id}{ext}"
    size = 0
    try:
        with dest.open("wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_MB * 1024 * 1024:
                    raise HTTPException(413, f"File is larger than {MAX_UPLOAD_MB} MB.")
                f.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise

    jobs[job_id] = {"status": "queued", "progress": 0, "stage": "Queued", "error": None,
                    "stems": [], "name": file.filename, "profile": profile, "sample_rate": None}
    threading.Thread(target=run_job, args=(job_id, dest, profile), daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/status/{job_id}")
def status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown job.")
    return {k: job.get(k) for k in ("status", "progress", "stage", "error", "stems", "name",
                                    "profile", "sample_rate")}


def _stem_path(job_id: str, stem: str) -> Path:
    job = jobs.get(job_id)
    if not job or job["status"] != "done" or stem not in job["stems"]:
        raise HTTPException(404, "Stem not found.")
    return Path(job["dir"]) / f"{stem}.wav"


@app.get("/api/stems/{job_id}/{stem}")
def get_stem(job_id: str, stem: str, fmt: str = "wav24"):
    """fmt=raw: the file exactly as separated (used for in-browser playback).
    fmt=wav24 (default): 24-bit WAV for download, compatible with every player and editor."""
    path = _stem_path(job_id, stem)
    if fmt == "raw":
        return FileResponse(path, media_type="audio/wav")
    out = path.with_name(f"{stem}.24bit.wav")
    if not out.exists():
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        write_pcm24(out, data, sr)
    return FileResponse(out, media_type="audio/wav", filename=f"{stem}.wav")


@app.get("/api/spectrogram/{job_id}/{stem}")
def get_spectrogram(job_id: str, stem: str):
    """Return the neon glowing spectrogram PNG for a stem, generating it if missing."""
    path = _stem_path(job_id, stem)
    spec = path.with_name(f"{stem}.spec.png")
    if not spec.exists():
        generate_spectrogram_png(path, spec)
    return FileResponse(spec, media_type="image/png", headers={"Cache-Control": "no-store"})


class MixItem(BaseModel):
    stem: str
    gain: float = 1.0


class MixRequest(BaseModel):
    job_id: str
    items: list[MixItem]


@app.post("/api/mix")
def mix(req: MixRequest):
    """Sum the chosen stems sample-for-sample at their native sample rate (no resampling),
    in 32-bit float, and save as 24-bit WAV."""
    if not req.items:
        raise HTTPException(400, "Choose at least one stem.")
    acc, sr = None, None
    for item in req.items:
        data, rate = sf.read(str(_stem_path(req.job_id, item.stem)), dtype="float32", always_2d=True)
        data = data * float(min(max(item.gain, 0.0), 2.0))
        if acc is None:
            acc, sr = data, rate
        else:
            n = min(len(acc), len(data))
            acc = acc[:n] + data[:n]
    out = OUTPUTS / req.job_id / f"mix_{uuid.uuid4().hex}.wav"
    gain_db = write_pcm24(out, acc, sr)
    name = "+".join(i.stem for i in req.items) + ".wav"
    return FileResponse(out, media_type="audio/wav", filename=name,
                        headers={"X-Gain-Applied-Db": f"{gain_db:.2f}"},
                        background=BackgroundTask(lambda: out.unlink(missing_ok=True)))


# Must come last so it doesn't shadow the /api routes.
app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")

if __name__ == "__main__":
    # 127.0.0.1 = reachable only from your own computer.
    uvicorn.run(app, host="127.0.0.1", port=8000)
