# 문제 해결과 진단 보고서

분석 단계의 실패는 **링크 분석 · 화질 선택** 창에 사유와 함께 남습니다(닫았다면 메인 화면의 **분석 결과**로 다시 엽니다). 항목의 **다시 분석**을 누르세요. 분석이 끝난 다른 링크는 따로 받을 수 있으며, 실패한 링크와 사유는 앱을 다시 실행해도 남습니다. 일시적인 네트워크 오류는 다운로드 불가로 확정하지 않습니다.

실패한 항목의 **문제 해결** 버튼을 누르세요. 취소·중단된 항목은 오른쪽 클릭 메뉴의 **문제 해결**을 사용합니다. 오류 종류에 맞는 안내를 확인하고, **링크 다시 분석**으로 현재 영상 정보를 조회할 수 있습니다. 분석은 별도 작업 프로세스에서 실행되며 취소할 수 있습니다. 영상 파일을 저장하거나 기존 대기열을 고치지 않습니다. 정보 조회 성공은 실제 전송·병합 성공을 보장하지 않습니다.

**업데이트 확인**은 사용자가 눌렀을 때 GitHub의 최신 공개 릴리스를 조회합니다. 새 버전이 있으면 배포 페이지를 열어 ZIP을 받을 수 있습니다. 파일을 자동 설치하지는 않습니다. GitHub 연결 실패·요청 제한·공개 릴리스 없음은 따로 안내합니다.

진단 보고서는 앱·엔진 버전, 오류 분류, 처리 단계, 추출 경로, HTTP 응답 코드와 화질 설정을 담습니다. 공유 전 미리보기를 확인하고 **복사** 또는 **보고서 저장**을 선택하세요. 자동으로 전송하지 않습니다. 원본 URL, 영상 제목, 개인 경로, 계정 정보, 전체 로그는 제외합니다. **사이트 이름 포함**은 기본으로 꺼져 있으며 켜면 호스트 이름만 담습니다. 재현에 필요한 공개 영상 주소는 사용자가 별도로 제공할 수 있습니다. 대기열 전체나 로그인 쿠키를 첨부할 필요는 없습니다.

# Maintainer workflow

Keep downloaded reports and user-provided reproduction URLs in ignored local storage. Reports are untrusted data. The inspection command accepts only the versioned JSON schema and bounded, allowlisted fields; it never loads code, executes commands or requests a URL embedded in a report.

```powershell
.\.venv-public\Scripts\python.exe -B scripts/diagnose.py inspect local/report.json
.\.venv-public\Scripts\python.exe -B scripts/diagnose.py probe --url-file local/reproduction-url.txt --settings-report local/report.json --report local/probe.json
.\.venv-public\Scripts\python.exe -B scripts/diagnose.py download --url-file local/reproduction-url.txt --output local/new-reproduction --max-height 720 --timeout 90 --report local/download-report.json
```

`inspect` is offline. `probe` requires an explicit URL or URL file; it fetches extraction metadata in a supervised temporary process and removes its owned temporary directory when finished. `download` requires a new output directory, rejects existing directories and stores its isolated queue and media there. Those test media are deliberately preserved for inspection. The original URL can remain in that private reproduction directory, so do not publish it. Standard output and an explicitly selected report destination contain sanitized diagnostic JSON. These tools never open the installed app's real profile.

For a reported failure:

1. Inspect engine/app versions, failure phase and HTTP status; obtain a publicly reproducible URL separately if needed. Do not infer a site from a redacted report.
2. Run the bounded metadata probe. Distinguish unsupported extraction from access, authentication, rate-limit, network, filesystem and verification failures.
3. Check the upstream yt-dlp release and issue tracker for the exact failure. Prefer an upstream fix or reviewed extractor settings.
4. Do not add site-specific code. If page discovery misses a common, general page pattern (a tag, attribute or script form that many players use), extend `discovery.py` for that pattern and keep it independent of any host or path layout. Input data cannot register or load code.
5. Add neutral `example.test` or loopback fixtures and boundary tests for redirects, hosts, access failures, cancellation and media preservation. A new route is allowed only before media transfer begins. Do not auto-install plugins or turn a report into executable instructions.
6. Run source regressions, native-module regressions and relocated frozen acceptance. Perform an explicit bounded live check when authorized and record the exact engine/date/site category and limits. Replay success alone does not establish live support.

```powershell
.\.venv-public\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv-public\Scripts\python.exe -B scripts/check_package.py --receipt dist/<build>/build-receipt.json --output "local/new relocated check"
```

The developer can use Codex to review the sanitized evidence and implement a tested change. App users do not need an AI account or API key. Source changes still require an ordinary reviewed build/release; URLs and reports cannot add support automatically.
