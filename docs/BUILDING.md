# 개발 및 빌드

대상은 Windows x64입니다. 앱 사용자는 배포 ZIP만 있으면 됩니다. 아래 설치는 소스를 실행하거나 EXE를 만드는 개발자에게만 필요합니다.

## 새 환경

Windows x64 [Python 3.14.10](https://www.python.org/downloads/release/python-31410/)을 준비하고 프로젝트 루트에서 PowerShell을 엽니다. 아래 `python`이 해당 버전인지 `python --version`으로 확인하세요. 다른 Python이 기본값이면 3.14.10 실행 파일의 전체 경로를 사용합니다. 검증 결과는 [배포 점검](PUBLIC_RELEASE.md)에 기록합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip --isolated install --only-binary=:all: --no-deps --index-url https://pypi.org/simple -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -B scripts/prepare_runtime.py --download
.\.venv\Scripts\python.exe -X utf8 -B scripts/check_environment.py --gui
```

패키지와 도구 다운로드에는 인터넷 연결이 필요합니다. `requirements-lock.txt`는 의존성 버전을 고정합니다. Node·FFmpeg는 고정 URL에서 받으며 ZIP과 실행 파일의 SHA-256을 모두 검사합니다. 전역 PATH나 기본 Python 설정은 바꾸지 않습니다. 다른 기존 실행 파일은 `local/runtime-backups`에 보존합니다.

FFmpeg는 BtbN의 자동 빌드를 고정해 사용합니다. 이 자동 빌드는 몇 주 뒤 삭제되므로 고정 URL이 404를 반환할 수 있습니다. 이때 스크립트는 아무것도 바꾸지 않고 복구 방법을 안내합니다. 이전 릴리스 ZIP(또는 같은 파일이 있는 폴더)에서 SHA-256이 같은 실행 파일만 가져오세요. 매니페스트의 `mirror_urls`에 같은 아카이브를 제공하는 주소를 추가해도 됩니다. 검증된 도구는 사용자별 빌드 캐시(`%LOCALAPPDATA%\VideoDownloaderApp-build`, `VD_BUILD_CACHE`로 변경 가능)에 해시 이름으로 보관되므로, 같은 PC에서 새로 복제할 때는 다운로드가 필요 없습니다. `prepare_runtime.py`를 옵션 없이 실행하면 검사 후 이 캐시에 보관합니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 -B scripts/prepare_runtime.py --import-from "C:\경로\VideoDownloader-1.0.0-win-x64.zip"
```

이 저장소는 `.gitattributes`로 `assets/fonts`와 `vendor`의 줄바꿈 변환을 막습니다. `core.autocrlf=true`인 PC에서도 해시로 고정한 글꼴 라이선스가 바뀌지 않습니다. 이 규칙이 생기기 전에 복제한 작업 폴더에서 `tests/test_source_integrity.py`가 실패하면 다음 명령으로 두 폴더를 다시 체크아웃하세요.

```powershell
git rm -r --cached -q assets/fonts vendor; git checkout -- assets/fonts vendor
```

기존 가상환경을 보존하려면 새 이름(예: `.venv-public`)으로 만들고 아래 명령의 `.venv`도 해당 이름으로 바꾸세요. 공식 NuGet `python` x64 패키지를 프로젝트 안에 풀어 사용해도 됩니다. 이 릴리스는 이 방식으로 준비했으며, 설치본의 `LICENSE.txt`가 있어야 합니다.

## 실행과 테스트

```powershell
.\.venv\Scripts\python.exe -X utf8 -B scripts/launch_app.py
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
```

테스트는 임시 상태, 합성 미디어와 로컬 HTTP 서버를 사용합니다. 실사용 대기열과 다운로드 폴더를 대상으로 하지 않습니다. 실제 사이트 지원 여부는 별도 확인이 필요합니다.

## 포터블 EXE 빌드

자체 모듈은 Cython 3.3.0과 Visual Studio 2022 이상의 Windows x64 C++ 도구로 컴파일합니다. 개발자에게 필요한 도구이며 일반 사용자는 설치하지 않습니다. Cython은 별도 임시 폴더에 설치합니다. 생성된 C·오브젝트·디버그 파일을 배포하지 마세요. 빌드는 소스 해시와 컴파일 결과를 대조해 오래된 자체 모듈의 혼입을 차단합니다. 원본 소스를 따로 제공하지 않아도 기계어 분석이나 문자열 확인까지 막을 수는 없습니다.

앱 아이콘의 편집 원본은 `assets/app.svg`입니다. 수정한 경우 기존 빌드 환경에서 `python -B scripts/generate_icon.py`를 실행하면 16~256px ICO와 PNG가 생성됩니다. ICO는 EXE, 창과 작업 표시줄에 사용됩니다.

글꼴은 `assets/fonts/pretendard`의 Pretendard 1.3.9 Regular·SemiBold 원본 OTF를 사용합니다. 이 파일들과 OFL 고지는 소스 저장소에 포함되며 별도 설치가 필요하지 않습니다. `manifest.json`은 원본 커밋·Git 객체·SHA-256을 기록하고, 빌드는 폰트와 라이선스 해시를 검사한 뒤 앱에 포함합니다. 포터블 검증은 실제 글꼴·굵기와 한글·영문·숫자 표시도 확인합니다.

브라우저 분석 도우미 `native/render_probe`는 같은 C++ 도구로 빌드합니다. Microsoft.Web.WebView2 SDK 패키지는 버전과 SHA-512로 고정되어 있습니다. `--download`를 지정하면 nuget.org에서 받아 사용자별 빌드 캐시에 보관합니다. 패키지에서는 헤더 2개, 정적 로더 라이브러리, 라이선스 파일만 꺼냅니다. 결과물 `build/render-probe/render_probe.exe`의 소스·실행 파일 해시는 영수증에 기록됩니다. `build.py`는 소스가 바뀌었거나 버전이 다르면 빌드를 멈춥니다. 실행에는 Windows의 Microsoft Edge WebView2 Runtime이 필요합니다. 런타임은 앱에 포함하지 않습니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 -B scripts/build_render_probe.py --download
.\.venv\Scripts\python.exe -m pip --isolated install --only-binary=:all: --no-deps --no-cache-dir --require-hashes --target build/native-tools -r requirements-build-native.txt
.\.venv\Scripts\python.exe -B scripts/build_native.py --output build/native-<새 이름> --tools build/native-tools
.\.venv\Scripts\python.exe -X utf8 -B scripts/build.py --native build/native-<새 이름>
```

빌드는 패키지를 설치하지 않으며 기존 산출물을 덮어쓰지 않습니다. Python 버전이 대응 소스 목록과 다르면 빌드를 중단합니다. `build/시간표시`에 로그, `dist/시간표시/VideoDownloader`에 EXE와 의존성, `dist`에 ZIP을 만듭니다. Python·Qt·Node·FFmpeg와 라이선스 고지가 포함됩니다. 자식 빌드 프로세스의 PATH만 가상환경과 Windows 시스템 폴더로 제한합니다.

새 ZIP을 한글·공백이 있는 다른 폴더에 풀고 검증 옵션을 실행합니다. 결과 폴더는 새 빈 폴더를 사용하세요.

```powershell
.\VideoDownloader.exe --verify-package "C:\검증용 폴더\새 결과"
```

결과는 지정 폴더의 `result.json`에 기록됩니다. 합성 다운로드·작업 취소·이어받기·전체 디코딩·작은 창 배치를 검사하며 사용자 프로필을 사용하지 않습니다. 포터블 검증에서는 자식 프로세스 PATH에 개발용 Python·Node·FFmpeg를 넣지 않아야 합니다.

개발 환경에서는 `scripts/check_package.py --receipt dist/시간표시/build-receipt.json --output "local/새 포터블 검증"`을 Python으로 실행하면 ZIP 해시 검사, 별도 경로 압축 해제, 시스템 전용 PATH, 임시 사용자 프로필, 실제 다운로드 검증과 DLL 출처 점검을 함께 수행합니다.

## 저장소와 배포 파일

소스·테스트·빌드 스크립트·고지와 고정 버전은 공개 저장소 [Mackeabit/VideoDownloader](https://github.com/Mackeabit/VideoDownloader)에서 GPL-3.0-or-later로 관리합니다. `.venv`, `local`, `build`, `dist`, 개인 상태, 미디어, 임시 빌드 결과는 커밋하지 않습니다.

각 릴리스에는 실행 ZIP, 앱 소스 ZIP, 외부 구성요소 소스 묶음·목록과 체크섬(`SHA256SUMS.txt`)을 함께 올립니다. 외부 구성요소 소스 묶음은 `scripts/package_sources.py --cache <원본 아카이브 폴더> --include-application-source`로 만듭니다. 원본 아카이브는 `vendor/source-manifest.json`의 SHA-256과 일치해야 합니다. 소스 검증과 재배포 조건은 [라이선스 안내](LICENSING.md), 문제 재현·검증 흐름은 [지원 도구 안내](SUPPORT.md)를 따릅니다.
