# Build only through scripts/build.py, which isolates the child environment.
from pathlib import Path
import hashlib
import json
import os
import re
from PyInstaller.utils.hooks import collect_all, copy_metadata
from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                VarFileInfo, VarStruct, VSVersionInfo)

root = Path(SPECPATH).parent
native_root = Path(os.environ['VD_NATIVE_DIR']).resolve()
receipt = json.loads((native_root.parent / 'native-receipt.json').read_text(encoding='utf-8'))
native_binaries = []
for entry in receipt['modules']:
    binary = (native_root / entry['file']).resolve()
    if not binary.is_relative_to(native_root) or binary.suffix != '.pyd':
        raise RuntimeError('Unsafe native module path')
    with binary.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
            raise RuntimeError('Native module hash mismatch')
    native_binaries.append((str(binary), 'video_downloader'))
datas, binaries, hiddenimports = [], [], []
binaries += native_binaries
for package in ('yt_dlp', 'yt_dlp_ejs'):
    data, binary, hidden = collect_all(package)
    datas += data
    binaries += binary
    hiddenimports += hidden
datas += copy_metadata('yt-dlp-ejs')
datas += [(os.environ['VD_NOTICES_DIR'], 'notices')]
datas += [(str(root / 'assets/app.ico'), 'assets')]
datas += [(str(root / 'assets/fonts/pretendard'), 'assets/fonts/pretendard')]
binaries += [(str(root / 'vendor/node/node.exe'), 'tools'),
             (str(root / 'vendor/ffmpeg/ffmpeg.exe'), 'tools'),
             (str(root / 'vendor/ffmpeg/ffprobe.exe'), 'tools'),
             # WebView2 page analysis helper; build.py checks it against its receipt.
             (os.environ['VD_RENDER_PROBE'], 'tools')]
a = Analysis([str(root / 'scripts/launch_app.py')], pathex=[str(root / 'src')],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             hookspath=[], hooksconfig={}, runtime_hooks=[],
             module_collection_mode={'PySide6': 'py', 'shiboken6': 'py'},
             excludes=['mutagen', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
                       'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtPdf',
                       'tkinter', 'pytest'], noarchive=False, optimize=0)

# Qt's default GUI hook also collects PDF, virtual-keyboard, QML and image
# plugins that this Widgets-only application never uses. Keep the reviewed
# QtBase surface; do not redistribute unrelated native modules implicitly.
qt_modules = {'Qt6Core.dll', 'Qt6Gui.dll', 'Qt6Widgets.dll'}
qt_plugins = {'platforms/qwindows.dll', 'imageformats/qico.dll',
              'imageformats/qjpeg.dll', 'imageformats/qgif.dll'}

def required_binary(entry):
    name = entry[0].replace('\\', '/')
    if name.startswith('PySide6/plugins/'):
        return name.removeprefix('PySide6/plugins/') in qt_plugins
    if name.startswith('PySide6/Qt6') and name.endswith('.dll'):
        return name.rsplit('/', 1)[-1] in qt_modules
    if name.startswith('PySide6/Qt') and name.endswith('.pyd'):
        return name.rsplit('/', 1)[-1] in {'QtCore.pyd', 'QtGui.pyd', 'QtWidgets.pyd'}
    return name != 'PySide6/opengl32sw.dll'

a.binaries = [entry for entry in a.binaries if required_binary(entry)]
a.datas = [entry for entry in a.datas
           if not entry[0].replace('\\', '/').startswith(('PySide6/translations/', 'PySide6/qml/'))]
# Analyze original imports for dependency discovery, then remove ALL own
# bytecode from PYZ. Only the verified native modules are shipped.
a.pure = [entry for entry in a.pure if entry[0] != 'video_downloader'
          and not entry[0].startswith('video_downloader.')]
assert not any(entry[0] == 'mutagen' or entry[0].startswith('mutagen.') for entry in a.pure)
pyz = PYZ(a.pure)
# A version resource identifies the program to Windows and antivirus products;
# executables without one are treated as less trustworthy by reputation checks.
match = re.search(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', (root / 'src/video_downloader/__init__.py').read_text(encoding='utf-8'), re.M)
if not match:
    raise RuntimeError('Application version not found')
numbers = tuple(int(part) for part in match.groups()) + (0,)
dotted = '.'.join(match.groups())
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers, mask=0x3f, flags=0x0, OS=0x40004,
                      fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('041204B0', [
              StringStruct('CompanyName', 'VideoDownloader'),
              StringStruct('FileDescription', 'VideoDownloader'),
              StringStruct('FileVersion', dotted),
              StringStruct('InternalName', 'VideoDownloader'),
              StringStruct('LegalCopyright', 'Copyright (c) 2026 Mackeabit'),
              StringStruct('OriginalFilename', 'VideoDownloader.exe'),
              StringStruct('ProductName', 'VideoDownloader'),
              StringStruct('ProductVersion', dotted)])]),
          VarFileInfo([VarStruct('Translation', [0x0412, 1200])])])
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='VideoDownloader',
          icon=str(root / 'assets/app.ico'), version=version_info,
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='VideoDownloader')
