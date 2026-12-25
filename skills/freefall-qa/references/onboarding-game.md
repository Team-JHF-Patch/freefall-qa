# 새 Windows 게임 온보딩 워크북

## 1단계: 단일 `.venv` 부트스트랩 (업스트림 `freefall` 직접 설치)

스킬에 동봉된 `scripts/bootstrap.py`가 고정 커밋의 upstream `walidboulanouar/freefall`과 `freefall-qa`, `frida`, `mcp`, `pywin32`, `pillow`, `websockets`를 하나의 `.venv`에 설치하고 `doctor`를 실행합니다. `uv`가 있으면 우선 사용하고, 없으면 `venv` + `pip`로 폴백합니다.

```powershell
# 대상 프로젝트 폴더에서 설치된 라우터 스킬의 bootstrap.py 호출
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv

# 커밋/태그 고정 원격 설치 또는 로컬 체크아웃 지정
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --freefall-qa-ref <tag-or-sha>
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --repo <local-repo-path>

<project-dir>\.venv\Scripts\python.exe -m freefall_qa doctor
```

특정 upstream 태그/커밋을 시험할 때는 `--freefall-ref <tag-or-sha>`를 추가합니다.

## 2단계: 프로파일 생성 및 검증

1. `templates/profile.toml.tmpl`을 대상 프로젝트 폴더나 `<repo-path>/profiles/<game>.toml`로 복사합니다.
2. `tool_prefix`(영소문자 시작, `[a-z0-9_]+`), `exe_name`, `logical_width`, `logical_height`, 다른 세션과 겹치지 않는 `port`를 채웁니다.
3. 절대 경로(`game_dir`, `scratch_dir`, `ledger_dir`, `glyph_registry_path`)는 `${ENV_VAR}` 형식으로 둡니다. 단일 `.venv` 환경에서는 `client_python`을 비워 두면 현재 `.venv` Python이 자동 선택됩니다.
4. 스키마를 검증합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa validate-profile <profile-path>
```

## 3단계: 캡처 모드 판별

게임을 1회 띄운 상태에서 `PrintWindow` 플래그별 출력을 비교합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa probe-window --exe MyGame.exe
```

- `pw2`(`PW_RENDERFULLCONTENT`)에서 `std > 5`, `non_black_ratio > 0.1`이면 `capture.mode = "printwindow"` 또는 `"auto"`로 바로 진행할 수 있습니다.
- `pw2`, `pw1`, `pw0`가 모두 검은 화면이면 D3D9 백버퍼 캡처가 필요합니다. 어댑터의 Present/Render 훅 `onLeave`에서 `triggerPendingFrameCapture(pDevice)`를 호출하고 `capture.mode = "auto"`(또는 `"d3d9"`)를 설정합니다.

## 4단계: 입력 경로 진단 및 텍스트 훅 연결

- 기본 Win32 메시지 앱: `frida.enabled = false`로도 `PostMessageA` 클릭·키 입력이 동작할 수 있습니다.
- DirectInput 키보드 사용 게임: `frida.dinput_hook = true`. 시스템 `dinput8.dll`을 찾아 `GetDeviceState(256)`와 `Acquire`를 후킹합니다.
- `GetAsyncKeyState`/`GetKeyState` 사용 게임: `frida.win32_key_hook = true`.
- 자체 마우스 좌표 버퍼가 있는 게임: 어댑터 `onMoveMouse`/`onClickMouse`에서 내부 구조체에 논리 좌표를 기록합니다.
- 로컬라이제이션 텍스트 훅이 필요하면 `templates/adapter.js.tmpl`에서 `readCStringHex(strPtr, 160)` → `recordTextSample(res.hex, res.len)`을 연결하고, `text.decoder`를 `utf8`/`cp949`/`cp950`/`shift_jis`/`glyph_registry` 중 하나로 고릅니다.
- 빌드된 JS 번들을 `node --check`로 점검합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa build-agent <profile-path> --out scratch\<game>_agent.js
node --check scratch\<game>_agent.js
```

## 5단계: MCP 설정 생성 및 등록

`mcp-config` 명령이 단일 `.venv`와 프로파일을 기준으로 이식 가능한 MCP 등록 JSON(`env`는 플레이스홀더만 포함)을 생성합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa mcp-config --profile <profile-path>
```

출력된 `command`, `args`, `env` 항목의 플레이스홀더만 실제 실행 환경 값으로 채워 사용 중인 MCP 클라이언트에 등록합니다. 이후 `<prefix>_launch_client` → `<prefix>_watchdog_check` → `<prefix>_burst_capture` 순서로 스모크 검증을 수행하고, 독립 크롤러가 필요하면 `<prefix>_stop_client` 후 `<prefix>_start_crawl`을 실행합니다(선택적 외부 `kr-patch-qa` 게이트 사용 시 결과를 환류).
