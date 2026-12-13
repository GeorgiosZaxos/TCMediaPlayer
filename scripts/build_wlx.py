"""Compile the native Total Commander WLX64/WLX bridge DLL and bundle a TC-installable zip."""

from __future__ import annotations

import argparse
import configparser
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from tc_media_player import build_tc_detect_string  # noqa: E402

NAME = "TCMediaPlayer"


def find_compiler(arch: str) -> tuple[str, Path] | None:
    """Locate MinGW `gcc.exe` or MSVC `cl.exe` on PATH."""
    gcc = shutil.which("x86_64-w64-mingw32-gcc" if arch == "x64" else "i686-w64-mingw32-gcc") or shutil.which("gcc")
    if gcc:
        return ("gcc", Path(gcc))
    cl = shutil.which("cl")
    return ("msvc", Path(cl)) if cl else None


def write_plugin_ini(ini_path: Path) -> None:
    """INI read by the C bridge: which pythonw.exe and main.py to launch, and the TC detect string."""
    py_exe = Path(sys.executable)
    if py_exe.with_name("pythonw.exe").exists():
        py_exe = py_exe.with_name("pythonw.exe")
    cp = configparser.ConfigParser()
    cp.optionxform = str  # keep key case
    cp[NAME] = {
        "PythonExe": str(py_exe),
        "ViewerScript": str(PROJECT_ROOT / "src" / "tc_media_player" / "main.py"),
        "DetectString": build_tc_detect_string(),
    }
    with ini_path.open("w", encoding="utf-8") as fh:
        cp.write(fh)


SETUP_CMD = r"""@echo off
rem One-time setup after TC installed the plugin: a private Python env next to the DLL.
cd /d "%~dp0"
where py >nul 2>&1 && (py -3.13 -m venv .venv || py -3 -m venv .venv) || python -m venv .venv
if not exist .venv\Scripts\pythonw.exe (echo Python 3.13+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt || (pause & exit /b 1)
echo TCMediaPlayer is ready. & pause
"""


def write_portable_zip(zip_path: Path, dll: Path, inf: Path) -> None:
    """TC auto-install zip that works on any PC: no absolute paths, so the bridge uses its defaults
    (<plugin dir>\\.venv\\Scripts\\pythonw.exe and <plugin dir>\\src\\tc_media_player\\main.py)."""
    deps = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(dll, arcname=dll.name)
        zf.write(inf, arcname="pluginst.inf")
        zf.writestr("tc_media_player.ini", f"[{NAME}]\r\nDetectString = {build_tc_detect_string()}\r\n")
        zf.writestr("requirements.txt", "\n".join(deps) + "\n")
        zf.writestr("setup.cmd", SETUP_CMD.replace("\n", "\r\n"))
        for py in sorted((PROJECT_ROOT / "src" / "tc_media_player").glob("*.py")):
            zf.write(py, arcname=f"src/tc_media_player/{py.name}")


def build_plugin(arch: str = "x64", package_zip: bool = True) -> Path:
    dist_dir = PROJECT_ROOT / "dist" / NAME
    dist_dir.mkdir(parents=True, exist_ok=True)
    ext = ".wlx64" if arch == "x64" else ".wlx"
    out_dll = dist_dir / f"{NAME}{ext}"
    c_src = PROJECT_ROOT / "native_bridge" / "tc_media_wlx.c"
    def_file = PROJECT_ROOT / "native_bridge" / "tc_media_wlx.def"

    compiler = find_compiler(arch)
    if compiler is None:
        raise RuntimeError(
            "No C compiler found on PATH. Run from a 'x64 Native Tools Command Prompt for VS' "
            "(cl.exe) or add MinGW-w64 (gcc.exe) to PATH."
        )
    kind, exe = compiler
    if kind == "gcc":
        cmd = [str(exe), "-shared", "-O2", "-std=c17", "-municode", str(c_src), str(def_file),
               "-o", str(out_dll), "-luser32", "-lshell32"]
    else:
        obj_dir = PROJECT_ROOT / "build"
        obj_dir.mkdir(exist_ok=True)
        cmd = [str(exe), "/nologo", "/O2", "/LD", str(c_src), f"/Fo:{obj_dir}\\", f"/Fe:{out_dll}",
               "/link", f"/DEF:{def_file}", f"/IMPLIB:{obj_dir / (NAME + '.lib')}", "user32.lib", "shell32.lib"]
    print(f"[build_wlx] Compiling {out_dll.name} with {kind} ({exe})")
    subprocess.run(cmd, cwd=PROJECT_ROOT, check=True)

    write_plugin_ini(dist_dir / "tc_media_player.ini")
    inf = (PROJECT_ROOT / "native_bridge" / "pluginst.inf").read_text(encoding="utf-8")
    (dist_dir / "pluginst.inf").write_text(inf.replace(f"file={NAME}.wlx64", f"file={NAME}{ext}"), encoding="utf-8")

    if not package_zip:
        return out_dll
    zip_path = PROJECT_ROOT / "dist" / f"{NAME}_{arch}_TC_Plugin.zip"
    write_portable_zip(zip_path, out_dll, dist_dir / "pluginst.inf")
    print(f"[build_wlx] Packaged Total Commander auto-install archive: {zip_path}")
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the Total Commander WLX64/WLX plugin DLL")
    parser.add_argument("--arch", choices=("x64", "x86"), default="x64")
    parser.add_argument("--package", action="store_true", help="Create the TC auto-install zip")
    args = parser.parse_args()
    build_plugin(arch=args.arch, package_zip=args.package)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
