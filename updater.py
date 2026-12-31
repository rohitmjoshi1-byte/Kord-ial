"""Lightweight over-the-air (OTA) updater for Kord-ial.

Checks GitHub for a newer version.json with a short timeout so offline launches
stay instant. Downloads only the small source zip, locates the folder containing
app.py (even if nested one level deep), verifies required files exist, and leaves
.venv/ and data/ untouched.
"""
import hashlib
import io
import json
import shutil
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

TIMEOUT_SEC = 4
EXCLUDE_TOP = {".venv", "venv", "data", "separated", "__pycache__", ".git", "dist", "build"}
REQUIRED_FILES = ("app.py", "requirements.txt")


def sha256_file(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_ver(v: str) -> tuple[int, ...]:
    parts = []
    for chunk in str(v).strip().lstrip("v").split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def load_local_version(app_dir: Path) -> dict:
    vf = app_dir / "version.json"
    if vf.exists():
        try:
            return json.loads(vf.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"version": "0.0.0", "repo": "YOUR_GITHUB_USERNAME/kord-ial", "branch": "main"}


def fetch_remote_version(repo: str, branch: str = "main") -> dict | None:
    if not repo or "YOUR_GITHUB_USERNAME" in repo:
        return None
    url = f"https://raw.githubusercontent.com/{repo}/{branch}/version.json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Kord-ial-Updater"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def check_for_update(app_dir: Path, repo: str | None = None, branch: str = "main") -> dict:
    local = load_local_version(app_dir)
    repo = repo or local.get("repo", "")
    branch = local.get("branch", branch)
    remote = fetch_remote_version(repo, branch)
    if not remote:
        return {"update_available": False, "offline": True, "local": local.get("version")}
    is_newer = _parse_ver(remote.get("version", "0.0.0")) > _parse_ver(local.get("version", "0.0.0"))
    return {
        "update_available": is_newer,
        "offline": False,
        "local": local.get("version"),
        "remote": remote.get("version"),
        "notes": remote.get("notes", ""),
        "repo": repo,
        "branch": branch,
    }


def _find_app_root(extracted_root: Path) -> Path | None:
    """Locate the directory containing app.py (root or up to 2 levels nested)."""
    if (extracted_root / "app.py").exists():
        return extracted_root
    for match in sorted(extracted_root.rglob("app.py")):
        if len(match.relative_to(extracted_root).parts) <= 3:
            return match.parent
    return None


def apply_update(app_dir: Path, repo: str, branch: str = "main") -> bool:
    zip_url = f"https://github.com/{repo}/archive/refs/heads/{branch}.zip"
    try:
        req = urllib.request.Request(zip_url, headers={"User-Agent": "Kord-ial-Updater"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            blob = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"[Kord-ial] Update download failed: {exc}")
        return False

    tmp_dir = app_dir.parent / "_kordial_update_tmp"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            zf.extractall(tmp_dir)
        roots = [p for p in tmp_dir.iterdir() if p.is_dir()]
        if not roots:
            print("[Kord-ial] Downloaded archive was empty.")
            return False

        src_root = _find_app_root(roots[0])
        if src_root is None:
            found = [p.name for p in sorted(roots[0].iterdir())]
            print(f"[Kord-ial] ERROR: 'app.py' was not found in GitHub repo '{repo}' ({branch}).")
            print(f"[Kord-ial] Top-level files found in repo: {found}")
            print("[Kord-ial] Make sure app.py, pipeline.py, refine.py, requirements.txt, and static/ are pushed to the repo root.")
            return False

        app_dir.mkdir(parents=True, exist_ok=True)
        for item in src_root.iterdir():
            if item.name in EXCLUDE_TOP:
                continue
            dest = app_dir / item.name
            if item.is_dir():
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.copytree(item, dest)
            else:
                shutil.copy2(item, dest)

        missing = [f for f in REQUIRED_FILES if not (app_dir / f).exists()]
        if missing:
            print(f"[Kord-ial] WARNING: Downloaded repo is missing required file(s): {', '.join(missing)}")
            return False
        return True
    except Exception as exc:
        print(f"[Kord-ial] Update apply failed: {exc}")
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
