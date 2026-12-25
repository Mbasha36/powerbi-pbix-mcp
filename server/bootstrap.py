"""Fast self-bootstrapping launcher for the Claude Desktop .mcpb Extension Bundle.

Uses ONLY Python standard library so Claude Desktop can launch it cleanly on any machine:
1. Reuses %LOCALAPPDATA%\\powerbi-pbix-mcp\\.venv immediately (<0.2s) if dependencies are already present
2. Only runs one-time venv + pip install if dependencies are missing
3. Prepends this bundle's `src/` to PYTHONPATH so bundle upgrades take effect instantly without slow pip reinstalls
4. On Windows, auto-downloads Microsoft TOM & ADOMD.NET DLLs into %LOCALAPPDATA%\\powerbi-pbix-mcp\\lib if missing
5. Launches `python -m powerbi_pbix_mcp` over stdio seamlessly.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

BUNDLE_VERSION = "1.0.3"
BUNDLE_DIR = Path(__file__).resolve().parents[1]

NUGET_PACKAGES = (
    ("Microsoft.AnalysisServices.retail.amd64", "19.84.1"),
    ("Microsoft.AnalysisServices.AdomdClient.retail.amd64", "19.84.1"),
)

REQUIRED_MODULES = ("mcp", "pydantic", "matplotlib", "PIL")


def _log(msg: str) -> None:
    print(f"[powerbi-pbix-mcp] {msg}", file=sys.stderr, flush=True)


def _runtime_home() -> Path:
    if platform.system().lower() == "windows":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    home = base / "powerbi-pbix-mcp"
    home.mkdir(parents=True, exist_ok=True)
    return home


def _venv_python(venv_dir: Path) -> Path:
    if platform.system().lower() == "windows":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _deps_ready(py_exe: Path) -> bool:
    if not py_exe.exists():
        return False
    check_code = "; ".join(f"import {m}" for m in REQUIRED_MODULES)
    proc = subprocess.run(
        [str(py_exe), "-c", check_code],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def _ensure_venv(home: Path) -> Path:
    venv_dir = home / ".venv"
    py_exe = _venv_python(venv_dir)
    marker = venv_dir / ".installed_version"

    if _deps_ready(py_exe):
        # Fast path (<0.2s): venv already has all dependencies; PYTHONPATH loads latest bundle src/
        return py_exe

    if not py_exe.exists():
        _log("First run: creating dedicated Python virtual environment...")
        subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            check=True,
            stdout=sys.stderr,
            stderr=sys.stderr,
        )

    _log(f"Installing powerbi-pbix-mcp v{BUNDLE_VERSION} dependencies (one-time setup)...")
    subprocess.run(
        [
            str(py_exe),
            "-m",
            "pip",
            "install",
            "--quiet",
            "--disable-pip-version-check",
            "--no-warn-script-location",
            str(BUNDLE_DIR),
        ],
        check=True,
        stdout=sys.stderr,
        stderr=sys.stderr,
    )
    marker.write_text(BUNDLE_VERSION, encoding="utf-8")
    _log("Python environment ready.")
    return py_exe


def _ensure_windows_tom_dlls(home: Path) -> Path:
    lib_dir = home / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    if platform.system().lower() != "windows":
        return lib_dir

    for pkg_id, version in NUGET_PACKAGES:
        pkg_dir = lib_dir / pkg_id
        if pkg_dir.exists() and any(pkg_dir.rglob("*.dll")):
            continue
        url = f"https://www.nuget.org/api/v2/package/{pkg_id}/{version}"
        zip_path = lib_dir / f"{pkg_id}.nupkg.zip"
        try:
            _log(f"Downloading Microsoft library {pkg_id} {version}...")
            urllib.request.urlretrieve(url, zip_path)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(pkg_dir)
        except Exception as exc:
            _log(f"Warning: could not auto-download {pkg_id} ({exc}); will fall back to Power BI Desktop DLLs.")
        finally:
            if zip_path.exists():
                zip_path.unlink(missing_ok=True)
    return lib_dir


def main() -> int:
    home = _runtime_home()
    py_exe = _ensure_venv(home)
    lib_dir = _ensure_windows_tom_dlls(home)

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PBI_MCP_LIB_DIR"] = str(lib_dir)

    # Always prefer this bundle's own src/ & scripts/ so upgrades take effect immediately
    bundle_src = BUNDLE_DIR / "src"
    if bundle_src.exists():
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{bundle_src}{os.pathsep}{existing_pp}" if existing_pp else str(bundle_src)
        )

    bridge_ps1 = BUNDLE_DIR / "scripts" / "pbi_tom_bridge.ps1"
    if bridge_ps1.exists():
        env["PBI_MCP_BRIDGE_SCRIPT"] = str(bridge_ps1)

    proc = subprocess.run([str(py_exe), "-m", "powerbi_pbix_mcp"], env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
