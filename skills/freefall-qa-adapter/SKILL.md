---
name: freefall-qa-adapter
description: "freefall-qa의 Frida 어댑터(registerAdapter)와 커스텀 크롤러(BaseCrawler)를 작성·디버깅할 때 사용합니다. D3D9 백버퍼 캡처 훅, 텍스트 훅, 프록시 DLL 인라인 훅 공존, 내부 마우스 좌표 동기화, build-agent 및 node --check 검증을 다룹니다."
---

# freefall-qa-adapter

`freefall-qa-adapter`는 스캐폴딩 이후 Frida 타깃 어댑터와 커스텀 크롤러 개발을 담당합니다. 아직 환경 세팅이나 프로파일 스캐폴딩이 끝나지 않았다면 먼저 [freefall-qa-setup](../freefall-qa-setup/SKILL.md)을 완료합니다.

## 핵심 규칙

1. 오프셋 분리: 특정 타이틀의 RVA와 구조체 오프셋은 프로젝트 비공개 프로파일의 `[frida.extra_config]`에 두고, 공유 어댑터 코드는 `CONFIG.extra`에서 읽도록 작성합니다.
2. 인라인 훅 공존: 루트 프록시 DLL(`d3d9.dll` 등)이 대상 함수 프롤로그를 이미 `jmp`로 덮어쓴 경우 원본 진입점을 직접 훅하지 말고 프롤로그 이후(`+6` 등, `CONFIG.extra.text_hook_post_offset`)에 `Interceptor.attach`합니다.
3. 안전한 팝업, 콜백, 파일 처리: `MessageBoxA`와 `MessageBoxW` 대체 콜백은 각각 `MessageBoxExA`와 `MessageBoxExW`로 넘겨 재귀를 막고, 모든 `NativeCallback`은 `_retainedCallbacks.push(...)`에 보관합니다. 파일 출력에는 유니코드 경로에 대응하는 `CreateFileW`를 사용합니다.
4. 32/64비트 호환: 포인터 크기와 vtable 오프셋은 `PTR`(`Process.pointerSize`), 호출 규약은 `ABI`(`PTR === 4 ? 'stdcall' : 'win64'`), `WPARAM`/`LPARAM`은 `'pointer'`(`ptr(...)`) 기준으로 작성합니다.
5. 안티치트 차단: 안티치트 보호 프로세스에는 어댑터를 붙이지 않습니다.

## `registerAdapter` 8개 슬롯

코어 모듈(`00_header.js`부터 `50_input_win32.js`) 이후, `90_rpc_core.js` 이전에 어댑터 JS가 결합됩니다. 식별자 1개와 선택적 훅/RPC 슬롯 7개로 구성됩니다.

| 슬롯 | 역할 |
| --- | --- |
| `name` | 식별용 이름 문자열 |
| `onInit()` | 메인 모듈 탐색과 렌더, 텍스트, 내부 입력 훅 설치 |
| `onMoveMouse(x, y) -> bool` | 자체 마우스 버퍼 좌표 동기화 |
| `onClickMouse(x, y, button, holdMs) -> bool` | 클릭 전후 좌표 동기화 |
| `onDiPoll()` | DirectInput `GetDeviceState(256)` 메인 스레드 폴링 시점에 지연 작업 소비 |
| `onEnsureTextDraw() -> {attached, ...}` | 언패킹 지연으로 초기 훅이 실패했을 때 재시도 |
| `getExtraStatus() -> object` | `rpc.exports.status()` 응답에 병합할 진단 정보 |
| `extraRpc` | `rpc.exports`에 추가할 타깃 전용 RPC 함수 맵 |

공통 헬퍼(`PTR`, `CONFIG`, `state`, `readHex`, `readCStringHex`, `recordTextSample`, `triggerPendingFrameCapture`)는 [architecture.md](../freefall-qa/references/architecture.md)에서 확인합니다.

## 커스텀 크롤러 확장 (`BaseCrawler` / `LinearCrawler`)

- `scaffold --with-crawler`로 생성한 `crawlers/<prefix>_crawler.py`에서 `LinearCrawler`를 상속합니다.
- 화면 변화 감지는 프로파일의 `crawler.roi_boxes`와 `capture.skip_flash_std`로 조절하며, Windows 동시 읽기 락 안전 저장에는 `freefall_qa.ledger.atomic_write_text()`를 사용합니다.

## 빌드와 문법 검증

```powershell
.\.venv\Scripts\python.exe -m freefall_qa build-agent <profile.toml> --out scratch\<prefix>_agent.js
node --check scratch\<prefix>_agent.js
```

검증에 통과하면 [freefall-qa-run](../freefall-qa-run/SKILL.md)으로 넘겨 실기 스모크와 QA 실행을 진행합니다. 캡처 암전, 입력 무시, 크래시가 발생하면 [troubleshooting.md](../freefall-qa/references/troubleshooting.md)를 먼저 점검합니다.
