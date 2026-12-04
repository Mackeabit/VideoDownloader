# 라이선스와 외부 구성요소 소스

## 앱 라이선스

VideoDownloader의 자체 코드(Python 소스, C++ 페이지 분석 도우미, 빌드 스크립트, 테스트, 문서)는 Copyright (C) 2026 Mackeabit이며 [GNU General Public License 버전 3 또는 그 이후 버전](../LICENSE)(GPL-3.0-or-later)으로 배포합니다. 누구나 GPL 조건에 따라 사용·수정·재배포할 수 있습니다. 수정한 실행 파일을 배포할 때는 그 대응 소스도 같은 조건으로 제공해야 합니다. 이 프로그램은 법이 허용하는 범위에서 어떠한 보증도 없이 제공됩니다.

1.0.0부터 공개 저장소 [Mackeabit/VideoDownloader](https://github.com/Mackeabit/VideoDownloader)에서 소스를 관리합니다. 이전 0.1.x 배포본에 적용된 조건은 해당 배포본에 그대로 적용됩니다. 다운로드하는 콘텐츠의 이용 권한은 사용자가 별도로 확인해야 합니다.

외부 구성요소에는 각자의 라이선스가 적용됩니다. 앱의 라이선스는 해당 구성요소가 부여하는 권리를 제한하지 않습니다. 구성요소 목록은 [외부 구성요소 고지](THIRD_PARTY_NOTICES.md)에 있습니다. 전체 라이선스 원문과 고지는 실행 ZIP의 `_internal/notices`에서 확인할 수 있습니다. 앱 오른쪽 위의 **정보**에서도 고지 폴더를 열 수 있습니다.

## 소스 자료 내려받기

[v1.2.1 릴리스](https://github.com/Mackeabit/VideoDownloader/releases/tag/v1.2.1)에서 실행 ZIP과 함께 다음 자료를 제공합니다.

- `VideoDownloader-1.2.1-source.zip`: 이 버전의 앱 소스. 같은 내용은 저장소의 `v1.2.1` 태그에도 있습니다.
- `VideoDownloader-1.2.1-third-party-sources-01.zip`, `VideoDownloader-1.2.1-third-party-sources-02.zip`: 외부 구성요소의 대응 소스
- `source-manifest.json`, `source-file-inventory.json`, `application-source-inventory.json`
- 파일 검증용 `SHA256SUMS.txt`

두 외부 소스 ZIP은 서로 다른 구성요소 자료를 담으므로 모두 받으세요. 일반적인 앱 실행에는 실행 ZIP만 필요합니다.

실행 파일을 재배포할 때는 GPL 조건, 외부 구성요소의 라이선스·고지와 필요한 대응 소스 접근 정보를 함께 유지하세요. 대응 소스는 실행 파일과 같은 배포 위치에서 추가 비용이나 접근 제한 없이 제공하고, 실행 파일을 배포하는 동안 이용할 수 있도록 유지해야 합니다.

## 구성요소별 안내

- **Qt Core/Gui/Widgets, PySide6, shiboken6**: LGPLv3와 포함된 외부 구성요소 약관을 적용합니다. QtBase와 PySide의 해당 버전 소스, 빌드 자료, 라이선스와 저작권 고지를 제공합니다.
- **FFmpeg·ffprobe**: 별도 명령줄 프로그램으로 실행합니다. 포함된 BtbN 빌드는 GPLv3 설정이며 nonfree 옵션을 사용하지 않습니다. 대응 소스에는 정확한 FFmpeg 리비전, 빌드 스크립트, 패치와 정적으로 연결된 의존성이 포함됩니다.
- **certifi**: MPL-2.0 고지와 해당 버전 대응 소스를 제공합니다.
- **yt-dlp·yt-dlp-ejs**: Python 패키지에 적용되는 Unlicense 및 MIT·ISC 고지를 유지합니다.
- **curl_cffi·libcurl-impersonate**: yt-dlp의 브라우저 방식 요청에 사용합니다. curl_cffi 0.17.0(MIT)과 함께 배포되는 `libcurl-impersonate` v2.3.1 DLL은 공식 Windows x64 빌드를 수정 없이 담습니다. 이 DLL에 포함된 curl, BoringSSL, nghttp2, ngtcp2, nghttp3, zlib, zstd, brotli, c-ares의 라이선스 원문과 DLL의 SHA-256 기록은 `_internal/notices/runtime/curl-impersonate-v2.3.1`에 있습니다. 해당 버전의 curl-impersonate 소스와 고정된 의존성 소스는 외부 소스 ZIP의 `sources/curl-impersonate`에 있습니다.
- **Python·Node**: 각각 PSF·MIT 및 함께 제공되는 외부 구성요소 약관을 적용합니다.
- **Microsoft WebView2 SDK 1.0.4370.26**: 브라우저 분석 도우미 `render_probe.exe`에 정적 로더(`WebView2LoaderStatic.lib`)를 연결합니다. Microsoft의 BSD 3조항형 라이선스와 NOTICE(ANTLR 3, StringTemplate 4)는 `_internal/notices/webview2`에 포함됩니다. WebView2 Runtime 자체는 앱에 포함하지 않고 Windows에 설치된 런타임을 사용합니다.
- **PyInstaller 부트로더**: 부트로더 예외가 포함된 라이선스를 적용합니다.
- **Cython 생성 런타임**: Apache-2.0 고지는 `_internal/notices/runtime/Cython-3.3.0-LICENSE.txt`에 포함됩니다.
- **Pretendard 1.3.9**: 수정하지 않은 Regular·SemiBold 글꼴을 OFL-1.1로 제공합니다. 원본 글꼴·저작권·라이선스는 `_internal/assets/fonts/pretendard`와 `_internal/notices/fonts`에 포함됩니다.

세부 조건은 각 구성요소의 라이선스 원문을 따릅니다.

## LGPL 라이브러리 교체

Qt/PySide/shiboken의 DLL·확장 모듈·Python 지원 파일은 `_internal/PySide6`, `_internal/shiboken6` 등에 별도 파일로 배치되어 있습니다.

1. 앱을 닫고 전체 프로그램 폴더를 백업합니다.
2. 제공된 Qt/PySide 소스의 빌드 안내에 따라 Python 3.14·Qt 6.12·Windows x64와 호환되는 라이브러리를 준비합니다.
3. 모듈 경로와 호환되는 ABI를 유지하면서 해당 DLL·.pyd·.py 파일과 필요한 의존성을 교체합니다.

호환되는 교체에 제작자의 승인·서명 키·자체 앱 소스 재컴파일은 필요하지 않습니다. 앱의 GPL 조건은 라이브러리 교체에 필요한 수정, 디버깅을 위한 역분석, 해당 라이선스에 따른 재배포를 제한하지 않습니다.

## 외부 구성요소 빌드 자료

소스 묶음의 `FFMPEG_SOURCE.md`에는 정확한 입력 자료와 재빌드 절차가 있습니다. `source-manifest.json`은 각 소스 자료의 내용 체크섬과 출처를 기록합니다. Qt/PySide 소스에도 각 프로젝트의 빌드 안내가 포함되어 있습니다.

FFmpeg 빌드 식별 정보:

- 배포 바이너리: BtbN `autobuild-2026-10-30-13-01`, `ffmpeg-n9.0.2-39-g7adfbe40dc-win64-gpl-9.0.zip`
- 빌드 스크립트: `5031c6f1082414e53688d39e521849905071070d`
- FFmpeg 리비전: `7adfbe40dcde598f93a6963d2f7b22cd75202ccc`
- 빌드 실행: https://github.com/BtbN/FFmpeg-Builds/actions/runs/41053493863
- 해당 실행에서 생성·사용한 대상 이미지: `sha256:f5d2004dc8f0b8390042b8b7454c4aa99a84a945559b2ddd089fd5c071eef0b7`

정확한 의존성 아카이브와 빌드 자료는 릴리스 소스 묶음에 포함됩니다. 일반 운영체제·컴파일러·시스템 라이브러리는 이 묶음의 제공 범위에 포함하지 않습니다. 외부 바이너리를 독립적으로 비트 단위까지 동일하게 재빌드했다는 의미는 아닙니다.

참고: [GNU GPLv3](https://www.gnu.org/licenses/gpl-3.0.html) · [Qt LGPL 안내](https://www.qt.io/development/open-source-lgpl-obligations) · [FFmpeg 라이선스](https://ffmpeg.org/legal.html) · [PyInstaller 라이선스](https://pyinstaller.org/en/stable/license.html)
