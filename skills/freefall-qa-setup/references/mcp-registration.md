# MCP 서버 등록·검증·해제 절차

`freefall-qa`는 호스트 MCP 클라이언트에 대상별 서버를 등록해 에이전트가 직접 게임을 실행·캡처·조작·종료하도록 설계되어 있습니다. 이 문서는 하네스별 표준 등록, 검증, 해제 절차를 정리합니다.

## 1. MCP 등록이 필요한 이유 (격리 데스크톱 vs 일반 데스크톱)

- 일부 에이전트 셸은 격리 데스크톱(`WinSta0\exebox-*` 등)에서 실행됩니다. 이 환경에서는 구형 Direct3D 9 게임과 더미 D3D9 장치 생성 호출(`IDirect3D9::CreateDevice`)이 `D3DERR_NOTAVAILABLE (0x8876086a)`로 실패하여 화면 초기화와 입력 루프가 중단됩니다.
- 호스트 MCP 클라이언트에 서버를 등록하면 MCP 서버 프로세스가 일반 데스크톱 세션(`WinSta0\Default`)에서 기동됩니다. 사용자는 매번 별도 PowerShell 창을 띄우지 않아도 되고, 에이전트는 `launch_client`·`save_roi`·`burst_capture`·`stop_client` 같은 도구로 끝까지 검증할 수 있습니다.
- 격리 데스크톱을 `lpDesktop` 변경 등으로 우회하지 않습니다. 반드시 호스트 클라이언트의 공식 MCP 등록 경로를 사용합니다.

## 2. 등록 전 체크리스트

1. 프로파일 정적 검증을 먼저 통과합니다.
   ```powershell
   <project-dir>\.venv\Scripts\python.exe -m freefall_qa validate-profile <target-qa-dir>\<prefix>.toml
   ```
2. `[freefall].port`가 이미 등록된 다른 `freefall-qa` MCP 서버 포트와 겹치지 않는지 확인합니다.
3. 단일 `.venv` 환경이면 `<PREFIX>_CLIENT_PYTHON`은 빈 문자열 `""`로 유지합니다(MCP 서버 인터프리터 자동 재사용).
4. 비밀 값(`*_API_KEY`, `*_TOKEN`, `*_SECRET` 등)은 평문으로 넣지 않습니다. `mcp-config`는 평문 시크릿 리터럴을 `ERR_FFQA_MCP_SECRET_LITERAL`로 거부하며 `${ENV_VAR}` 참조나 클라이언트 비밀 저장소(`secretRef`)만 허용합니다.

## 3. 하네스별 등록·해제 절차

공통 CLI가 하네스별 등록 페이로드와 제거 명령을 함께 생성합니다.

### T3 Code

```powershell
<project-dir>\.venv\Scripts\python.exe -m freefall_qa mcp-config `
  --profile <target-qa-dir>\<prefix>.toml `
  --format t3 `
  --env <PREFIX>_GAME_DIR=<game-dir> `
  --env <PREFIX>_SCRATCH_DIR=<target-qa-dir>\scratch `
  --env <PREFIX>_LEDGER_DIR=<target-qa-dir>\ledger `
  --env <PREFIX>_CLIENT_PYTHON=
```

- 출력된 `arguments` 객체로 `t3_mcp_server_update`를 호출해 등록합니다(`settings.json`을 직접 수정하지 않습니다).
- 특정 프로젝트에서만 노출하려면 `--project-id <project-id>` 옵션을 추가합니다.
- 임시 검증이 끝나면 출력된 `remove_arguments` (`{"name": "...", "server": null}`)로 `t3_mcp_server_update`를 호출해 해제합니다.

### Claude Code

```powershell
<project-dir>\.venv\Scripts\python.exe -m freefall_qa mcp-config `
  --profile <target-qa-dir>\<prefix>.toml `
  --format claude `
  --env <PREFIX>_GAME_DIR=<game-dir> `
  --env <PREFIX>_SCRATCH_DIR=<target-qa-dir>\scratch `
  --env <PREFIX>_LEDGER_DIR=<target-qa-dir>\ledger `
  --env <PREFIX>_CLIENT_PYTHON=
```

- 출력된 `argv` 배열로 `claude mcp add --scope local ...`를 실행합니다.
- 해제할 때는 `remove_argv` (`claude mcp remove --scope local <server_name>`)를 실행합니다.

### Codex CLI

```powershell
<project-dir>\.venv\Scripts\python.exe -m freefall_qa mcp-config `
  --profile <target-qa-dir>\<prefix>.toml `
  --format codex `
  --env <PREFIX>_GAME_DIR=<game-dir> `
  --env <PREFIX>_SCRATCH_DIR=<target-qa-dir>\scratch `
  --env <PREFIX>_LEDGER_DIR=<target-qa-dir>\ledger `
  --env <PREFIX>_CLIENT_PYTHON=
```

- 출력된 `argv` 배열로 `codex mcp add ...`를 실행합니다.
- 해제할 때는 `remove_argv` (`codex mcp remove <server_name>`)를 실행합니다.

### Antigravity / 범용 JSON 클라이언트

```powershell
<project-dir>\.venv\Scripts\python.exe -m freefall_qa mcp-config `
  --profile <target-qa-dir>\<prefix>.toml `
  --format json `
  --env <PREFIX>_GAME_DIR=<game-dir> `
  --env <PREFIX>_SCRATCH_DIR=<target-qa-dir>\scratch `
  --env <PREFIX>_LEDGER_DIR=<target-qa-dir>\ledger `
  --env <PREFIX>_CLIENT_PYTHON=
```

- 출력된 `mcpServers` 객체를 클라이언트의 MCP 설정 파일에 병합합니다.
- 해제할 때는 해당 `<server_name>` 항목을 설정에서 삭제합니다.

## 4. 등록 후 검증 및 정리 체크리스트

1. 현재 세션에 도구가 바로 나타나지 않으면 새 스레드를 열거나 MCP 서버 목록을 리로드합니다.
2. 도구 목록에 `<prefix>_launch_client`, `<prefix>_client_status`, `<prefix>_watchdog_check`, `<prefix>_save_roi`, `<prefix>_burst_capture`, `<prefix>_start_story_crawl`, `<prefix>_crawl_status`, `<prefix>_recent_textdraw`, `<prefix>_log_finding`, `<prefix>_stop_client` 10개가 노출되는지 확인합니다.
3. 대상 앱을 띄우기 전에 `<prefix>_client_status`와 `<prefix>_watchdog_check`를 호출해 미연결 상태에서 안전하게 응답하는지 확인합니다.
4. 임시 스모크·검증 전용으로 등록한 서버는 작업이 끝난 뒤 `stop_client`로 소유 프로세스를 종료한 다음 MCP 등록을 해제합니다.
