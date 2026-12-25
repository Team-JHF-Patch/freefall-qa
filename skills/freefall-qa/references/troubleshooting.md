# 트러블슈팅 체크리스트

Windows PC 게임 자동화와 업스트림 `freefall` 통합 과정에서 확인된 대표 실패 유형과 대응 방법입니다.

| 증상 요약 | 확인할 절 |
| --- | --- |
| `ERR_FFQA_UPSTREAM_COMPAT` 발생 | 업스트림 `freefall` 심볼 불일치 |
| `PrintWindow` 크롭 위치 어긋남 | DPI 스케일링 불일치 |
| 검은 화면 또는 순백 화면만 반환 | `PrintWindow` 암전/백지 |
| `ERR_FFQA_D3D9_CAPTURE_TIMEOUT` 또는 `health="degraded"` | D3D9 캡처 타임아웃과 비활성 창 렌더 일시정지 |
| `fresh=false` 또는 `native_frame_stale` | `burst_capture` 신선도 대기 초과 |
| `0x8876086a` / `D3DERR_NOTAVAILABLE` | 격리 데스크톱 D3D9 장치 생성 실패 |
| `press_key` 무반응, `DIERR_NOTACQUIRED` | 백그라운드 DirectInput 무시 |
| 프록시 `dinput8.dll` 오인 후킹 | 시스템 `dinput8.dll` 선택 확인 |
| 텍스트 훅 부착 직후 크래시 | 패치 DLL 인라인 훅 충돌 |
| 팝업 시 스택 오버플로우 또는 임의 접근 위반 | `MessageBoxA` 재귀 / `NativeCallback` GC |
| 커서 이탈, `stale` 과민 판정, `PermissionError`, PID 조기 종료 | 마우스 상대 델타 / `stale` 설정 / JSONL 락 / Steamworks 재실행 |

## 업스트림 `freefall` 심볼 불일치 (`ERR_FFQA_UPSTREAM_COMPAT`)

