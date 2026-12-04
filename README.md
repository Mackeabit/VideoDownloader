# VideoDownloader

Windows x64용 한국어 영상 다운로드 앱입니다. 로그인이 필요 없는 페이지의 공개 영상을 받습니다. 여러 링크를 대기열에 모아 차례로 저장하고, 화질 선택·음성만 MP3로 받기·취소·재시도·이어받기를 지원합니다.

**[⬇ Windows 64비트 다운로드 · v1.2.0 무설치 ZIP](https://github.com/Mackeabit/VideoDownloader/releases/download/v1.2.0/VideoDownloader-1.2.0-win-x64.zip)**

[최신 릴리스](https://github.com/Mackeabit/VideoDownloader/releases/latest) · [사용 안내](docs/USER_GUIDE.md) · [문제 제보](https://github.com/Mackeabit/VideoDownloader/issues/new/choose)

일반 사용자는 위의 **Windows 실행 ZIP 하나만** 받으면 됩니다. ZIP 전체를 풀고 `VideoDownloader.exe`를 실행하세요. Python·Node·FFmpeg 설치는 필요하지 않습니다.

![앱 화면 — 가상 대기열 예시](docs/images/app.png)

## 사용하기

[Releases](https://github.com/Mackeabit/VideoDownloader/releases/latest)에서 **VideoDownloader-1.2.0-win-x64.zip**을 받으세요. 같은 릴리스의 `source`·`third-party-sources` ZIP은 앱과 외부 구성요소의 대응 소스입니다. 앱 실행에는 필요하지 않습니다.

1. 배포 ZIP **전체**를 원하는 폴더에 풉니다.
2. `VideoDownloader.exe`를 실행합니다. 옆의 `_internal` 폴더도 필요합니다.
3. 위쪽 입력칸에 영상 링크를 붙여넣고 **Enter**를 누릅니다. 여러 개는 한 줄에 하나씩 넣습니다.
4. 분석 창에서 영상마다 확인된 화질(기본: 최고 화질)을 고르고 **받기**를 누르면 바로 다운로드합니다. 음성만 받으려면 화질 목록 맨 아래의 **MP3**를 고르거나 **모두 MP3로**를 누르세요. 저장 위치는 입력칸 아래에서 바꿀 수 있습니다.

관리자 권한이나 설치 프로그램은 필요하지 않습니다. 업데이트할 때는 실행 중인 앱을 닫고 새 ZIP을 다른 폴더에 푸세요. 기존 대기열과 설정을 이어서 사용합니다. [자세한 사용 안내](docs/USER_GUIDE.md)

현재 버전은 **1.2.0**입니다. 실행 파일의 전자서명과 자동 업데이트는 포함하지 않습니다. 배포 파일의 SHA-256은 릴리스의 `SHA256SUMS.txt`로 확인할 수 있습니다. [변경 사항과 검증 범위](docs/PUBLIC_RELEASE.md)

## 기능과 범위

- 여러 URL의 순차 다운로드와 재실행 후 대기열 복원
- 링크를 먼저 분석해 영상마다 실제로 있는 화질만 보여 주고, 고른 뒤 바로 받기
- 음성만 MP3로 받기: 영상마다 고르거나 한 번에 전환, 새로 변환하면 192kbps, 영상 제목을 MP3 태그로 저장
- 진행률·속도·남은 시간·실제 저장 결과를 항목마다 표시하고 항목별 버튼으로 바로 처리
- 선택 취소, 서버가 지원하는 경우 부분 파일 이어받기
- 영상 파일을 보존하는 완료 기록 정리와 선택 기록 제거, 상태별 탭
- Windows 라이트/다크 모드를 따르는 화면, 작은 창에서도 쓸 수 있는 배치
- 실패 원인 안내, 링크 재분석, 공유 전 미리보는 진단 보고서
- 사용자가 요청할 때만 하는 업데이트 확인 — 자동 설치 없음
- 앱에 포함된 Pretendard 글꼴 — 별도 폰트 설치 불필요
- 파일 존재·영상·음성·길이와 화질 상한 검사

추출은 기본 → 일반 → 페이지 분석 → 브라우저 분석 순서로 시도합니다. 특정 사이트 전용 코드는 없습니다([추출 경로](docs/SITES.md)). 브라우저 분석은 Windows에 포함된 Microsoft Edge WebView2 Runtime으로 페이지를 보이지 않게 열어, 자바스크립트로 만들어지는 플레이어의 영상 요청을 찾습니다. 사용자의 브라우저 프로필·쿠키는 사용하지 않습니다.

공개 단일 영상 중심입니다. 로그인, 쿠키 가져오기, DRM, 실시간 방송, 재생목록 확장은 지원하지 않습니다. 사이트 변경과 접근 제한에 따라 실패할 수 있으며 모든 사이트 지원을 보장하지 않습니다. MP4 선호는 코덱 변환을 뜻하지 않습니다. 원본이 음성을 제공하지 않는 무음 영상도 받을 수 있습니다.

기본 저장 위치는 Windows 다운로드 폴더 아래 `VideoDownloader`이며, 대기열·설정·작업 기록은 `%LOCALAPPDATA%\VideoDownloaderApp`에 남습니다. URL에는 비밀값이 포함될 수 있으므로 이 폴더를 공개 저장소나 이슈에 올리지 마세요. [개인정보와 오류 보고](docs/PRIVACY.md)

## 소스와 빌드

[개발 및 빌드 안내](docs/BUILDING.md)에 새 환경 준비, 버전 고정, 도구 다운로드·검증, 테스트와 포터블 빌드 절차가 있습니다.

주요 구성: Python, PySide6 Widgets, 별도 yt-dlp 작업 프로세스, FFmpeg/ffprobe, Node, C++ WebView2 페이지 분석 도우미, PyInstaller onedir. 다운로드 작업은 GUI 프로세스 밖에서 Windows 작업 개체(Job Object)로 묶어 실행합니다. 플러그인과 원격 실행 구성요소는 자동으로 받아 실행하지 않습니다.

## 라이선스

Copyright (C) 2026 Mackeabit

이 프로그램은 자유 소프트웨어입니다. [GNU General Public License](LICENSE) 버전 3 또는 (선택에 따라) 그 이후 버전(GPL-3.0-or-later)의 조건에 따라 재배포·수정할 수 있습니다. 이 프로그램은 유용하게 쓰이기를 바라며 배포하지만, 상품성이나 특정 목적 적합성에 대한 묵시적 보증을 포함해 **어떠한 보증도 없습니다**.

외부 구성요소는 각자의 라이선스를 유지합니다. 배포 ZIP에 고지가 들어 있고, 필요한 대응 소스는 같은 릴리스에서 제공합니다. [라이선스·소스 제공 안내](docs/LICENSING.md) · [외부 구성요소 고지](docs/THIRD_PARTY_NOTICES.md)

본인이 다운로드할 권한이 있는 콘텐츠에만 사용하세요.
