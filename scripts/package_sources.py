"""Package verified third-party sources; own source export is explicit opt-in.

No downloads, installs or uploads. Keep generated source parts with the binary.
"""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_FILES = ('README.md', 'LICENSE', '.gitignore', 'run.ps1', 'requirements-dev.txt',
                'requirements-lock.txt', 'packaging/VideoDownloader.spec',
                'docs/BUILDING.md', 'docs/USER_GUIDE.md', 'docs/PRIVACY.md', 'docs/SITES.md',
                'docs/SUPPORT.md', 'requirements-build-native.txt',
                'docs/LICENSING.md', 'docs/THIRD_PARTY_NOTICES.md', 'docs/PUBLIC_RELEASE.md',
                'vendor/README.md', 'vendor/runtime-manifest.json', 'vendor/source-manifest.json',
                'vendor/FFMPEG_SOURCE.md', 'docs/images/app.png', '.gitattributes',
                '.github/ISSUE_TEMPLATE/config.yml', '.github/ISSUE_TEMPLATE/download-problem.yml',
                'assets/app.svg', 'assets/app.ico', 'assets/app.png')
MAX_PART_BYTES = 1800 * 1024 * 1024


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def public_files(root=ROOT):
    paths = [root / name for name in PUBLIC_FILES]
    for directory, pattern in (('src', '*.py'), ('tests', '*.py'), ('scripts', '*.py'), ('native', '*'),
                               ('vendor/licenses', '*'), ('assets/fonts', '*')):
        paths += [p for p in (root / directory).rglob(pattern) if p.is_file()
                  and '__pycache__' not in p.parts and p.name != 'Node-v22.15.0-LICENSE.txt'
                  and p.suffix.lower() not in {'.p12', '.crt', '.a'}]
    for path in paths:
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f'Missing or unsafe public source: {path.relative_to(root)}')
    return sorted(set(paths))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True, help='Directory containing source-manifest archive files')
    parser.add_argument('--output', type=Path, help='New empty output directory')
    parser.add_argument('--include-application-source', action='store_true',
                        help='Also write the application source ZIP (GPL-3.0-or-later) for the release')
    args = parser.parse_args()
    manifest = json.loads((ROOT / 'vendor/source-manifest.json').read_text(encoding='utf-8-sig'))
    version = manifest['application_version']
    cache = args.cache.resolve()
    files = []
    for entry in manifest['archives']:
        path = (cache / entry['file']).resolve()
        if not path.is_relative_to(cache) or not path.is_file() or digest(path) != entry['sha256']:
            raise ValueError(f'Missing, unsafe or changed corresponding source: {entry["file"]}')
        files.append((path, entry['file']))
    output = args.output or ROOT / 'dist' / ('sources-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
    output.mkdir(parents=True, exist_ok=False)
    app = output / f'VideoDownloader-{version}-source.zip'
    inventory = []
    if args.include_application_source:
        with zipfile.ZipFile(app, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for path in public_files():
                name = path.relative_to(ROOT).as_posix()
                archive.write(path, f'VideoDownloader-{version}/{name}')
                inventory.append({'file': name, 'sha256': digest(path)})
    parts, current, total = [], [], 0
    for path, name in files:
        if path.stat().st_size > MAX_PART_BYTES:
            raise ValueError(f'A source archive exceeds the part limit: {name}')
        if current and total + path.stat().st_size > MAX_PART_BYTES:
            parts.append(current)
            current, total = [], 0
        current.append((path, name))
        total += path.stat().st_size
    if current:
        parts.append(current)
    for index, part in enumerate(parts, 1):
        archive_path = output / f'VideoDownloader-{version}-third-party-sources-{index:02d}.zip'
        # Most inputs are already compressed; preserve original bytes.
        with zipfile.ZipFile(archive_path, 'x', zipfile.ZIP_STORED) as archive:
            for path, name in part:
                archive.write(path, 'sources/' + name)
            for name in ('vendor/source-manifest.json', 'vendor/FFMPEG_SOURCE.md', 'docs/LICENSING.md'):
                archive.write(ROOT / name, Path(name).name)
    checksums = []
    for path in sorted(output.glob('*.zip')):
        checksums.append(f'{digest(path)}  {path.name}')
    (output / 'SHA256SUMS-sources.txt').write_text('\n'.join(checksums) + '\n', encoding='utf-8')
    if args.include_application_source:
        (output / 'application-source-inventory.json').write_text(json.dumps(inventory, indent=2) + '\n', encoding='utf-8')
    (output / 'source-file-inventory.json').write_text(json.dumps(manifest['archives'], indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(output), 'app_files': len(inventory), 'third_party_archives': len(files),
                      'parts': len(parts), 'source_status': manifest['status']}, indent=2))


if __name__ == '__main__':
    main()
