---
name: freefall-qa-setup
description: "새 Windows 게임·GUI 앱에 freefall-qa 테스트 파이프라인을 초기 세팅하고 스캐폴딩할 때 사용합니다. 단일 .venv 부트스트랩, 읽기 전용 타깃 정찰(inspect-target), 프리셋별 프로파일·Frida 어댑터·커스텀 크롤러 자동 생성(scaffold), 캡처 프로브, MCP 등록을 단계별로 안내합니다."
---

# freefall-qa-setup

`freefall-qa-setup`은 **초기 환경 구축**과 **새 Windows 타깃 온보딩·스캐폴딩**을 전담합니다. 일상 런타임 QA 실행 문맥은 분리하고, 세팅이 끝나면 [freefall-qa-adapter](../freefall-qa-adapter/SKILL.md) 또는 [freefall-qa-run](../freefall-qa-run/SKILL.md)으로 넘깁니다.

## 단계별 온보딩 절차

### Phase 0: 단일 `.venv` 부트스트랩

로컬 `freefall` 클론 없이 고정 커밋의 업스트림 `walidboulanouar/freefall`과 `frida`·`mcp`·`pywin32`·`pillow`·`websockets`를 한 `.venv`에 설치합니다.

대상 작업 폴더 기준으로 설치된 라우터 스킬의 `bootstrap.py`를 실행합니다(공용 스킬 폴더 안에 `.venv`를 생성하지 마세요).

```powershell
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv
# 커밋/태그 고정 설치 시:
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --freefall-qa-ref <tag-or-sha>
<project-dir>\.venv\Scripts\python.exe -m freefall_qa doctor
```

`doctor` 결과에서 `ok: true`, `single_runtime_ready: true`, `upstream.missing: []`를 확인합니다.

### Phase 1: 읽기 전용 타깃 정찰 (`inspect-target`)

대상 폴더를 수정하거나 실행하지 않고 PE 아키텍처(`x86`/`x64`), 그래픽/입력 API, 엔진 힌트, 루트 프록시 DLL, 안티치트 시그니처를 확인합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa inspect-target --game-dir <game-dir>
```

- `anticheat_detected: true`이면 **즉시 Frida 주입을 중단**하고 `frida_blocked_anticheat` 프리셋만 허용합니다(명시적 `--preset`으로 우회하면 `ERR_FFQA_ANTICHEAT_BLOCKED` 오류가 발생합니다).
- `existing_proxy_dlls`가 탐지되면 인라인 훅 충돌 가능성을 기록해 두고 어댑터 작성 단계로 전달합니다.

### Phase 2: 프리셋 선택 및 스캐폴딩 (`scaffold`)

프리셋 비교 기준은 [references/presets-matrix.md](references/presets-matrix.md)를 확인합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa scaffold `
  --out <target-qa-dir> `
  --name "<Display Name>" `
  --prefix <tool_prefix> `
  --game-dir <game-dir> `
  --preset auto `
  --port 8768
```

생성 결과물:
- `<prefix>.toml`: `${PREFIX}_*` 환경변수만 사용하는 이식형 프로파일 (자동 `validate_profile` 통과 확인)
- `adapters/<prefix>_adapter.js`: `with_adapter` 활성 시 생성되는 `registerAdapter` 스켈레톤 (`CONFIG.extra` 기반 `0x0` 오프셋)
- `crawlers/<prefix>_crawler.py`: `--with-crawler` 지정 시 생성되는 `BaseCrawler`/`LinearCrawler` 확장 스켈레톤
- `env.example`: 빈 값 환경변수 템플릿
- `ONBOARDING_CHECKLIST.md`: 탐지 요약과 실행 순서 체크리스트

### Phase 3: 창 캡처 모드 프로브

대상 앱을 1회 띄운 상태에서 `PrintWindow` 플래그(`2`, `1`, `0`)의 밝기·분산·크기를 측정합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa probe-window --exe <ExeName>
```

- `pw2`에서 `std > 5`, `non_black_ratio > 0.1`이면 `capture.mode = "printwindow"` 또는 `"auto"`로 충분합니다.
- 모두 검은 화면이면 대상 렌더러에 따라 분기합니다. 구형 D3D9 게임이면 `legacy_d3d9_dinput` 백버퍼 훅 어댑터 단계로 넘기고, DX11+/Unity/Unreal/Electron 등 현대 렌더러는 창 모드·GPU 가속 옵션 또는 전용 캡처 백엔드를 먼저 확인합니다.

### Phase 4: MCP 설정 생성 및 등록

```powershell
.\.venv\Scripts\python.exe -m freefall_qa mcp-config --profile <target-qa-dir>/<prefix>.toml
```

출력된 `env` 플레이스홀더만 실제 로컬 환경 값으로 채워 MCP 클라이언트에 등록합니다.

## 다음 단계 라우팅

- D3D9 백버퍼 훅, 텍스트 훅, 내부 마우스 동기화, 커스텀 크롤러 구현이 필요하면 [freefall-qa-adapter](../freefall-qa-adapter/SKILL.md)로 이동합니다.
- 기본 프로파일·캡처만으로 준비가 끝났다면 [freefall-qa-run](../freefall-qa-run/SKILL.md)으로 이동해 첫 스모크와 QA 실행을 수행합니다.
- 세부 온보딩 팁과 장애 체크는 [../freefall-qa/references/onboarding-game.md](../freefall-qa/references/onboarding-game.md)와 [../freefall-qa/references/troubleshooting.md](../freefall-qa/references/troubleshooting.md)를 참고합니다.
