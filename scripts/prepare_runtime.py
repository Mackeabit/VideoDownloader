"""Verify pinned tools, or restore them with --download / --import-from.

Every source is checked against the SHA-256 values in vendor/runtime-manifest.json
before vendor files change; a file with any other content is never used.

Sources, in order:
  1. a verified copy kept in the per-user build cache (outside the clone),
  2. a cached archive (--cache, local/runtime-cache, per-user build cache),
  3. --import-from: a previous release ZIP or any folder holding the same files,
  4. with --download: the manifest's source_url, then its mirror_urls.

Upstream CI builds (FFmpeg) are deleted after a while, so a pinned URL can stop
working. Verified tools are therefore remembered in the per-user build cache
(%LOCALAPPDATA%\\VideoDownloaderApp-build, or VD_BUILD_CACHE) whenever they pass.
Existing different executables are backed up under local/runtime-backups.
This does not install anything globally, modify PATH or run downloaded code.
"""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {"vendor/node/node.exe", "vendor/ffmpeg/ffmpeg.exe", "vendor/ffmpeg/ffprobe.exe"}
MAX_TOOL_BYTES = 350 * 1024 * 1024


class RuntimeSourceUnavailable(ValueError):
    pass


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build_cache_root():
    """Per-user cache shared by every clone on this computer."""
    configured = os.environ.get("VD_BUILD_CACHE")
    if configured:
        return Path(configured)
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VideoDownloaderApp-build"


def entries(root):
    records = json.loads((root / "vendor/runtime-manifest.json").read_text(encoding="utf-8"))["files"]
    if {item["path"] for item in records} != ALLOWED or len(records) != len(ALLOWED):
        raise ValueError("Runtime manifest must contain exactly the three reviewed tools")
    for item in records:
        member = PurePosixPath(item["archive_member"])
        if member.is_absolute() or ".." in member.parts or "\\" in item["archive_member"]:
            raise ValueError("Invalid archive member")
        if not (root / item["path"]).resolve().is_relative_to((root / "vendor").resolve()):
            raise ValueError("Runtime destination escapes vendor")
        for url in [item["source_url"], *item.get("mirror_urls", [])]:
            if not url.startswith("https://"):
                raise ValueError("Runtime source must use HTTPS")
    return records


def verify(root=ROOT):
    for item in entries(root):
        path = root / item["path"]
        if not path.is_file() or digest(path) != item["sha256"]:
            raise ValueError(f"Missing or changed {item['name']}; run scripts/prepare_runtime.py --download "
                             "or --import-from <previous release ZIP>")


def remember(root=ROOT, user_cache=None):
    """Keep verified tools by content hash so a new clone never depends on upstream URLs."""
    tools = (user_cache or build_cache_root()) / "runtime-tools"
    tools.mkdir(parents=True, exist_ok=True)
    kept = []
    for item in entries(root):
        source = root / item["path"]
        target = tools / (item["sha256"] + ".exe")
        if not source.is_file() or digest(source) != item["sha256"]:
            continue
        if not target.is_file() or digest(target) != item["sha256"]:
            partial = target.with_suffix(".partial")
            shutil.copyfile(source, partial)
            partial.replace(target)
        kept.append(item["name"])
    return tools, kept


def _copy_verified(source, target, expected):
    with source as stream, target.open("wb") as out:
        shutil.copyfileobj(stream, out)
    if digest(target) != expected:
        target.unlink()
        return False
    return True


def _from_imports(item, imports, stage):
    """Search release ZIPs and folders for a file whose content matches the manifest."""
    name = item["name"] + ".exe"
    for source in imports:
        source = Path(source)
        if source.is_dir():
            for path in source.rglob(name):
                if path.is_file() and path.stat().st_size <= MAX_TOOL_BYTES and digest(path) == item["sha256"]:
                    target = stage / name
                    if _copy_verified(path.open("rb"), target, item["sha256"]):
                        return target, f"import {path}"
        elif zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as archive:
                for info in archive.infolist():
                    if info.is_dir() or PurePosixPath(info.filename).name.lower() != name or info.file_size > MAX_TOOL_BYTES:
                        continue
                    target = stage / name
                    if _copy_verified(archive.open(info), target, item["sha256"]):
                        return target, f"import {source.name}:{info.filename}"
    return None, None


