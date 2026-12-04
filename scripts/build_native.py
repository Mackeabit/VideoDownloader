"""Compile own modules in a fresh staging directory; never edit source in place."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--tools", required=True, type=Path, help="Approved Cython installation directory")
    args = parser.parse_args()
    output, tools = args.output.resolve(), args.tools.resolve()
    if not (tools / "Cython/__init__.py").is_file():
        raise RuntimeError("Cython build tools are missing; this script never installs packages")
    output.mkdir(parents=True, exist_ok=False)
    source = output / "source" / "video_downloader"
    source.mkdir(parents=True)
    files = sorted((ROOT / "src/video_downloader").glob("*.py"))
    for path in files:
        shutil.copyfile(path, source / path.name)
    driver = output / "source" / "compile.py"
    driver.write_text('''from pathlib import Path
from setuptools import Extension, setup
from Cython.Build import cythonize
from Cython.Compiler import Options
import Cython
assert Cython.__version__ == "3.3.0", "Unexpected Cython build-tool version"
Options.docstrings = False
extensions = [Extension("video_downloader." + p.stem, [p.as_posix()])
              for p in sorted(Path("video_downloader").glob("*.py"))]
setup(name="video-downloader-native", ext_modules=cythonize(
    extensions, build_dir="../generated", compiler_directives={
        "language_level": 3, "annotation_typing": False,
        "embedsignature": False, "emit_code_comments": False}))
''', encoding="utf-8")
    env = os.environ.copy()
    for key in list(env):
        if key.upper() in {"PYTHONHOME", "PYTHONPATH"}:
            env.pop(key)
    env["PYTHONPATH"] = str(tools)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with (output / "compile.log").open("w", encoding="utf-8") as log:
        process = subprocess.run([sys.executable, "-B", str(driver), "build_ext", "--build-lib", str(output / "modules"),
                                  "--build-temp", str(output / "objects")], cwd=driver.parent, env=env,
                                 stdout=log, stderr=subprocess.STDOUT)
    if process.returncode:
        raise RuntimeError("Native compilation failed; see " + str(output / "compile.log"))
    modules = sorted((output / "modules/video_downloader").glob("*.pyd"))
    if {p.name.split(".")[0] for p in modules} != {p.stem for p in files}:
        raise RuntimeError("Native module inventory does not match own source modules")
    receipt = {"python": sys.version.split()[0], "modules": [], "compiler": "MSVC", "cython": "3.3.0",
               "sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    for path in modules:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        receipt["modules"].append({"file": path.relative_to(output / "modules").as_posix(), "sha256": digest})
    (output / "native-receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps({"modules": len(modules), "output": str(output)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
