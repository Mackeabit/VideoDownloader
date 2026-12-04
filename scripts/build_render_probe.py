"""Build native/render_probe (WebView2 page analysis helper) with MSVC.

The Microsoft.Web.WebView2 SDK package is pinned by version and SHA-512. It is
taken from --sdk, the per-user build cache, or (with --download) nuget.org,
and only the two headers, the static loader library and its license files are
extracted. Nothing is installed; Visual Studio C++ tools must already exist.
The result goes to build/render-probe with a receipt that build.py checks.
"""
import argparse
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_runtime import build_cache_root  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "native/render_probe"
OUTPUT = ROOT / "build/render-probe"
SDK_VERSION = "1.0.4370.26"
SDK_SHA512 = "6y+vmgBDP/1YeSZiQt9JRSj3w5ffdiL/uu/SwIQ3hSgyvqcnRGunhOvwGGG5WOrDp150G6MP8JjRG8AtW5FZ5w=="
SDK_NAME = f"microsoft.web.webview2.{SDK_VERSION}.nupkg"
SDK_URL = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{SDK_VERSION}/{SDK_NAME}"
SDK_MEMBERS = {
    "build/native/include/WebView2.h": "include/WebView2.h",
    "build/native/include/WebView2EnvironmentOptions.h": "include/WebView2EnvironmentOptions.h",
    "build/native/x64/WebView2LoaderStatic.lib": "lib/WebView2LoaderStatic.lib",
    "LICENSE.txt": "LICENSE.txt",
    "NOTICE.txt": "NOTICE.txt",
}
LIBRARIES = ["WebView2LoaderStatic.lib", "user32.lib", "ole32.lib", "oleaut32.lib", "shell32.lib",
             "advapi32.lib", "shlwapi.lib", "version.lib"]


def sha512(path):
    with Path(path).open("rb") as stream:
        return base64.b64encode(hashlib.file_digest(stream, "sha512").digest()).decode()


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_hashes():
    return {path.name: sha256(path) for path in sorted(SOURCE.iterdir()) if path.is_file()}


def app_version():
    text = (ROOT / "src/video_downloader/__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', text, re.M)
    if not match:
        raise RuntimeError("Application version not found")
    return match.groups()


def find_sdk(explicit, download):
    candidates = [explicit] if explicit else []
    cache = build_cache_root() / "downloads" / SDK_NAME
    candidates += [cache, ROOT / "build/webview2-sdk-download" / SDK_NAME]
    for path in candidates:
        if path and Path(path).is_file():
            if sha512(path) != SDK_SHA512:
                raise RuntimeError(f"WebView2 SDK checksum mismatch: {path}")
            if Path(path) != cache and not cache.is_file():
                # Keep the verified package outside the clone for later builds.
                cache.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, cache.with_suffix(".partial"))
                cache.with_suffix(".partial").replace(cache)
            return Path(path)
    if not download:
        raise RuntimeError(f"WebView2 SDK {SDK_VERSION} not found; pass --sdk <{SDK_NAME}> or --download")
    cache.parent.mkdir(parents=True, exist_ok=True)
    partial = cache.with_suffix(".download")
    with urllib.request.urlopen(SDK_URL, timeout=120) as response, partial.open("wb") as out:
        shutil.copyfileobj(response, out)
    if sha512(partial) != SDK_SHA512:
        partial.unlink()
        raise RuntimeError("Downloaded WebView2 SDK checksum mismatch")
    partial.replace(cache)
    return cache


def extract_sdk(package, destination):
    with zipfile.ZipFile(package) as archive:
        for member, relative in SDK_MEMBERS.items():
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)


