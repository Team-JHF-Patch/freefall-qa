# 트러블슈팅 체크리스트

구형 Windows PC 게임 자동화 및 업스트림 `freefall` 통합 과정에서 확인된 대표 실패 유형과 대응 방법입니다.

## 업스트림 `freefall` 심볼 불일치 (`ERR_FFQA_UPSTREAM_COMPAT`)

- 증상: `freefall-qa doctor` 또는 MCP 기동 시 `ERR_FFQA_UPSTREAM_COMPAT`가 발생합니다.
- 원인: 설치된 `freefall` 버전에서 `freefall.cli:main`, `freefall.mcp:Bridge`, `freefall.mcp:build`, `OpenAICompatibleProvider.headers`, `freefall.server.dispatch` 중 일부 계약이 변경되었거나 `freefall`이 미설치 상태입니다.
- 대응: `scripts/bootstrap.py`로 고정 커밋(`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)을 설치하거나, 새 ref를 시험한 뒤 `upstream.py`와 어댑터 계약을 맞춥니다.

## DPI 스케일링으로 `PrintWindow` 크롭이 어긋남

- 증상: 클라이언트 영역 대신 제목표시줄이 섞이거나 우하단이 잘립니다.
- 원인: DPI-unaware 프로세스를 고해상도 모니터에서 `PrintWindow`로 캡처할 때 `GetWindowRect`/`GetClientRect` 좌표계와 비트맵 크기가 배율만큼 차이 납니다.
- 대응: `capture.py`가 `SetProcessDpiAwarenessContext(-4)`와 `GetDpiForWindow`/`GetDpiForMonitor` 비율로 크롭 박스를 보정합니다.

## `PrintWindow`가 검은 화면 또는 순백 화면만 반환함

- 증상: `image_stats`의 `std`가 0에 가깝고 `non_black_ratio`가 거의 0이거나 완전 백지(`mean=255`, `std=0`)입니다.
- 원인: 구형 Direct3D 9 Exclusive/하드웨어 서피스가 GDI/DWM `PrintWindow`에 내용을 복사하지 않거나, 초기화 단계 모달 팝업·격리 데스크톱 오류로 렌더 루프가 시작되지 못했습니다.
- 대응: `d3d9_capture = true`를 켜면 RVA가 없는 상태에서도 `30_d3d9_capture.js`의 `initAutoD3D9PresentHook()`가 시스템 `d3d9.dll`의 `IDirect3DDevice9::Present`(vtable slot 17)를 자동 후킹(`d3d9AutoPresent: true`)합니다. 전용 어댑터가 있으면 렌더 루프의 `onLeave`에 `triggerPendingFrameCapture(pDevice)`를 연결합니다. `30_d3d9_capture.js`는 `GetRenderTargetData`를 우선 시도하고 실패 시 `direct_lock`으로 폴백합니다.

## 격리 데스크톱(`exebox`)에서 D3D9 `CreateDevice` 실패 (`0x8876086a` / `D3DERR_NOTAVAILABLE`)

- 증상: 에이전트 셸(`WinSta0\exebox-*` 등)에서 직접 실행한 구형 D3D9 게임이 `"This device does not support the queried technique."` 오류 팝업을 띄우고 멈추거나, `d3d9Error`가 `CreateDevice_hal_hr=0x8876086a`로 기록됩니다.
- 원인: 격리 데스크톱 세션에서 D3D9 하드웨어 가속(`HAL`) 장치 생성이 차단됩니다.
- 금지: `lpDesktop` 변경 등으로 격리 데스크톱 경계를 우회하지 않습니다.
- 대응: 호스트 MCP 클라이언트의 공식 등록 경로로 `freefall-qa` MCP 서버를 등록해 일반 데스크톱 세션(`WinSta0\Default`)에서 기동합니다. 하네스별 절차는 [../../freefall-qa-setup/references/mcp-registration.md](../../freefall-qa-setup/references/mcp-registration.md)를 확인합니다.

## 백그라운드 상태에서 DirectInput 키 입력이 무시됨

- 증상: `press_key`는 성공으로 반환되지만 게임 반응이 없고 `lastDiHr`가 `DIERR_NOTACQUIRED` 등으로 나타납니다.
- 대응: `40_input_dinput.js`가 `Acquire` 실패 반환값을 `DI_OK(0)`으로 스푸핑하고, `GetDeviceState(256)` 버퍼의 해당 DIK 바이트에 `0x80`을 OR 연산합니다.

## 게임 폴더의 프록시 `dinput8.dll`을 잘못 후킹함

- 증상: DirectInput 훅이 초기화 실패하거나 게임 패치 DLL과 충돌합니다.
- 대응: `findSystemDInput8()`는 모듈 경로에 `\system32\` 또는 `\syswow64\`가 포함된 시스템 DLL만 선택합니다.

## 패치 DLL 인라인 훅과 Frida 훅 충돌

- 증상: 텍스트 훅 부착 직후 게임이 크래시하거나 문자열이 잡히지 않습니다.
- 원인: 로컬 프록시 `d3d9.dll` 등이 대상 함수 프롤로그 5~6바이트를 `jmp`로 덮어쓴 상태입니다.
- 대응: 원본 진입점을 직접 훅하지 않고 프롤로그 이후 오프셋(`+6` 등, `CONFIG.extra.text_hook_post_offset`)에 `Interceptor.attach`합니다.

## `MessageBoxA` 후킹 시 스택 오버플로우

- 증상: 억제 대상이 아닌 일반 팝업이 뜰 때 프로세스가 즉시 종료됩니다.
- 원인: `MessageBoxA` 대체 콜백 내부에서 다시 `MessageBoxA`를 호출해 무한 재귀가 발생합니다.
- 대응: `20_popup_guard.js`처럼 비차단 팝업은 `MessageBoxExA`로 전달합니다.

## Frida `NativeCallback` GC 크래시

- 증상: 실행 몇 분 뒤 임의 시점에 접근 위반으로 게임이 종료됩니다.
- 원인: `Interceptor.replace`에 넘긴 `NativeCallback`이 JS 참조를 잃어 GC에 회수됩니다.
- 대응: 모든 콜백을 `00_header.js`의 `_retainedCallbacks.push(cb)`에 저장합니다.

## Freefall `stale` 과민 판정

- 증상: 커서 깜빡임·배경 애니메이션만으로 클릭 명령이 stale 거부됩니다.
- 대응: 프로파일 `[freefall]`의 `stale_grace_s`(기본 `6.0`)와 `stale_mean_diff`(기본 `14.0`)를 조정합니다. 환경변수 `FREEFALL_<PREFIX>_STALE_GRACE_S`, `FREEFALL_<PREFIX>_STALE_MEAN_DIFF`로 즉시 오버라이드할 수 있습니다.

## Windows JSONL 동시 읽기 `PermissionError`

- 증상: 대시보드나 다른 에이전트가 `qa_coverage.json`/`qa_ledger.jsonl`을 읽는 순간 `os.replace`가 실패합니다.
- 대응: `ledger.atomic_write_text()`가 임시 파일 작성 후 지수 백오프(최대 8회)로 `os.replace`를 재시도합니다.

## Steamworks 게임 초기 PID 조기 종료 (`ERR_FFQA_TARGET_EXITED_EARLY` / `ProcessNotFoundError`)

- 증상: 직접 실행한 초기 PID가 안정화 대기 중 종료되고, Steam 클라이언트가 새 PID로 게임을 재실행합니다(`RestartAppIfNecessary`).
- 대응: 대상 게임의 Steam 매니페스트에서 공식 AppID를 확인한 뒤 프로파일 `[target.env_overrides]`에 `SteamAppId = "<appid>"`, `SteamGameId = "<appid>"`를 설정합니다(실행 중인 Steam 클라이언트와 본인 소유 정품 환경 기준).

## 상대 델타 누적 마우스 게임에서 커서가 화면 밖으로 이탈함

- 증상: `move` 또는 `click`을 한 번 보내면 게임 내 커서가 화면 밖(우하단 등)으로 사라지거나 버튼에 반응하지 않고, `setCursorPosBlocked`가 매 호출마다 증가합니다.
- 원인: 구형 게임이 `SetCursorPos`로 창 내부 기준점(예: `400, 300`)에 커서를 계속 되돌리며 `WM_MOUSEMOVE`의 상대 델타를 누적하기 때문에, DPI/창 크기 배율로 확대된 절대 좌표를 보내면 한 번에 화면 밖으로 벗어납니다.
- 대응: `cursor_guard = true` 상태에서 `10_cursor_guard.js`가 차단된 `SetCursorPos` 인자를 `ScreenToClient`로 변환해 `frida.lastSetCursorPos`에 기록하고, 어댑터가 없는 경우 `90_rpc_core.js`가 자동으로 `relative_recenter` / `postmessage_relative` 경로(`(0, 0)` 홈잉 → 기준점 기준 분할 상대 델타 → 추가 `WM_MOUSEMOVE` 없이 클릭)를 사용합니다.
