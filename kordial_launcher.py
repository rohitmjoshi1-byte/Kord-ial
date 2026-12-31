"""Kord-ial single-executable bootstrapper with pre-flight checks, OTA updates, and uninstaller.

Build into a single ~10-15 MB executable with PyInstaller:
    pyinstaller --onefile --clean --name "Kord-ial" --hidden-import updater --hidden-import uninstall_kordial kordial_launcher.py

Flags:
    Kord-ial.exe             Launch Kord-ial (checks deps, updates OTA, starts server + browser)
    Kord-ial.exe --uninstall Cleanly remove %LOCALAPPDATA%\\Kord-ial\\ and shortcuts
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

import uninstall_kordial
import updater

GITHUB_REPO = "rohitmjoshi1-byte/Kord-ial"
GITHUB_BRANCH = "main"
APP_URL = "http://127.0.0.1:8000"

HOME_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Kord-ial"
APP_DIR = HOME_DIR / "app"
VENV_DIR = HOME_DIR / ".venv"
REQ_HASH_FILE = HOME_DIR / "requirements.sha256"

REQUIRED_IMPORTS = ["fastapi", "uvicorn", "numpy", "scipy", "soundfile", "torch", "demucs"]


def venv_python() -> Path:
    return VENV_DIR / "Scripts" / "python.exe" if os.name == "nt" else VENV_DIR / "bin" / "python"


def find_system_python() -> str | None:
    for cmd in ("python", "python3", "py"):
        path = shutil.which(cmd)
        if not path:
            continue
        try:
            ver = subprocess.check_output(
                [path, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            major, minor = (int(x) for x in ver.split(".")[:2])
            if (major, minor) >= (3, 10):
                return path
        except Exception:
            continue
    return None


def try_winget_install(package_id: str, label: str) -> bool:
    if os.name != "nt" or not shutil.which("winget"):
        return False
    ans = input(f"[Kord-ial] {label} is missing. Install automatically with winget? [Y/n]: ").strip().lower()
    if ans in ("n", "no"):
        return False
    try:
        subprocess.check_call([
            "winget", "install", "--id", package_id, "-e",
            "--accept-package-agreements", "--accept-source-agreements",
        ])
        return True
    except subprocess.CalledProcessError as exc:
        print(f"[Kord-ial] winget install failed for {label}: {exc}")
        return False


def preflight_system_tools() -> str:
    sys_py = find_system_python()
    if not sys_py:
        print("[Kord-ial] Python 3.10+ not found.")
        if try_winget_install("Python.Python.3.11", "Python 3.11"):
            sys_py = find_system_python()
        if not sys_py:
            print("[Kord-ial] Please install Python 3.10+ (check 'Add Python to PATH'), then re-run Kord-ial.")
            webbrowser.open("https://www.python.org/downloads/")
            input("Press Enter to exit...")
            sys.exit(1)

    if not shutil.which("ffmpeg"):
        print("[Kord-ial] Warning: ffmpeg not found on PATH (needed for MP3/M4A/AAC & Wilder consistency mode).")
        if try_winget_install("Gyan.FFmpeg", "ffmpeg"):
            print("[Kord-ial] ffmpeg installed. (If still undetected, restart Kord-ial once PATH refreshes.)")
        else:
            print("[Kord-ial] Continuing without ffmpeg — WAV/FLAC will still work.")
    else:
        print("[Kord-ial] Pre-flight OK: Python & ffmpeg detected.")

    return sys_py


def seed_initial_app():
    if (APP_DIR / "app.py").exists() and (APP_DIR / "requirements.txt").exists():
        return
    print("[Kord-ial] First run or incomplete install: downloading Kord-ial source from GitHub...")
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    if not updater.apply_update(APP_DIR, GITHUB_REPO, GITHUB_BRANCH):
        if APP_DIR.exists():
            print(f"[Kord-ial] Current contents of {APP_DIR}: {[p.name for p in sorted(APP_DIR.iterdir())]}")
        print("[Kord-ial] Fix: Push app.py, pipeline.py, refine.py, requirements.txt, and static/ to GitHub, then re-run Kord-ial.")
        input("Press Enter to exit...")
        sys.exit(1)


def run_ota_check():
    info = updater.check_for_update(APP_DIR, GITHUB_REPO, GITHUB_BRANCH)
    if info.get("offline"):
        print("[Kord-ial] Offline mode — skipping update check.")
        return
    if info.get("update_available"):
        print(f"[Kord-ial] Update found: {info['local']} -> {info['remote']}. Installing...")
        if updater.apply_update(APP_DIR, info["repo"], info["branch"]):
            print(f"[Kord-ial] Updated to {info['remote']}!")
        else:
            print("[Kord-ial] Update failed; continuing with installed version.")
    else:
        print(f"[Kord-ial] Up to date (v{info.get('local')}).")


def missing_python_packages(py: Path) -> list[str]:
    check_code = (
        "import importlib.util, json; "
        f"pkgs = {REQUIRED_IMPORTS!r}; "
        "print(json.dumps([p for p in pkgs if importlib.util.find_spec(p) is None]))"
    )
    try:
        out = subprocess.check_output([str(py), "-c", check_code], text=True).strip()
        return json.loads(out)
    except Exception:
        return list(REQUIRED_IMPORTS)


def ensure_venv_and_deps(sys_py: str):
    py = venv_python()
    if not py.exists():
        print("[Kord-ial] Creating persistent virtual environment...")
        subprocess.check_call([sys_py, "-m", "venv", str(VENV_DIR)])

    req_file = APP_DIR / "requirements.txt"
    if not req_file.exists():
        print(f"[Kord-ial] ERROR: Missing {req_file}. Cannot install dependencies.")
        input("Press Enter to exit...")
        sys.exit(1)

    new_hash = updater.sha256_file(req_file)
    old_hash = REQ_HASH_FILE.read_text(encoding="utf-8").strip() if REQ_HASH_FILE.exists() else ""
    missing = missing_python_packages(py)

    if missing or (new_hash and new_hash != old_hash):
        if missing:
            print(f"[Kord-ial] Missing Python packages detected: {', '.join(missing)}")
        else:
            print("[Kord-ial] requirements.txt changed — updating dependencies...")
        subprocess.check_call([str(py), "-m", "pip", "install", "--upgrade", "pip"])
        subprocess.check_call([str(py), "-m", "pip", "install", "-r", str(req_file)])
        if new_hash:
            REQ_HASH_FILE.write_text(new_hash, encoding="utf-8")
    else:
        print("[Kord-ial] All dependencies verified — skipping pip install.")


def wait_and_open_browser(timeout: float = 25.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(APP_URL, timeout=1.5):
                webbrowser.open(APP_URL)
                return
        except Exception:
            time.sleep(0.4)
    webbrowser.open(APP_URL)


def main():
    if "--uninstall" in sys.argv:
        uninstall_kordial.run_uninstall(confirm=True)
        input("Press Enter to exit...")
        return

    print("=== Kord-ial Launcher ===")
    sys_py = preflight_system_tools()
    seed_initial_app()
    run_ota_check()
    ensure_venv_and_deps(sys_py)

    app_py = APP_DIR / "app.py"
    if not app_py.exists():
        print(f"[Kord-ial] ERROR: {app_py} is missing. Check your GitHub repository layout.")
        input("Press Enter to exit...")
        sys.exit(1)

    print(f"[Kord-ial] Starting server at {APP_URL} ...")
    proc = subprocess.Popen([str(venv_python()), str(app_py)], cwd=str(APP_DIR))
    wait_and_open_browser()
    print("[Kord-ial] Running. Close this window to stop Kord-ial.")
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()


if __name__ == "__main__":
    main()