- 증상: `freefall-qa doctor` 또는 MCP 기동 시 `ERR_FFQA_UPSTREAM_COMPAT`가 발생합니다.
- 원인: 설치된 `freefall` 버전에서 `freefall.cli:main`, `freefall.mcp:Bridge`, `freefall.mcp:build`, `OpenAICompatibleProvider.headers`, `freefall.server.dispatch` 중 일부 계약이 바뀌었거나 `freefall`이 미설치 상태입니다.
- 대응: `scripts/bootstrap.py`로 고정 커밋(`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)을 설치하거나, 새 ref를 시험한 뒤 `upstream.py`와 어댑터 계약을 맞춥니다.

## DPI 스케일링 불일치

- 증상: `PrintWindow` 캡처에서 클라이언트 영역 대신 제목표시줄이 섞이거나 우하단이 잘립니다.
- 원인: DPI-unaware 프로세스를 고해상도 모니터에서 캡처할 때 `GetWindowRect`/`GetClientRect` 좌표계와 비트맵 크기가 배율만큼 차이 납니다.
- 대응: `capture.py`가 `SetProcessDpiAwarenessContext(-4)`와 `GetDpiForWindow`/`GetDpiForMonitor` 비율로 크롭 박스를 보정합니다.

## `PrintWindow` 암전/백지

- 증상: `image_stats`의 `std`가 0에 가깝고 `non_black_ratio`가 거의 0이거나 완전 백지(`mean=255`, `std=0`)입니다.
- 원인: 구형 Direct3D 9 Exclusive나 하드웨어 서피스가 GDI/DWM `PrintWindow`에 내용을 복사하지 않거나, 초기화 모달 팝업과 격리 데스크톱 오류로 렌더 루프가 시작되지 못했습니다.
- 대응: `d3d9_capture = true`를 켜면 RVA가 없는 상태에서도 `30_d3d9_capture.js`의 `initAutoD3D9PresentHook()`가 시스템 `d3d9.dll`의 `IDirect3DDevice9::Present`(vtable slot 17)를 자동 후킹(`d3d9AutoPresent: true`)합니다. 전용 어댑터가 있으면 렌더 루프의 `onLeave`에 `triggerPendingFrameCapture(pDevice)`를 연결합니다. `30_d3d9_capture.js`는 `GetRenderTargetData`를 우선 시도하고 실패 시 `direct_lock`으로 폴백합니다.

## D3D9 캡처 타임아웃과 비활성 창 렌더 일시정지

- 증상: 로그에 `ERR_FFQA_D3D9_CAPTURE_TIMEOUT`이 기록되거나 `watchdog_check`가 `health="degraded"`, `stall_reason="d3d9_capture_degraded"`를 반환하고 `save_roi`가 `d3d9_capture_degraded`로 거부됩니다.
- 원인: 게임이 비활성 창 상태에서 렌더 루프를 멈춰 `Present` 호출이 들어오지 않거나(`presentCalls=0`), 타임아웃 직후 이전 캡처 요청이 해제되지 않은 상태일 수 있습니다.
- 대응: 현재 코어는 타임아웃 시 `cancelFrameCapture`로 pending 요청을 정리해 `ERR_FFQA_D3D9_CAPTURE_BUSY` 고착을 막고, `presentCalls=0` 또는 타임아웃 상황에서 포그라운드를 뺏지 않는 가상 활성화(`pulse_activate`)로 렌더 루프 재개를 시도합니다. 폴백 중에는 흰 화면이 네이티브 증거로 섞이지 않도록 `save_roi`가 fail-closed로 차단됩니다. `watchdog_check`의 `capture_req`, `d3d9_last_error`, `presentCalls` 증가 여부를 확인한 뒤, 계속 멈춰 있으면 일반 데스크톱 실행 여부와 모달 팝업을 점검합니다.

## `burst_capture` 신선도 대기 초과 (`fresh=false` / `native_frame_stale`)

- 증상: `burst_capture` 결과에서 특정 스텝이 `fresh=false`로 기록되거나 `native_frame_stale`로 조기 종료됩니다.
- 원인: 입력 이후 제한 시간 안에 해당 입력 세대(`input_gen`) 이상의 새 네이티브 프레임이 저장되지 않았습니다.
- 대응: 해당 스텝은 `ok=true`여도 PASS 근거에서 제외합니다. `watchdog_check`로 `health`, `status_age_s`, `presentCalls` 증가 여부를 먼저 확인하고, 화면 전환이 느린 장면이라면 대기 간격을 늘린 뒤 재캡처합니다.

## 격리 데스크톱 D3D9 장치 생성 실패 (`0x8876086a` / `D3DERR_NOTAVAILABLE`)

- 증상: 에이전트 셸(`WinSta0\exebox-*` 등)에서 직접 실행한 구형 D3D9 게임이 `"This device does not support the queried technique."` 오류 팝업을 띄우고 멈추거나, `d3d9Error`가 `CreateDevice_hal_hr=0x8876086a`로 기록됩니다.
- 원인: 격리 데스크톱 세션에서 D3D9 하드웨어 가속(`HAL`) 장치 생성이 차단됩니다.
- 금지: `lpDesktop` 변경 등으로 격리 데스크톱 경계를 우회하지 않습니다.
- 대응: 호스트 MCP 클라이언트의 공식 등록 경로로 `freefall-qa` MCP 서버를 등록해 일반 데스크톱 세션(`WinSta0\Default`)에서 기동합니다. 하네스별 절차는 [mcp-registration.md](../../freefall-qa-setup/references/mcp-registration.md)에서 확인합니다.

## 백그라운드 DirectInput 무시

- 증상: `press_key`는 성공으로 반환되지만 게임 반응이 없고 `lastDiHr`가 `DIERR_NOTACQUIRED` 등으로 나타납니다.
- 대응: `40_input_dinput.js`가 `Acquire` 실패 반환값을 `DI_OK(0)`으로 스푸핑하고, `GetDeviceState(256)` 버퍼의 해당 DIK 바이트에 `0x80`을 OR 연산합니다.

## 시스템 `dinput8.dll` 선택 확인

- 증상: DirectInput 훅이 초기화에 실패하거나 게임 폴더의 패치 `dinput8.dll`과 충돌합니다.
- 대응: `findSystemDInput8()`는 모듈 경로에 `\system32\` 또는 `\syswow64\`가 포함된 시스템 DLL만 선택합니다.

## 패치 DLL 인라인 훅 충돌

- 증상: 텍스트 훅 부착 직후 게임이 크래시하거나 문자열이 잡히지 않습니다.
- 원인: 로컬 프록시 `d3d9.dll` 등이 대상 함수 프롤로그 5~6바이트를 `jmp`로 덮어쓴 상태입니다.
- 대응: 원본 진입점을 직접 훅하지 않고 프롤로그 이후 오프셋(`+6` 등, `CONFIG.extra.text_hook_post_offset`)에 `Interceptor.attach`합니다.

## `MessageBoxA` 재귀와 `NativeCallback` GC 크래시

- `MessageBoxA` 재귀: 억제 대상이 아닌 일반 팝업이 뜰 때 프로세스가 즉시 종료된다면 `MessageBoxA` 콜백 안에서 다시 `MessageBoxA`를 부르는 무한 재귀를 의심합니다. `20_popup_guard.js`처럼 비차단 팝업은 `MessageBoxExA`로 전달합니다.
- `NativeCallback` GC: 실행 몇 분 뒤 임의 시점에 접근 위반으로 종료된다면 `Interceptor.replace`에 넘긴 `NativeCallback`이 JS 참조를 잃어 회수된 경우입니다. 모든 콜백은 `00_header.js`의 `_retainedCallbacks.push(cb)`에 저장합니다.

## Freefall `stale` 과민 판정

- 증상: 커서 깜빡임이나 배경 애니메이션만으로 클릭 명령이 stale 거부됩니다.
- 대응: 프로파일 `[freefall]`의 `stale_grace_s`(기본 `6.0`)와 `stale_mean_diff`(기본 `14.0`)를 조정합니다. 환경변수 `FREEFALL_<PREFIX>_STALE_GRACE_S`, `FREEFALL_<PREFIX>_STALE_MEAN_DIFF`로 즉시 오버라이드할 수 있습니다.

## Windows JSONL 동시 읽기 `PermissionError`

- 증상: 대시보드나 다른 에이전트가 `qa_coverage.json`이나 `qa_ledger.jsonl`을 읽는 순간 `os.replace`가 실패합니다.
- 대응: `ledger.atomic_write_text()`가 임시 파일 작성 후 지수 백오프(최대 8회)로 `os.replace`를 재시도합니다.

## Steamworks 게임 초기 PID 조기 종료 (`ERR_FFQA_TARGET_EXITED_EARLY` / `ProcessNotFoundError`)

- 증상: 직접 실행한 초기 PID가 안정화 대기 중 종료되고, Steam 클라이언트가 새 PID로 게임을 재실행합니다(`RestartAppIfNecessary`).
- 대응: 대상 게임의 Steam 매니페스트에서 공식 AppID를 확인한 뒤 프로파일 `[target.env_overrides]`에 `SteamAppId = "<appid>"`, `SteamGameId = "<appid>"`를 설정합니다(실행 중인 Steam 클라이언트와 본인 소유 정품 환경 기준).

## 상대 델타 누적 마우스 게임에서 커서가 화면 밖으로 이탈함

- 증상: `move` 또는 `click`을 한 번 보내면 게임 내 커서가 화면 밖(우하단 등)으로 사라지거나 버튼에 반응하지 않고, `setCursorPosBlocked`가 매 호출마다 증가합니다.
- 원인: 구형 게임이 `SetCursorPos`로 창 내부 기준점(예: `400, 300`)에 커서를 계속 되돌리며 `WM_MOUSEMOVE`의 상대 델타를 누적합니다. DPI나 창 크기 배율로 확대된 절대 좌표를 보내면 한 번에 화면 밖으로 벗어납니다.
- 대응: `cursor_guard = true` 상태에서 `10_cursor_guard.js`가 차단된 `SetCursorPos` 인자를 `ScreenToClient`로 변환해 `frida.lastSetCursorPos`에 기록하고, 어댑터가 없는 경우 `90_rpc_core.js`가 자동으로 `relative_recenter` / `postmessage_relative` 경로(`(0, 0)` 홈잉 -> 기준점 기준 분할 상대 델타 -> 추가 `WM_MOUSEMOVE` 없이 클릭)를 사용합니다.
