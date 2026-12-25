# 아키텍처

`freefall-qa`는 게임별 복붙 래퍼, 로컬 `freefall` 포크 의존, 타이틀 특정 오프셋 혼재를 제거하기 위해 코어·프로파일/어댑터·배포용 스킬의 3계층으로 구성합니다.

## 1. 코어 엔진 (`src/freefall_qa/`)

- `upstream.py`: 업스트림 `walidboulanouar/freefall` 고정 pin(`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`), 필수 심볼 5종 계약 검증, `doctor`, `bootstrap_venv`, `generate_mcp_config`.
- `profile.py`: TOML/JSON 프로파일 로더, `${ENV_VAR}` 확장, 스키마·정규식·범위 검증.
- `keys.py`: `KEY_MAP`(DirectInput DIK + Win32 VK) 및 Freefall 액션 명령(`click`, `double`, `move`, `press`, `wait`, `meta`) 파서.
- `decoders.py`: `utf8`, `cp949`, `cp950`, `shift_jis`, 2바이트 `glyph_registry` 디코더.
- `linter.py`: 표시 폭(ASCII=1, 비-ASCII=2), 미매핑 코드(`<xxxx>`), 미번역 정규식, 줄 수, 노이즈 필터.
- `ledger.py`: Windows 리더 락 대응 atomic replace, `findings.jsonl`, `qa_ledger.jsonl`, `qa_coverage.json`, VLM 판정 반영.
- `win32.py`: `tasklist`/`taskkill`, 창 탐색, `SW_SHOWNOACTIVATE`/`HWND_BOTTOM`, Frida 비활성 시 `PostMessageA` 폴백.
- `capture.py`: DPI 보정 `PrintWindow(PW_RENDERFULLCONTENT)`, Frida D3D9 백버퍼 디코드, `frame_signature`, `roi_changed_px`, `save_roi_png`, 컨택트 시트 빌더.
- `frida_core/*.js` + `frida_builder.py`: 피처 플래그 기반 조립식 Frida 에이전트.
- `client.py`: Freefall Protocol v1 WebSocket 클라이언트.
- `mcp_server.py`: `assert_upstream_compat()` 가드, `freefall serve` 수명주기 관리, `stale`/헤더 패치, 시크릿 env 제거, 프로파일 prefix 기반 10개 MCP 툴 동적 등록.
- `crawler.py`: `BaseCrawler`와 `LinearCrawler` 기반 결정론적 크롤러.

## 2. 업스트림 `freefall` 연동 계약

`freefall-qa`는 upstream `freefall` 소스를 수정하지 않고 아래 5개 심볼만 사용하며, `doctor`와 MCP 기동 시 자동으로 검증합니다.

1. `freefall.cli:main` — `serve` 브레인 CLI 진입점
2. `freefall.mcp:Bridge` — 로컬 제어 포트 RPC 브리지 (`call()` 메서드)
3. `freefall.mcp:build` — FastMCP 서버 빌더 (`bridge` 파라미터)
4. `freefall.providers.openai_compatible:OpenAICompatibleProvider` — 세션 헤더 패치 대상(`headers`)
5. `freefall.server.dispatch` — `stale`, `target`, `ELEMENT_REF_VERBS`, `READS_ITS_FRAME`

upstream 버전을 올릴 때는 `bootstrap --freefall-ref <tag-or-sha>` 후 `freefall-qa doctor`로 계약 호환 여부를 먼저 확인합니다.

## 3. Freefall Protocol v1 WebSocket 흐름

1. `session.create`: `platform="windows"`, `mode`, `displays=[{id:0, origin:[0,0], size:[logical_w, logical_h]}]`.
2. `client.state`: `held`, `frontmost_app`.
3. 프레임 스트림: big-endian `>BdI` 헤더(타입 `1`, monotonic timestamp, sequence) + JPEG 페이로드, 뒤이어 `media.frame.meta` JSON.
4. 명령 처리: 서버가 `computer.commands`를 보내면 클라이언트가 실행 후 `computer.command.results`를 회신하고 `frame_trigger`로 다음 캡처를 앞당깁니다.

## 4. Frida 어댑터 계약 (`registerAdapter`)

어댑터 JS 파일은 `00_header.js`와 코어 훅 파일 이후, `90_rpc_core.js` 이전에 삽입됩니다. 특정 게임 전용 오프셋은 각 프로젝트의 비공개 프로파일(`frida.extra_config`)과 로컬 어댑터에 두고, 공유 저장소에는 범용 예제(`profiles/examples/adapters/d3d9_game_adapter.js`)만 둡니다.

선택적 어댑터 슬롯:

- `name`: 식별용 문자열.
- `onInit()`: 코어 훅 초기화 직후 실행. 메인 모듈 탐색, 렌더/텍스트/내부 입력 훅 설치.
- `onMoveMouse(x, y) -> bool`: 마우스 이동 시 내부 좌표 버퍼 동기화.
- `onClickMouse(x, y, button, holdMs) -> bool`: 클릭 전후 내부 좌표 동기화.
- `onDiPoll()`: DirectInput `GetDeviceState(256)` 메인 스레드 폴링 시점에 지연 작업 소비.
- `onEnsureTextDraw() -> {attached, ...}`: 언패킹 지연으로 초기 훅이 실패했을 때 재시도.
- `getExtraStatus() -> object`: `rpc.exports.status()` 응답에 병합할 진단 필드.
- `extraRpc`: `rpc.exports`에 추가할 타깃 전용 RPC 함수 맵.

코어가 제공하는 공통 헬퍼:

- `PTR` (`Process.pointerSize`), `CONFIG`, `state`, `_retainedCallbacks`
- `findModuleLower(name)`, `getExport(mod, sym)`, `readHex(addr, len)`, `readCStringHex(addr, maxLen)`, `readAsciiStringSafe(addr, maxLen)`
- `recordTextSample(hexStr, len)` (1초 중복 제거 + 64개 링버퍼)
- `triggerPendingFrameCapture(pDevice)` (D3D9 백버퍼 캡처 요청 소비)

## 5. 보안 및 배포 경계

- 자식 프로세스(클라이언트·크롤러)에는 `_API_KEY`, `_KEY`, `_TOKEN`, `_SECRET`로 끝나는 환경변수를 전달하지 않습니다.
- `freefall` 서버의 `x-opencode-session` 헤더 패치는 `opencode.ai` 호스트에만 한정해 적용합니다.
- `scripts/validate_skill_repo.py --strict-tracked`로 버전·업스트림 핀·상대 링크·경로/비밀/타이틀 누수를 fail-closed로 검증합니다.
