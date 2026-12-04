"""Build a standalone HumanTyper.exe (needs: pip install pyinstaller pywebview)."""
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

from humantyper import __version__, logo

ROOT = Path(__file__).parent
BUILD = ROOT / "build"


def write_version_resource(path: Path) -> None:
    version = __version__
    parts = [int(part) for part in version.split(".")]
    parts = (parts + [0, 0, 0, 0])[:4]
    version_tuple = ", ".join(map(str, parts))
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({version_tuple}), prodvers=({version_tuple}), mask=0x3f,
    flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('CompanyName', 'Human Typer'),
    StringStruct('FileDescription', 'Human Typer'),
    StringStruct('FileVersion', '{version}'),
    StringStruct('InternalName', 'HumanTyper'),
    StringStruct('OriginalFilename', 'HumanTyper.exe'),
    StringStruct('ProductName', 'Human Typer'),
    StringStruct('ProductVersion', '{version}')
  ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)""", encoding="utf-8")


def verify_webview_bundle(executable: Path) -> None:
    archive = CArchiveReader(str(executable))
    modules = archive.open_embedded_archive("PYZ.pyz").toc
    files = {name.replace("\\", "/") for name in archive.toc}
    webview_arch = {"win-amd64": "x64", "win-arm64": "arm64", "win32": "x86"}[sysconfig.get_platform()]
    required_modules = {"webview", "webview.platforms.winforms", "webview.platforms.edgechromium", "clr"}
    required_files = {
        "webview/js/api.js",
        "webview/lib/Microsoft.Web.WebView2.Core.dll",
        "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
        "pythonnet/runtime/Python.Runtime.dll",
        f"webview/lib/runtimes/win-{webview_arch}/native/WebView2Loader.dll",
    }
    missing = (required_modules - modules.keys()) | (required_files - files)
    if missing:
        raise SystemExit(f"Build is missing pywebview components: {', '.join(sorted(missing))}")


def main() -> None:
    env = os.environ.copy()
    local_deps = ROOT / ".deps"
    if (local_deps / "webview" / "__init__.py").is_file():
        search_paths = [str(local_deps), env.get("PYTHONPATH", "")]
        env["PYTHONPATH"] = os.pathsep.join(filter(None, search_paths))
    try:
        subprocess.run([sys.executable, "-c", "import webview"], env=env, check=True)
    except subprocess.CalledProcessError:
        raise SystemExit("Install the build dependencies with python -m pip install -r requirements.txt.") from None

    BUILD.mkdir(exist_ok=True)
    ico = BUILD / "HumanTyper.ico"
    ico.write_bytes(logo.ico())
    version_file = BUILD / "HumanTyper.version.txt"
    write_version_resource(version_file)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "HumanTyper", "--icon", str(ico), "--version-file", str(version_file),
        "--add-data", f"{ROOT / 'humantyper' / 'web'};humantyper/web",
        "--collect-submodules", "webview",
        "--exclude-module", "tkinter",
        "--distpath", str(ROOT / "dist"), "--workpath", str(BUILD / "work"), "--specpath", str(BUILD),
        str(ROOT / "HumanTyper.pyw"),
    ], env=env, check=True)
    executable = ROOT / "dist" / "HumanTyper.exe"
    verify_webview_bundle(executable)
    release = ROOT / f"HumanTyper-{__version__}.exe"
    shutil.copy2(executable, release)
    try:
        shutil.copy2(executable, ROOT / "HumanTyper.exe")
    except PermissionError:
        print("HumanTyper.exe is in use or inaccessible.")
    print("Built", release)


if __name__ == "__main__":
    main()
