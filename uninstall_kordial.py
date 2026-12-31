"""Clean uninstaller for Kord-ial.

Removes %LOCALAPPDATA%\\Kord-ial\\ (including app/, .venv/, data/, requirements.sha256)
and any Desktop / Start Menu shortcuts named Kord-ial.lnk.
"""
import os
import shutil
from pathlib import Path

HOME_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Kord-ial"


def remove_shortcuts():
    candidates = [
        Path.home() / "Desktop" / "Kord-ial.lnk",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Kord-ial.lnk",
    ]
    removed = []
    for p in candidates:
        if p.exists():
            try:
                p.unlink()
                removed.append(str(p))
            except OSError as exc:
                print(f"[Kord-ial] Could not remove shortcut {p}: {exc}")
    return removed


def run_uninstall(confirm: bool = True) -> bool:
    print("=== Kord-ial Uninstaller ===")
    print(f"This will permanently delete: {HOME_DIR}")
    print("(Including installed app files, virtual environment, cached stems, and uploads.)")
    if confirm:
        ans = input("Continue? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("[Kord-ial] Uninstall cancelled.")
            return False

    if HOME_DIR.exists():
        try:
            shutil.rmtree(HOME_DIR)
            print(f"[Kord-ial] Removed {HOME_DIR}")
        except OSError as exc:
            print(f"[Kord-ial] Some files could not be removed (close Kord-ial first): {exc}")
            return False
    else:
        print(f"[Kord-ial] Directory not found (already removed): {HOME_DIR}")

    for sc in remove_shortcuts():
        print(f"[Kord-ial] Removed shortcut: {sc}")

    print("[Kord-ial] Uninstall complete. You can now delete Kord-ial.exe itself.")
    return True


if __name__ == "__main__":
    run_uninstall(confirm=True)
    input("Press Enter to exit...")
