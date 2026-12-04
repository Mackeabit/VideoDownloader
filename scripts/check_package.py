"""Relocate and exercise a fresh ZIP with OS-only PATH and isolated state."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import zipfile

import pefile
from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='New directory; Korean/spaced path recommended')
    args = parser.parse_args()
    receipt = json.loads(args.receipt.read_text(encoding='utf-8-sig'))
    archive = Path(receipt['zip'])
    with archive.open('rb') as stream:
        assert hashlib.file_digest(stream, 'sha256').hexdigest() == receipt['sha256']
    destination = args.output.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive) as package:
        for entry in package.infolist():
            assert (destination / entry.filename).resolve().is_relative_to(destination)
        package.extractall(destination)
    bundle = destination / 'VideoDownloader'
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'source-manifest.json', 'SOURCE_AND_LICENSES.md'):
        assert (bundle / name).is_file(), name
    assert (bundle / 'LICENSE').read_bytes() == (ROOT / 'LICENSE').read_bytes()
    font_root = ROOT / 'assets/fonts/pretendard'
    font_manifest = json.loads((font_root / 'manifest.json').read_text(encoding='utf-8'))
    for entry in font_manifest['files']:
        packaged = bundle / '_internal/assets/fonts/pretendard' / entry['file']
        with packaged.open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == entry['sha256'], entry['file']
    assert (bundle / '_internal/notices/fonts/Pretendard-OFL.txt').read_bytes() == (font_root / 'OFL.txt').read_bytes()
    icon = (ROOT / 'assets/app.ico').read_bytes()
    assert (bundle / '_internal/assets/app.ico').read_bytes() == icon
    count = struct.unpack_from('<H', icon, 4)[0]
    frames = set()
    for index in range(count):
        size, offset = struct.unpack_from('<II', icon, 6 + index * 16 + 8)
        frames.add(hashlib.sha256(icon[offset:offset + size]).hexdigest())
    # Confirm Explorer/desktop resources contain the custom artwork as well
    # as the separate ICO loaded by Qt at runtime.
    pe = pefile.PE(str(bundle / 'VideoDownloader.exe'), fast_load=True)
    try:
        pe.parse_data_directories([pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
        embedded = set()
        for resource in pe.DIRECTORY_ENTRY_RESOURCE.entries:
            if resource.id == pefile.RESOURCE_TYPE['RT_ICON']:
                for identity in resource.directory.entries:
                    for language in identity.directory.entries:
                        data = language.data.struct
                        embedded.add(hashlib.sha256(pe.get_data(data.OffsetToData, data.Size)).hexdigest())
        assert frames <= embedded, 'The EXE does not contain the application icon frames'
    finally:
        pe.close()
    runtime = json.loads((bundle / '_internal/notices/runtime-manifest.json').read_text(encoding='utf-8'))
    for item in runtime['files']:
        with (bundle / '_internal/tools' / (item['name'] + '.exe')).open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == item['sha256']
    probe_receipt = json.loads((bundle / '_internal/notices/render-probe-receipt.json').read_text(encoding='utf-8'))
    with (bundle / '_internal/tools/render_probe.exe').open('rb') as stream:
        assert hashlib.file_digest(stream, 'sha256').hexdigest() == probe_receipt['exe_sha256']
    assert (bundle / '_internal/notices/webview2/WebView2-SDK-LICENSE.txt').is_file()
    # libcurl-impersonate (inside the curl_cffi wheel) must be the recorded official build, with its license texts.
    curl_notices = bundle / '_internal/notices/runtime/curl-impersonate-v2.3.1'
    curl_provenance = json.loads((curl_notices / 'provenance.json').read_text(encoding='utf-8'))
    curl_dlls = list((bundle / '_internal/curl_cffi.libs').glob('libcurl-impersonate-*.dll'))
    assert len(curl_dlls) == 1, curl_dlls
    with curl_dlls[0].open('rb') as stream:
        assert hashlib.file_digest(stream, 'sha256').hexdigest() == curl_provenance['dll_sha256']
    assert {'LICENSE', 'LICENSE_CURL', 'LICENSE_BORINGSSL'} <= {p.name for p in curl_notices.iterdir()}
    qt = bundle / '_internal/PySide6'
    assert {p.name for p in qt.glob('Qt6*.dll')} == {'Qt6Core.dll', 'Qt6Gui.dll', 'Qt6Widgets.dll'}
    assert {p.relative_to(qt / 'plugins').as_posix() for p in (qt / 'plugins').rglob('*.dll')} == {
        'platforms/qwindows.dll', 'imageformats/qgif.dll', 'imageformats/qico.dll', 'imageformats/qjpeg.dll'}
    assert not list((bundle / '_internal/notices').rglob('*.p12'))
    assert not list((bundle / '_internal/notices').rglob('*.a'))
    env = os.environ.copy()
    windows = Path(env.get('SYSTEMROOT', r'C:\Windows'))
    env['PATH'] = os.pathsep.join(map(str, (windows / 'System32', windows)))
    env['LOCALAPPDATA'] = str(destination / 'isolated-profile')
    for key in list(env):
        if key.upper() in {'PYTHONHOME', 'PYTHONPATH'} or key.upper().startswith(('QT_', 'QML')):
            env.pop(key)
    acceptance = destination / '검증 결과'
    process = subprocess.run([str(bundle / 'VideoDownloader.exe'), '--verify-package', str(acceptance)],
                             env=env, cwd=destination, capture_output=True, timeout=300,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    result = json.loads((acceptance / 'result.json').read_text(encoding='utf-8'))
    assert process.returncode == 0, process.returncode
    assert result['status'] == 'passed' and result['frozen'], result
    assert not any(result['developer_tools_on_path'].values())
    assert result['python'] == receipt['python']
    assert result['rendered']['route'] == 'rendered' and result['rendered']['state'] == 'completed', result['rendered']
    embedded = CArchiveReader(str(bundle / 'VideoDownloader.exe')).open_embedded_archive('PYZ.pyz')
    assert not any(name == 'video_downloader' or name.startswith('video_downloader.') for name in embedded.toc)
    assert not any(name == 'mutagen' or name.startswith('mutagen.') for name in embedded.toc)
    assert not any(name == 'PySide6' or name.startswith('PySide6.') or name == 'shiboken6' or name.startswith('shiboken6.') for name in embedded.toc)
    own = bundle / '_internal/video_downloader'
    assert len(list(own.glob('*.pyd'))) == len(receipt['native_receipt']['modules'])
    assert not any(p.suffix in {'.py', '.pyc', '.c', '.pdb'} for p in own.rglob('*'))
    for item in receipt['native_receipt']['modules']:
        with (bundle / '_internal' / item['file']).open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == item['sha256']
    # Prove that replacement library Python files actually execute; the original
    # bytes are restored only in this isolated extracted verification copy.
    originals = {}
    try:
        for package in ('PySide6', 'shiboken6'):
            path = bundle / '_internal' / package / '__init__.py'
            originals[path] = path.read_bytes()
            # PySide replaces its module dictionary at the end of __init__.
            # Set the marker on the exported module, not the previous globals.
            path.write_bytes(originals[path] + b'\nimport sys as _vd_probe_sys\nsetattr(_vd_probe_sys.modules[__name__], "_vd_replacement_probe", True)\n')
        components_path = acceptance / 'components.json'
        subprocess.run([str(bundle / 'VideoDownloader.exe'), '--verify-components', str(components_path)],
                       env=env, cwd=destination, timeout=45, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        components = json.loads(components_path.read_text(encoding='utf-8'))
        assert components['mutagen_absent'] and components['frozen']
        assert all(components['replacement_markers'].values())
        assert all(Path(path).suffix == '.pyd' for path in components['own_modules'].values())
        assert len(components['own_modules']) == len(receipt['native_receipt']['modules'])
        assert all(Path(path).suffix == '.py' for path in components['qt_python_files'].values())
    finally:
        for path, original in originals.items():
            path.write_bytes(original)
    for event in result['events']:
        if event['type'] == 'runtime':
            assert all(Path(p).resolve().is_relative_to(bundle.resolve()) for p in event['tools'].values())
    toc_path = next(Path(receipt['build_log']).parent.rglob('Analysis-00.toc'))
    toc = ast.literal_eval(toc_path.read_text(encoding='utf-8'))
    origins = []

    def collect(value):
        if isinstance(value, (list, tuple)):
            if len(value) == 3 and isinstance(value[2], str) and value[2] in {'BINARY', 'EXTENSION'}:
                origins.append(Path(value[1]).resolve())
            else:
                for item in value:
                    collect(item)

    collect(toc)
    allowed = [Path(sys.prefix), ROOT / 'vendor', Path(sys.base_prefix), windows, Path(receipt['native_dir']),
               ROOT / 'build/render-probe']
    unexpected = [str(path) for path in origins if not any(path.is_relative_to(base.resolve()) for base in allowed)]
    assert not unexpected, unexpected
    summary = {'status': 'passed', 'process_exit': process.returncode, 'zip_sha256': receipt['sha256'],
               'relocated_exe': str(bundle / 'VideoDownloader.exe'), 'result': str(acceptance / 'result.json'),
               'binary_origins_checked': len(origins), 'unexpected_binary_origins': unexpected,
               'python': result['python'], 'queue_save_failure': result['queue_save_failure'],
               'layouts': result['layouts'], 'resume_offsets': result['resume_offsets'],
               'close_cancel_seconds': result['close_cancel_seconds'], 'licenses': result['licenses'],
               'icon': result['icon'], 'embedded_icon_frames_verified': len(frames), 'font': result['font'],
               'native_module_count': len(components['own_modules']), 'own_bytecode_absent': True,
               'mutagen_absent': True, 'qt_library_replacement_verified': True, 'support': result['support'], 'intake': result['intake'],
               'rendered': result['rendered']}
    (destination / 'package-check.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
