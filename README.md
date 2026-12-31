# Kord-ial

Local 6-stem audio separator powered by Demucs (`htdemucs_6s`) with a minimalist retro cassette interface, palette-matched spectrograms (`#E4EEEA`, `#A9CDB8`, `#3E8E7E`, `#123B36`), automatic GPU/CPU detection, bleed-reduction profiles (`Faster(Baseline)`, `Better(Recommended)`, `Wilder(Experimental)`), over-the-air (OTA) updates, and a clean uninstaller.

## Required GitHub Repository Structure

Make sure **all** of these files sit in the **root** of your GitHub repo (`main` branch). If `app.py` or `requirements.txt` is missing (for example, if only the installer kit was pushed), `Kord-ial.exe` will stop with a missing-file error.

```text
kord-ial/
├── app.py                  # FastAPI backend + spectrogram generator
├── pipeline.py             # Demucs runner (GPU/CPU auto-detect + profiles)
├── refine.py               # In-memory STFT bleed cleanup (HPSS + soft-masking)
├── requirements.txt        # Python dependencies
├── version.json            # App version & repo pointer for OTA updates
├── kordial_launcher.py     # Single-exe bootstrapper
├── updater.py              # GitHub OTA updater
├── uninstall_kordial.py    # Clean uninstaller
├── Uninstall Kord-ial.bat  # Double-click uninstaller wrapper
├── build_exe.bat           # Builds dist\Kord-ial.exe via PyInstaller
├── rename_to_kordial.ps1   # One-time rename helper
├── .gitignore              # Excludes .venv, data, separated, dist, build
├── README.md
└── static/
    └── index.html          # Cassette + spectrogram front-end
```

## 1. Upload to GitHub (First Release)

1. Copy all files from `kordial-installer-kit.zip` into your local project folder alongside `app.py`, `pipeline.py`, `refine.py`, `requirements.txt`, and `static\index.html`.
2. (One-time) Rename `"Stem Splitter"` references to `"Kord-ial"`:
   ```powershell
   .\rename_to_kordial.ps1
   ```
3. Create a public GitHub repository named `kord-ial`.
4. Replace `YOUR_GITHUB_USERNAME/kord-ial` inside both `version.json` and `kordial_launcher.py` with your real `username/kord-ial`.
5. Build the single executable:
   - Double-click `build_exe.bat` (creates `dist\Kord-ial.exe`).
6. Push all project files (including `app.py`, `requirements.txt`, and `static\`) to GitHub:
   ```powershell
   git init
   git add .
   git commit -m "Initial Kord-ial v1.0.0 release"
   git branch -M main
   git remote add origin https://github.com/YOUR_GITHUB_USERNAME/kord-ial.git
   git push -u origin main
   ```
7. On GitHub, verify `app.py`, `requirements.txt`, `version.json`, and `static/index.html` are visible at the top level of your repo.
8. Go to **GitHub → Releases → Draft a new release**, tag `v1.0.0`, attach `dist\Kord-ial.exe` (and optionally `Uninstall Kord-ial.bat`), and click **Publish release**.

## 2. Install & Run (End Users)

1. Download `Kord-ial.exe` from the GitHub Releases page.
2. Double-click `Kord-ial.exe`.
   - On first run it checks for **Python 3.10+** and **`ffmpeg`** (offering automatic `winget` installation if missing on Windows).
   - It downloads the app files into `%LOCALAPPDATA%\Kord-ial\app\`, creates a persistent virtual environment at `%LOCALAPPDATA%\Kord-ial\.venv\`, installs `requirements.txt`, starts the server, and opens `http://127.0.0.1:8000` in your default browser.
3. Close the launcher console window to stop the server.

## 3. Publish Updates (No Dependency Reinstall for Users)

- **Code-only update:**
  1. Edit `app.py`, `pipeline.py`, `refine.py`, or `static\index.html`.
  2. Bump `"version"` in `version.json` (e.g., `"1.0.0"` → `"1.0.1"`).
  3. Commit and push:
     ```powershell
     git add .
     git commit -m "Release v1.0.1"
     git push
     ```
  Users receive the update automatically on next launch. Because `.venv\` and `requirements.sha256` are untouched, PyTorch and Demucs are **not** reinstalled.

- **Dependency update:**
  Edit `requirements.txt` and bump `"version"` in `version.json`. On next launch, the launcher detects the new SHA-256 hash and runs an incremental `pip install -r requirements.txt` only for changed/new packages.

## 4. Uninstall

Either:
- Double-click `Uninstall Kord-ial.bat`, **or**
- Run from Command Prompt / PowerShell:
  ```powershell
  Kord-ial.exe --uninstall
  ```
This deletes `%LOCALAPPDATA%\Kord-ial\` (app files, `.venv`, uploads, cached stems) and any `Kord-ial.lnk` Desktop/Start Menu shortcut. Afterward, delete `Kord-ial.exe`.

## 5. Troubleshooting

- **`can't open file ... app\app.py`**:
  `app.py` was missing from the GitHub repository root when `Kord-ial.exe` downloaded the zip. Push `app.py`, `pipeline.py`, `refine.py`, `requirements.txt`, and `static/` to the repo root, delete `%LOCALAPPDATA%\Kord-ial\app`, and relaunch `Kord-ial.exe`.
- **`ffmpeg not found`**:
  WAV/FLAC still work; install `ffmpeg` via `winget install Gyan.FFmpeg` for MP3/M4A/AAC support and the `Wilder(Experimental)` consistency step.