def msvc_environment():
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio/Installer/vswhere.exe"
    if not vswhere.is_file():
        raise RuntimeError("Visual Studio (vswhere.exe) not found; install the C++ desktop workload first")
    installation = subprocess.run([str(vswhere), "-latest", "-products", "*", "-requires",
                                   "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                                  capture_output=True, text=True, check=True).stdout.strip()
    vcvars = Path(installation) / "VC/Auxiliary/Build/vcvars64.bat"
    if not vcvars.is_file():
        raise RuntimeError("MSVC x64 tools (vcvars64.bat) not found")
    output = subprocess.run(f'cmd /d /s /c ""{vcvars}" >nul && set"', capture_output=True, text=True,
                            shell=False, check=True).stdout
    environment = {}
    for line in output.splitlines():
        name, separator, value = line.partition("=")
        if separator and name:
            environment[name] = value
    tool("cl.exe", environment)
    return environment


def tool(name, environment):
    # CreateProcess searches the parent's PATH, not the child's: resolve it here.
    path = shutil.which(name, path=environment.get("Path") or environment.get("PATH"))
    if not path:
        raise RuntimeError(f"{name} is not available after vcvars64.bat")
    return path


def run(command, environment, log, cwd):
    command = [tool(command[0], environment), *command[1:]]
    log.write("> " + subprocess.list2cmdline(command) + "\n")
    log.flush()
    result = subprocess.run(command, env=environment, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"{Path(command[0]).name} failed; see {log.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sdk", type=Path, help=f"Path to {SDK_NAME}")
    parser.add_argument("--download", action="store_true", help="Download the pinned SDK package from nuget.org")
    args = parser.parse_args()
    package = find_sdk(args.sdk, args.download)
    environment = msvc_environment()
    major, minor, patch = app_version()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="render-probe-", dir=OUTPUT.parent) as temporary:
        work = Path(temporary)
        sdk = work / "sdk"
        extract_sdk(package, sdk)
        for path in SOURCE.iterdir():
            shutil.copyfile(path, work / path.name)
        (work / "version.h").write_text(
            f"#define VD_VERSION_NUM {major},{minor},{patch},0\n#define VD_VERSION_STR \"{major}.{minor}.{patch}\"\n",
            encoding="ascii")
        with (work / "build.log").open("w", encoding="utf-8", errors="replace") as log:
            run(["rc.exe", "/nologo", "/fo", "render_probe.res", "render_probe.rc"], environment, log, work)
            run(["cl.exe", "/nologo", "/std:c++20", "/permissive-", "/W4", "/WX", "/O2", "/MT", "/EHsc", "/GS",
                 "/guard:cf", "/sdl", "/utf-8", "/DUNICODE", "/D_UNICODE", f"/I{sdk / 'include'}",
                 "render_probe.cpp", "/Ferender_probe.exe", "/link", "/SUBSYSTEM:WINDOWS", "/DYNAMICBASE",
                 "/NXCOMPAT", "/CETCOMPAT", "/guard:cf", "/OPT:REF", "/OPT:ICF", "/INCREMENTAL:NO", "/Brepro",
                 f"/LIBPATH:{sdk / 'lib'}", "render_probe.res", *LIBRARIES], environment, log, work)
        banner = subprocess.run([tool("cl.exe", environment)], env=environment, capture_output=True,
                                text=True, errors="replace").stderr.splitlines()
        staged = work / "out"
        staged.mkdir()
        shutil.copyfile(work / "render_probe.exe", staged / "render_probe.exe")
        shutil.copyfile(work / "build.log", staged / "build.log")
        (staged / "licenses").mkdir()
        shutil.copyfile(sdk / "LICENSE.txt", staged / "licenses/WebView2-SDK-LICENSE.txt")
        shutil.copyfile(sdk / "NOTICE.txt", staged / "licenses/WebView2-SDK-NOTICE.txt")
        receipt = {
            "built": datetime.now().isoformat(timespec="seconds"),
            "version": f"{major}.{minor}.{patch}",
            "sources": source_hashes(),
            "exe_sha256": sha256(staged / "render_probe.exe"),
            "sdk": {"package": "Microsoft.Web.WebView2", "version": SDK_VERSION, "sha512": SDK_SHA512, "url": SDK_URL},
            "compiler": banner[0] if banner else "MSVC",
        }
        (staged / "render-probe-receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        if OUTPUT.exists():
            shutil.rmtree(OUTPUT)
        staged.replace(OUTPUT)
    print(json.dumps(receipt, indent=2))
    return 0


def verify_receipt(root=ROOT):
    """Used by build.py: the helper must match the current sources and its receipt."""
    output = root / "build/render-probe"
    receipt_path = output / "render-probe-receipt.json"
    if not receipt_path.is_file():
        raise RuntimeError("render_probe.exe is not built; run scripts/build_render_probe.py")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    sources = {path.name: sha256(path) for path in sorted((root / "native/render_probe").iterdir()) if path.is_file()}
    if receipt["sources"] != sources:
        raise RuntimeError("render_probe.exe is stale; rebuild it with scripts/build_render_probe.py")
    if sha256(output / "render_probe.exe") != receipt["exe_sha256"]:
        raise RuntimeError("render_probe.exe does not match its build receipt")
    if receipt["version"] != ".".join(app_version()):
        raise RuntimeError("render_probe.exe carries another application version; rebuild it")
    return output, receipt


if __name__ == "__main__":
    raise SystemExit(main())
