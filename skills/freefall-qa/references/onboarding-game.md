# 새 Windows 게임 온보딩 워크북

처음 붙이는 Windows 게임이나 GUI 앱을 단일 `.venv` 구축부터 첫 MCP 스모크 검증까지 연결하는 단계별 워크북입니다.

## 1단계: 단일 `.venv` 부트스트랩과 `doctor`

스킬에 동봉된 `scripts/bootstrap.py`가 고정 커밋의 업스트림 `walidboulanouar/freefall`과 `freefall-qa`, `frida`, `mcp`, `pywin32`, `pillow`, `websockets`를 하나의 `.venv`에 설치하고 `doctor`를 실행합니다. `uv`가 있으면 우선 사용하고, 없으면 `venv` + `pip`로 폴백합니다.

```powershell
# 대상 프로젝트 폴더에서 설치된 라우터 스킬의 bootstrap.py 호출
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv

# 커밋/태그 고정 원격 설치 또는 로컬 체크아웃 지정
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --freefall-qa-ref <tag-or-sha>
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --repo <local-repo-path>

<project-dir>\.venv\Scripts\python.exe -m freefall_qa doctor
```

다른 업스트림 태그나 커밋을 시험할 때는 `--freefall-ref <tag-or-sha>`를 추가합니다.

## 2단계: 타깃 정찰과 프로파일 생성, 검증

읽기 전용 정찰과 자동 스캐폴딩(`scaffold`)을 권장합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa inspect-target --game-dir <game-dir>
.\.venv\Scripts\python.exe -m freefall_qa scaffold `
  --out <target-qa-dir> `
  --name "<Display Name>" `
  --prefix <tool_prefix> `
  --game-dir <game-dir> `
  --preset auto `
  --with-crawler `
  --port 8768
```

수동으로 프로파일을 작성할 때는 다음 순서로 진행합니다.

1. `templates/profile.toml.tmpl`을 대상 프로젝트 폴더나 `<repo-path>/profiles/<game>.toml`로 복사합니다.
2. `tool_prefix`(영소문자 시작, `[a-z0-9_]+`), `exe_name`, `logical_width`, `logical_height`, 다른 세션과 겹치지 않는 `port`를 채웁니다.
3. 절대 경로(`game_dir`, `scratch_dir`, `ledger_dir`, `glyph_registry_path`)는 `${ENV_VAR}` 형식으로 둡니다. 단일 `.venv` 환경에서 `client_python`을 비워 두면 현재 `.venv` Python이 자동 선택됩니다.
4. 스키마를 검증합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa validate-profile <profile-path>
```

## 3단계: 창 캡처 모드 판별

게임을 1회 띄운 상태에서 `PrintWindow` 플래그별 출력을 비교합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa probe-window --exe MyGame.exe
```

- `pw2`(`PW_RENDERFULLCONTENT`)에서 `std > 5`, `non_black_ratio > 0.1`이면 `capture.mode = "printwindow"` 또는 `"auto"`로 진행할 수 있습니다.
- `pw2`, `pw1`, `pw0`가 모두 검은 화면이거나 순백 화면이면 구형 D3D9 게임은 RVA 없는 시스템 `d3d9.dll` `Present` 자동 후킹(`d3d9AutoPresent`)을 우선 시도합니다. 전용 어댑터가 있으면 렌더 루프의 `onLeave`에서 `triggerPendingFrameCapture(pDevice)`를 호출하고 `capture.mode = "auto"`(또는 `"d3d9"`)를 설정합니다.
- 격리 데스크톱 셸에서 `D3DERR_NOTAVAILABLE (0x8876086a)`가 발생하면 5단계 MCP 등록 경로로 일반 데스크톱 세션에서 실행합니다.

## 4단계: 입력 경로와 텍스트 훅 연결

- 기본 Win32 메시지 앱: `frida.enabled = false`로도 `PostMessageA` 클릭과 키 입력이 동작할 수 있습니다.
- DirectInput 키보드 사용 게임: `frida.dinput_hook = true`. 시스템 `dinput8.dll`을 찾아 `GetDeviceState(256)`와 `Acquire`를 후킹합니다.
- `GetAsyncKeyState`/`GetKeyState` 사용 게임: `frida.win32_key_hook = true`.
- 마우스 입력 경로: `SetCursorPos`로 창 내부 기준점을 고정하며 상대 델타를 누적하는 게임은 `cursor_guard = true` 상태에서 `90_rpc_core.js`가 `relative_recenter`와 `postmessage_relative` 경로를 자동 사용합니다. 별도의 내부 좌표 버퍼를 직접 써야 하는 게임만 어댑터의 `onMoveMouse`/`onClickMouse`를 구현합니다.
- 로컬라이제이션 텍스트 훅: `templates/adapter.js.tmpl`에서 `readCStringHex(strPtr, 160)` 호출 결과를 `recordTextSample(res.hex, res.len)`에 전달하고, `text.decoder`를 `utf8`, `cp949`, `cp950`, `shift_jis`, `glyph_registry` 중 하나로 지정합니다.
- 빌드된 JS 번들을 `node --check`로 점검합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa build-agent <profile-path> --out scratch\<game>_agent.js
node --check scratch\<game>_agent.js
```

## 5단계: MCP 설정 생성과 첫 스모크 검증

`mcp-config` 명령이 단일 `.venv`와 프로파일을 기준으로 하네스별 등록 페이로드(`json`, `t3`, `claude`, `codex`)를 출력합니다. 하네스별 등록과 해제 절차는 [mcp-registration.md](../../freefall-qa-setup/references/mcp-registration.md)에서 확인합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa mcp-config `
  --profile <profile-path> `
  --format <json|t3|claude|codex> `
  --env <PREFIX>_GAME_DIR=<game-dir> `
  --env <PREFIX>_SCRATCH_DIR=<target-qa-dir>/scratch `
  --env <PREFIX>_LEDGER_DIR=<target-qa-dir>/ledger `
  --env <PREFIX>_CLIENT_PYTHON=
```

등록이 끝나면 `<prefix>_launch_client` -> `<prefix>_watchdog_check` -> `<prefix>_save_roi` -> `<prefix>_burst_capture` -> `<prefix>_stop_client` 순서로 첫 스모크 검증을 수행합니다. 독립 선형 크롤러는 `<prefix>_stop_client`로 대화형 클라이언트를 종료한 뒤 `<prefix>_start_crawl`로 실행합니다(선택적 외부 `kr-patch-qa` 게이트 사용 시 결과를 환류).
