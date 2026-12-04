"""Build a fresh portable release without installs or global environment changes."""
import argparse
from datetime import datetime
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import zipfile

from build_render_probe import verify_receipt as verify_render_probe
from prepare_runtime import verify

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native', type=Path, required=True, help='Verified native build directory')
    args = parser.parse_args()
    native = args.native.resolve()
    native_receipt = json.loads((native / 'native-receipt.json').read_text(encoding='utf-8'))
    sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / 'src/video_downloader').glob('*.py')}
    if native_receipt['sources'] != sources or native_receipt['python'] != platform.python_version():
        raise RuntimeError('Native modules are stale or use a different Python version; rebuild them first')
    source_manifest = json.loads((ROOT / 'vendor/source-manifest.json').read_text(encoding='utf-8'))
    expected_python = source_manifest['python_binary_version']
    if platform.python_version() != expected_python:
        raise RuntimeError(f'Python {expected_python} is required to match the release sources; got {platform.python_version()}')
    verify(ROOT)
    render_probe, render_receipt = verify_render_probe(ROOT)
    font_root = ROOT / 'assets/fonts/pretendard'
    font_manifest = json.loads((font_root / 'manifest.json').read_text(encoding='utf-8'))
    for entry in font_manifest['files']:
        font_file = (font_root / entry['file']).resolve()
        if not font_file.is_relative_to(font_root.resolve()):
            raise RuntimeError('Unsafe font manifest path')
        with font_file.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
                raise RuntimeError('Bundled font provenance mismatch: ' + entry['file'] +
                                   ' (line endings converted by Git? .gitattributes keeps assets/fonts binary; '
                                   're-check out with: git rm -r --cached -q assets/fonts vendor && '
                                   'git checkout -- assets/fonts vendor)')
    sys.path.insert(0, str(ROOT / 'src'))
    from video_downloader import __version__
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    work = ROOT / 'build' / stamp
    distribution = ROOT / 'dist' / stamp
    notices = work / 'notices'
    notices.mkdir(parents=True)
    inventory = []
    for line in (ROOT / 'requirements-lock.txt').read_text().splitlines():
        if '==' not in line:
            continue
        name, expected = line.split('==')
        package = metadata.distribution(name)
        if package.version != expected:
            raise RuntimeError(f'Pinned version mismatch: {name}')
        copied = []
        for entry in package.files or []:
            if '.dist-info/' in str(entry).replace('\\', '/') and any(word in entry.name.lower() for word in ('license', 'copying', 'notice', 'authors')):
                source = Path(package.locate_file(entry))
                relative = str(entry).replace('\\', '/').split('.dist-info/', 1)[1]
                target = notices / name / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                copied.append(str(target.relative_to(notices)))
        inventory.append({'name': name, 'version': expected, 'license': package.metadata.get('License-Expression') or package.metadata.get('License'), 'notices': copied})
    shutil.copytree(ROOT / 'vendor/licenses', notices / 'runtime',
                    ignore=shutil.ignore_patterns('Node-v22.15.0-LICENSE.txt', '*.p12', '*.crt', '*.a'))
    shutil.copyfile(ROOT / 'vendor/runtime-manifest.json', notices / 'runtime-manifest.json')
    # WebView2 SDK (static loader linked into render_probe.exe): BSD-style license and its notice.
    shutil.copytree(render_probe / 'licenses', notices / 'webview2')
    shutil.copyfile(render_probe / 'render-probe-receipt.json', notices / 'render-probe-receipt.json')
    shutil.copyfile(ROOT / 'vendor/source-manifest.json', notices / 'source-manifest.json')
    shutil.copyfile(ROOT / 'LICENSE', notices / 'LICENSE')
    shutil.copyfile(ROOT / 'docs/LICENSING.md', notices / 'LICENSING.md')
    (notices / 'fonts').mkdir()
    shutil.copyfile(font_root / 'OFL.txt', notices / 'fonts/Pretendard-OFL.txt')
    shutil.copyfile(font_root / 'manifest.json', notices / 'fonts/Pretendard-manifest.json')
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    if not python_license.exists():
        raise RuntimeError('The Python distribution license is missing')
    shutil.copyfile(python_license, notices / 'Python-LICENSE.txt')
    (notices / 'dependency-inventory.json').write_text(json.dumps(inventory, ensure_ascii=False, indent=2), encoding='utf-8')
    shutil.copyfile(ROOT / 'docs/THIRD_PARTY_NOTICES.md', notices / 'THIRD_PARTY_NOTICES.md')
    env = os.environ.copy()
    windows = Path(env.get('SYSTEMROOT', r'C:\Windows'))
    env['PATH'] = os.pathsep.join(map(str, (Path(sys.executable).parent, windows / 'System32', windows)))
    for key in list(env):
        if key in {'PYTHONHOME', 'PYTHONPATH'} or key.startswith(('QT_', 'QML')):
            env.pop(key)
    env['VD_NOTICES_DIR'] = str(notices)
    env['VD_NATIVE_DIR'] = str(native / 'modules')
    env['VD_RENDER_PROBE'] = str(render_probe / 'render_probe.exe')
    work.mkdir(parents=True, exist_ok=True)
    with (work / 'build.log').open('w', encoding='utf-8') as log:
        result = subprocess.run([sys.executable, '-B', '-m', 'PyInstaller', '--distpath', str(distribution),
                                 '--workpath', str(work / 'pyinstaller'), str(ROOT / 'packaging/VideoDownloader.spec')],
                                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        print(f'Build failed; see {work / "build.log"}')
        return result.returncode
    bundle = distribution / 'VideoDownloader'
    shutil.copyfile(ROOT / 'docs/USER_GUIDE.md', bundle / '사용 안내.txt')
    shutil.copyfile(ROOT / 'requirements-lock.txt', bundle / 'dependency-versions.txt')
    shutil.copyfile(ROOT / 'docs/THIRD_PARTY_NOTICES.md', bundle / 'THIRD_PARTY_NOTICES.md')
    shutil.copyfile(ROOT / 'LICENSE', bundle / 'LICENSE')
    shutil.copyfile(ROOT / 'docs/LICENSING.md', bundle / 'SOURCE_AND_LICENSES.md')
    shutil.copyfile(ROOT / 'vendor/source-manifest.json', bundle / 'source-manifest.json')
    toc = next((work / 'pyinstaller').rglob('Analysis-00.toc')).read_text(encoding='utf-8')
    # Every collected file must come from this checkout (its venv, native and build outputs),
    # the build Python or Windows: never a sibling project's environment or an inherited PATH.
    allowed = (ROOT, Path(sys.prefix), Path(sys.base_prefix), windows)
    origins = {Path(path.replace('\\\\', '\\')) for path in re.findall(r"'([A-Za-z]:\\\\[^']*)'", toc)}
    foreign = sorted(str(path) for path in origins if not any(path.is_relative_to(root) for root in allowed))
    if 'poppler' in toc.lower() or foreign:
        raise RuntimeError('Unexpected sibling or Poppler dependency origin: ' + ', '.join(foreign[:5]))
    archive = ROOT / 'dist' / f'VideoDownloader-{__version__}-win-x64-{stamp}.zip'
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for path in bundle.rglob('*'):
            if path.is_file():
                output.write(path, path.relative_to(distribution))
    receipt = {'version': __version__, 'python': sys.version.split()[0], 'exe': str(bundle / 'VideoDownloader.exe'), 'zip': str(archive), 'size': archive.stat().st_size,
               'sha256': hashlib.file_digest(archive.open('rb'), 'sha256').hexdigest(), 'build_log': str(work / 'build.log'),
               'native_dir': str(native / 'modules'), 'native_receipt': native_receipt,
               'render_probe': render_receipt}
    (distribution / 'build-receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