def _download(item, opener, destination):
    errors = []
    for url in [item["source_url"], *item.get("mirror_urls", [])]:
        partial = destination.with_suffix(".download")
        try:
            with opener(url, timeout=90) as response, partial.open("wb") as out:
                shutil.copyfileobj(response, out)
        except urllib.error.HTTPError as error:
            errors.append(f"{url} -> HTTP {error.code}")
            continue
        except (urllib.error.URLError, OSError) as error:
            errors.append(f"{url} -> {error}")
            continue
        finally:
            if partial.exists() and not partial.stat().st_size:
                partial.unlink()
        if digest(partial) != item["archive_sha256"]:
            partial.unlink()
            errors.append(f"{url} -> archive checksum mismatch")
            continue
        partial.replace(destination)
        return destination, errors
    return None, errors


def prepare(root=ROOT, cache=None, *, imports=(), download=True, user_cache=None, opener=None):
    records = entries(root)
    opener = opener or urllib.request.urlopen
    user_cache = user_cache or build_cache_root()
    archive_dirs = [path for path in (cache, root / "local/runtime-cache", user_cache / "runtime-archives") if path]
    tools_cache = user_cache / "runtime-tools"
    for directory in archive_dirs + [tools_cache]:
        directory.mkdir(parents=True, exist_ok=True)
    work = user_cache / "staging"
    work.mkdir(parents=True, exist_ok=True)
    # Stage every tool first: a failure for a later tool preserves all tools.
    with tempfile.TemporaryDirectory(prefix="runtime-", dir=work) as temporary:
        stage = Path(temporary)
        staged, missing, archives = [], [], {}
        for item in records:
            target = stage / (item["name"] + ".exe")
            current = root / item["path"]
            if current.is_file() and digest(current) == item["sha256"]:
                staged.append((current, current, "vendor"))
                continue
            remembered = tools_cache / (item["sha256"] + ".exe")
            if remembered.is_file() and _copy_verified(remembered.open("rb"), target, item["sha256"]):
                staged.append((target, current, "cache"))
                continue
            found, origin = _from_imports(item, imports, stage)
            if found:
                staged.append((found, current, origin))
                continue
            key = item["archive_sha256"]
            archive = archives.get(key)
            if archive is None:
                for directory in archive_dirs:
                    path = directory / (key + ".zip")
                    if path.is_file():
                        if digest(path) != key:
                            raise ValueError(f"Cached archive checksum mismatch: {path.name}")
                        archive = path
                        break
            errors = []
            if archive is None and download:
                archive, errors = _download(item, opener, user_cache / "runtime-archives" / (key + ".zip"))
            if archive is None:
                missing.append((item, errors))
                continue
            archives[key] = archive
            with zipfile.ZipFile(archive) as opened:
                info = opened.getinfo(item["archive_member"])
                if info.is_dir() or info.file_size > MAX_TOOL_BYTES:
                    raise ValueError("Unexpected runtime archive member")
                if not _copy_verified(opened.open(info), target, item["sha256"]):
                    raise ValueError(f"Executable checksum mismatch: {item['name']}")
            staged.append((target, current, "archive"))
        if missing:
            lines = []
            for item, errors in missing:
                lines.append(f"- {item['name']} (sha256 {item['sha256']})" + "".join(f"\n    {line}" for line in errors))
            raise RuntimeSourceUnavailable(
                "No verified source for:\n" + "\n".join(lines) +
                "\nPinned upstream builds can be deleted. Restore the exact files with "
                "--import-from <previous VideoDownloader release ZIP or folder>, or add a mirror_urls "
                "entry that serves the same archive (checked by SHA-256). Nothing was changed.")
        backup = root / "local/runtime-backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        for source, target, _ in staged:
            if source != target and target.exists():
                previous = backup / target.relative_to(root)
                previous.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, previous)
        for source, target, _ in staged:
            if source == target:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    verify(root)
    remember(root, user_cache)
    return {Path(target).name: origin for _, target, origin in staged}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--download", action="store_true", help="Allow downloads from the pinned URLs and mirrors")
    parser.add_argument("--import-from", action="append", type=Path, default=[], metavar="ZIP_OR_FOLDER",
                        help="Release ZIP or folder that contains the exact pinned executables (repeatable)")
    parser.add_argument("--cache", type=Path, help="Optional archive cache directory")
    args = parser.parse_args()
    if args.download or args.import_from:
        origins = prepare(cache=args.cache, imports=args.import_from, download=args.download)
        for name, origin in sorted(origins.items()):
            print(f"{name}: {origin}")
    else:
        verify()
        tools, kept = remember()
        print(f"Remembered verified copies of {', '.join(kept)} in {tools}")
    print("Pinned Node, FFmpeg and ffprobe checksums verified.")


if __name__ == "__main__":
    main()
